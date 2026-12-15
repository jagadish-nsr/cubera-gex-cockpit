"""Hand-checkable wall dominance / challenger / seal tests."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import pytest

from analytics import wall_migration as wm
from gex import core


def _fixture_gex() -> pd.DataFrame:
    """Same 5-strike book as test_fixture_gex (contract_size=100, spot=100)."""
    rows = [
        (90, "C", 0.010, 1000),
        (90, "P", 0.010, 500),
        (95, "C", 0.020, 2000),
        (95, "P", 0.020, 5000),
        (100, "C", 0.030, 1500),
        (100, "P", 0.030, 2000),
        (105, "C", 0.020, 3000),
        (105, "P", 0.020, 1500),
        (110, "C", 0.010, 800),
        (110, "P", 0.010, 1000),
    ]
    contracts = pd.DataFrame(rows, columns=["strike", "type", "gamma", "oi"])
    return core.per_strike_gex(contracts, spot=100.0, contract_size=100)


def test_call_dominance_and_runner_hand_check():
    # call mags: 90=1e5, 95=4e5, 100=4.5e5, 105=6e5, 110=8e4 → wall 105, runner 100
    df = _fixture_gex()
    snap = wm.wall_side_snapshot(df, "CALL", spot=100.0, step=5.0, wall_strike=105.0)
    assert snap.wall_strike == 105.0
    assert snap.runner_strike == 100.0
    assert snap.wall_mag == 600_000
    assert snap.runner_mag == 450_000
    # 600 / (600+450) = 600/1050 ≈ 0.5714 → CONTESTED band
    assert abs(snap.dominance - (600_000 / 1_050_000)) < 1e-9


def test_put_dominance_hand_check():
    # put mags: 95=1e6 largest; runner 100=6e5 → dom = 1e6/1.6e6 = 0.625
    df = _fixture_gex()
    snap = wm.wall_side_snapshot(df, "PUT", spot=100.0, step=5.0, wall_strike=95.0)
    assert snap.wall_strike == 95.0
    assert snap.runner_strike == 100.0
    assert abs(snap.dominance - (1_000_000 / 1_600_000)) < 1e-9


def test_classify_states():
    assert wm.classify_state(dominance=0.72, dwell_min=40) == "DOMINANT"
    assert wm.classify_state(dominance=0.58, dwell_min=40) == "CONTESTED"
    assert wm.classify_state(
        dominance=0.56, dwell_min=40, prev_dominance=0.70,
    ) == "WEAKENING"
    assert wm.classify_state(
        dominance=0.70, dwell_min=40, title_just_changed=True,
    ) == "MIGRATING"
    assert wm.classify_state(dominance=None, dwell_min=0, near_book_expired=True) == "EXPIRED"


def test_dwell_contiguous_trailing():
    base = datetime(2026, 4, 14, 4, 0, tzinfo=timezone.utc)
    hist = [
        {"timestamp_utc": (base + timedelta(minutes=i * 5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
         "call_wall": 24600 if i >= 2 else 24550}
        for i in range(6)
    ]
    # last 4 snapshots at 24600 → 15 minutes (t0 of trailing block to now)
    dwell = wm.dwell_minutes_for_strike(
        hist, wall_key="call_wall", strike=24600.0,
        now=base + timedelta(minutes=25),
    )
    assert dwell == pytest.approx(15.0)


def test_challenger_from_rising_gex():
    rows = []
    t0 = datetime(2026, 4, 14, 5, 0, tzinfo=timezone.utc)
    for i, mag_24650 in ((0, 100.0), (1, 400.0)):
        ts = (t0 + timedelta(minutes=i * 15)).strftime("%Y-%m-%dT%H:%M:%SZ")
        rows.append({
            "timestamp_utc": ts, "strike": 24600, "expiry": "2026-04-14",
            "net_gex": -1000, "call_oi_near": 500, "call_doi_near": 0,
            "spot": 24580,
        })
        rows.append({
            "timestamp_utc": ts, "strike": 24650, "expiry": "2026-04-14",
            "net_gex": -mag_24650, "call_oi_near": 100 + i * 80, "call_doi_near": 80,
            "spot": 24580,
        })
    frame = pd.DataFrame(rows)
    chal, doi = wm.challenger_from_strike_tape(
        [frame], side="CALL", spot=24580.0, step=50.0,
        wall_strike=24600.0, expiry="2026-04-14", window_min=30.0,
    )
    assert chal == 24650.0
    assert doi is True


def test_migration_character_chase_vs_relocate():
    assert wm.migration_character(
        old_strike=24600, new_strike=24650, spot=24620, side="CALL",
    ) == "CHASE"
    assert wm.migration_character(
        old_strike=24600, new_strike=24650, spot=24550, side="CALL",
    ) == "RELOCATE"
    assert wm.migration_character(
        old_strike=24600, new_strike=24550, spot=24500, side="CALL",
        near_book_was_expired=True,
    ) == "DUST_COLLAPSE"


def test_kpi_sub_and_clause():
    sub = wm.format_kpi_sub("WEAKENING", 0.58, 372, challenger_strike=24650)
    assert "WEAKENING" in sub
    assert "dom 58%" in sub
    assert "6.2h" in sub
    assert "next 24650" in sub

    call = wm.SideMigration(
        side="CALL", expiry="2026-04-14", state="WEAKENING", dominance=0.58,
        dwell_min=372, wall_strike=24600, wall_mag=1.0, runner_strike=24650,
        runner_dominance_gap=0.42, challenger_strike=24650,
        challenger_doi_confirm=True, peak_delta_30m=-0.1, character=None,
    )
    put = wm.SideMigration(
        side="PUT", expiry="2026-04-14", state="DOMINANT", dominance=0.74,
        dwell_min=600, wall_strike=24400, wall_mag=1.0, runner_strike=24350,
        runner_dominance_gap=0.26, challenger_strike=None,
        challenger_doi_confirm=False, peak_delta_30m=0.0, character=None,
    )
    clause = wm.wall_migration_clause(call, put)
    assert clause is not None
    assert "WEAKENING" in clause
    assert "not a defend claim" in clause
    assert wm.wall_migration_clause(put, put) is None  # both dominant → no clause


def test_seal_immutable(tmp_path, monkeypatch):
    import data.journal.wall_expiry_store as store

    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "wall_expiry.db")
    payload = wm.seal_summary_payload(
        symbol="NIFTY",
        expiry="2026-04-07",
        history=[
            {"timestamp_utc": "2026-04-06T04:00:00Z", "call_wall": 24550, "put_wall": 24400},
            {"timestamp_utc": "2026-04-07T05:00:00Z", "call_wall": 24550, "put_wall": 24400},
            {"timestamp_utc": "2026-04-07T09:00:00Z", "call_wall": 24600, "put_wall": 24400},
        ],
        final_call_wall=24600,
        final_put_wall=24400,
        final_magnet=24500,
        last_call_state="MIGRATING",
        last_put_state="DOMINANT",
        settled_at="2026-04-07T10:15:00Z",
    )
    assert store.seal_expiry("NIFTY", "2026-04-07", payload) is True
    assert store.seal_expiry("NIFTY", "2026-04-07", payload) is False  # no overwrite
    prior = store.latest_prior_seal("NIFTY", "2026-04-14")
    assert prior is not None
    assert prior["final_call_wall"] == 24600
    assert prior["context_only"] is True
    assert prior["high_dwell_call"] in (24550.0, 24550)


def test_persist_gate_rejects_demo_and_off_session():
    assert wm.should_persist_wall_ledger(
        symbol="NIFTY", spot=25920.0, source="dhan", market_open=True,
    ) is True
    assert wm.should_persist_wall_ledger(
        symbol="NIFTY", spot=24500.0, source="dhan", market_open=True,
    ) is False
    assert wm.should_persist_wall_ledger(
        symbol="NIFTY", spot=25920.0, source="demo", market_open=True,
    ) is False
    assert wm.should_persist_wall_ledger(
        symbol="NIFTY", spot=25920.0, source="dhan", market_open=False,
    ) is False
    assert wm.is_demo_spot("NIFTY", 24500.0) is True
    trusted = wm.filter_trusted_history(
        [
            {"spot": 25920.0, "call_wall": 26000},
            {"spot": 24500.0, "call_wall": 24600},
            {"spot": 25921.0, "call_wall": 26000, "payload": {"source": "demo"}},
        ],
        symbol="NIFTY",
    )
    assert len(trusted) == 1
    assert trusted[0]["call_wall"] == 26000


def test_spark_collapses_repeats_and_marks_migration_time():
    base = datetime(2026, 4, 14, 4, 0, tzinfo=timezone.utc)
    hist = []
    for i, cw in enumerate([24550, 24550, 24550, 24600, 24600, 24650]):
        hist.append({
            "timestamp_utc": (base + timedelta(minutes=i * 5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "call_wall": cw,
            "cw_state": "CONTESTED",
            "cw_dom": 0.6,
        })
    spark = wm.spark_from_history(hist, wall_key="call_wall", state_key="cw_state")
    assert [p["strike"] for p in spark] == [24550, 24600, 24650]
    assert spark[0]["since"] == "2026-04-14T04:00:00Z"
    assert spark[1]["migrated_at"] == "2026-04-14T04:15:00Z"
    assert spark[1]["from_strike"] == 24550
    assert spark[2]["migrated_at"] == "2026-04-14T04:25:00Z"
    events = wm.migration_events_from_history(hist, wall_key="call_wall", side="CALL")
    assert len(events) == 2
    assert events[0]["from_strike"] == 24550
    assert events[0]["to_strike"] == 24600
    assert events[0]["migrated_at"] == "2026-04-14T04:15:00Z"


def test_spark_same_strike_updates_status_not_new_edge():
    """Status/dominance changes on one title must not mint extra path nodes."""
    base = datetime(2026, 4, 14, 4, 0, tzinfo=timezone.utc)
    states = ["DOMINANT", "DOMINANT", "CONTESTED", "WEAKENING", "WEAKENING"]
    hist = []
    for i, st in enumerate(states):
        hist.append({
            "timestamp_utc": (base + timedelta(minutes=i * 5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "call_wall": 24600,
            "cw_state": st,
            "cw_dom": 0.8 - i * 0.05,
        })
    spark = wm.spark_from_history(hist, wall_key="call_wall", state_key="cw_state")
    assert [p["strike"] for p in spark] == [24600]
    assert spark[0]["since"] == "2026-04-14T04:00:00Z"
    assert spark[0]["state"] == "WEAKENING"
    assert spark[0]["dom"] == pytest.approx(0.6)


def test_spark_drops_open_auction_thrash_under_hold():
    """1-minute put-wall flaps at the open must not appear as migration edges."""
    base = datetime(2026, 12, 14, 3, 45, tzinfo=timezone.utc)  # 09:15 IST
    sequence = [
        (0, 25900),
        (30, 25900),  # held before open noise
        (45, 25700),
        (46, 26000),
        (47, 25800),
        (48, 26000),
        (53, 25900),
        (80, 25900),  # stable again
    ]
    hist = []
    for mins, pw in sequence:
        hist.append({
            "timestamp_utc": (base + timedelta(minutes=mins - 45)).strftime("%Y-%m-%dT%H:%M:%SZ")
            if mins >= 45 else (base + timedelta(minutes=mins - 45)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "put_wall": pw,
            "pw_state": "CONTESTED",
            "pw_dom": 0.51,
        })
    # Rebuild with clear absolute times: 08:45 hold 25900, then 09:15.. thrash, then 09:23+ stable
    hist = []
    t0 = datetime(2026, 12, 14, 3, 15, tzinfo=timezone.utc)  # 08:45 IST
    for i, pw in enumerate([25900, 25900, 25900]):
        hist.append({
            "timestamp_utc": (t0 + timedelta(minutes=i * 10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "put_wall": pw, "pw_state": "CONTESTED", "pw_dom": 0.51,
        })
    open_t = datetime(2026, 12, 14, 3, 45, tzinfo=timezone.utc)
    for i, pw in enumerate([25700, 26000, 25800, 26000]):
        hist.append({
            "timestamp_utc": (open_t + timedelta(minutes=i)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "put_wall": pw, "pw_state": "CONTESTED", "pw_dom": 0.51,
        })
    # 26000 then settles to 25900 and holds
    hist.append({
        "timestamp_utc": (open_t + timedelta(minutes=8)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "put_wall": 25900, "pw_state": "CONTESTED", "pw_dom": 0.55,
    })
    hist.append({
        "timestamp_utc": (open_t + timedelta(minutes=20)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "put_wall": 25900, "pw_state": "CONTESTED", "pw_dom": 0.55,
    })
    spark = wm.spark_from_history(hist, wall_key="put_wall", state_key="pw_state")
    strikes = [p["strike"] for p in spark]
    assert 25700 not in strikes
    assert 25800 not in strikes
    # Noise between identical titles must not mint a second same-strike node.
    assert strikes == [25900]
    assert spark[0]["state"] == "CONTESTED"


def test_append_and_load_ledger(tmp_path, monkeypatch):
    import data.journal.wall_expiry_store as store

    monkeypatch.setattr(store, "_DB_PATH", tmp_path / "wall_expiry.db")
    store.append_snapshot(
        "NIFTY", "2026-04-14",
        timestamp_utc="2026-04-14T04:00:00Z",
        spot=24580, call_wall=24600, put_wall=24400,
        cw_dom=0.58, pw_dom=0.74, cw_state="WEAKENING", pw_state="DOMINANT",
        cw_challenger=24650,
    )
    hist = store.load_expiry_history("NIFTY", "2026-04-14")
    assert len(hist) == 1
    assert hist[0]["cw_state"] == "WEAKENING"
    assert hist[0]["cw_challenger"] == 24650
