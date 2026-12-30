"""Unit tests for app.chain_archiver (5-min full-chain archiver + live_fetcher hook)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd

from app import chain_archiver as ca
from app.data_access import DashboardData
from gex.levels import Levels
from regime.classify import from_levels

IST = timezone(timedelta(hours=5, minutes=30))


def _make_dashboard(spot: float = 24550.0, fetched_at: datetime | None = None, *,
                    source: str = "dhan", is_degraded: bool = False) -> DashboardData:
    contracts = pd.DataFrame([
        {"strike": 24500.0, "type": "C", "expiry": "2026-12-17", "T": 0.01, "oi": 1000, "iv": 0.14, "ltp": 120.5},
        {"strike": 24500.0, "type": "P", "expiry": "2026-12-17", "T": 0.01, "oi": 1500, "iv": 0.15, "ltp": 65.0},
    ])
    levels = Levels(
        spot=spot,
        call_wall=24700.0,
        put_wall=24300.0,
        magnet=24500.0,
        flip=24480.0,
        max_pain=24500.0,
        total_net_gex=-1.2e8,
        regime="POSITIVE_GAMMA",
        dealer_sign_model="short_call_short_put",
        expiry_window="current_week",
        oi_timestamp=fetched_at,
        oi_stale=False,
        source=source,
        pcr_oi=1.18,
        total_net_dex=4.5e7,
    )
    view = from_levels(levels)
    return DashboardData(
        levels=levels,
        view=view,
        fetched_at=fetched_at or datetime(2026, 12, 15, 4, 46, tzinfo=timezone.utc),
        contracts=contracts,
        n_contracts=len(contracts),
        expiries=["2026-12-17"],
        window="current_week",
        source=source,
        symbol="NIFTY",
        india_vix={"last": 13.45, "pct_change": -1.2},
        usdinr={"last": 84.51, "pct_change": 0.05},
        is_degraded=is_degraded,
        chain_spot=spot,
    )


def test_slot_key_floors_to_5_minutes():
    dt = datetime(2026, 12, 15, 10, 19, 42, tzinfo=IST)
    day, hhmm, epoch = ca.slot_key_for(dt)
    assert day == "2026-12-15"
    assert hhmm == "10:15"
    assert epoch == int(datetime(2026, 12, 15, 10, 15, 0, tzinfo=IST).timestamp())


def test_archive_deduplicates_within_5m_and_roundtrips(tmp_path, monkeypatch):
    ca.reset_cache()
    import app.spot_ticker as st

    monkeypatch.setitem(st._STORE, "NIFTY", {
        "ohlc": {"ltp": 24552.0, "open": 24500.0},
        "fut": {"price": 24610.0, "oi": 900000},
        "quote": {"spot": 24552.0, "fut_px": 24610.0, "vix": 13.45},
        "at": 1000.0,
        "ws_at": 1000.0,
        "source": "ws",
    })
    monkeypatch.setitem(st._STORE_OPTIONS, ("NIFTY", 24550.0, "CE"), {"ltp": 98.5})

    t1 = datetime(2026, 12, 15, 10, 15, 10, tzinfo=IST)
    t2 = datetime(2026, 12, 15, 10, 18, 50, tzinfo=IST)
    t3 = datetime(2026, 12, 15, 10, 20, 5, tzinfo=IST)

    d1 = _make_dashboard(24550.0, t1.astimezone(timezone.utc))
    d2 = _make_dashboard(24560.0, t2.astimezone(timezone.utc))
    d3 = _make_dashboard(24575.0, t3.astimezone(timezone.utc))

    assert ca.maybe_archive_5m_snapshot("NIFTY", "current_week", d1, slot_dt=t1, directory=tmp_path) is True
    assert ca.maybe_archive_5m_snapshot("NIFTY", "current_week", d2, slot_dt=t2, directory=tmp_path) is False
    assert ca.maybe_archive_5m_snapshot("NIFTY", "current_week", d3, slot_dt=t3, directory=tmp_path) is True

    assert ca.list_archived_dates(directory=tmp_path) == ["2026-12-15"]
    slots = ca.list_archived_slots("2026-12-15", "NIFTY", "current_week", directory=tmp_path)
    assert [s["slot_hhmm"] for s in slots] == ["10:15", "10:20"]
    assert slots[0]["call_wall"] == 24700.0
    assert slots[0]["fut_px"] == 24610.0
    assert slots[0]["vix"] == 13.45

    loaded = ca.load_archived_slot("2026-12-15", "NIFTY", "10:15", "current_week", directory=tmp_path)
    assert loaded is not None
    assert loaded["data"].levels.spot == 24550.0
    assert len(loaded["data"].contracts) == 2
    assert loaded["spot_quote"]["fut_px"] == 24610.0
    assert loaded["option_quotes"]["24550.0:CE"]["ltp"] == 98.5

    nearest = ca.load_archived_slot_at_or_before("2026-12-15", "NIFTY", "10:18", "current_week", directory=tmp_path)
    assert nearest is not None
    assert nearest["slot_hhmm"] == "10:15"


def test_refuses_degraded_synthetic_and_offhours(tmp_path):
    ca.reset_cache()
    in_session = datetime(2026, 12, 15, 11, 5, tzinfo=IST)
    off_hours = datetime(2026, 12, 15, 20, 0, tzinfo=IST)

    assert ca.maybe_archive_5m_snapshot(
        "NIFTY", "current_week",
        _make_dashboard(is_degraded=True, fetched_at=in_session),
        slot_dt=in_session, directory=tmp_path,
    ) is False
    assert ca.maybe_archive_5m_snapshot(
        "NIFTY", "current_week",
        _make_dashboard(source="demo", fetched_at=in_session),
        slot_dt=in_session, directory=tmp_path,
    ) is False
    assert ca.maybe_archive_5m_snapshot(
        "NIFTY", "current_week",
        _make_dashboard(fetched_at=off_hours),
        slot_dt=off_hours, directory=tmp_path,
    ) is False
    assert ca.list_archived_dates(directory=tmp_path) == []


def test_live_fetcher_publish_calls_archiver_and_survives_errors(tmp_path, monkeypatch):
    from app import live_fetcher as lf

    monkeypatch.setattr(lf, "_SNAP_DIR", tmp_path)
    monkeypatch.setattr(lf, "_STORE", dict(lf._STORE))
    in_session = datetime(2026, 12, 15, 10, 30, tzinfo=IST)
    dash = _make_dashboard(24600.0, fetched_at=in_session.astimezone(timezone.utc))

    with patch("app.chain_archiver.maybe_archive_5m_snapshot", side_effect=RuntimeError("disk full")) as m_arch:
        fetched = lf.publish_snapshot("NIFTY", "current_week", dash)
        assert fetched is not None
        m_arch.assert_called_once()


def test_afternoon_ist_stamp_and_weekly_alias(tmp_path):
    ca.reset_cache()
    # Regression guard: epoch converted with tz=IST must stay in afternoon session (not +11h)
    stamp = datetime(2026, 12, 15, 13, 45, 0, tzinfo=IST).timestamp()
    slot_ist = datetime.fromtimestamp(stamp, tz=IST)
    dash = _make_dashboard(24550.0, fetched_at=datetime.fromtimestamp(stamp, tz=timezone.utc))

    assert ca.maybe_archive_5m_snapshot("NIFTY", "weekly", dash, slot_dt=slot_ist, directory=tmp_path) is True
    loaded = ca.load_archived_slot("2026-12-15", "NIFTY", "13:45", "current_week", directory=tmp_path)
    assert loaded is not None
    assert loaded["slot_hhmm"] == "13:45"


def test_naive_datetime_treated_as_ist_and_gate_fails_closed(tmp_path, monkeypatch):
    ca.reset_cache()
    naive_ist = datetime(2026, 12, 15, 10, 17, 0)
    dash = _make_dashboard(24550.0, fetched_at=naive_ist)
    assert ca.maybe_archive_5m_snapshot("NIFTY", "current_week", dash, slot_dt=naive_ist, directory=tmp_path) is True
    assert ca.load_archived_slot("2026-12-15", "NIFTY", "10:15", "current_week", directory=tmp_path) is not None

    # Fail-closed gate check: exception in config.is_chain_ingest_open must refuse archive
    ca.reset_cache()
    import config

    def _boom(*_a, **_kw):
        raise RuntimeError("calendar broken")

    monkeypatch.setattr(config, "is_chain_ingest_open", _boom)
    naive_later = datetime(2026, 12, 15, 10, 25, 0)
    assert ca.maybe_archive_5m_snapshot(
        "NIFTY", "current_week", _make_dashboard(24560.0, fetched_at=naive_later),
        slot_dt=naive_later, directory=tmp_path,
    ) is False
    assert ca.load_archived_slot("2026-12-15", "NIFTY", "10:25", "current_week", directory=tmp_path) is None
