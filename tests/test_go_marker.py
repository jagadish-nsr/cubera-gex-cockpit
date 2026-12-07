"""Open staged GOs are marked server-side, whether or not a browser is on that index.

4-Dec: BANKNIFTY STRUCTURE was last marked 09:21:29 (marks only refreshed when the UI polled
/api/go/alerts for the symbol on screen), then sat unmarked for ~6h. No time stop, hard stop
or trail could run, and SESSION_END booked the 09:21 mark as its exit.
"""

from __future__ import annotations

import asyncio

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
    go_eff._LAST_EMIT_FP.clear()
    go_eff.ensure_schema()
    return go_eff


def _stage(ge, did, symbol, strike, ltp, opt="CE"):
    decision = {
        "id": did,
        "symbol": symbol,
        "mode": "directional",
        "state": "FIRE",
        "score": 80,
        "strategy_key": "STRUCTURE",
        "contracts": [{"action": "BUY", "opt_type": opt, "strike": strike, "ltp": ltp}],
        "risk": {"credit_or_debit": -ltp},
        "context": {"spot": float(strike), "lot_size": 30},
    }
    ge.record_event("STAGE", decision, trade_id=f"pt_{did}")


def _dash(strike, mid, spot):
    class _D:
        contracts = pd.DataFrame(
            [{"expiry": "2026-12-29", "strike": float(strike), "type": "C", "mid": float(mid)}]
        )
        levels = type("L", (), {"spot": float(spot)})()

    return _D()


# --- the marker reaches every index, not just the one on screen ---------------------


def test_cycle_marks_every_index_with_an_open_go(ge, monkeypatch):
    import web_server as ws

    _stage(ge, "bn1", "BANKNIFTY", 63300, 1156.83)
    _stage(ge, "sx1", "SENSEX", 84000, 300.0)
    # NIFTY has none and must not be loaded at all.
    loaded, refreshed = [], []

    async def fake_load(sym, win=None, timeout=25.0):
        loaded.append(sym)
        return _dash(63300, 1100, 63400)

    async def fake_refresh(sym, dash):
        refreshed.append(sym)
        return 1

    monkeypatch.setattr(ws, "_aload_active_dashboard", fake_load)
    monkeypatch.setattr(ws, "_go_refresh_open_marks", fake_refresh)

    out = asyncio.run(ws._go_mark_cycle("current_week"))

    assert out == {"BANKNIFTY": 1, "SENSEX": 1}
    assert loaded == ["BANKNIFTY", "SENSEX"]
    assert refreshed == ["BANKNIFTY", "SENSEX"]


def test_cycle_does_nothing_when_nothing_is_open(ge, monkeypatch):
    import web_server as ws

    async def boom(*a, **k):  # pragma: no cover - must not be reached
        raise AssertionError("no open GO, so no chain load")

    monkeypatch.setattr(ws, "_aload_active_dashboard", boom)
    assert asyncio.run(ws._go_mark_cycle("current_week")) == {}


def test_cycle_reports_an_unreadable_chain_loudly_and_rate_limited(ge, monkeypatch):
    import web_server as ws

    _stage(ge, "bn2", "BANKNIFTY", 63300, 1156.83)
    events = []

    async def no_chain(sym, win=None, timeout=25.0):
        return None

    async def never(sym, dash):  # pragma: no cover - must not mark from a missing chain
        raise AssertionError("must not mark without a chain")

    monkeypatch.setattr(ws, "_aload_active_dashboard", no_chain)
    monkeypatch.setattr(ws, "_go_refresh_open_marks", never)
    monkeypatch.setattr(ws, "event", lambda name, **kw: events.append((name, kw)))
    ws._GO_MARK_NO_CHAIN_LOGGED.clear()

    assert asyncio.run(ws._go_mark_cycle("current_week")) == {"BANKNIFTY": 0}
    assert asyncio.run(ws._go_mark_cycle("current_week")) == {"BANKNIFTY": 0}

    assert [e[0] for e in events] == ["go.mark.no_chain"]  # second pass is inside the window
    assert events[0][1]["symbol"] == "BANKNIFTY" and events[0][1]["open"] == 1


def test_off_screen_position_gets_its_hard_stop(ge, monkeypatch):
    """A BANKNIFTY long that never ran is stopped without anyone viewing BANKNIFTY.

    Hand check: entry 100, hard stop at 35% below = 65. Chain mid 60 <= 65 -> HARD_STOP
    settled at the stop, not at the mark.
    """
    import web_server as ws

    _stage(ge, "bn3", "BANKNIFTY", 55000, 100.0)
    ws._PENDING_MARK_JUMP.clear()

    async def fake_load(sym, win=None, timeout=25.0):
        return _dash(55000, 60.0, 55020)

    monkeypatch.setattr(ws, "_aload_active_dashboard", fake_load)

    out = asyncio.run(ws._go_mark_cycle("current_week"))

    assert out == {"BANKNIFTY": 1}
    assert ge.list_open("BANKNIFTY") == []
    closed = ge.list_closed_today("BANKNIFTY")
    assert len(closed) == 1
    assert closed[0]["exit_reason"] == "HARD_STOP"
    conn = ge._conn()
    stored = conn.execute(
        "SELECT exit_premium FROM go_open WHERE decision_id = 'bn3'"
    ).fetchone()[0]
    conn.close()
    assert stored == -65.0


def test_marker_arm_is_idempotent_and_can_be_disabled(monkeypatch):
    import web_server as ws

    async def run():
        monkeypatch.setattr(ws, "_GO_MARK_TASK", None)
        monkeypatch.setenv("COCKPIT_GO_MARKER", "0")
        ws._ensure_go_marker()
        assert ws._GO_MARK_TASK is None

        monkeypatch.setenv("COCKPIT_GO_MARKER", "1")
        ws._ensure_go_marker()
        first = ws._GO_MARK_TASK
        assert first is not None and not first.done()
        ws._ensure_go_marker()
        assert ws._GO_MARK_TASK is first
        first.cancel()
        try:
            await first
        except asyncio.CancelledError:
            pass

    asyncio.run(run())


def test_startup_arms_the_marker_in_both_ingest_modes():
    """The marker must start before the external-ingest early return."""
    import inspect

    import web_server as ws

    src = inspect.getsource(ws._start_ingest_lanes)
    assert '_run_lane("go.marker", _ensure_go_marker)' in src
    assert src.index("go.marker") < src.index("if external:")


# --- settlement never presents an old mark as a live exit ---------------------------


def _set_updated_at(ge, did, stamp):
    conn = ge._conn()
    conn.execute("UPDATE go_open SET updated_at = ? WHERE decision_id = ?", (stamp, did))
    conn.commit()
    conn.close()


def test_session_end_on_a_stale_mark_is_flagged(ge):
    _stage(ge, "stale1", "BANKNIFTY", 63300, 1156.83)
    _set_updated_at(ge, "stale1", "2026-12-04T09:21:29+05:30")

    settled = ge.close_open(
        "stale1", exit_reason="SESSION_END", closed_at="2026-12-04T15:40:20+05:30",
    )

    # 09:21:29 -> 15:40:20 is 378.85 min.
    assert settled["stale_mark_min"] == pytest.approx(378.9, abs=0.1)


def test_session_end_on_a_fresh_mark_is_not_flagged(ge):
    _stage(ge, "fresh1", "BANKNIFTY", 63300, 1156.83)
    _set_updated_at(ge, "fresh1", "2026-12-04T15:38:20+05:30")

    settled = ge.close_open(
        "fresh1", exit_reason="SESSION_END", closed_at="2026-12-04T15:40:20+05:30",
    )

    assert "stale_mark_min" not in settled


def test_unreadable_mark_stamp_counts_as_stale(ge):
    _stage(ge, "junk1", "BANKNIFTY", 63300, 1156.83)
    _set_updated_at(ge, "junk1", "not-a-time")

    settled = ge.close_open(
        "junk1", exit_reason="SESSION_END", closed_at="2026-12-04T15:40:20+05:30",
    )

    assert settled["stale_mark_min"] == ge.UNKNOWN_MARK_AGE_MIN


def test_explicit_exit_premium_is_never_flagged_stale(ge):
    """A rotate or manual close that supplies its own exit price did not use the stored mark."""
    _stage(ge, "rot1", "BANKNIFTY", 63300, 1156.83)
    _set_updated_at(ge, "rot1", "2026-12-04T09:21:29+05:30")

    settled = ge.close_open(
        "rot1", exit_premium=-1100.0, exit_reason="ROTATE_STOP",
        closed_at="2026-12-04T15:40:20+05:30",
    )

    assert "stale_mark_min" not in settled


# --- the scorecard keeps stale-mark settlements apart from live-priced P&L ----------


def _srow(net, stale):
    return {"net_pnl_inr": net, "stale_mark_min": stale}


def test_stale_settlement_stats_hand_checked():
    """+800 priced off a 6h-old mark, +100 and -300 live: headline net is +600, live net -200."""
    from data.journal.go_efficiency import STALE_MARK_MIN, stale_settlement_stats

    out = stale_settlement_stats([_srow(800.0, 379.0), _srow(100.0, None), _srow(-300.0, None)])
    assert out["stale_settled"] == 1
    assert out["stale_settled_net_inr"] == 800.0
    assert out["net_pnl_ex_stale_inr"] == -200.0
    assert out["stale_mark_threshold_min"] == STALE_MARK_MIN


def test_stale_settlement_stats_empty_is_none_not_zero():
    from data.journal.go_efficiency import stale_settlement_stats

    for rows in (None, [], [{"net_pnl_inr": None, "stale_mark_min": None}]):
        out = stale_settlement_stats(rows)
        assert out["stale_settled"] == 0
        assert out["stale_settled_net_inr"] is None
        assert out["net_pnl_ex_stale_inr"] is None


def _set_mark(ge, did, premium, stamp):
    conn = ge._conn()
    conn.execute(
        "UPDATE go_open SET mark_premium = ?, updated_at = ? WHERE decision_id = ?",
        (premium, stamp, did),
    )
    conn.commit()
    conn.close()


def _stored(ge, did):
    conn = ge._conn()
    row = conn.execute(
        "SELECT stale_mark_min, net_pnl_inr FROM go_open WHERE decision_id = ?", (did,)
    ).fetchone()
    conn.close()
    return row


def test_stale_close_persists_the_flag_and_the_scorecard_splits_it(ge):
    # A: long BN 100 -> marked 130 at 09:21, settled at 15:40 on that mark (a profit that was
    # never a live exit). B: long BN 100, explicit live exit at 80 (a loss).
    _stage(ge, "stl_a", "BANKNIFTY", 55000, 100.0)
    _stage(ge, "stl_b", "BANKNIFTY", 55100, 100.0)
    _set_mark(ge, "stl_a", -130.0, "2026-12-04T09:21:29+05:30")

    ge.close_open("stl_a", exit_reason="SESSION_END", closed_at="2026-12-04T15:40:20+05:30")
    ge.close_open(
        "stl_b", exit_premium=-80.0, exit_reason="MANUAL", closed_at="2026-12-04T15:40:21+05:30",
    )

    a_stale, a_net = _stored(ge, "stl_a")
    b_stale, b_net = _stored(ge, "stl_b")
    assert a_stale == pytest.approx(378.9, abs=0.1)
    assert b_stale is None  # an explicit exit price was not read off a stored mark
    assert a_net > 0 > b_net

    pnl = ge.summarize("BANKNIFTY")["pnl"]
    assert pnl["closed_count"] == 2
    assert pnl["stale_settled"] == 1
    assert pnl["stale_settled_net_inr"] == pytest.approx(a_net)
    assert pnl["net_pnl_inr"] == pytest.approx(a_net + b_net)
    assert pnl["net_pnl_ex_stale_inr"] == pytest.approx(b_net)  # live-priced book is the loss


def test_live_priced_stop_leaves_the_flag_empty(ge, monkeypatch):
    """A hard stop prices at the current mark, so there is nothing stale to flag."""
    import web_server as ws

    _stage(ge, "live_hs", "BANKNIFTY", 55000, 100.0)
    ws._PENDING_MARK_JUMP.clear()

    async def fake_load(sym, win=None, timeout=25.0):
        return _dash(55000, 60.0, 55020)

    monkeypatch.setattr(ws, "_aload_active_dashboard", fake_load)
    asyncio.run(ws._go_mark_cycle("current_week"))

    stale, _net = _stored(ge, "live_hs")
    assert stale is None
