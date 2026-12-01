"""26-Nov: every GO mark leaves a trace of the chain row it was priced from.

Logging only. These tests also pin that the mark value itself is unchanged.
"""

from __future__ import annotations

import asyncio
import json

import pandas as pd
import pytest


@pytest.fixture
def ge(tmp_path, monkeypatch):
    import data.journal.go_efficiency as go_eff
    import data.journal.store as paper

    monkeypatch.setattr(go_eff, "_DB_PATH", tmp_path / "go_efficiency.db")
    monkeypatch.setattr(paper, "_DB_PATH", tmp_path / "paper.db")
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    go_eff._SCHEMA_READY_PATHS.clear()
    return go_eff


def _chain():
    # Two expiries share NIFTY CE 25500. Front (Nov 17) is 28.5; next week (Nov 24) is 191.7.
    return pd.DataFrame(
        [
            {"expiry": "2026-11-17", "strike": 25500.0, "type": "C", "mid": 28.5},
            {"expiry": "2026-11-24", "strike": 25500.0, "type": "C", "mid": 191.7},
            {"expiry": "2026-11-17", "strike": 25150.0, "type": "P", "mid": 1.45},
        ]
    )


def test_chain_leg_row_returns_front_expiry_and_price():
    import web_server as ws

    px, used = ws._chain_leg_row(_chain(), 25500.0, "CE", expiry="")
    assert (px, used) == (28.5, "2026-11-17")


def test_chain_leg_row_named_expiry_wins_over_front():
    import web_server as ws

    px, used = ws._chain_leg_row(_chain(), 25500.0, "CE", expiry="2026-11-24")
    assert (px, used) == (191.7, "2026-11-24")


def test_chain_leg_row_missing_strike_is_none():
    import web_server as ws

    assert ws._chain_leg_row(_chain(), 26000.0, "CE") == (None, None)


def test_chain_leg_ltp_value_unchanged_by_refactor():
    import web_server as ws

    assert ws._chain_leg_ltp(_chain(), 25500.0, "CE", expiry="") == 28.5
    assert ws._chain_leg_ltp(_chain(), 25150.0, "PE") == 1.45  # PE asked, only PE row exists
    assert ws._chain_leg_ltp(_chain(), 26000.0, "CE") is None


def test_record_mark_audit_writes_row_with_legs(ge):
    legs = [{"action": "BUY", "opt": "CE", "strike": 25500.0, "expiry_used": "2026-11-17", "price": 28.5}]
    ge.record_mark_audit("dec-1", source="chain_refresh", mark_premium=-28.5, mark_spot=25413.0, legs=legs)
    conn = ge._conn()
    row = conn.execute("SELECT decision_id, source, mark_premium, mark_spot, legs_json FROM go_mark_audit").fetchone()
    conn.close()
    assert row[0] == "dec-1" and row[1] == "chain_refresh"
    assert row[2] == -28.5 and row[3] == 25413.0
    assert json.loads(row[4]) == legs


def test_refresh_records_expiry_used_and_keeps_mark(ge, monkeypatch):
    import config
    import web_server as ws

    decision = {
        "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25500.0, "expiry": ""}],
    }
    monkeypatch.setattr(config, "is_market_open", lambda: True)
    monkeypatch.setattr(ge, "list_open", lambda sym, include_decision=True: [
        {"decision_id": "dec-9", "decision": decision},
    ])
    marks = []

    def spy_mark_open(decision_id, **kw):
        # Stand in for the real update: record what would have been written.
        marks.append((decision_id, kw["mark_premium"]))
        return {"decision_id": decision_id}

    monkeypatch.setattr(ge, "mark_open", spy_mark_open)

    class _Dash:
        contracts = _chain()
        levels = type("L", (), {"spot": 25413.0})()

    updated = asyncio.run(ws._go_refresh_open_marks("NIFTY", _Dash()))
    assert updated == 1
    assert marks == [("dec-9", -28.5)]  # BUY priced at front-expiry LTP, sign unchanged

    conn = ge._conn()
    row = conn.execute("SELECT source, legs_json FROM go_mark_audit WHERE decision_id='dec-9'").fetchone()
    conn.close()
    assert row[0] == "chain_refresh"
    legs = json.loads(row[1])
    assert legs[0]["expiry_used"] == "2026-11-17"
    assert legs[0]["price"] == 28.5
    assert legs[0]["strike"] == 25500.0


# --- 28-Nov: single-tick mark jump guard -------------------------------------------

def test_mark_jump_small_move_accepted_and_clears_pending():
    import web_server as ws

    ws._PENDING_MARK_JUMP.clear()
    assert ws._mark_jump_check("d1", -30.0, -40.0) == "accept"  # 33% move
    assert "d1" not in ws._PENDING_MARK_JUMP


def test_mark_jump_first_big_move_held_then_confirmed():
    import web_server as ws

    ws._PENDING_MARK_JUMP.clear()
    assert ws._mark_jump_check("d2", -30.0, -143.3) == "hold"  # 4.8x in one refresh
    assert ws._mark_jump_check("d2", -30.0, -143.3) == "accept"  # confirmed next refresh


def test_mark_jump_unconfirmed_spike_does_not_stick():
    import web_server as ws

    ws._PENDING_MARK_JUMP.clear()
    assert ws._mark_jump_check("d3", -30.0, -143.3) == "hold"
    assert ws._mark_jump_check("d3", -30.0, -31.0) == "accept"  # back to normal, spike dropped
    assert ws._mark_jump_check("d3", -30.0, -143.3) == "hold"  # a new spike is held again


def test_mark_jump_first_mark_always_accepted():
    import web_server as ws

    ws._PENDING_MARK_JUMP.clear()
    assert ws._mark_jump_check("d4", None, -28.5) == "accept"


def test_refresh_holds_single_tick_spike_without_writing_mark(ge, monkeypatch):
    import config
    import web_server as ws

    ws._PENDING_MARK_JUMP.clear()
    decision = {
        "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 25500.0, "expiry": ""}],
    }
    monkeypatch.setattr(config, "is_market_open", lambda: True)
    monkeypatch.setattr(ge, "list_open", lambda sym, include_decision=True: [
        {"decision_id": "dec-J", "decision": decision, "mark_premium": -28.5},
    ])
    marks = []
    monkeypatch.setattr(ge, "mark_open", lambda decision_id, **kw: marks.append(kw["mark_premium"]) or {})

    chain = _chain()
    chain.loc[(chain["strike"] == 25500.0) & (chain["expiry"] == "2026-11-17"), "mid"] = 143.3

    class _Dash:
        contracts = chain
        levels = type("L", (), {"spot": 25413.0})()

    assert asyncio.run(ws._go_refresh_open_marks("NIFTY", _Dash())) == 0
    assert marks == []  # the spike never reached go_open

    conn = ge._conn()
    src = [r[0] for r in conn.execute(
        "SELECT source FROM go_mark_audit WHERE decision_id='dec-J'"
    ).fetchall()]
    conn.close()
    assert src == ["held_jump"]  # held and visible in the audit trail


# --- 02-Dec: Bugbot mark-refresh guards -------------------------------------

def test_chain_source_next_uses_second_expiry_in_same_frame():
    import web_server as ws

    src, resolved = ws._chain_source_for_leg(_chain(), "next", next_df=None)
    assert resolved == "2026-11-24"
    px, used = ws._chain_leg_row(src, 25500.0, "CE", expiry=resolved)
    assert px == 191.7
    assert used == "2026-11-24"


def test_chain_source_next_uses_dedicated_next_df():
    import web_server as ws
    import pandas as pd

    next_df = pd.DataFrame([
        {"expiry": "2026-11-24", "strike": 25500.0, "type": "C", "mid": 191.7},
    ])
    src, resolved = ws._chain_source_for_leg(_chain(), "next", next_df=next_df)
    assert src is next_df
    px, used = ws._chain_leg_row(src, 25500.0, "CE", expiry=resolved)
    assert px == 191.7


def test_refresh_calendar_marks_near_and_next_separately(ge, monkeypatch):
    import config
    import web_server as ws

    decision = {
        "contracts": [
            {"action": "SELL", "opt_type": "CE", "strike": 25500.0, "expiry": "near"},
            {"action": "BUY", "opt_type": "CE", "strike": 25500.0, "expiry": "next"},
        ],
    }
    monkeypatch.setattr(config, "is_market_open", lambda: True)
    monkeypatch.setattr(ge, "list_open", lambda sym, include_decision=True: [
        {"decision_id": "dec-cal", "decision": decision, "mark_premium": None},
    ])
    marks = []
    monkeypatch.setattr(
        ge, "mark_open",
        lambda decision_id, **kw: marks.append(kw["mark_premium"]) or {"decision_id": decision_id},
    )
    async def _no_next(*_a, **_k):
        raise RuntimeError("no next-week dash — use same-frame second expiry")

    monkeypatch.setattr(ws, "_aload_active_dashboard", _no_next)

    class _Dash:
        contracts = _chain()
        levels = type("L", (), {"spot": 25413.0})()

    assert asyncio.run(ws._go_refresh_open_marks("NIFTY", _Dash())) == 1
    # sell front 28.5 − buy next 191.7 = −163.2
    assert marks == [-163.2]


def test_refresh_holds_partial_leg_book(ge, monkeypatch):
    import config
    import web_server as ws

    decision = {
        "contracts": [
            {"action": "SELL", "opt_type": "CE", "strike": 25500.0, "expiry": ""},
            {"action": "SELL", "opt_type": "PE", "strike": 25000.0, "expiry": ""},  # missing from chain
        ],
    }
    monkeypatch.setattr(config, "is_market_open", lambda: True)
    monkeypatch.setattr(ge, "list_open", lambda sym, include_decision=True: [
        {"decision_id": "dec-part", "decision": decision, "mark_premium": 30.0},
    ])
    marks = []
    monkeypatch.setattr(ge, "mark_open", lambda decision_id, **kw: marks.append(kw) or {})

    class _Dash:
        contracts = _chain()
        levels = type("L", (), {"spot": 25413.0})()

    assert asyncio.run(ws._go_refresh_open_marks("NIFTY", _Dash())) == 0
    assert marks == []
    conn = ge._conn()
    src = conn.execute(
        "SELECT source FROM go_mark_audit WHERE decision_id='dec-part'"
    ).fetchone()
    conn.close()
    assert src[0] == "held_partial"
