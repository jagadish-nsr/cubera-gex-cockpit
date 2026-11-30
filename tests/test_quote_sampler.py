"""Quote sampler: strike window, depth parsing (mid vs last), journal header, cycle with a fake client."""

import csv
import importlib.util
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

_SPEC = importlib.util.spec_from_file_location(
    "quote_sampler", Path(__file__).resolve().parents[1] / "scripts" / "quote_sampler.py")
qs = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(qs)


def _contracts():
    # Strikes 25400..25800 step 50, CE id = 1000+k/50, PE id = 2000+k/50
    by = {}
    for k in range(25400, 25801, 50):
        by[float(k)] = {"CE": 1000 + k // 50, "PE": 2000 + k // 50}
    return {"seg": "NSE_FNO", "expiry": "2026-12-01", "by_strike": by}


def test_ids_for_window_is_centred_and_symmetric():
    ids, where = qs.ids_for(_contracts(), centre=25600.0, window=2)
    strikes = sorted({s for s, _ in where.values()})
    assert strikes == [25500.0, 25550.0, 25600.0, 25650.0, 25700.0]
    assert len(ids) == 10                       # 5 strikes x CE/PE
    assert where[str(1000 + 25600 // 50)] == (25600.0, "CE")


def test_parse_marks_mid_when_both_sides_quoted_and_last_otherwise():
    _, where = qs.ids_for(_contracts(), centre=25600.0, window=1)
    ce_id = next(k for k, v in where.items() if v == (25600.0, "CE"))
    pe_id = next(k for k, v in where.items() if v == (25600.0, "PE"))
    payload = {"data": {
        "IDX_I": {"13": {"last_price": 25607.2, "last_trade_time": "27/11/2026 15:29:59"}},
        "NSE_FNO": {
            ce_id: {"last_price": 143.75, "last_trade_time": "27/11/2026 15:39:59", "oi": 5000,
                    "depth": {"buy": [{"price": 142.55, "quantity": 520}],
                              "sell": [{"price": 143.75, "quantity": 845}]}},
            pe_id: {"last_price": 80.0, "last_trade_time": "27/11/2026 12:00:00",
                    "depth": {"buy": [{"price": 0, "quantity": 0}],
                              "sell": [{"price": 81.0, "quantity": 100}]}},
        }}}
    index_ltp, rows = qs.parse_response(payload, "NSE_FNO", "IDX_I", 13, where,
                                        "2026-11-27T10:10:00Z", "15:40", "2026-12-01")
    assert index_ltp == 25607.2
    by_side = {r["side"]: r for r in rows}
    ce, pe = by_side["CE"], by_side["PE"]
    assert (ce["bid"], ce["ask"], ce["mid"], ce["src"]) == (142.55, 143.75, 143.15, "mid")
    assert ce["last_trade_time"] == "27/11/2026 15:39:59"
    # zero bid means "not quoted", never a price of 0; falls back to last trade
    assert pe["bid"] is None and pe["mid"] is None
    assert (pe["ask"], pe["src"], pe["last_price"]) == (81.0, "last", 80.0)


def test_parse_missing_prices_stay_empty_not_zero():
    _, where = qs.ids_for(_contracts(), centre=25600.0, window=0)
    sid = next(iter(where))
    payload = {"data": {"NSE_FNO": {sid: {"depth": {"buy": [], "sell": []}}}}}
    _, rows = qs.parse_response(payload, "NSE_FNO", "IDX_I", 13, where, "t", "t", "e")
    assert rows[0]["src"] == "" and rows[0]["last_price"] is None and rows[0]["mid"] is None


def test_append_writes_header_once_and_fixed_columns(tmp_path):
    rows = [{f: "" for f in qs.FIELDS} | {"ts_utc": "t1", "strike": 25600.0, "side": "CE"}]
    qs.append_rows(rows, "2026-11-27", tmp_path)
    qs.append_rows(rows, "2026-11-27", tmp_path)
    with open(tmp_path / "2026-11-27.csv", newline="") as fh:
        table = list(csv.reader(fh))
    assert table[0] == qs.FIELDS
    assert len(table) == 3 and all(len(r) == len(qs.FIELDS) for r in table)


class _FakeResp:
    def __init__(self, status, payload):
        self.ok = status == 200
        self.status_code = status
        self._payload = payload

    def json(self):
        return self._payload


class _FakeDl:
    IDX_SEG = "IDX_I"
    NIFTY_SCRIP = 13

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []
        self._contracts = _contracts()

    def _option_contracts(self, symbol):
        return self._contracts

    def _post(self, path, body, timeout):
        self.calls.append((path, body))
        return self._responses.pop(0)


def test_cycle_uses_index_then_one_combined_request_and_writes(tmp_path):
    index_only = _FakeResp(200, {"data": {"IDX_I": {"13": {"last_price": 25610.0}}}})
    combined = _FakeResp(200, {"data": {"IDX_I": {"13": {"last_price": 25612.0,
                                                          "last_trade_time": "x"}},
                                        "NSE_FNO": {}}})
    dl = _FakeDl([index_only, combined])
    state = {}
    now = datetime(2026, 11, 27, 10, 10, tzinfo=timezone.utc)
    assert qs.cycle(state, dl, now, tmp_path, pause_s=0) == 0          # no option rows in the fake reply
    assert len(dl.calls) == 2
    assert list(dl.calls[0][1].keys()) == ["IDX_I"]          # first cycle: index only
    assert set(dl.calls[1][1].keys()) == {"IDX_I", "NSE_FNO"}  # then one combined request
    assert state["centre"] == 25600.0                        # re-centred on 25612 -> 25600


def test_cycle_skips_on_throttle_and_writes_nothing(tmp_path):
    dl = _FakeDl([_FakeResp(429, {}), _FakeResp(429, {})])
    now = datetime(2026, 11, 27, 10, 10, tzinfo=timezone.utc)
    assert qs.cycle({}, dl, now, tmp_path, pause_s=0) == 0
    assert list(tmp_path.glob("*.csv")) == []           # no journal rows written
