"""Unit tests for app.archive_manager (archive-before-purge guarantees)."""

from __future__ import annotations

import gzip
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

IST = timezone(timedelta(hours=5, minutes=30))


def _read_gz_sqlite(gz_path: Path, tmp_dir: Path) -> sqlite3.Connection:
    tmp_dir.mkdir(parents=True, exist_ok=True)
    out_db = tmp_dir / gz_path.stem
    with gzip.open(gz_path, "rb") as src, open(out_db, "wb") as dst:
        shutil.copyfileobj(src, dst)
    con = sqlite3.connect(str(out_db))
    con.row_factory = sqlite3.Row
    return con


def test_orderbook_tape_archives_before_prune(tmp_path, monkeypatch):
    from app import orderbook_tape as ob

    monkeypatch.setattr(ob, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(ob, "_SCHEMA_READY", False)
    ob.ensure_schema()

    arch_root = tmp_path / "archive"
    with ob._conn() as conn:
        for i, day in enumerate(("2026-12-01", "2026-12-02", "2026-12-03")):
            conn.execute(
                """
                INSERT INTO orderbook_depth_slices (
                    instrument_key, symbol, session_date, ts_epoch, time_ist,
                    depth_levels, ltp, best_bid, best_ask, tot_buy_qty, tot_sell_qty,
                    bids_json, asks_json, prints_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                ("NIFTY-FUT", "NIFTY", day, 1700000000 + i, "10:00:00", 5, 24500.0,
                 24499.0, 24501.0, 100, 90, "[]", "[]", "[]"),
            )
        conn.execute(
            """
            INSERT INTO orderbook_meta (
                instrument_key, symbol, role, strike, side, expiry, lot_size, tick_size, updated_ts
            ) VALUES (?,?,?,?,?,?,?,?,?)
            """,
            ("NIFTY-24400-CE-2026-12-17", "NIFTY", "ATM_CE", 24400.0, "CE", "2026-12-17", 65, 0.05, "2026-12-01T10:00:00"),
        )
        conn.execute(
            """
            INSERT INTO orderbook_meta (
                instrument_key, symbol, role, strike, side, expiry, lot_size, tick_size, updated_ts
            ) VALUES (?,?,?,?,?,?,?,?,?)
            """,
            ("NIFTY-24500-CE-2026-12-17", "NIFTY", "ATM_CE", 24500.0, "CE", "2026-12-17", 65, 0.05, "2026-12-03T10:00:00"),
        )
        conn.commit()

    deleted = ob.prune_old_tape(retain_days=2, archive_root=arch_root)
    assert deleted == 1

    with ob._conn() as conn:
        left_days = [r[0] for r in conn.execute("SELECT session_date FROM orderbook_depth_slices ORDER BY session_date")]
        assert left_days == ["2026-12-02", "2026-12-03"]

    gz = arch_root / "orderbook_tape" / "2026-12-01.sqlite.gz"
    assert gz.is_file()
    acon = _read_gz_sqlite(gz, tmp_path / "out_ob")
    try:
        rows = acon.execute("SELECT * FROM orderbook_depth_slices").fetchall()
        assert len(rows) == 1
        assert rows[0]["session_date"] == "2026-12-01"
        meta = acon.execute("SELECT * FROM orderbook_meta").fetchall()
        assert len(meta) == 1
        assert meta[0]["strike"] == 24400.0
    finally:
        acon.close()


def test_footprint_archives_before_prune(tmp_path, monkeypatch):
    from app import footprint as fp

    monkeypatch.setattr(fp, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(fp, "_SCHEMA_READY", False)
    fp.ensure_schema()

    arch_root = tmp_path / "archive"
    with fp._conn() as conn:
        for i, day in enumerate(("2026-12-01", "2026-12-02", "2026-12-03")):
            conn.execute(
                """
                INSERT INTO footprint_bars_5m (
                    instrument_key, symbol, session_date, bar_ts, time_ist, bin_pts,
                    open, high, low, close, bar_poc, delta, tot_vol, cvd, cells_json, updated_ts
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                ("NIFTY-FUT", "NIFTY", day, 1700000000 + i * 300, "09:15", 5.0,
                 24500.0, 24510.0, 24495.0, 24505.0, 24505.0, 130, 500, 130, "{}", "2026-12-03"),
            )
        conn.commit()

    deleted = fp.prune_old_footprints(retain_days=1, archive_root=arch_root)
    assert deleted == 2
    assert (arch_root / "footprint_5m" / "2026-12-01.sqlite.gz").is_file()
    assert (arch_root / "footprint_5m" / "2026-12-02.sqlite.gz").is_file()


def test_strike_sr_archives_before_prune(tmp_path, monkeypatch):
    from data.journal import strike_sr_store as sr

    monkeypatch.setattr(sr, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(sr, "_SCHEMA_READY", False)
    sr.ensure_schema()

    arch_root = tmp_path / "archive"
    with sr._conn() as conn:
        for day in ("2026-12-01", "2026-12-02"):
            conn.execute(
                """
                INSERT INTO strike_sr_levels (
                    symbol, strike, kind, side, tier, reject_count, reject_ts_json,
                    max_pullback_steps, session_date, status, notes_json, meta_json,
                    promoted_ts, last_seen_ts, invalidate_ts
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                ("NIFTY", 24500.0, "SUP", "PE", "T1", 2, "[]", 1.0, day, "ACTIVE", "[]", "{}", None, day, None),
            )
        conn.commit()

    deleted = sr.prune_old_sessions(retain=1, archive_root=arch_root)
    assert deleted == 1
    gz = arch_root / "strike_sr" / "2026-12-01.sqlite.gz"
    assert gz.is_file()
    acon = _read_gz_sqlite(gz, tmp_path / "out_sr")
    try:
        rows = acon.execute("SELECT * FROM strike_sr_levels").fetchall()
        assert len(rows) == 1
        assert rows[0]["session_date"] == "2026-12-01"
    finally:
        acon.close()


def test_sentinel_purge_merges_and_archives_bars_signals_outcomes(tmp_path):
    from sentinel.models import Bar, SentinelSignal, SignalOutcome
    from sentinel.storage import db as sdb

    arch_root = tmp_path / "archive"
    old_ts = datetime(2025, 1, 10, 9, 20, tzinfo=IST)
    recent_ts = datetime.now(IST)

    sdb.save_bar(Bar(
        instrument_id="NIFTY-FUT", timeframe="1m", start_ts=old_ts,
        open=24000, high=24010, low=23995, close=24005,
        volume_units=1000, volume_lots=15.0, buy_vol_est=600, sell_vol_est=400,
        delta=200, delta_ratio=0.2, delta_quality=1.0, cvd=200,
        vwap=24002, vwap_sigma_1=24008, vwap_sigma_2=24014, vwap_lower_1=23996, vwap_lower_2=23990,
        oi=10000, delta_oi=50,
    ))
    sdb.save_bar(Bar(
        instrument_id="NIFTY-FUT", timeframe="5m", start_ts=old_ts,
        open=24000, high=24020, low=23995, close=24015,
        volume_units=5000, volume_lots=75.0, buy_vol_est=3000, sell_vol_est=2000,
        delta=1000, delta_ratio=0.2, delta_quality=1.0, cvd=1000,
        vwap=24005, vwap_sigma_1=24015, vwap_sigma_2=24025, vwap_lower_1=23995, vwap_lower_2=23985,
        oi=10000, delta_oi=100,
    ))
    sdb.save_bar(Bar(
        instrument_id="NIFTY-FUT", timeframe="1m", start_ts=recent_ts,
        open=24500, high=24510, low=24495, close=24505,
        volume_units=1000, volume_lots=15.0, buy_vol_est=600, sell_vol_est=400,
        delta=200, delta_ratio=0.2, delta_quality=1.0, cvd=200,
        vwap=24502, vwap_sigma_1=24508, vwap_sigma_2=24514, vwap_lower_1=24496, vwap_lower_2=24490,
        oi=10000, delta_oi=50,
    ))
    sig = SentinelSignal(
        event_id="sig_old_1", instrument_id="NIFTY-FUT", timeframe="1m",
        bar_start_ts=old_ts, type="CONTINUATION_BULL", category="BULLISH", bias="LONG",
        score=80, confidence="HIGH", rvol_tod=1.5, delta=200, delta_ratio=0.2,
        oi_change=50, context_tags=[], insight_text="test", invalidation_level=23980.0,
    )
    sdb.save_signal(sig, emit_recommendations=False)
    sdb.save_outcome(SignalOutcome(
        event_id="sig_old_1", instrument_id="NIFTY-FUT", signal_type="CONTINUATION_BULL",
        entry_price=24005.0, invalidation_level=23980.0, ret_5m_pts=12.0,
    ))

    res = sdb.purge_old_sentinel_data(bars_1m_days=60, bars_5m_days=180, signals_days=365, archive_root=arch_root)
    assert res["bars_1m"] == 1
    assert res["bars_5m"] == 1
    assert res["signals"] == 1
    assert res["outcomes"] == 1

    gz = arch_root / "sentinel" / "2025-01-10.sqlite.gz"
    assert gz.is_file()
    acon = _read_gz_sqlite(gz, tmp_path / "out_sent")
    try:
        assert acon.execute("SELECT COUNT(*) FROM sentinel_bars").fetchone()[0] == 2
        assert acon.execute("SELECT COUNT(*) FROM sentinel_signals").fetchone()[0] == 1
        assert acon.execute("SELECT COUNT(*) FROM signal_outcomes").fetchone()[0] == 1
    finally:
        acon.close()


def test_storage_purge_old_data_archives_csvs(tmp_path, monkeypatch):
    from data import storage

    journal = tmp_path / "data" / "journal"
    monkeypatch.setattr(storage, "ROOT", tmp_path)
    monkeypatch.setattr(storage, "EOD_DIR", journal / "eod")
    monkeypatch.setattr(storage, "PURGE_GUARD", journal / ".last_purge")

    old_csv = journal / "timeseries" / "NIFTY" / "2020-01-15.csv"
    old_csv.parent.mkdir(parents=True, exist_ok=True)
    old_csv.write_text("date_ist,spot\n2020-01-15,12300\n", encoding="utf-8")

    arch_root = tmp_path / "archive"
    removed = storage.purge_old_data(months=2, force=True, archive_root=arch_root)
    assert removed == 1
    assert not old_csv.exists()

    archived_gz = arch_root / "journals" / "timeseries" / "NIFTY" / "2020-01-15.csv.gz"
    assert archived_gz.is_file()
    with gzip.open(archived_gz, "rt", encoding="utf-8") as fh:
        assert "12300" in fh.read()


def test_purge_aborts_if_archive_fails(tmp_path, monkeypatch):
    from app import orderbook_tape as ob

    monkeypatch.setattr(ob, "_DB_PATH", tmp_path / "orderflow_tape.db")
    monkeypatch.setattr(ob, "_SCHEMA_READY", False)
    ob.ensure_schema()

    with ob._conn() as conn:
        for day in ("2026-12-01", "2026-12-02"):
            conn.execute(
                """
                INSERT INTO orderbook_depth_slices (
                    instrument_key, symbol, session_date, ts_epoch, time_ist,
                    depth_levels, ltp, best_bid, best_ask, tot_buy_qty, tot_sell_qty,
                    bids_json, asks_json, prints_json
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                ("NIFTY-FUT", "NIFTY", day, 1700000000, "10:00:00", 5, 24500.0,
                 24499.0, 24501.0, 100, 90, "[]", "[]", "[]"),
            )
        conn.commit()

    def _boom(*args, **kwargs):
        raise OSError("archive disk unreachable")

    monkeypatch.setattr("app.archive_manager.archive_query_by_date", _boom)
    with pytest.raises(OSError, match="archive disk unreachable"):
        ob.prune_old_tape(retain_days=1, archive_root=tmp_path / "archive")

    with ob._conn() as conn:
        assert conn.execute("SELECT COUNT(*) FROM orderbook_depth_slices").fetchone()[0] == 2


def test_archive_merges_across_additive_column_migration(tmp_path):
    from app import archive_manager as am

    src_db = tmp_path / "src.db"
    arch_root = tmp_path / "archive"
    conn = sqlite3.connect(str(src_db))
    try:
        conn.execute("CREATE TABLE demo (id INTEGER PRIMARY KEY, session_date TEXT, val REAL)")
        conn.execute("INSERT INTO demo VALUES (1, '2026-12-01', 10.5)")
        conn.commit()
        am.archive_query_by_date(
            conn, category="demo_cat", table="demo", date_col="session_date",
            where_sql="id = 1", archive_root=arch_root,
        )

        # Simulate additive schema migration on source before second merge for the same date
        conn.execute("ALTER TABLE demo ADD COLUMN extra REAL DEFAULT 0.0")
        conn.execute("INSERT INTO demo VALUES (2, '2026-12-01', 20.5, 99.0)")
        conn.commit()
        am.archive_query_by_date(
            conn, category="demo_cat", table="demo", date_col="session_date",
            where_sql="id = 2", archive_root=arch_root,
        )
    finally:
        conn.close()

    acon = _read_gz_sqlite(arch_root / "demo_cat" / "2026-12-01.sqlite.gz", tmp_path / "out_mig")
    try:
        rows = acon.execute("SELECT id, val, extra FROM demo ORDER BY id").fetchall()
        assert [(r["id"], r["val"], r["extra"]) for r in rows] == [(1, 10.5, 0.0), (2, 20.5, 99.0)]
    finally:
        acon.close()


def test_health_daemon_archive_prune_retries_after_error(monkeypatch):
    from app.admin import health_daemon as hd

    hd.reset_gap_cache()
    calls = {"n": 0}

    def _flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            return {"orderbook_tape": {"error": "database is locked"}}
        return {"orderbook_tape": 0}

    monkeypatch.setattr("app.archive_manager.run_daily_archive_and_prune", _flaky)
    now = datetime(2026, 12, 15, 15, 50, tzinfo=IST)
    hd._archive_and_prune_post_close(hd.ROOT, now)
    assert "2026-12-15" not in hd._archive_prune_done
    hd._archive_and_prune_post_close(hd.ROOT, now)
    assert "2026-12-15" in hd._archive_prune_done
    assert calls["n"] == 2
    hd.reset_gap_cache()


def test_archive_replaces_updated_pk_and_uses_lock(tmp_path):
    from app import archive_manager as am

    src_db = tmp_path / "src_rep.db"
    arch_root = tmp_path / "archive"
    conn = sqlite3.connect(str(src_db))
    try:
        conn.execute("CREATE TABLE bars (k TEXT PRIMARY KEY, session_date TEXT, close REAL)")
        conn.execute("INSERT INTO bars VALUES ('b1', '2026-12-01', 24500.0)")
        conn.commit()
        am.archive_query_by_date(
            conn, category="bars_cat", table="bars", date_col="session_date",
            where_sql="k = 'b1'", archive_root=arch_root,
        )

        # Updated live row with the same PK must replace the stale archived row.
        conn.execute("INSERT OR REPLACE INTO bars VALUES ('b1', '2026-12-01', 24525.0)")
        conn.commit()
        am.archive_query_by_date(
            conn, category="bars_cat", table="bars", date_col="session_date",
            where_sql="k = 'b1'", archive_root=arch_root,
        )
    finally:
        conn.close()

    gz = arch_root / "bars_cat" / "2026-12-01.sqlite.gz"
    assert gz.with_name(gz.name + ".lock").exists()
    acon = _read_gz_sqlite(gz, tmp_path / "out_rep")
    try:
        rows = acon.execute("SELECT close FROM bars WHERE k = 'b1'").fetchall()
        assert [r["close"] for r in rows] == [24525.0]
    finally:
        acon.close()


def test_daily_archive_prune_lock_nonblocking_skip(tmp_path):
    from app import archive_manager as am

    arch_root = tmp_path / "archive"
    held = []

    with am.daily_archive_prune_lock(archive_root=arch_root, blocking=True) as outer:
        assert outer is True
        with am.daily_archive_prune_lock(archive_root=arch_root, blocking=False) as inner:
            held.append(inner)
    assert held == [False]

    with am.daily_archive_prune_lock(archive_root=arch_root, blocking=False) as free:
        assert free is True
