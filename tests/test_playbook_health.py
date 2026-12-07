"""Plan 2.2: a playbook that keeps losing on live-priced exits is de-sized, visibly.

The verdict needs a real sample (20 closed trades), a negative net AND a win rate under 40%.
Stale-mark settlements and voided rows are excluded because they do not measure the playbook.
Hand check, 20 trades at +/-1000: 7 wins and 13 losses -> net -6000, win rate 0.35 -> suspend.
"""

from __future__ import annotations

import inspect

import pytest

from analytics.go_desk import apply_playbook_health_cap
from data.journal import go_efficiency as go_eff


def _rows(n_win, win_pnl, n_loss, loss_pnl, *, key=("directional", "ICEBERG_FADE"), stale=None, exit_reason="STOP"):
    rows = []
    for pnl in [win_pnl] * n_win + [loss_pnl] * n_loss:
        rows.append({
            "mode": key[0], "strategy_key": key[1], "net_pnl_inr": pnl,
            "stale_mark_min": stale, "exit_reason": exit_reason,
        })
    return rows


KEY = "directional|ICEBERG_FADE"


def test_suspend_needs_sample_negative_net_and_low_win_rate():
    v = go_eff.playbook_health_from_rows(_rows(7, 1000.0, 13, -1000.0))[KEY]
    assert (v["n"], v["wins"], v["win_rate"], v["net_pnl_inr"]) == (20, 7, 0.35, -6000.0)
    assert v["verdict"] == "suspend"


def test_below_min_sample_is_thin_not_suspended():
    # Same 35% record, one trade short of the sample floor.
    v = go_eff.playbook_health_from_rows(_rows(6, 1000.0, 13, -1000.0))[KEY]
    assert v["n"] == 19 and v["verdict"] == "thin_sample"


def test_positive_net_is_ok_even_with_a_low_win_rate():
    # 7 wins x +3000 vs 13 losses x -1000: win rate 0.35 but net +8000.
    assert go_eff.playbook_health_from_rows(_rows(7, 3000.0, 13, -1000.0))[KEY]["verdict"] == "ok"


def test_negative_net_with_a_fine_win_rate_is_ok():
    # 9 wins x +100 vs 11 losses x -1000: net -10100 but win rate 0.45, so no suspend.
    v = go_eff.playbook_health_from_rows(_rows(9, 100.0, 11, -1000.0))[KEY]
    assert v["net_pnl_inr"] < 0 and v["verdict"] == "ok"


def test_stale_settlements_and_voids_do_not_count():
    live = _rows(7, 1000.0, 5, -1000.0)  # 12 live trades
    stale = _rows(0, 0.0, 8, -1000.0, stale=378.9, exit_reason="SESSION_END")
    voided = _rows(0, 0.0, 6, 0.0, exit_reason="VOID_CROSS_DAY")
    v = go_eff.playbook_health_from_rows(live + stale + voided)[KEY]
    assert v["n"] == 12 and v["verdict"] == "thin_sample"


def test_modes_are_kept_apart():
    rows = _rows(7, 1000.0, 13, -1000.0) + _rows(
        20, 1000.0, 0, 0.0, key=("structure", "ICEBERG_FADE"),
    )
    out = go_eff.playbook_health_from_rows(rows)
    assert out[KEY]["verdict"] == "suspend"
    assert out["structure|ICEBERG_FADE"]["verdict"] == "ok"


# --- the cap ---------------------------------------------------------------------------


def _health(verdict):
    return {KEY: {"verdict": verdict, "n": 20, "wins": 7, "net_pnl_inr": -6000.0, "window_days": 14}}


def test_suspend_turns_fire_into_a_visible_scout():
    soft: list[str] = []
    state, size, thesis = apply_playbook_health_cap(
        health=_health("suspend"), mode="directional", strategy_key="ICEBERG_FADE",
        state="FIRE", size="FULL", soft=soft, thesis="Fade the wall.",
    )
    assert (state, size) == ("SCOUT", "SCOUT")
    assert soft == ["playbook_underperforming"]
    assert thesis.startswith("SCOUT — ICEBERG_FADE is 7/20 winners, net ₹-6,000 over the last 14 days")
    assert thesis.endswith("Fade the wall.")


def test_suspend_never_promotes_hold_and_keeps_scout_a_scout():
    soft: list[str] = []
    assert apply_playbook_health_cap(
        health=_health("suspend"), mode="directional", strategy_key="ICEBERG_FADE",
        state="HOLD", size="FULL", soft=soft, thesis="t",
    ) == ("HOLD", "FULL", "t")
    assert soft == ["playbook_underperforming"]  # still on the record
    state, size, thesis = apply_playbook_health_cap(
        health=_health("suspend"), mode="directional", strategy_key="ICEBERG_FADE",
        state="SCOUT", size="FULL", soft=[], thesis="t",
    )
    assert (state, size, thesis) == ("SCOUT", "SCOUT", "t")


@pytest.mark.parametrize("health", [None, {}, _health("ok"), _health("thin_sample")])
def test_no_suspend_means_no_change(health):
    soft: list[str] = []
    assert apply_playbook_health_cap(
        health=health, mode="directional", strategy_key="ICEBERG_FADE",
        state="FIRE", size="FULL", soft=soft, thesis="t",
    ) == ("FIRE", "FULL", "t")
    assert soft == []


def test_a_different_playbook_is_untouched():
    assert apply_playbook_health_cap(
        health=_health("suspend"), mode="directional", strategy_key="ABSORPTION_BEAR",
        state="FIRE", size="FULL", soft=[], thesis="t",
    )[0] == "FIRE"


# --- ledger end to end, and the wiring -----------------------------------------------------


@pytest.fixture
def ge(tmp_path, monkeypatch):
    import data.journal.store as paper

    monkeypatch.setattr(go_eff, "_DB_PATH", tmp_path / "go_efficiency.db")
    monkeypatch.setattr(paper, "_DB_PATH", tmp_path / "paper.db")
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    go_eff._SCHEMA_READY_PATHS.clear()
    go_eff._LAST_EMIT_FP.clear()
    go_eff.ensure_schema()
    return go_eff


def test_ledger_window_excludes_old_rows(ge):
    from datetime import datetime, timedelta, timezone

    ist = timezone(timedelta(hours=5, minutes=30))
    now = datetime(2026, 12, 6, 12, 0, tzinfo=ist)
    assert ge.playbook_health(now=now) == {}  # nothing closed yet is not an error

    def stage_and_close(did, exit_premium, closed_at):
        ge.record_event("STAGE", {
            "id": did, "symbol": "NIFTY", "mode": "directional", "state": "FIRE", "score": 80,
            "strategy_key": "ICEBERG_FADE",
            "contracts": [{"action": "BUY", "opt_type": "CE", "strike": 24000, "ltp": 100.0}],
            "risk": {"credit_or_debit": -100.0},
            "context": {"spot": 24000.0, "lot_size": 65},
        }, trade_id=f"pt_{did}")
        ge.close_open(did, exit_premium=exit_premium, exit_reason="STOP", closed_at=closed_at)

    stage_and_close("recent", -80.0, "2026-12-04T11:00:00+05:30")  # lost: bought at 100, sold 80
    stage_and_close("old", -80.0, "2026-11-01T11:00:00+05:30")  # outside the 14-day window

    out = ge.playbook_health(now=now)
    assert out["directional|ICEBERG_FADE"]["n"] == 1


def test_go_compose_applies_the_health_cap():
    import web_server as ws

    src = inspect.getsource(ws._compose_go_decision_sync)
    assert "_apply_playbook_health(decision)" in src
    assert "apply_playbook_health_cap" in inspect.getsource(ws._apply_playbook_health)
