#!/usr/bin/env python3
"""Safely sync real historical/session data from prod/dev cockpit into this worktree.

Strictly READ-ONLY against source repos (SQLite ``mode=ro&immutable=1`` backup API +
file copy). Never mutates prod or dev databases. Never fabricates missing rows.
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DEV = ROOT.parent / "cubera-gex-cockpit"
DEFAULT_PROD = ROOT.parent / "cubera-gex-cockpit-prod"


def _sqlite_backup_ro(src: Path, dst: Path) -> bool:
    if not src.exists():
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".sync_tmp")
    src_conn = sqlite3.connect(f"file:{src.resolve()}?mode=ro&immutable=1", uri=True)
    dst_conn = sqlite3.connect(str(tmp))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    # Replace target safely (remove stale WAL/SHM from empty placeholder DB)
    for ext in ("-wal", "-shm"):
        side = Path(str(dst) + ext)
        if side.exists():
            side.unlink()
    tmp.replace(dst)
    return True


def _copy_tree_merge(src: Path, dst: Path) -> int:
    if not src.exists():
        return 0
    copied = 0
    for f in src.rglob("*"):
        if f.is_file() and not f.name.startswith("."):
            rel = f.relative_to(src)
            out = dst / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            if not out.exists() or f.stat().st_size != out.stat().st_size:
                shutil.copy2(f, out)
                copied += 1
    return copied


def main() -> None:
    ap = argparse.ArgumentParser(description="Sync real cockpit data read-only into local worktree")
    ap.add_argument("--prod", type=Path, default=DEFAULT_PROD)
    ap.add_argument("--dev", type=Path, default=DEFAULT_DEV)
    ap.add_argument("--include-orderflow", action="store_true", help="Also backup ~1GB orderflow_tape.db")
    args = ap.parse_args()

    # 1. sentinel.db (prefer prod — richest 71k+ authentic OHLC/Delta/CVD/OI bars)
    sent_src = args.prod / "data" / "sentinel.db"
    if not sent_src.exists():
        sent_src = args.dev / "data" / "sentinel.db"
    if _sqlite_backup_ro(sent_src, ROOT / "data" / "sentinel.db"):
        print(f"Synced sentinel.db from {sent_src}")

    # 2. dhan_futures/ (55+ days of 1m OHLCV+OI parquets), futures/, futures_intraday_dhan/
    for sub in ("dhan_futures", "dhan_index", "futures", "futures_intraday_dhan"):
        total = 0
        for base in (args.dev, args.prod):
            total += _copy_tree_merge(base / "data" / "journal" / sub, ROOT / "data" / "journal" / sub)
        print(f"Synced data/journal/{sub}: {total} files updated")

    # 3. Cache files (heavyweights snapshot)
    hw_src = args.prod / "data" / ".cache" / "last_heavyweight_snap.json"
    if not hw_src.exists():
        hw_src = args.dev / "data" / ".cache" / "last_heavyweight_snap.json"
    if hw_src.exists():
        hw_dst = ROOT / "data" / ".cache" / "last_heavyweight_snap.json"
        hw_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(hw_src, hw_dst)
        print(f"Synced last_heavyweight_snap.json from {hw_src}")

    # 4. Latest option chain snapshots & term snapshots (NIFTY / BANKNIFTY / SENSEX)
    for sym in ("NIFTY", "BANKNIFTY", "SENSEX"):
        for name in (
            f"latest_snap_{sym}.pkl",
            f"latest_snap_{sym}.meta.json",
            f"latest_term_snap_{sym}.pkl",
        ):
            src = args.prod / "data" / "journal" / name
            if not src.exists():
                src = args.dev / "data" / "journal" / name
            if src.exists():
                dst = ROOT / "data" / "journal" / name
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
        print(f"Synced latest_snap_{sym} + term snap")

    # 4b. big_money.db (real institutional prints) & market_snapshot.db (gap/auction/VIX history)
    for db_name in ("big_money.db", "market_snapshot.db"):
        src = args.prod / "data" / "journal" / db_name
        if not src.exists():
            src = args.dev / "data" / "journal" / db_name
        if _sqlite_backup_ro(src, ROOT / "data" / "journal" / db_name):
            print(f"Synced data/journal/{db_name} from {src}")

    # 4c. Pre-open digests (overnight/gap context)
    copied_digests = 0
    for base in (args.dev, args.prod):
        jdir = base / "data" / "journal"
        if jdir.exists():
            for f in jdir.glob("pre_open_digest_*.json"):
                out = ROOT / "data" / "journal" / f.name
                if not out.exists() or f.stat().st_size != out.stat().st_size:
                    shutil.copy2(f, out)
                    copied_digests += 1
    print(f"Synced pre_open_digest_*.json: {copied_digests} files updated")

    # 5. Optional: orderflow_tape.db (~1GB)
    if args.include_orderflow:
        of_src = args.dev / "data" / "journal" / "orderflow_tape.db"
        if not of_src.exists():
            of_src = args.prod / "data" / "journal" / "orderflow_tape.db"
        if _sqlite_backup_ro(of_src, ROOT / "data" / "journal" / "orderflow_tape.db"):
            print(f"Synced orderflow_tape.db from {of_src}")
    else:
        print("Skipped orderflow_tape.db (~1GB). Pass --include-orderflow to copy it.")


if __name__ == "__main__":
    main()
