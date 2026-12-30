"""Archive-before-purge manager for Cubera GEX Cockpit.

Ensures no expiring intraday market data (1s DOM slices, 5m footprints, Strike S/R,
Sentinel 1m/5m bars & signals, or journal CSVs) is ever deleted by retention jobs
without first being safely archived to ``data/journal/archive/``.

If archiving fails for any reason, the purge step must NOT delete source rows/files.
"""

from __future__ import annotations

import contextlib
import gzip
import logging
import os
import shutil
import sqlite3
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Sequence

try:
    import fcntl as _fcntl
except ImportError:  # Windows fallback
    _fcntl = None

log = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
ROOT = Path(__file__).resolve().parents[1]
ARCHIVE_ROOT = ROOT / "data" / "journal" / "archive"

_LOCK = threading.RLock()


@contextlib.contextmanager
def _cross_process_lock(lock_path: Path, *, blocking: bool = True) -> Iterator[bool]:
    """Serialize read-merge-replace across both threads and processes.

    Yields ``True`` when the lock is held. When ``blocking=False`` and another
    holder already owns the lock, yields ``False`` without waiting.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    got_thread = _LOCK.acquire(blocking=blocking)
    if not got_thread:
        yield False
        return
    fh = None
    try:
        if _fcntl is None:
            yield True
            return
        fh = open(lock_path, "a+", encoding="utf-8")
        flags = _fcntl.LOCK_EX if blocking else (_fcntl.LOCK_EX | _fcntl.LOCK_NB)
        try:
            _fcntl.flock(fh.fileno(), flags)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
    finally:
        if fh is not None:
            fh.close()
        _LOCK.release()


def default_archive_root() -> Path:
    data_dir = os.environ.get("CUBERA_DATA_DIR", "").strip()
    if data_dir:
        return Path(data_dir) / "journal" / "archive"
    return ARCHIVE_ROOT


def daily_archive_prune_lock_path(archive_root: Path | None = None) -> Path:
    root = Path(archive_root) if archive_root is not None else default_archive_root()
    return root / ".daily_archive_prune.lock"


@contextlib.contextmanager
def daily_archive_prune_lock(
    *,
    archive_root: Path | None = None,
    blocking: bool = True,
) -> Iterator[bool]:
    """Single-flight lock for retention prune/archive across processes.

    Live call sites should pass ``blocking=False`` and skip when ``False`` is
    yielded so a post-close daemon run is not contended on a request path.
    """
    with _cross_process_lock(
        daily_archive_prune_lock_path(archive_root),
        blocking=blocking,
    ) as acquired:
        yield acquired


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

    for session_date, rows in rows_by_date.items():
        if not rows:
            continue
        safe_day = _safe_date_key(str(session_date))
        dest = _archive_db_path(category, safe_day, archive_root)
        lock_path = dest.with_name(dest.name + ".lock")

        with _cross_process_lock(lock_path):
            with tempfile.TemporaryDirectory(prefix=".arch_db_", dir=str(dest.parent)) as tmp_dir:
                tmp_db = Path(tmp_dir) / f"{safe_day}.sqlite"
                if dest.is_file():
                    with gzip.open(dest, "rb") as gz_in, open(tmp_db, "wb") as db_out:
                        shutil.copyfileobj(gz_in, db_out)

                aconn = sqlite3.connect(str(tmp_db), timeout=10.0)
                try:
                    aconn.execute(ddl)
                    _sync_missing_columns(src_conn, aconn, table)
                    before_changes = aconn.total_changes
                    aconn.executemany(
                        f'INSERT OR REPLACE INTO "{table}" ({col_list}) VALUES ({placeholders})',
                        [tuple(r) for r in rows],
                    )
                    aconn.commit()
                    applied = aconn.total_changes - before_changes
                    row_total = aconn.execute(f'SELECT COUNT(*) FROM "{table}"').fetchone()[0]
                    if applied < len(rows) or row_total < len(rows):
                        raise RuntimeError(
                            f"Archive row verification failed for {table} ({safe_day}): "
                            f"expected>={len(rows)} applied={applied} total={row_total}"
                        )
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
            with gzip.open(dest, "rb") as verify_gz:
                if verify_gz.read(16) != b"SQLite format 3\x00":
                    raise RuntimeError(f"Archive SQLite header verification failed for {dest}")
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
    lock_path = dest.with_name(dest.name + ".lock")
    with _cross_process_lock(lock_path):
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
    with daily_archive_prune_lock(archive_root=archive_root, blocking=True) as acquired:
        if not acquired:
            return {"skipped": "lock_busy"}
        for name, fn in steps:
            try:
                summary[name] = fn()
            except Exception as exc:
                log.warning("archive/prune step %s failed: %s", name, exc, exc_info=True)
                summary[name] = {"error": str(exc)}
    return summary
