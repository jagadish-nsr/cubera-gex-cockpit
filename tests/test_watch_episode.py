"""CALL/PUT WATCH episode ledger — trigger stamp + kill/target resolution."""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from pathlib import Path
import json

from analytics.watch_episode import (
    derive_watch_levels,
    evaluate_watch_episode,
    open_watch_episode,
    resolve_episode_side,
    side_from_stance,
    _journal_path,
)

IST = timezone(timedelta(hours=5, minutes=30))


def test_derive_levels_call_uses_stretch_and_kill_text(tmp_path, monkeypatch):
    monkeypatch.setattr("analytics.watch_episode._journal_path", lambda: tmp_path)
    levels = derive_watch_levels(
        symbol="SENSEX",
        side="CALL",
        spot=82700,
        kill_text="Fail back below ₹82,500",
        stretch={"next_map_strike": 82800, "first_wall": 82500, "last_wall": 82700, "strike_step": 100},
        call_wall=82700,
        strike_step=100,
    )
    assert levels["kill_level"] == 82500.0
    assert levels["target_level"] == 82800.0


def test_open_and_resolve_target_hit(tmp_path, monkeypatch):
    monkeypatch.setattr("analytics.watch_episode._journal_path", lambda: tmp_path)
    now = datetime(2026, 11, 20, 10, 0, tzinfo=IST)
    ep = open_watch_episode(
        symbol="NIFTY",
        side="CALL",
        stance="CALL WATCH",
        spot=25500,
        now_ist=now,
        kill_text="Fail back below ₹25,450",
        stretch={"next_map_strike": 25550, "last_wall": 25500, "strike_step": 50},
        strike_step=50,
    )
    assert ep.status == "ACTIVE"
    assert "2026-11-20 10:00:00 IST" in ep.triggered_at
    assert ep.kill_level == 25450.0
    assert ep.target_level == 25550.0

    # Still active below target
    mid = evaluate_watch_episode(ep, spot=25520, now_ts=now.timestamp() + 60)
    assert mid.status == "ACTIVE"
    assert mid.mfe_pts == 20.0

    hit = evaluate_watch_episode(ep, spot=25555, now_ts=now.timestamp() + 120)
    assert hit.status == "TARGET_HIT"
    assert hit.resolved_at
    assert Path(tmp_path / f"{ep.episode_id}.json").exists()


def test_invalidate_on_kill(tmp_path, monkeypatch):
    monkeypatch.setattr("analytics.watch_episode._journal_path", lambda: tmp_path)
    now = datetime(2026, 11, 20, 14, 0, tzinfo=IST)
    ep = open_watch_episode(
        symbol="BANKNIFTY",
        side="CALL",
        stance="CALL WATCH",
        spot=64000,
        now_ist=now,
        kill_text="Fail back below ₹63,800",
        stretch={"next_map_strike": 64200, "last_wall": 64000},
        strike_step=100,
    )
    bad = evaluate_watch_episode(ep, spot=63750, now_ts=now.timestamp() + 300)
    assert bad.status == "INVALIDATED"
    assert bad.mae_pts < 0


def test_reuse_active_same_side_within_15m(tmp_path, monkeypatch):
    monkeypatch.setattr("analytics.watch_episode._journal_path", lambda: tmp_path)
    now = datetime(2026, 11, 20, 11, 0, tzinfo=IST)
    a = open_watch_episode(
        symbol="NIFTY", side="CALL", stance="CALL WATCH", spot=25600,
        now_ist=now, kill_text="Kill ₹25,500", stretch={"next_map_strike": 25650},
    )
    b = open_watch_episode(
        symbol="NIFTY", side="CALL", stance="CALL WATCH", spot=25610,
        now_ist=now + timedelta(minutes=5), kill_text="Kill ₹25,500",
        stretch={"next_map_strike": 25650},
    )
    assert a is not None and b is not None
    assert a.episode_id == b.episode_id


def test_side_follows_stance_not_map_side(tmp_path, monkeypatch):
    """23-Nov: CALL map migrations + PUT WATCH must not open CALL geometry."""
    monkeypatch.setattr("analytics.watch_episode._journal_path", lambda: tmp_path)
    assert side_from_stance("PUT WATCH") == "PUT"
    assert resolve_episode_side(stance="PUT WATCH", map_side="CALL") is None
    assert resolve_episode_side(stance="PUT WATCH", side="CALL") == "PUT"
    assert resolve_episode_side(stance="PUT WATCH", map_side="PUT") == "PUT"

    now = datetime(2026, 11, 23, 15, 20, tzinfo=IST)
    skipped = open_watch_episode(
        symbol="NIFTY",
        side="CALL",
        stance="PUT WATCH",
        spot=25366,
        now_ist=now,
        map_side="CALL",
        kill_text="Price gets back through ₹25,415",
        trigger_text="Hold the bearish tape idea; clear ₹25,350 if walls are split.",
        put_wall=25350,
        call_wall=25400,
        stretch={"next_map_strike": 25550, "last_wall": 25400},
    )
    assert skipped is None

    ep = open_watch_episode(
        symbol="NIFTY",
        side="CALL",  # stale arg — stance wins
        stance="PUT WATCH",
        spot=25366,
        now_ist=now,
        map_side="PUT",
        kill_text="Price gets back through ₹25,415",
        trigger_text="Hold below ₹25,350 with tape agreement.",
        put_wall=25350,
        call_wall=25400,
        stretch={"next_map_strike": 25300, "last_wall": 25350},
        strike_step=50,
    )
    assert ep is not None
    assert ep.side == "PUT"
    assert ep.stance == "PUT WATCH"
    assert ep.facts.get("map_side") == "PUT"
    # PUT geometry: target at or below spot
    assert ep.target_level <= ep.spot


def test_reuse_active_same_side_beyond_15m_prevents_stacking(tmp_path, monkeypatch):
    """25-Nov: 11:06 CALL stayed ACTIVE for 80m; later CALLs must reuse, not stack."""
    monkeypatch.setattr("analytics.watch_episode._journal_path", lambda: tmp_path)
    now = datetime(2026, 11, 25, 11, 6, tzinfo=IST)
    first = open_watch_episode(
        symbol="SENSEX", side="CALL", stance="CALL WATCH", spot=84330,
        now_ist=now, kill_text="Kill ₹84,200", stretch={"next_map_strike": 84600},
        strike_step=100,
    )
    second = open_watch_episode(
        symbol="SENSEX", side="CALL", stance="CALL WATCH", spot=84390,
        now_ist=now + timedelta(minutes=32), kill_text="Kill ₹84,250",
        stretch={"next_map_strike": 84600}, strike_step=100,
    )
    assert first is not None and second is not None
    assert first.episode_id == second.episode_id


def test_post_kill_cooldown_blocks_immediate_rearm(tmp_path, monkeypatch):
    """25-Nov: 09:54 PUT killed at 10:19 must not re-arm 36s later."""
    monkeypatch.setattr("analytics.watch_episode._journal_path", lambda: tmp_path)
    t0 = datetime(2026, 11, 25, 9, 54, tzinfo=IST)
    ep = open_watch_episode(
        symbol="SENSEX", side="PUT", stance="PUT WATCH", spot=83874,
        now_ist=t0, kill_text="Kill ₹83,960", stretch={"next_map_strike": 83600},
        strike_step=100,
    )
    assert ep is not None
    t_kill = datetime(2026, 11, 25, 10, 19, 0, tzinfo=IST)
    killed = evaluate_watch_episode(ep, spot=83970, now_ts=t_kill.timestamp())
    assert killed.status == "INVALIDATED"

    # 36s and 2m after kill -> blocked
    assert open_watch_episode(
        symbol="SENSEX", side="PUT", stance="PUT WATCH", spot=83933,
        now_ist=t_kill + timedelta(seconds=36), kill_text="Kill ₹84,020",
        strike_step=100,
    ) is None
    assert open_watch_episode(
        symbol="SENSEX", side="PUT", stance="PUT WATCH", spot=84011,
        now_ist=t_kill + timedelta(minutes=2), kill_text="Kill ₹84,100",
        strike_step=100,
    ) is None

    # Opposite side (CALL) is NOT blocked by PUT kill cooldown
    call_ep = open_watch_episode(
        symbol="SENSEX", side="CALL", stance="CALL WATCH", spot=84015,
        now_ist=t_kill + timedelta(minutes=2), kill_text="Kill ₹83,900",
        strike_step=100,
    )
    assert call_ep is not None and call_ep.side == "CALL"

    # After 5m cooldown -> PUT allowed again
    later_put = open_watch_episode(
        symbol="SENSEX", side="PUT", stance="PUT WATCH", spot=83900,
        now_ist=t_kill + timedelta(minutes=6), kill_text="Kill ₹84,000",
        strike_step=100,
    )
    assert later_put is not None and later_put.side == "PUT"


def test_derive_levels_enforces_min_kill_and_reachable_target_cap():
    """25-Nov: no 15.7-pt noise kills, no 60-pt half-risk fallback, no 997-pt targets."""
    # Noise-tight kill (15.7 pts on Sensex) widened to >= 80 pts
    tight = derive_watch_levels(
        symbol="SENSEX", side="CALL", spot=83965.7,
        kill_text="Fail back below ₹83,950", call_wall=84000, put_wall=83800,
        strike_step=100,
    )
    assert 83965.7 - tight["kill_level"] >= 80.0

    # Unreachable 997-pt WALL_CHASE target capped to <= 400 pts (or nearest reachable put_wall)
    far = derive_watch_levels(
        symbol="SENSEX", side="PUT", spot=83897.3,
        kill_text="Price gets back through ₹83,985",
        stretch={"next_map_strike": 82900, "last_wall": 83000},
        call_wall=85000, put_wall=83500, strike_step=100,
    )
    assert far["target_level"] == 83500.0  # nearest reachable put_wall (397.3 pts <= 400)
    assert far["kill_level"] == 83985.0

    # No reachable wall -> capped at 400 pts on Sensex
    far_no_wall = derive_watch_levels(
        symbol="SENSEX", side="PUT", spot=83897.3,
        kill_text="Price gets back through ₹83,985",
        stretch={"next_map_strike": 82900, "last_wall": 83000},
        call_wall=85000, put_wall=83000, strike_step=100,
    )
    assert round(83897.3 - far_no_wall["target_level"], 1) == 400.0



def _open_call(tmp_path, monkeypatch, now):
    monkeypatch.setattr("analytics.watch_episode._journal_path", lambda: tmp_path)
    return open_watch_episode(
        symbol="SENSEX", side="CALL", stance="CALL WATCH", spot=83900, now_ist=now,
        kill_text="Fail back below ₹83,800",
        stretch={"last_wall": 83900, "next_map_strike": 84000, "strike_step": 100},
        strike_step=100,
    )


def test_stale_active_copy_cannot_resurrect_a_resolved_episode(tmp_path, monkeypatch):
    """25 Nov Sensex: a resolved CALL WATCH was written back ACTIVE by a stale copy."""
    now = datetime(2026, 11, 25, 11, 6, tzinfo=IST)
    ep = _open_call(tmp_path, monkeypatch, now)
    stale_copy = type(ep)(**ep.to_dict())  # what a second evaluator holds in memory
    killed = evaluate_watch_episode(ep, spot=83700, now_ts=now.timestamp() + 600)
    assert killed.status == "INVALIDATED"

    # The stale evaluator now sees a spot that does not resolve anything.
    out = evaluate_watch_episode(stale_copy, spot=83890, now_ts=now.timestamp() + 700)
    assert out.status == "INVALIDATED"  # returns the resolved on-disk state
    on_disk = json.loads((tmp_path / f"{ep.episode_id}.json").read_text())
    assert on_disk["status"] == "INVALIDATED"
    assert on_disk["resolve_spot"] == 83700.0

    # Even a direct ACTIVE save is refused over a resolved file.
    from analytics.watch_episode import _save_episode
    _save_episode(stale_copy)
    assert json.loads((tmp_path / f"{ep.episode_id}.json").read_text())["status"] == "INVALIDATED"


def test_episode_never_resolves_on_another_days_spot(tmp_path, monkeypatch):
    """23 Nov Bank Nifty: resolved at 09:38 next morning, TARGET_HIT on the new day's spot."""
    now = datetime(2026, 11, 23, 14, 58, tzinfo=IST)
    ep = _open_call(tmp_path, monkeypatch, now)
    next_day = datetime(2026, 11, 25, 9, 38, tzinfo=IST)
    # 84,300 would be a target hit on the same day; on the next day it must not count.
    out = evaluate_watch_episode(ep, spot=84300, now_ts=next_day.timestamp())
    assert out.status == "EXPIRED"
    assert out.resolve_spot == 0.0
    assert out.mfe_pts == 0.0  # the new day's move was not folded in
    assert out.resolved_at == "2026-11-23 15:30:00 IST"
    assert "no cross-day spot" in out.facts["expired_reason"]


def test_same_day_after_the_close_still_resolves_on_that_days_spot(tmp_path, monkeypatch):
    now = datetime(2026, 11, 25, 15, 0, tzinfo=IST)
    ep = _open_call(tmp_path, monkeypatch, now)
    out = evaluate_watch_episode(ep, spot=83700, now_ts=datetime(2026, 11, 25, 15, 33, tzinfo=IST).timestamp())
    assert out.status == "INVALIDATED"


def test_unresolved_watch_expires_at_the_close_not_when_next_evaluated(tmp_path, monkeypatch):
    """26 Nov Sensex: 12:51 PUT and 14:42 CALL were stamped EXPIRED at 20:19:29."""
    now = datetime(2026, 11, 26, 14, 42, 15, tzinfo=IST)
    ep = _open_call(tmp_path, monkeypatch, now)
    late = datetime(2026, 11, 26, 20, 19, 29, tzinfo=IST)
    out = evaluate_watch_episode(ep, spot=83910, now_ts=late.timestamp())
    assert out.status == "EXPIRED"
    assert out.resolved_at == "2026-11-26 15:30:00 IST"
    assert out.facts["expired_reason"] == "session close"


def test_session_end_sweep_expires_a_watch_nobody_evaluated(tmp_path, monkeypatch):
    """27 Nov: an ACTIVE Sensex watch was still open after the session."""
    import analytics.watch_episode as we
    monkeypatch.setattr(we, "_WATCH_SESSION_END_DATE", None)
    # Keep the settle above the kill so this case is EXPIRED, not INVALIDATED.
    monkeypatch.setattr(
        we, "_spot_for_session_expire",
        lambda symbol, *, day, fallback: float(fallback or 83900),
    )
    now = datetime(2026, 11, 27, 12, 51, tzinfo=IST)
    ep = _open_call(tmp_path, monkeypatch, now)
    assert we.expire_active_at_session_end(now=datetime(2026, 11, 27, 15, 20, tzinfo=IST)) == 0
    on_disk = json.loads((tmp_path / f"{ep.episode_id}.json").read_text())
    assert on_disk["status"] == "ACTIVE"
    assert we.expire_active_at_session_end(now=datetime(2026, 11, 27, 15, 41, tzinfo=IST)) == 1
    on_disk = json.loads((tmp_path / f"{ep.episode_id}.json").read_text())
    assert on_disk["status"] == "EXPIRED"
    assert on_disk["resolved_at"] == "2026-11-27 15:30:00 IST"
    assert we.expire_active_at_session_end(now=datetime(2026, 11, 27, 15, 50, tzinfo=IST)) == 0


def test_session_end_sweep_uses_settlement_not_entry_spot(tmp_path, monkeypatch):
    """3-Dec: expired puts stamped resolve_spot = entry. Prefer settlement."""
    import analytics.watch_episode as we
    monkeypatch.setattr(we, "_journal_path", lambda: tmp_path)
    monkeypatch.setattr(we, "_WATCH_SESSION_END_DATE", None)
    monkeypatch.setattr(
        we,
        "_spot_for_session_expire",
        lambda symbol, *, day, fallback: 63275.7,
    )
    now = datetime(2026, 12, 3, 13, 29, tzinfo=IST)
    ep = open_watch_episode(
        symbol="BANKNIFTY",
        side="PUT",
        stance="PUT WATCH",
        spot=63193.35,
        now_ist=now,
        kill_text="Price gets back through ₹63,585",
        stretch={"next_map_strike": 63043.3, "last_wall": 63200, "strike_step": 100},
        strike_step=100,
        zone="BELOW_MAGNET",
        source="ALERT_TAPE",
    )
    assert ep is not None
    assert we.expire_active_at_session_end(now=datetime(2026, 12, 3, 15, 41, tzinfo=IST)) == 1
    on_disk = json.loads((tmp_path / f"{ep.episode_id}.json").read_text())
    assert on_disk["status"] == "EXPIRED"
    assert on_disk["resolve_spot"] == 63275.7
    assert on_disk["resolve_spot"] != on_disk["spot"]


def test_unresolved_watch_expires_three_hours_after_trigger(tmp_path, monkeypatch):
    now = datetime(2026, 11, 26, 10, 0, tzinfo=IST)
    ep = _open_call(tmp_path, monkeypatch, now)
    out = evaluate_watch_episode(ep, spot=83910, now_ts=datetime(2026, 11, 26, 14, 0, tzinfo=IST).timestamp())
    assert out.status == "EXPIRED"
    assert out.resolved_at == "2026-11-26 13:00:00 IST"
    assert out.facts["expired_reason"] == "3h without target or kill"


def test_derive_levels_rewrites_kill_text_when_level_moves():
    """4-Dec Sensex CALL: signal kill ₹84,457 was rewritten to spot−risk while text stayed."""
    levels = derive_watch_levels(
        symbol="SENSEX",
        side="CALL",
        spot=84056.93,
        kill_text="Price gets back through ₹84,457",
        invalidation_level=84457.0,
        call_wall=84000,
        put_wall=83500,
        strike_step=100,
    )
    assert levels["kill_level"] < 84056.93
    assert "84,457" not in levels["kill_text"]
    parsed = [
        float(x.replace(",", ""))
        for x in __import__("re").findall(r"₹([\d,]+(?:\.\d+)?)", levels["kill_text"])
    ]
    assert parsed and abs(parsed[-1] - levels["kill_level"]) <= 0.51


def _clock(cash_close, fno_close):
    from data.session_calendar import REGULAR_CLOCK
    from dataclasses import replace

    return replace(REGULAR_CLOCK, cash_close_min=cash_close, fno_close_min=fno_close)


def _arm(now):
    return open_watch_episode(
        symbol="NIFTY", side="PUT", stance="PUT WATCH", spot=25698.9, now_ist=now,
        kill_text="Price gets back through ₹25,864",
        stretch={"next_map_strike": 25638.9}, strike_step=50, source="ALERT_TAPE",
    )


def test_arming_cutoff_follows_the_session_calendar_not_a_hardcode(tmp_path, monkeypatch):
    """A session pinned to close at 15:20 must refuse a 15:25 watch; the regular one allows it."""
    import analytics.watch_episode as we

    monkeypatch.setattr(we, "_journal_path", lambda: tmp_path)
    t = datetime(2026, 12, 4, 15, 25, tzinfo=IST)

    monkeypatch.setattr("data.session_calendar.clock_for", lambda d=None: _clock(15 * 60 + 20, 15 * 60 + 30))
    assert _arm(t) is None  # 15:25 is after this session's 15:20 cash close

    monkeypatch.setattr("data.session_calendar.clock_for", lambda d=None: _clock(15 * 60 + 30, 15 * 60 + 40))
    assert _arm(t) is not None  # same minute, regular 15:30 close


def test_expiry_stamp_and_sweep_follow_the_session_calendar(tmp_path, monkeypatch):
    import analytics.watch_episode as we

    monkeypatch.setattr(we, "_journal_path", lambda: tmp_path)
    monkeypatch.setattr(we, "_WATCH_SESSION_END_DATE", None)
    monkeypatch.setattr(
        we, "_spot_for_session_expire", lambda symbol, *, day, fallback: float(fallback or 83900),
    )
    monkeypatch.setattr("data.session_calendar.clock_for", lambda d=None: _clock(15 * 60 + 10, 15 * 60 + 20))
    ep = _open_call(tmp_path, monkeypatch, datetime(2026, 11, 27, 12, 51, tzinfo=IST))

    # Before this session's 15:20 F&O close the sweep does nothing.
    assert we.expire_active_at_session_end(now=datetime(2026, 11, 27, 15, 15, tzinfo=IST)) == 0
    # At 15:21 it runs, and the stamp is this session's 15:10 cash close, not 15:30.
    assert we.expire_active_at_session_end(now=datetime(2026, 11, 27, 15, 21, tzinfo=IST)) == 1
    on_disk = json.loads((tmp_path / f"{ep.episode_id}.json").read_text())
    assert on_disk["status"] == "EXPIRED"
    assert on_disk["resolved_at"] == "2026-11-27 15:10:00 IST"


def test_unreadable_calendar_falls_back_to_the_regular_clock_loudly(caplog, monkeypatch):
    import analytics.watch_episode as we

    def boom(d=None):
        raise RuntimeError("calendar down")

    monkeypatch.setattr("data.session_calendar.clock_for", boom)
    with caplog.at_level("WARNING"):
        clock = we._session_clock(datetime(2026, 12, 4, tzinfo=IST).date())
    assert clock.cash_close_min == 15 * 60 + 30 and clock.fno_close_min == 15 * 60 + 40
    assert "session calendar unreadable" in caplog.text


def test_open_watch_refuses_after_cash_session_close(tmp_path, monkeypatch):
    """4-Dec NF PUT opened 15:34 after session-end expire stamped 15:30."""
    monkeypatch.setattr("analytics.watch_episode._journal_path", lambda: tmp_path)
    late = datetime(2026, 12, 4, 15, 34, tzinfo=IST)
    ep = open_watch_episode(
        symbol="NIFTY",
        side="PUT",
        stance="PUT WATCH",
        spot=25698.9,
        now_ist=late,
        kill_text="Price gets back through ₹25,864",
        stretch={"next_map_strike": 25638.9},
        strike_step=50,
        source="ALERT_TAPE",
    )
    assert ep is None


def test_open_watch_refuses_on_degraded_book(tmp_path, monkeypatch):
    """A frozen LKGS book must not arm a watch; the same call on a live book does."""
    monkeypatch.setattr("analytics.watch_episode._journal_path", lambda: tmp_path)
    at = datetime(2026, 12, 7, 15, 4, tzinfo=IST)
    kwargs = dict(
        symbol="SENSEX",
        side="CALL",
        stance="CALL WATCH",
        spot=84164.28,
        now_ist=at,
        kill_text="Price gets back through ₹84,000",
        call_wall=84000.0,
        stretch={"next_map_strike": 84344.3},
        strike_step=100,
        zone="ABOVE_MAGNET",
        source="ALERT_TAPE",
    )
    assert open_watch_episode(**kwargs, book_degraded=True) is None
    assert open_watch_episode(**kwargs, book_degraded=False) is not None


def test_chain_is_degraded_reads_published_snap_meta(monkeypatch):
    from app import readiness
    monkeypatch.setenv("COCKPIT_INGEST_EXTERNAL", "1")
    import time as _t
    meta = {"fetched_at_epoch": _t.time() - 30, "degraded": True, "degraded_reason": "lkgs"}
    monkeypatch.setattr("app.latest_snap.read_snap_meta", lambda sym: meta)
    assert readiness.chain_is_degraded("SENSEX") is True
    meta["degraded"] = False
    assert readiness.chain_is_degraded("SENSEX") is False
