"""Archive-before-purge manager for Cubera GEX Cockpit.

Ensures no expiring intraday market data (1s DOM slices, 5m footprints, Strike S/R,
Sentinel 1m/5m bars & signals, or journal CSVs) is ever deleted by retention jobs
without first being safely archived to ``data/journal/archive/``.

If archiving fails for any reason, the purge step must NOT delete source rows/files.
"""

from __future__ import annotations

import gzip
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_ROOT = ROOT / "data" / "journal" / "archive"

_LOCK = threading.RLock()


def default_archive_root() -> Path:
    data_dir = os.environ.get("CUBERA_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir) / "journal" / "archive"
    return ARCHIVE_ROOT


def _safe_date_key(session_date: str) -> str:
    cleaned = str(session_date or "unknown").strip().replace("/", "_").replace("\\", "_")
    while ".." in cleaned:
        cleaned = cleaned.replace("..", "_")
    return cleaned or "unknown"


def _archive_db_path(category: str, session_date: str, archive_root: Path | None = None) -> Path:
    root = Path(archive_root) if archive_root is not None else default_archive_root()
    return root / category / f"{_safe_date_key(session_date)}.sqlite.gz"


def _archive_file_path(rel_path: Path, archive_root: Path | None = None) -> Path:
    root = Path(archive_root) if archive_root is not None else default_archive_root()
    return root / "journals" / rel_path.with_name(rel_path.name + ".gz")


def _ddl_for_table(src_conn: sqlite3.Connection, table: str) -> str:
    row = src_conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    ).fetchone()
    if not row or not row[0]:
        raise RuntimeError(f"Table DDL not found for {table!r}")
    ddl = str(row[0]).strip()
    if ddl.upper().startswith("CREATE TABLE ") and "IF NOT EXISTS" not in ddl[:40].upper():
        ddl = "CREATE TABLE IF NOT EXISTS " + ddl[len("CREATE TABLE "):]
    return ddl


def _table_info(conn: sqlite3.Connection, table: str) -> list[tuple[str, str, Any]]:
    return [
        (str(r[1]), str(r[2] or "TEXT"), r[4])
        for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    ]


def _table_columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [name for name, _typ, _dflt in _table_info(conn, table)]


def _sync_missing_columns(
    src_conn: sqlite3.Connection,
    dst_conn: sqlite3.Connection,
    table: str,
) -> None:
    dst_cols = set(_table_columns(dst_conn, table))
    for col_name, col_type, col_dflt in _table_info(src_conn, table):
        if col_name in dst_cols:
            continue
        sql = f'ALTER TABLE "{table}" ADD COLUMN "{col_name}" {col_type}'
        if col_dflt is not None:
            sql += f" DEFAULT {col_dflt}"
        dst_conn.execute(sql)


def archive_table_rows_by_date(
    src_conn: sqlite3.Connection,
    *,
    category: str,
    table: str,
    rows_by_date: dict[str, list[Sequence[Any]]],
    columns: list[str] | None = None,
    archive_root: Path | None = None,
) -> dict[str, Path]:
    """Export ``rows_by_date`` from ``src_conn`` into compressed per-date SQLite archives.

    Merges idempotently if an archive file for ``(category, session_date)`` already exists.
    Returns ``{session_date: archive_path}`` for dates written.
    """
    if not rows_by_date:
        return {}
    ddl = _ddl_for_table(src_conn, table)
    cols = columns or _table_columns(src_conn, table)
    if not cols:
        raise RuntimeError(f"No columns found for table {table!r}")
    col_list = ", ".join(f'"{c}"' for c in cols)
    placeholders = ", ".join("?" for _ in cols)
    written: dict[str, Path] = {}

    with _LOCK:
        for session_date, rows in rows_by_date.items():
            if not rows:
                continue
            safe_day = _safe_date_key(str(session_date))
            dest = _archive_db_path(category, safe_day, archive_root)
            dest.parent.mkdir(parents=True, exist_ok=True)

            with tempfile.TemporaryDirectory(prefix=".arch_db_", dir=str(dest.parent)) as tmp_dir:
                tmp_db = Path(tmp_dir) / f"{safe_day}.sqlite"
                if dest.is_file():
                    with gzip.open(dest, "rb") as gz_in, open(tmp_db, "wb") as db_out:
                        shutil.copyfileobj(gz_in, db_out)

                aconn = sqlite3.connect(str(tmp_db), timeout=10.0)
                try:
                    aconn.execute(ddl)
                    _sync_missing_columns(src_conn, aconn, table)
                    aconn.executemany(
                        f'INSERT OR IGNORE INTO "{table}" ({col_list}) VALUES ({placeholders})',
                        [tuple(r) for r in rows],
                    )
                    aconn.commit()
                finally:
                    aconn.close()

                fd, tmp_gz = tempfile.mkstemp(
                    prefix=f".{dest.name}.",
                    suffix=".tmp",
                    dir=str(dest.parent),
                )
                try:
                    with os.fdopen(fd, "wb") as raw_out:
                        with gzip.GzipFile(fileobj=raw_out, mode="wb", compresslevel=6) as gz_out:
                            with open(tmp_db, "rb") as db_in:
                                shutil.copyfileobj(db_in, gz_out)
                    os.replace(tmp_gz, dest)
                except Exception:
                    try:
                        os.unlink(tmp_gz)
                    except OSError:
                        pass
                    raise

            if not dest.is_file() or dest.stat().st_size == 0:
                raise RuntimeError(f"Archive write verification failed for {dest}")
            written[str(session_date)] = dest
    return written


def archive_query_by_date(
    src_conn: sqlite3.Connection,
    *,
    category: str,
    table: str,
    date_col: str,
    where_sql: str,
    params: Sequence[Any] = (),
    archive_root: Path | None = None,
) -> dict[str, Path]:
    """Select rows matching ``where_sql`` from ``src_conn`` and archive grouped by date."""
    cols = _table_columns(src_conn, table)
    col_list = ", ".join(f'"{c}"' for c in cols)
    sql = f'SELECT {col_list} FROM "{table}" WHERE {where_sql}'
    fetched = src_conn.execute(sql, tuple(params)).fetchall()
    if not fetched:
        return {}
    date_idx = cols.index(date_col)
    grouped: dict[str, list[Sequence[Any]]] = {}
    for row in fetched:
        raw_d = row[date_idx]
        day = _safe_date_key(str(raw_d)[:10]) if raw_d else "unknown"
        grouped.setdefault(day, []).append(tuple(row))
    return archive_table_rows_by_date(
        src_conn,
        category=category,
        table=table,
        rows_by_date=grouped,
        columns=cols,
        archive_root=archive_root,
    )


def archive_full_table_for_dates(
    src_conn: sqlite3.Connection,
    *,
    category: str,
    table: str,
    dates: Sequence[str],
    archive_root: Path | None = None,
) -> dict[str, Path]:
    """Copy a small reference/metadata table into each date's archive DB."""
    if not dates:
        return {}
    cols = _table_columns(src_conn, table)
    col_list = ", ".join(f'"{c}"' for c in cols)
    rows = [tuple(r) for r in src_conn.execute(f'SELECT {col_list} FROM "{table}"').fetchall()]
    if not rows:
        return {}
    return archive_table_rows_by_date(
        src_conn,
        category=category,
        table=table,
        rows_by_date={str(d): rows for d in dates},
        columns=cols,
        archive_root=archive_root,
    )


def archive_file_before_delete(
    src_path: Path,
    *,
    base_dir: Path,
    archive_root: Path | None = None,
) -> Path:
    """Gzip-compress ``src_path`` into ``archive/journals/<rel_path>.gz`` and verify."""
    src = Path(src_path)
    try:
        rel = src.resolve().relative_to(Path(base_dir).resolve())
    except ValueError:
        rel = Path(src.name)
    dest = _archive_file_path(rel, archive_root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        fd, tmp_gz = tempfile.mkstemp(
            prefix=f".{dest.name}.",
            suffix=".tmp",
            dir=str(dest.parent),
        )
        try:
            with os.fdopen(fd, "wb") as raw_out:
                with gzip.GzipFile(fileobj=raw_out, mode="wb", compresslevel=6) as gz_out:
                    with open(src, "rb") as src_in:
                        shutil.copyfileobj(src_in, gz_out)
            os.replace(tmp_gz, dest)
        except Exception:
            try:
                os.unlink(tmp_gz)
            except OSError:
                pass
            raise
    if not dest.is_file() or dest.stat().st_size == 0:
        raise RuntimeError(f"File archive verification failed for {dest}")
    return dest


def run_daily_archive_and_prune(*, archive_root: Path | None = None) -> dict[str, Any]:
    """Run all retention pruners (each archives expiring data first). Safe post-close."""
    summary: dict[str, Any] = {}
    steps: list[tuple[str, Any]] = []

    def _tape():
        from app.orderbook_tape import prune_old_tape
        return prune_old_tape(archive_root=archive_root)

    def _footprint():
        from app.footprint import prune_old_footprints
        return prune_old_footprints(archive_root=archive_root)

    def _strike_sr():
        from data.journal.strike_sr_store import prune_old_sessions
        return prune_old_sessions(archive_root=archive_root)

    def _sentinel():
        from sentinel.storage.db import purge_old_sentinel_data, sentinel_writes_allowed
        if not sentinel_writes_allowed():
            return {"skipped": "read_only"}
        return purge_old_sentinel_data(archive_root=archive_root)

    def _journals():
        from data.storage import purge_old_data
        return purge_old_data(archive_root=archive_root)

    steps = [
        ("orderbook_tape", _tape),
        ("footprint_5m", _footprint),
        ("strike_sr", _strike_sr),
        ("sentinel", _sentinel),
        ("journals", _journals),
    ]
    for name, fn in steps:
        try:
            summary[name] = fn()
        except Exception as exc:
            log.warning("archive/prune step %s failed: %s", name, exc, exc_info=True)
            summary[name] = {"error": str(exc)}
    return summary
