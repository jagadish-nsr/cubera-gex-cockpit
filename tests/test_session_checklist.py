"""Admin session-open checklist automation."""

from __future__ import annotations

from datetime import datetime
from unittest import mock

from app.admin.clock import IST
from app.session_checklist import build_session_checklist


def _probes(**overrides):
    base = {
        "chains": {},
        "spots": {},
        "feed": {"ok": False},
        "circuits": {"NIFTY": {"ok": True}},
        "token": {
            "ok": True, "present": True, "hours_left": 8.0,
            "expired": False, "reason": "",
        },
        "nse_fallback": {"active": False, "lifetime_count": 0, "ok": True, "reason": ""},
    }
    base.update(overrides)
    return base


def _ok_entitlement():
    return {
        "ok": True, "missing": [], "per_symbol": {
            "NIFTY": {"ok": True, "n": 3, "error": ""},
            "BANKNIFTY": {"ok": True, "n": 2, "error": ""},
            "SENSEX": {"ok": True, "n": 3, "error": ""},
        }, "reason": "",
    }


def _ok_futmap():
    return {"ok": True, "n": 3, "ws_error": None, "reason": ""}


def _gate_mocks():
    """Avoid live Dhan / scrip CDN in checklist unit tests."""
    return mock.patch.multiple(
        "app.session_checklist",
        _expiry_entitlement_probe=_ok_entitlement,
        _futures_map_probe=lambda **kw: _ok_futmap(),
    )


def test_checklist_pre_open_passes_with_fresh_token():
    now = datetime(2026, 11, 13, 8, 0, tzinfo=IST)  # pre-open Friday
    with mock.patch("app.readiness.build_readiness", return_value={
        "ready": True,
        "market_open": False,
        "reasons": [],
        "degrade_mode": "OFF_SESSION",
        "probes": _probes(),
    }), mock.patch("app.session_checklist._ideas_probe", return_value={
        "ok": True, "count": 0, "summary": "", "reason": "no_batch_yet",
    }), _gate_mocks():
        payload = build_session_checklist(now=now, version="5.3.120")
    assert payload["pass"] is True
    assert payload["pre_open"] is True
    assert payload["market_open"] is False
    token_check = next(c for c in payload["checks"] if c["id"] == "token_hours")
    assert token_check["ok"] is True
    assert token_check["skipped"] is False
    exp = next(c for c in payload["checks"] if c["id"] == "dhan_expiries")
    assert exp["ok"] is True
    assert exp["skipped"] is False


def test_checklist_pre_open_fails_when_token_under_2h():
    now = datetime(2026, 11, 13, 8, 30, tzinfo=IST)
    with mock.patch("app.readiness.build_readiness", return_value={
        "ready": True,
        "market_open": False,
        "reasons": [],
        "degrade_mode": "OFF_SESSION",
        "probes": _probes(token={
            "ok": False, "present": True, "hours_left": 1.2,
            "expired": False, "reason": "token_hours_1.2",
        }),
    }), mock.patch("app.session_checklist._ideas_probe", return_value={
        "ok": True, "count": 0, "summary": "", "reason": "no_batch_yet",
    }), _gate_mocks():
        payload = build_session_checklist(now=now, version="5.3.121")
    assert payload["pass"] is False
    assert "token_hours" in payload["failed"]


def test_checklist_pre_open_fails_when_no_expiries():
    """14 Dec: JWT hours ok but Dhan returned no expiries — fail loud pre-open."""
    now = datetime(2026, 12, 14, 8, 45, tzinfo=IST)
    bad = {
        "ok": False,
        "missing": ["NIFTY", "BANKNIFTY", "SENSEX"],
        "per_symbol": {
            "NIFTY": {"ok": False, "n": 0, "error": "no expiries (token/entitlement?)"},
            "BANKNIFTY": {"ok": False, "n": 0, "error": "no expiries (token/entitlement?)"},
            "SENSEX": {"ok": False, "n": 0, "error": "no expiries (token/entitlement?)"},
        },
        "reason": "no_expiries:NIFTY,BANKNIFTY,SENSEX (token/entitlement?)",
    }
    with mock.patch("app.readiness.build_readiness", return_value={
        "ready": True,
        "market_open": False,
        "reasons": [],
        "degrade_mode": "OFF_SESSION",
        "probes": _probes(),
    }), mock.patch("app.session_checklist._ideas_probe", return_value={
        "ok": True, "count": 0, "summary": "", "reason": "no_batch_yet",
    }), mock.patch("app.session_checklist._expiry_entitlement_probe", return_value=bad), \
         mock.patch("app.session_checklist._futures_map_probe", return_value=_ok_futmap()):
        payload = build_session_checklist(now=now, version="5.3.234")
    assert payload["pass"] is False
    assert "dhan_expiries" in payload["failed"]
    exp = next(c for c in payload["checks"] if c["id"] == "dhan_expiries")
    assert "no_expiries" in exp["detail"]


def test_checklist_session_fails_on_empty_futures_map_after_0916():
    """14 Dec: futures map unresolved past 09:16 → orderbook/footprint stay dark."""
    now = datetime(2026, 12, 14, 9, 20, tzinfo=IST)
    with mock.patch("config.is_market_open", return_value=True), \
         mock.patch("app.readiness.build_readiness", return_value={
             "ready": True,
             "market_open": True,
             "reasons": [],
             "degrade_mode": "OK",
             "probes": _probes(
                 chains={"NIFTY": {"ok": True}},
                 spots={"NIFTY": {"ok": True}},
                 feed={"ok": True, "reason": ""},
                 circuits={"NIFTY": {"ok": True}, "BANKNIFTY": {"ok": True}, "SENSEX": {"ok": True}},
             ),
         }), mock.patch("app.session_checklist._ideas_probe", return_value={
             "ok": True, "count": 1, "summary": "ok", "reason": "",
         }), mock.patch("app.session_checklist._expiry_entitlement_probe",
                        return_value=_ok_entitlement()), \
         mock.patch("app.session_checklist._futures_map_probe", return_value={
             "ok": False, "n": 0, "ws_error": "futures map empty", "reason": "futures_map_empty",
         }):
        payload = build_session_checklist(now=now, version="5.3.234")
    assert payload["pass"] is False
    assert "futures_map" in payload["failed"]


def test_checklist_session_fails_on_open_circuit():
    now = datetime(2026, 11, 13, 10, 0, tzinfo=IST)
    with mock.patch("config.is_market_open", return_value=True), \
         mock.patch("app.readiness.build_readiness", return_value={
             "ready": False,
             "market_open": True,
             "reasons": ["circuit_open:NIFTY"],
             "degrade_mode": "NOT_READY",
             "probes": _probes(
                 chains={"NIFTY": {"ok": True}},
                 spots={"NIFTY": {"ok": True}},
                 feed={"ok": True, "reason": ""},
                 circuits={"NIFTY": {"ok": False}, "BANKNIFTY": {"ok": True}, "SENSEX": {"ok": True}},
             ),
         }), mock.patch("app.session_checklist._ideas_probe", return_value={
             "ok": True, "count": 2, "summary": "ok", "reason": "",
         }), _gate_mocks():
        payload = build_session_checklist(now=now, version="5.3.120")
    assert payload["pass"] is False
    assert "circuits" in payload["failed"]
    assert "readiness" in payload["failed"]


def test_checklist_flags_vwap_blackout_after_0916():
    now = datetime(2026, 11, 13, 9, 30, tzinfo=IST)
    with mock.patch("config.is_market_open", return_value=True), \
         mock.patch("app.readiness.build_readiness", return_value={
             "ready": True,
             "market_open": True,
             "reasons": [],
             "degrade_mode": "OK",
             "probes": _probes(
                 chains={"NIFTY": {"ok": True}},
                 spots={"NIFTY": {"ok": True}},
                 feed={"ok": True, "reason": ""},
                 circuits={"NIFTY": {"ok": True}, "BANKNIFTY": {"ok": True}, "SENSEX": {"ok": True}},
             ),
         }), mock.patch("app.session_checklist._ideas_probe", return_value={
             "ok": False, "count": 0, "summary": "Missing session VWAP",
             "vwap_blackout": True, "reason": "vwap_blackout",
         }), _gate_mocks():
        payload = build_session_checklist(now=now, version="5.3.120")
    assert payload["pass"] is False
    assert "ideas_vwap" in payload["failed"]


def test_checklist_flags_active_nse_fallback():
    now = datetime(2026, 11, 13, 10, 0, tzinfo=IST)
    with mock.patch("config.is_market_open", return_value=True), \
         mock.patch("app.readiness.build_readiness", return_value={
             "ready": False,
             "market_open": True,
             "reasons": ["book_from_nse_scrape:NIFTY"],
             "degrade_mode": "CHAIN_DEGRADED",
             "probes": _probes(
                 chains={"NIFTY": {"ok": True}},
                 spots={"NIFTY": {"ok": True}},
                 feed={"ok": True, "reason": ""},
                 circuits={"NIFTY": {"ok": True}, "BANKNIFTY": {"ok": True}, "SENSEX": {"ok": True}},
                 nse_fallback={
                     "active": True, "symbols": ["NIFTY"], "lifetime_count": 3,
                     "ok": False, "reason": "book_from_nse_scrape:NIFTY",
                 },
             ),
         }), mock.patch("app.session_checklist._ideas_probe", return_value={
             "ok": True, "count": 1, "summary": "ok", "reason": "",
         }), _gate_mocks():
        payload = build_session_checklist(now=now, version="5.3.121")
    assert payload["pass"] is False
    assert "nse_fallback" in payload["failed"]
    assert payload["degrade_mode"] == "CHAIN_DEGRADED"


def _owner_chain(age_s=12.0, data_source="dhan", ok=True, degraded=False, reason=""):
    return {
        "ok": ok, "degraded": degraded, "age_s": age_s,
        "data_source": data_source, "reason": reason, "has_snapshot": True,
    }


def _run_in_session_non_owner(chains):
    """22 Dec: serve (non-owner) in session — the live expiry probe must not run."""
    now = datetime(2026, 12, 22, 10, 30, tzinfo=IST)

    def _live_probe_must_not_run(*_a, **_k):
        raise AssertionError("live expiry probe ran in a process that must yield the quota")

    with mock.patch("app.readiness.build_readiness", return_value={
        "ready": True,
        "market_open": True,
        "reasons": [],
        "degrade_mode": "OK",
        "probes": _probes(chains=chains),
    }), mock.patch("app.session_checklist._ideas_probe", return_value={
        "ok": True, "count": 1, "summary": "ok", "reason": "",
    }), mock.patch(
        "app.session_checklist._chain_yield_reason",
        return_value="chain quota owned by ingest pid 4242 (/prod); this process reads the published book",
    ), mock.patch(
        "app.session_checklist._expiry_entitlement_probe", side_effect=_live_probe_must_not_run,
    ), mock.patch("app.session_checklist._futures_map_probe", return_value=_ok_futmap()):
        payload = build_session_checklist(now=now, version="5.3.254")
    return payload, next(c for c in payload["checks"] if c["id"] == "dhan_expiries")


def test_in_session_non_owner_passes_entitlement_on_fresh_dhan_books():
    chains = {s: _owner_chain() for s in ("NIFTY", "BANKNIFTY", "SENSEX")}
    payload, exp = _run_in_session_non_owner(chains)
    assert exp["ok"] is True
    assert exp["detail"] == "owner_book_fresh_dhan"
    assert "dhan_expiries" not in payload["failed"]


def test_in_session_non_owner_fails_on_nse_scrape_stale_or_missing_book():
    """An NSE scrape, a stale book, or no book is not evidence of Dhan entitlement."""
    chains = {
        "NIFTY": _owner_chain(data_source="nse (Dhan fallback)"),
        "BANKNIFTY": _owner_chain(),
        "SENSEX": _owner_chain(age_s=130.0, ok=False, reason="chain_age_130s"),
    }
    payload, exp = _run_in_session_non_owner(chains)
    assert exp["ok"] is False
    assert "dhan_expiries" in payload["failed"]
    assert exp["detail"].startswith("owner_book_not_fresh_dhan:")
    assert "NIFTY(book_source=nse (Dhan fallback))" in exp["detail"]
    assert "SENSEX(chain_age_130s)" in exp["detail"]
    assert "BANKNIFTY" not in exp["detail"]


def test_in_session_non_owner_fails_on_unknown_source_and_degraded_book():
    chains = {
        "NIFTY": _owner_chain(data_source=""),
        "BANKNIFTY": _owner_chain(degraded=True, reason="lkgs_degraded"),
        "SENSEX": _owner_chain(),
    }
    _payload, exp = _run_in_session_non_owner(chains)
    assert exp["ok"] is False
    assert "NIFTY(book_source=unknown)" in exp["detail"]
    assert "BANKNIFTY(lkgs_degraded)" in exp["detail"]


def test_snap_meta_carries_book_data_source_to_readiness(tmp_path, monkeypatch):
    import time as _time

    from app import readiness
    from app.latest_snap import read_snap_meta, write_snap_meta

    write_snap_meta(
        "NIFTY", fetched_at_epoch=_time.time(), window="current_week",
        data_source="dhan", directory=tmp_path,
    )
    assert read_snap_meta("NIFTY", directory=tmp_path)["data_source"] == "dhan"
    monkeypatch.setattr(
        "app.latest_snap.read_snap_meta",
        lambda sym, directory="data/journal": read_snap_meta(sym, directory=tmp_path),
    )
    out = readiness._chain_from_meta("NIFTY", {"symbol": "NIFTY"})
    assert out["ok"] is True
    assert out["data_source"] == "dhan"


def test_expiry_entitlement_probe_force_live_empty():
    """Hand check: empty force_live expiry list → not ok, named missing symbols."""
    from app.session_checklist import _expiry_entitlement_probe

    with mock.patch("data.dhan_live.fetch_expiry_list", return_value=[]):
        out = _expiry_entitlement_probe(("NIFTY", "SENSEX"))
    assert out["ok"] is False
    assert out["missing"] == ["NIFTY", "SENSEX"]
    assert "no_expiries" in out["reason"]
