"""Silence resync escalate after K no-progress heals (14-Dec plan)."""

from __future__ import annotations

from unittest import mock

from sentinel.feed import live as live_mod
from sentinel.feed.live import LiveSentinelManager


def test_gap_resync_escalates_after_no_progress(monkeypatch):
    mgr = LiveSentinelManager()
    events: list[dict] = []

    def _event(name, **kwargs):
        events.append({"name": name, **kwargs})

    monkeypatch.setattr("app.obs.event", _event)
    monkeypatch.setattr(
        live_mod, "resolve_gex_levels_for_symbol",
        lambda symbol: {"call_wall": None, "put_wall": None, "flip": None, "magnet": None},
    )
    monkeypatch.setattr(
        mgr, "sync_live_session",
        lambda *a, **k: False,  # charts empty / fail
    )
    monkeypatch.setattr(
        live_mod, "list_recent_bars",
        lambda *a, **k: [],
    )
    monkeypatch.setattr(
        live_mod, "trailing_1m_gap_minutes",
        lambda bars, now_ist=None: 8,
    )

    class ImmediateThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(live_mod.threading, "Thread", ImmediateThread)

    # Force cool=0 so each schedule runs.
    for i in range(live_mod._RESYNC_NO_PROGRESS_LIMIT):
        mgr._gap_resync_at.clear()
        mgr._schedule_gap_resync(
            "SENSEX-FUT",
            "SENSEX",
            cooldown_s=0.0,
            trailing_gap_min=8,
            tick_age_s=120.0,
        )

    assert mgr._resync_no_progress.get("SENSEX-FUT") == live_mod._RESYNC_NO_PROGRESS_LIMIT
    assert mgr._resync_unhealable_until.get("SENSEX-FUT", 0) > 0
    names = [e["name"] for e in events]
    assert "sentinel.tape_unhealable" in names
    assert names.count("sentinel.resync_failed") >= live_mod._RESYNC_NO_PROGRESS_LIMIT


def test_gap_resync_progress_clears_counter(monkeypatch):
    mgr = LiveSentinelManager()
    mgr._resync_no_progress["NIFTY-FUT"] = 3

    monkeypatch.setattr("app.obs.event", lambda *a, **k: None)
    monkeypatch.setattr(
        live_mod, "resolve_gex_levels_for_symbol",
        lambda symbol: {},
    )
    monkeypatch.setattr(mgr, "sync_live_session", lambda *a, **k: True)
    monkeypatch.setattr(live_mod, "list_recent_bars", lambda *a, **k: [object()])
    monkeypatch.setattr(
        live_mod, "trailing_1m_gap_minutes",
        lambda bars, now_ist=None: 1,  # healed under gap minutes
    )

    class ImmediateThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(live_mod.threading, "Thread", ImmediateThread)
    mgr._gap_resync_at.clear()
    mgr._schedule_gap_resync(
        "NIFTY-FUT", "NIFTY", cooldown_s=0.0, trailing_gap_min=5,
    )
    assert mgr._resync_no_progress.get("NIFTY-FUT", 0) == 0
    assert "NIFTY-FUT" not in mgr._resync_unhealable_until


def test_gap_resync_missing_trail_before_is_not_progress(monkeypatch):
    """trail_before None + tip still lagging must increment no-progress (Bugbot)."""
    mgr = LiveSentinelManager()

    monkeypatch.setattr("app.obs.event", lambda *a, **k: None)
    monkeypatch.setattr(live_mod, "resolve_gex_levels_for_symbol", lambda symbol: {})
    monkeypatch.setattr(mgr, "sync_live_session", lambda *a, **k: True)
    monkeypatch.setattr(live_mod, "list_recent_bars", lambda *a, **k: [object()])
    monkeypatch.setattr(
        live_mod, "trailing_1m_gap_minutes",
        lambda bars, now_ist=None: 5,  # still above _GAP_RESYNC_MINUTES
    )

    class ImmediateThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(live_mod.threading, "Thread", ImmediateThread)
    mgr._gap_resync_at.clear()
    mgr._schedule_gap_resync("BANKNIFTY-FUT", "BANKNIFTY", cooldown_s=0.0)
    assert mgr._resync_no_progress.get("BANKNIFTY-FUT") == 1
