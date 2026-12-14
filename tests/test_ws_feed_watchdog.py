"""Tick-age stale-feed watchdog + post-FEED_DOWN tape heal (14-Dec plan)."""

from __future__ import annotations

from unittest import mock

import pytest

from app import ws_spot_feed as feed


@pytest.fixture(autouse=True)
def _reset_status():
    feed._STATUS.update({
        "ws_connected": False,
        "ws_error": None,
        "ws_symbol_ticks": {},
        "last_tick_epoch": None,
        "started_at": None,
        "silent_reconnects": 0,
        "last_silent_reconnect_epoch": None,
        "stale_feed_reconnects": 0,
        "last_stale_feed_reconnect_epoch": None,
        "feed_recovery_armed": False,
        "last_feed_recovery_heal_epoch": None,
        "feed_recovery_attempts": 0,
        "feed_recovery_in_flight": False,
    })
    yield
    feed._STATUS["ws_connected"] = False


def test_reconnect_if_silent_requests_once_when_connected_but_silent(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(feed, "_this_process_owns_feed", lambda: True)
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr(feed, "request_reconnect", lambda reason="token_refresh": calls.append(reason))
    feed._STATUS["ws_connected"] = True
    feed._STATUS["last_tick_epoch"] = 1000.0

    assert feed.reconnect_if_silent(now=1000.0 + 5600.0) is True
    assert calls == ["stale_feed"]
    assert feed._STATUS["stale_feed_reconnects"] == 1
    assert feed._STATUS["feed_recovery_armed"] is True

    # Cooldown blocks a second call.
    assert feed.reconnect_if_silent(now=1000.0 + 5600.0 + 30.0) is False
    assert calls == ["stale_feed"]

    # After cooldown, reconnect again.
    assert feed.reconnect_if_silent(now=1000.0 + 5600.0 + 130.0) is True
    assert calls == ["stale_feed", "stale_feed"]


def test_reconnect_if_silent_skips_closed_fresh_or_disconnected(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(feed, "_this_process_owns_feed", lambda: True)
    monkeypatch.setattr(feed, "request_reconnect", lambda reason="token_refresh": calls.append(reason))
    feed._STATUS["ws_connected"] = True
    feed._STATUS["last_tick_epoch"] = 1000.0

    monkeypatch.setattr("config.is_market_open", lambda *a, **k: False)
    assert feed.reconnect_if_silent(now=2000.0) is False

    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    feed._STATUS["last_tick_epoch"] = 1990.0  # age 10s under silence_s
    assert feed.reconnect_if_silent(now=2000.0) is False

    feed._STATUS["ws_connected"] = False
    feed._STATUS["last_tick_epoch"] = 1000.0
    assert feed.reconnect_if_silent(now=2000.0) is False
    assert calls == []


def test_readiness_stays_feed_down_after_reconnect_request(monkeypatch):
    """Watchdog never masks failure — silent feed still burns ready."""
    from app import readiness

    monkeypatch.setattr(feed, "_this_process_owns_feed", lambda: True)
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr(feed, "request_reconnect", lambda reason="token_refresh": None)
    feed._STATUS["ws_connected"] = True
    feed._STATUS["last_tick_epoch"] = 1000.0
    feed.reconnect_if_silent(now=1000.0 + 5600.0)

    # Feed probe reads ws status; keep it silent.
    monkeypatch.setattr(
        "app.ws_spot_feed.get_status",
        lambda: {
            "ws_connected": True,
            "is_live": False,
            "last_tick_age_s": 5600.0,
            "ws_error": "Reconnect requested (stale_feed)",
        },
    )
    # Avoid unrelated readiness burns from chains/token/ingest.
    monkeypatch.setattr(readiness, "_chain_probe", lambda s: {"ok": True, "degraded": False, "age_s": 5})
    monkeypatch.setattr(readiness, "_spot_probe", lambda s: {"ok": True, "age_s": 5})
    monkeypatch.setattr(readiness, "_circuit_probe", lambda s: {"ok": True, "state": "CLOSED"})
    monkeypatch.setattr(readiness, "_ingest_probe", lambda: {"ok": True, "required": False})
    monkeypatch.setattr(readiness, "_token_probe", lambda: {"ok": True, "reason": ""})
    monkeypatch.setattr(
        readiness, "_nse_fallback_probe",
        lambda symbols: {"active": False, "ok": True, "reason": "", "symbols": []},
    )
    monkeypatch.setattr(
        readiness, "_feed_probe",
        lambda: {
            "ok": False,
            "reason": "feed_age_5600s",
            "is_live": False,
            "last_tick_age_s": 5600.0,
        },
    )

    payload = readiness.build_readiness(market_open=True)
    assert payload["ready"] is False
    assert payload["degrade_mode"] == "FEED_DOWN"
    assert any("feed_age" in r for r in payload["reasons"])


def test_write_beat_still_heals_when_watchdog_raises(tmp_path, monkeypatch):
    from app import ingest_heartbeat as hb

    heal = mock.Mock(return_value=False)
    monkeypatch.setattr(hb, "heartbeat_path", lambda: tmp_path / "beat.json")
    monkeypatch.setattr(hb, "_local_feed_detail", lambda: {
        "ws_connected": True, "is_live": False, "last_tick_age_s": 99.0, "ws_error": None,
    })
    monkeypatch.setattr(
        "app.ws_spot_feed.reconnect_if_silent",
        mock.Mock(side_effect=RuntimeError("boom")),
    )
    monkeypatch.setattr(
        "app.ws_spot_feed.maybe_heal_tapes_after_feed_recovery",
        heal,
    )
    path = hb.write_beat(role="ingest")
    assert path.exists()
    heal.assert_called_once()


def test_feed_recovery_schedules_fut_sync_and_disarms_when_tips_ok(monkeypatch):
    sync_calls: list[tuple] = []

    monkeypatch.setattr(feed, "_this_process_owns_feed", lambda: True)
    monkeypatch.setattr(
        "config.is_market_open",
        lambda *a, **k: True,
    )
    monkeypatch.setattr(feed, "is_ws_live", lambda max_silence_s=10.0: True)

    def _fake_sync(iid, sym, force=False, **kwargs):
        sync_calls.append((iid, sym, force))
        return True

    monkeypatch.setattr(
        "sentinel.feed.live.sync_live_sentinel_if_needed",
        _fake_sync,
    )
    monkeypatch.setattr(
        "sentinel.storage.db.list_recent_bars",
        lambda *a, **k: [object()],
    )
    monkeypatch.setattr(
        "sentinel.feed.live.trailing_1m_gap_minutes",
        lambda bars, now_ist=None: 1,
    )

    feed._STATUS["feed_recovery_armed"] = True
    feed._STATUS["last_tick_epoch"] = 1000.0

    class ImmediateThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(feed.threading, "Thread", ImmediateThread)

    assert feed.maybe_heal_tapes_after_feed_recovery(now=1005.0) is True
    assert feed._STATUS["feed_recovery_armed"] is False
    assert feed._STATUS["feed_recovery_in_flight"] is False
    assert [c[0] for c in sync_calls] == ["NIFTY-FUT", "BANKNIFTY-FUT", "SENSEX-FUT"]
    assert all(c[2] is True for c in sync_calls)

    # Cooldown after successful heal
    feed._STATUS["feed_recovery_armed"] = True
    assert feed.maybe_heal_tapes_after_feed_recovery(now=1010.0) is False


def test_feed_recovery_stays_armed_when_trail_unknown(monkeypatch):
    """trail None must not count as healed (Bugbot)."""
    monkeypatch.setattr(feed, "_this_process_owns_feed", lambda: True)
    monkeypatch.setattr("config.is_market_open", lambda *a, **k: True)
    monkeypatch.setattr(feed, "is_ws_live", lambda max_silence_s=10.0: True)
    monkeypatch.setattr(
        "sentinel.feed.live.sync_live_sentinel_if_needed",
        lambda *a, **k: True,
    )
    monkeypatch.setattr(
        "sentinel.storage.db.list_recent_bars",
        lambda *a, **k: [],
    )
    monkeypatch.setattr(
        "sentinel.feed.live.trailing_1m_gap_minutes",
        lambda bars, now_ist=None: 0,
    )

    class ImmediateThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            if self._target:
                self._target()

    monkeypatch.setattr(feed.threading, "Thread", ImmediateThread)
    feed._STATUS["feed_recovery_armed"] = True
    feed._STATUS["last_tick_epoch"] = 1000.0

    assert feed.maybe_heal_tapes_after_feed_recovery(now=1005.0, retry_budget=3) is True
    # Incomplete — still armed for retry after cool
    assert feed._STATUS["feed_recovery_armed"] is True
    assert feed._STATUS["feed_recovery_attempts"] == 1
