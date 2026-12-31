"""Dhan live-adapter hand-checks: the Dhan JSON -> NSE-shaped payload mapping must feed the
existing NSE parsers identically, must fail loud on a bad shape, and the token store/status must
work without touching the real secret file."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path
import os

import pytest

from data import dhan_live
from data.dhan import _jwt_exp, token_status, write_token
from data.nse import (parse_nse_option_chain, per_strike_nearest_changes, per_strike_oi)

FIXTURE = Path(__file__).resolve().parents[1] / "data" / "fixtures" / "dhan_optionchain_sample.json"


def _sample_chain():
    """Documented Dhan /v2/optionchain shape: data.last_price + data.oc{strike:{ce,pe}}."""
    def side(ltp, oi, poi, iv, pclose, vol):
        return {"last_price": ltp, "oi": oi, "previous_oi": poi,
                "implied_volatility": iv, "previous_close_price": pclose, "volume": vol}
    return {"data": {"last_price": 24360.0, "oc": {
        "24300.000000": {"ce": side(120.0, 1000, 800, 12.5, 100.0, 50),
                         "pe": side(60.0, 2000, 2200, 13.0, 70.0, 40)},
        "24400.000000": {"ce": side(70.0, 1500, 1500, 12.0, 80.0, 30),
                         "pe": side(110.0, 900, 700, 13.5, 90.0, 20)},
    }}}


def test_to_nse_rows_converts_share_oi_to_lots():
    rows, _ = dhan_live._to_nse_rows(_sample_chain(), "2026-07-23", lot_size=65)
    ce = next(r["CE"] for r in rows if r["strikePrice"] == 24300.0 and "CE" in r)
    assert ce["openInterest"] == pytest.approx(1000 / 65)
    assert ce["changeinOpenInterest"] == pytest.approx(200 / 65)


def test_to_nse_rows_maps_fields_and_spot():
    rows, spot = dhan_live._to_nse_rows(_sample_chain(), "2026-07-23")
    assert spot == 24360.0
    ce = next(r["CE"] for r in rows if r["strikePrice"] == 24300.0 and "CE" in r)
    assert ce["openInterest"] == 1000
    assert ce["changeinOpenInterest"] == 200          # 1000 - 800 (vs prev close)
    assert ce["impliedVolatility"] == 12.5            # PERCENT, matching NSE's convention
    assert ce["lastPrice"] == 120.0
    assert ce["change"] == 20.0                       # 120 - 100 (LTP - prev close)
    assert ce["expiryDate"] == "23-07-2026"           # ISO -> DD-MM-YYYY (parse_nse_date-friendly)
    # Mini sample has no greeks — must not invent delta.
    assert "delta" not in ce


def test_to_nse_rows_passes_dhan_greeks():
    """25Δ skew needs delta on the NSE-shaped side; drop = insufficient data badge."""
    raw = _sample_chain()
    raw["data"]["oc"]["24300.000000"]["ce"]["greeks"] = {
        "delta": 0.42, "theta": -12.0, "gamma": 0.001, "vega": 8.0,
    }
    raw["data"]["oc"]["24300.000000"]["pe"]["greeks"] = {
        "delta": -0.38, "theta": -10.0, "gamma": 0.001, "vega": 7.5,
    }
    rows, _ = dhan_live._to_nse_rows(raw, "2026-07-23")
    ce = next(r["CE"] for r in rows if r["strikePrice"] == 24300.0 and "CE" in r)
    pe = next(r["PE"] for r in rows if r["strikePrice"] == 24300.0 and "PE" in r)
    assert ce["delta"] == pytest.approx(0.42)
    assert pe["delta"] == pytest.approx(-0.38)
    assert ce["theta"] == pytest.approx(-12.0)
    assert pe["vega"] == pytest.approx(7.5)
    # Engine gamma is recomputed from IV; do not forward Dhan gamma on the NSE side.
    assert "gamma" not in ce


def test_payload_feeds_existing_nse_parsers_identically():
    rows, spot = dhan_live._to_nse_rows(_sample_chain(), "2026-07-23")
    payload = {"records": {"data": rows, "underlyingValue": spot}}
    # 1) the normalizer the engine consumes
    norm, sp = parse_nse_option_chain(payload)
    assert sp == 24360.0
    ce = next(r for r in norm if r["strike"] == 24300.0 and r["type"] == "C")
    assert ce["iv"] == pytest.approx(0.125)           # percent -> decimal in the parser
    assert ce["oi"] == 1000
    # 2) per-strike OI / dOI
    ps = {r["strike"]: r for r in per_strike_oi(payload)}
    assert ps[24300.0]["call_oi"] == 1000 and ps[24300.0]["call_doi"] == 200
    assert ps[24300.0]["put_doi"] == -200             # 2000 - 2200
    # 3) nearest-expiry premium change (the exact build-up tag input)
    nc = per_strike_nearest_changes(payload)
    assert nc[24300.0]["call_dprem"] == 20.0
    assert nc[24300.0]["put_dprem"] == -10.0          # 60 - 70


def test_parse_nse_preserves_delta_for_from_nse_results():
    from data.nse import from_nse_results

    raw = _sample_chain()
    raw["data"]["oc"]["24300.000000"]["ce"]["greeks"] = {"delta": 0.25, "theta": -1.0, "vega": 2.0}
    raw["data"]["oc"]["24300.000000"]["pe"]["greeks"] = {"delta": -0.25, "theta": -1.0, "vega": 2.0}
    rows, spot = dhan_live._to_nse_rows(raw, "2026-07-23")
    norm, _ = parse_nse_option_chain({"records": {"data": rows, "underlyingValue": spot}})
    ce = next(r for r in norm if r["strike"] == 24300.0 and r["type"] == "C")
    assert ce["delta"] == pytest.approx(0.25)
    snap = from_nse_results(
        norm, spot=spot, expiry_window="weekly", underlying="NIFTY",
        dealer_sign_model="short_call_short_put",
        fetched_at=datetime(2026, 7, 20, 10, 0, tzinfo=timezone.utc),
    )
    assert "delta" in snap.contracts.columns
    assert float(snap.contracts.loc[
        (snap.contracts["strike"] == 24300.0) & (snap.contracts["type"] == "C"), "delta"
    ].iloc[0]) == pytest.approx(0.25)


def test_to_nse_rows_raises_on_bad_shape():
    with pytest.raises(ValueError):
        dhan_live._to_nse_rows({"data": {"foo": 1}}, "2026-07-23")   # no oc / no spot


def test_to_nse_rows_treats_zero_spot_as_missing():
    raw = _sample_chain()
    raw["data"]["last_price"] = 0.0
    rows, spot = dhan_live._to_nse_rows(raw, "2026-07-23")
    assert rows and spot is None


def _ist_today() -> str:
    from datetime import timedelta
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")


def _zero_spot_chain(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    raw = _sample_chain()
    raw["data"]["last_price"] = 0.0

    class _Resp:
        ok = True

        def json(self):
            return raw

    monkeypatch.setattr(dhan_live, "_post", lambda *a, **k: _Resp())
    monkeypatch.setattr(dhan_live, "_window_expiries", lambda *a, **k: ["2026-12-10"])


def test_fetch_chain_substitutes_fresh_ws_spot_when_chain_spot_is_zero(monkeypatch, tmp_path):
    from app import spot_ticker
    _zero_spot_chain(monkeypatch, tmp_path)
    monkeypatch.setattr(spot_ticker, "latest",
                        lambda sym: {"ltp": 84164.28, "as_of": f"{_ist_today()} 10:15:00"})
    monkeypatch.setattr(dhan_live, "fetch_index_ohlc",
                        lambda *a, **k: pytest.fail("quote must not be called when the tick is fresh"))
    res = dhan_live.fetch_chain("SENSEX", force_live=True)
    assert res["records"]["underlyingValue"] == pytest.approx(84164.28)
    assert res["records"]["spotSource"] == "ws_tick"
    rows, spot = parse_nse_option_chain(res)
    assert rows and spot == pytest.approx(84164.28)


def test_fetch_chain_falls_back_to_index_quote_without_ws(monkeypatch, tmp_path):
    from app import spot_ticker
    from datetime import timedelta
    _zero_spot_chain(monkeypatch, tmp_path)
    monkeypatch.setattr(spot_ticker, "latest", lambda sym: None)
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d")
    monkeypatch.setattr(dhan_live, "fetch_index_ohlc",
                        lambda *a, **k: {"ltp": 84200.0, "as_of": f"{today} 15:00:30"})
    res = dhan_live.fetch_chain("SENSEX", force_live=True)
    assert res["records"]["underlyingValue"] == 84200.0
    assert res["records"]["spotSource"] == "index_quote"


def test_fetch_chain_refuses_prior_day_quote_and_names_dhan(monkeypatch, tmp_path):
    from app import spot_ticker
    _zero_spot_chain(monkeypatch, tmp_path)
    monkeypatch.setattr(spot_ticker, "latest", lambda sym: None)
    monkeypatch.setattr(dhan_live, "fetch_index_ohlc",
                        lambda *a, **k: {"ltp": 83796.94, "as_of": "2026-12-04 15:29:59"})
    with pytest.raises(RuntimeError, match="Dhan SENSEX chain spot missing or <= 0"):
        dhan_live.fetch_chain("SENSEX", force_live=True)


@pytest.mark.parametrize("tick", [
    {"ltp": 84000.0},                                         # no stamp
    {"ltp": 84000.0, "as_of": "2026-12-04 15:29:59"},         # prior session seeded into the store
])
def test_fetch_chain_refuses_unstamped_or_prior_day_ws_tick(monkeypatch, tmp_path, tick):
    from app import spot_ticker
    _zero_spot_chain(monkeypatch, tmp_path)
    monkeypatch.setattr(spot_ticker, "latest", lambda sym: tick)
    monkeypatch.setattr(dhan_live, "fetch_index_ohlc", lambda *a, **k: None)
    with pytest.raises(RuntimeError, match="Dhan SENSEX chain spot missing or <= 0"):
        dhan_live.fetch_chain("SENSEX", force_live=True)


def test_fetch_chain_refuses_unstamped_index_quote(monkeypatch, tmp_path):
    from app import spot_ticker
    _zero_spot_chain(monkeypatch, tmp_path)
    monkeypatch.setattr(spot_ticker, "latest", lambda sym: None)
    monkeypatch.setattr(dhan_live, "fetch_index_ohlc", lambda *a, **k: {"ltp": 83796.94, "as_of": None})
    with pytest.raises(RuntimeError, match="Dhan SENSEX chain spot missing or <= 0"):
        dhan_live.fetch_chain("SENSEX", force_live=True)


def test_fetch_chain_falls_through_to_source_selection(monkeypatch):
    """Dhan-success path returns source 'dhan' without touching NSE."""
    import app.data_access as da

    class _Idx:
        symbol = "NIFTY"
        has_weekly = True
    monkeypatch.setattr("app.spot_ticker._STORE", {})
    monkeypatch.setattr(dhan_live, "fetch_chain",
                        lambda sym, **k: {"records": {"data": [], "underlyingValue": 1.0}})
    monkeypatch.setattr(dhan_live, "fetch_index_ohlc", lambda sym, **k: {"high": 2, "low": 1})
    monkeypatch.setattr("data.dhan.token_status", lambda: {"present": True})
    payload, source, ohlc, note = da._fetch_live_chain(_Idx(), "dhan")
    assert source == "dhan" and note is None and ohlc == {"high": 2, "low": 1}


def test_sensex_retries_one_dhan_miss_and_does_not_scrape_nse(monkeypatch):
    """7 Dec: one failed Sensex pull became a last-known-good book."""
    import app.data_access as da

    class _Idx:
        symbol = "SENSEX"
        has_weekly = True

    calls = {"n": 0}

    def _chain(sym, **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("dhan timed out")
        return {"records": {"data": [{"strike": 83000}], "underlyingValue": 83600.0}}

    monkeypatch.setattr("app.spot_ticker._STORE", {})
    monkeypatch.setattr(dhan_live, "fetch_chain", _chain)
    monkeypatch.setattr(dhan_live, "fetch_index_ohlc", lambda sym, **k: {"high": 2, "low": 1})
    monkeypatch.setattr("data.dhan.token_status", lambda: {"present": True})
    monkeypatch.setattr(
        "data.nse.fetch_chain",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("NSE scrape")),
    )
    payload, source, _ohlc, note = da._fetch_live_chain(_Idx(), "dhan", max_expiries=1, force_live=True)
    assert calls["n"] == 2
    assert source == "dhan" and note is None
    assert payload["records"]["underlyingValue"] == 83600.0


def test_sensex_second_dhan_miss_names_the_error_and_skips_nse(monkeypatch):
    import app.data_access as da

    class _Idx:
        symbol = "SENSEX"

    monkeypatch.setattr("app.spot_ticker._STORE", {})
    monkeypatch.setattr(dhan_live, "fetch_chain", lambda *a, **k: (_ for _ in ()).throw(TimeoutError("gate closed")))
    monkeypatch.setattr(dhan_live, "fetch_index_ohlc", lambda *a, **k: None)
    monkeypatch.setattr("data.dhan.token_status", lambda: {"present": True})
    monkeypatch.setattr(
        "data.nse.fetch_chain",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("NSE scrape")),
    )
    with pytest.raises(RuntimeError, match="gate closed") as exc:
        da._fetch_live_chain(_Idx(), "auto")
    assert isinstance(exc.value.__cause__, TimeoutError)


def test_sensex_chain_yield_is_not_retried(monkeypatch):
    import app.data_access as da

    class _Idx:
        symbol = "SENSEX"

    calls = {"n": 0}

    def _chain(*_a, **_k):
        calls["n"] += 1
        raise dhan_live.DhanChainYield("owned")

    monkeypatch.setattr(dhan_live, "fetch_chain", _chain)
    monkeypatch.setattr("data.dhan.token_status", lambda: {"present": True})
    with pytest.raises(dhan_live.DhanChainYield):
        da._fetch_live_chain(_Idx(), "dhan")
    assert calls["n"] == 1


def _chain_response(ok: bool, code: int = 200):
    raw = _sample_chain()

    class _Resp:
        def __init__(self):
            self.ok = ok
            self.status_code = code

        def json(self):
            return raw

    return _Resp()


def test_fetch_chain_retries_one_http_429(monkeypatch, tmp_path):
    """8 Dec: one Nifty 429 became an NSE book. The gate has already backed off."""
    monkeypatch.chdir(tmp_path)
    calls = {"n": 0}

    def _post(*_a, **_k):
        calls["n"] += 1
        if calls["n"] == 1:
            return _chain_response(False, 429)
        return _chain_response(True, 200)

    monkeypatch.setattr(dhan_live, "_post", _post)
    monkeypatch.setattr(dhan_live, "_window_expiries", lambda *_a, **_k: ["2026-12-08"])
    res = dhan_live.fetch_chain("NIFTY", force_live=True)
    assert calls["n"] == 2
    assert res["records"]["underlyingValue"] == pytest.approx(24360.0)
    assert res["records"]["spotSource"] == "dhan_chain"


def test_fetch_chain_second_429_is_a_rate_limit(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls = {"n": 0}

    def _post(*_a, **_k):
        calls["n"] += 1
        return _chain_response(False, 429)

    monkeypatch.setattr(dhan_live, "_post", _post)
    monkeypatch.setattr(dhan_live, "_window_expiries", lambda *_a, **_k: ["2026-12-08"])
    with pytest.raises(dhan_live.DhanRateLimit, match="HTTP 429"):
        dhan_live.fetch_chain("NIFTY", force_live=True)
    assert calls["n"] == 2


def test_fetch_chain_does_not_retry_a_non_429(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    calls = {"n": 0}

    def _post(*_a, **_k):
        calls["n"] += 1
        return _chain_response(False, 500)

    monkeypatch.setattr(dhan_live, "_post", _post)
    monkeypatch.setattr(dhan_live, "_window_expiries", lambda *_a, **_k: ["2026-12-08"])
    with pytest.raises(RuntimeError, match="HTTP 500") as exc:
        dhan_live.fetch_chain("NIFTY", force_live=True)
    assert calls["n"] == 1
    assert type(exc.value) is RuntimeError


def test_nifty_rate_limit_does_not_scrape_nse(monkeypatch):
    import app.data_access as da

    class _Idx:
        symbol = "NIFTY"
        has_weekly = True

    monkeypatch.setattr(
        dhan_live, "fetch_chain",
        lambda *_a, **_k: (_ for _ in ()).throw(dhan_live.DhanRateLimit("HTTP 429")),
    )
    monkeypatch.setattr("data.dhan.token_status", lambda: {"present": True})
    monkeypatch.setattr(
        "data.nse.fetch_chain",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("NSE scrape")),
    )
    with pytest.raises(dhan_live.DhanRateLimit):
        da._fetch_live_chain(_Idx(), "auto")


def test_nifty_other_dhan_miss_still_uses_nse(monkeypatch):
    import app.data_access as da

    class _Idx:
        symbol = "NIFTY"
        has_weekly = True

    monkeypatch.setattr(
        dhan_live, "fetch_chain",
        lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError("dhan down")),
    )
    monkeypatch.setattr("data.dhan.token_status", lambda: {"present": True})
    monkeypatch.setattr(
        "data.nse.fetch_chain",
        lambda *_a, **_k: {"records": {"data": [], "underlyingValue": 25900.0}},
    )
    _payload, source, _ohlc, note = da._fetch_live_chain(_Idx(), "auto")
    assert source == "nse (Dhan fallback)"
    assert "using NSE" in (note or "")


def test_sensex_rate_limit_is_not_retried_outside_fetch_chain(monkeypatch):
    import app.data_access as da

    class _Idx:
        symbol = "SENSEX"

    calls = {"n": 0}

    def _chain(*_a, **_k):
        calls["n"] += 1
        raise dhan_live.DhanRateLimit("HTTP 429")

    monkeypatch.setattr(dhan_live, "fetch_chain", _chain)
    monkeypatch.setattr("data.dhan.token_status", lambda: {"present": True})
    monkeypatch.setattr(
        "data.nse.fetch_chain",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("NSE scrape")),
    )
    with pytest.raises(dhan_live.DhanRateLimit):
        da._fetch_live_chain(_Idx(), "dhan")
    assert calls["n"] == 1


def test_jwt_exp_and_token_status(monkeypatch, tmp_path):
    monkeypatch.setattr("data.dhan.TOKEN_FILE", tmp_path / ".dhan_token")
    monkeypatch.setattr("data.dhan.ROOT", tmp_path)
    exp = int(datetime.now(timezone.utc).timestamp()) + 3600
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).rstrip(b"=").decode()
    tok = f"aGRy.{payload}.sig"
    assert abs((_jwt_exp(tok) - datetime.now(timezone.utc)).total_seconds() - 3600) < 5
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", tok)
    stt = token_status()
    assert stt["present"] and stt["expired"] is False and 0.9 < stt["hours_left"] < 1.1


def test_write_token_writes_secret(monkeypatch, tmp_path):
    f = tmp_path / ".dhan_token"
    monkeypatch.setattr("data.dhan.TOKEN_FILE", f)
    monkeypatch.setattr("data.dhan.ROOT", tmp_path)  # keep the dummy out of the real .env
    write_token("  abc.def.ghi  ")
    assert f.read_text(encoding="utf-8") == "abc.def.ghi"
    assert os.environ.get("DHAN_ACCESS_TOKEN") == "abc.def.ghi"
    with pytest.raises(ValueError):
        write_token("   ")


def test_fresh_file_token_overrides_expired_env_var(monkeypatch, tmp_path):
    from data.dhan import _secret, token_status
    # Expired token in env
    exp_past = int(datetime.now(timezone.utc).timestamp()) - 3600
    p_past = base64.urlsafe_b64encode(json.dumps({"exp": exp_past}).encode()).rstrip(b"=").decode()
    tok_past = f"aGRy.{p_past}.sig"
    monkeypatch.setenv("DHAN_ACCESS_TOKEN", tok_past)

    # Valid fresh token in file
    exp_future = int(datetime.now(timezone.utc).timestamp()) + 7200
    p_future = base64.urlsafe_b64encode(json.dumps({"exp": exp_future}).encode()).rstrip(b"=").decode()
    tok_future = f"aGRy.{p_future}.sig"

    f = tmp_path / ".dhan_token"
    f.write_text(tok_future, encoding="utf-8")
    monkeypatch.setattr("data.dhan.TOKEN_FILE", f)
    monkeypatch.setattr("data.dhan.ROOT", tmp_path.parent)

    # Direct secret resolution must pick the fresh file token, not the expired env token
    resolved = _secret("DHAN_ACCESS_TOKEN", str(f.name))
    assert resolved == tok_future

    # token_status must report active, not expired
    status = token_status()
    assert status["present"] is True
    assert status["expired"] is False
    assert status["hours_left"] > 1.5


def test_backfill_resolves_bse_segment_for_sensex(monkeypatch):
    """SENSEX (BSE) historical pull must resolve BSE_FNO + id 51 + WEEK; NIFTY stays NSE_FNO.
    Verifies the wiring without any network (fetch_option_matrix is stubbed to capture args)."""
    from data import dhan
    seen = {}

    def fake_matrix(f, t, offsets, flag, code, interval, security_id, segment="NSE_FNO"):
        seen.update(segment=segment, sid=security_id, flag=flag)
        return None, []

    monkeypatch.setattr(dhan, "fetch_option_matrix", fake_matrix)
    monkeypatch.setattr(dhan, "available_intraday_days", lambda store: [])
    dhan.backfill_intraday_options("2026-07-01", "2026-07-02", symbol="SENSEX", log=lambda *a: None)
    assert seen == {"segment": "BSE_FNO", "sid": 51, "flag": "WEEK"}
    seen.clear()
    dhan.backfill_intraday_options("2026-07-01", "2026-07-02", symbol="NIFTY", log=lambda *a: None)
    assert seen["segment"] == "NSE_FNO" and seen["sid"] == 13


@pytest.mark.skipif(not FIXTURE.exists(), reason="run scripts/dhan_optionchain_smoke.py first")
def test_real_fixture_parses():
    """Locks the field map against a REAL captured response once the smoke test has saved one."""
    j = json.loads(FIXTURE.read_text(encoding="utf-8"))
    exp = "2026-01-01"  # expiry string only affects the label here
    rows, spot = dhan_live._to_nse_rows(j, exp)
    assert spot and spot > 0 and rows
    norm, sp = parse_nse_option_chain({"records": {"data": rows, "underlyingValue": spot}})
    assert len(norm) > 0
    # Fixture carries greeks — delta must survive into normalized rows.
    with_delta = [r for r in norm if r.get("delta") is not None]
    assert len(with_delta) >= 50


@pytest.mark.skipif(not FIXTURE.exists(), reason="run scripts/dhan_optionchain_smoke.py first")
def test_real_fixture_feeds_25d_skew_not_insufficient_data():
    """End-to-end: live Dhan bridge → contracts → skew badge must not stay dark."""
    from analytics.iv_skew import skew_25delta
    from data.nse import from_nse_results

    j = json.loads(FIXTURE.read_text(encoding="utf-8"))
    rows, spot = dhan_live._to_nse_rows(j, "2026-07-23")
    norm, _ = parse_nse_option_chain({"records": {"data": rows, "underlyingValue": spot}})
    snap = from_nse_results(
        norm, spot=spot, expiry_window="weekly", underlying="NIFTY",
        dealer_sign_model="short_call_short_put",
        fetched_at=datetime(2026, 7, 20, 10, 0, tzinfo=timezone.utc),
    )
    result = skew_25delta(snap.contracts, float(spot))
    assert result["skew_label"] != "insufficient data"
    assert result["skew_25d"] is not None
    assert result["near_atm_iv"] is not None


def test_chain_gate_yields_instead_of_waiting_past_the_cap(monkeypatch):
    """9-Dec: 21–31s gate waits became Topology P1 on two slow samples."""
    import threading
    import time as _time

    monkeypatch.setattr(dhan_live, "_CROSS_PROCESS_GATE", False)
    monkeypatch.setattr(dhan_live, "_MAX_CHAIN_GATE_WAIT_S", 0.05)
    st = dhan_live._BUCKETS["chain"]
    with st["cv"]:
        st["last"] = _time.time()  # slot just taken → local wait ≈ 3.1s
        st["hi"] = 0
    with pytest.raises(dhan_live.DhanChainYield, match="gate_wait_cap_"):
        dhan_live._gate("chain", hi=False)


def test_chain_gate_hi_priority_is_not_capped(monkeypatch):
    """Blast lane may wait; only the low-priority ingest path yields."""
    import time as _time

    monkeypatch.setattr(dhan_live, "_CROSS_PROCESS_GATE", False)
    monkeypatch.setattr(dhan_live, "_MAX_CHAIN_GATE_WAIT_S", 0.05)
    st = dhan_live._BUCKETS["chain"]
    # Free the slot so hi claims immediately.
    with st["cv"]:
        st["last"] = 0.0
        st["hi"] = 0
    dhan_live._gate("chain", hi=True)  # must not raise
