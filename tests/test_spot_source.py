"""WS vs REST spot-source probe (Pillar D4)."""

from __future__ import annotations

import time

from app.spot_ticker import _STORE, push_ws_tick, spot_source_status


def setup_function() -> None:
    _STORE.clear()


def test_ws_tick_marks_source_ws():
    push_ws_tick("NIFTY", ohlc={"ltp": 24500.0})
    st = spot_source_status(("NIFTY",))
    assert st["primary"] == "ws"
    assert st["per_symbol"]["NIFTY"]["source"] == "ws"


def test_rest_record_marks_primary_rest():
    _STORE["NIFTY"] = {
        "ohlc": {"ltp": 24500.0},
        "fut": None,
        "quote": {"spot": 24500.0},
        "at": time.time(),
        "ws_at": None,
        "source": "rest",
        "err": None,
    }
    st = spot_source_status(("NIFTY", "BANKNIFTY"))
    assert st["primary"] == "rest"
    assert st["per_symbol"]["NIFTY"]["source"] == "rest"
    assert st["per_symbol"]["BANKNIFTY"]["source"] == "none"


def _frozen_banknifty(age_s: float) -> float:
    """BANKNIFTY whose last index tick is ``age_s`` old, as on 24-Dec after 12:39."""
    then = time.time() - age_s
    _STORE["BANKNIFTY"] = {
        "ohlc": {"ltp": 62788.55, "as_of": "12:39"}, "fut": None, "quote": {"spot": 62788.55},
        "at": then, "ws_at": then, "source": "ws", "err": None,
    }
    return then


def test_fut_only_tick_does_not_mask_a_silent_index(monkeypatch):
    """24-Dec CI-0044: FUT ticks kept ws_at fresh, so the REST index poll (gated on 10 s of
    WS quiet) never ran. A FUT tick now refreshes only the futures leg and its own clock."""
    from app import spot_ticker
    saves = []
    monkeypatch.setattr(spot_ticker, "_bg_save_snapshot", lambda s, q: saves.append(s))
    monkeypatch.setattr("config.is_market_open", lambda: True)
    spot_ticker._LAST_SNAPSHOT_SAVE.pop("BANKNIFTY", None)
    then = _frozen_banknifty(60.0)

    push_ws_tick("BANKNIFTY", fut={"ltp": 62900.0})
    rec = _STORE["BANKNIFTY"]
    assert rec["ws_at"] == then and rec["at"] == then
    assert rec["fut"] == {"ltp": 62900.0} and rec["fut_at"] > then
    assert not spot_ticker._ws_is_live_for("BANKNIFTY")
    assert spot_ticker.STALE_AFTER_S == 45.0 and spot_ticker.latest_quote("BANKNIFTY") is None
    assert spot_source_status(("BANKNIFTY",))["per_symbol"]["BANKNIFTY"]["ws_age_s"] >= 60.0
    assert saves == []

    push_ws_tick("BANKNIFTY", ohlc={"ltp": 62801.0})
    rec = _STORE["BANKNIFTY"]
    assert rec["ws_at"] > then and rec["at"] > then
    assert spot_ticker._ws_is_live_for("BANKNIFTY")
    time.sleep(0.05)
    assert saves == ["BANKNIFTY"]


def test_futures_buildup_still_sees_a_fresh_fut_tick():
    """A live FUT leg stays usable for the futures snapshot while the index leg is quiet."""
    from app import spot_ticker
    _frozen_banknifty(spot_ticker.STALE_AFTER_S + 30.0)
    push_ws_tick("BANKNIFTY", fut={"ltp": 62900.0})
    rec = _STORE["BANKNIFTY"]
    newest = max(rec["ws_at"], rec["at"], rec["fut_at"])
    assert time.time() - newest < spot_ticker.STALE_AFTER_S
