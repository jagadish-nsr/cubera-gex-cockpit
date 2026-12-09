"""A trailing-gap resync must not run while on_tick still holds the feed lock.

_LOCK is a plain Lock. _schedule_gap_resync takes it again. Calling that from
inside on_tick's `with _LOCK` block deadlocks the tick thread, and the 1m tape
stops. The spy records the lock state so a regression fails instead of hanging.
"""

from __future__ import annotations

from datetime import datetime

from sentinel.feed import live
from sentinel.feed.live import IST, LiveSentinelManager
from sentinel.models import Bar


def _bar(start: datetime) -> Bar:
    return Bar(
        "NIFTY-FUT", "1m", start,
        24000.0, 24010.0, 23990.0, 24005.0,
        1000, 15, 600, 400, 200, 0.2, 1.0, 200,
        24000.0, 24020.0, 24040.0, 23980.0, 23960.0,
    )


class _Agg:
    def __init__(self, bar: Bar) -> None:
        self._bar = bar

    def add_tick(self, **_kwargs):
        return self._bar

    def check_micro_burst(self, _tick_dt):
        return None


def test_trailing_gap_resync_runs_after_the_tick_lock_is_released(monkeypatch):
    tip = datetime(2026, 12, 1, 14, 4, tzinfo=IST)
    tick_at = datetime(2026, 12, 1, 14, 8, tzinfo=IST)
    bar = _bar(tip)

    mgr = LiveSentinelManager()
    # A running silence poller must not call this instance during the assertion.
    with live._SILENCE_WATCHDOG_LOCK:
        if mgr in live._SILENCE_WATCH_MANAGERS:
            live._SILENCE_WATCH_MANAGERS.remove(mgr)
    mgr._aggregators["NIFTY-FUT"] = _Agg(bar)
    mgr._ensure_silence_watchdog = lambda: None
    mgr._arm_recommendations_if_needed = lambda: None

    monkeypatch.setattr(live, "save_bar", lambda *_a, **_k: None)
    monkeypatch.setattr(live, "save_signal", lambda *_a, **_k: None)
    monkeypatch.setattr(live, "save_outcome", lambda *_a, **_k: None)
    monkeypatch.setattr(live, "list_recent_bars", lambda *_a, **_k: [bar])
    monkeypatch.setattr(live, "list_recent_signals", lambda *_a, **_k: [])
    monkeypatch.setattr(
        LiveSentinelManager, "_normalize_tick_time",
        lambda _self, _ltt, _now: tick_at,
    )

    seen = []

    def _spy(instrument_id, symbol, **_kw):
        seen.append((instrument_id, symbol, live._LOCK.locked()))

    mgr._schedule_gap_resync = _spy
    # Live tip + short trailing lag uses the stuck threshold; force a stuck tip.
    monkeypatch.setattr(live, "trailing_1m_gap_minutes", lambda *_a, **_k: 8)
    mgr.on_tick({"ltp": 24000.0, "ltt": None}, "NIFTY")

    assert seen == [("NIFTY-FUT", "NIFTY", False)]
