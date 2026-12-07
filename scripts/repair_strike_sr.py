"""One-off repair of Strike S/R rows written before two fixes (2026-12-07).

1. **Ideas.** Until commit 00f2c0e a refresh of a live idea overwrote its ``tier`` and
   ``meta.reject_count`` with the latest values, so an idea that entered at PROMOTE could show
   GOLD. The paper trade's ``entry_regime_json`` is written once at fill and never changes, so
   it is the record of what the idea was at entry. This restores ``tier`` and
   ``meta.reject_count`` from it and keeps the overwritten values as ``meta.tier_now`` /
   ``meta.reject_count_now``. Only ideas with a paper trade can be repaired; the rest are left.

2. **Exits.** Before commit 74f4944 a target hit was booked at ``max(premium seen, premium
   target)``. An exit equal to the target premium is therefore a level, not a fill. Those
   rows get ``meta.exit_basis = assumed_option_target`` so the card says so.

3. **Levels / POCs.** Before the session filter, the 09:00 pre-open 15m bucket could sweep or
   run a prior-session strike level or POC. Those rows are reopened and re-scanned from
   session bars (09:15 on) only.

Dry run by default. ``--apply`` writes a timestamped backup of ``strike_sr.db`` first.

  python scripts/repair_strike_sr.py --root ../cubera-gex-cockpit-prod
  # add --apply once the dry-run plan looks right
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

IST = timezone(timedelta(hours=5, minutes=30))


def _ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def plan_idea_repairs(strike_db: Path, paper_db: Path) -> list[dict]:
    """Ideas whose frozen entry tier / reject_count disagree with the paper trade's record."""
    plans: list[dict] = []
    with _ro(strike_db) as sc, _ro(paper_db) as pc:
        for r in sc.execute(
            "SELECT idea_id, tier, meta_json, paper_trade_id FROM strike_sr_ideas "
            "WHERE paper_trade_id IS NOT NULL ORDER BY created_ts"
        ):
            row = pc.execute(
                "SELECT entry_regime_json FROM paper_trades WHERE trade_id=?",
                (r["paper_trade_id"],),
            ).fetchone()
            if row is None:
                continue
            try:
                er = json.loads(row["entry_regime_json"] or "{}")
            except json.JSONDecodeError:
                continue
            if er.get("strategy") != "STRIKE_SR" or not er.get("tier"):
                continue
            meta = json.loads(r["meta_json"] or "{}")
            new_tier = str(er["tier"])
            new_count = er.get("reject_count")
            tier_diff = new_tier != r["tier"]
            count_diff = new_count is not None and new_count != meta.get("reject_count")
            if not (tier_diff or count_diff):
                continue
            plans.append(
                {
                    "idea_id": r["idea_id"],
                    "old_tier": r["tier"],
                    "new_tier": new_tier,
                    "old_reject_count": meta.get("reject_count"),
                    "new_reject_count": new_count if count_diff else meta.get("reject_count"),
                }
            )
    return plans


def apply_idea_repairs(strike_db: Path, plans: list[dict]) -> int:
    n = 0
    now = datetime.now(IST).isoformat()
    con = sqlite3.connect(str(strike_db), timeout=30)
    try:
        for p in plans:
            row = con.execute(
                "SELECT meta_json FROM strike_sr_ideas WHERE idea_id=?", (p["idea_id"],)
            ).fetchone()
            if row is None:
                continue
            meta = json.loads(row[0] or "{}")
            # What the refresh had overwritten is the *current* reading; keep it as such.
            meta.setdefault("tier_now", p["old_tier"])
            if p["old_reject_count"] is not None:
                meta.setdefault("reject_count_now", p["old_reject_count"])
            meta["reject_count"] = p["new_reject_count"]
            meta["repaired_entry_from_paper"] = {
                "at": now,
                "was_tier": p["old_tier"],
                "was_reject_count": p["old_reject_count"],
            }
            con.execute(
                "UPDATE strike_sr_ideas SET tier=?, meta_json=?, updated_ts=? WHERE idea_id=?",
                (p["new_tier"], json.dumps(meta), now, p["idea_id"]),
            )
            n += 1
        con.commit()
    finally:
        con.close()
    return n


def plan_assumed_exits(strike_db: Path) -> list[dict]:
    """TARGET_HIT ideas closed by the code before 74f4944 at exactly the premium target.

    That code booked a spot-leg target at ``max(premium seen, premium target)``, so an exit
    equal to the target premium was a level, not a fill (the premium seen was at or below
    it). Rows with no ``meta.target_leg`` / ``meta.exit_basis`` predate the fix. An exit
    above the target premium was an observed fill and is left alone.
    """
    out: list[dict] = []
    with _ro(strike_db) as con:
        for r in con.execute(
            "SELECT idea_id, option_target, exit_price, meta_json FROM strike_sr_ideas "
            "WHERE status='TARGET_HIT' AND exit_price IS NOT NULL ORDER BY created_ts"
        ):
            meta = json.loads(r["meta_json"] or "{}")
            if meta.get("exit_basis") or meta.get("target_leg"):
                continue
            if abs(float(r["exit_price"]) - float(r["option_target"])) < 0.011:
                out.append({"idea_id": r["idea_id"], "exit_price": r["exit_price"]})
    return out


def apply_assumed_exits(strike_db: Path, plans: list[dict]) -> int:
    n = 0
    con = sqlite3.connect(str(strike_db), timeout=30)
    try:
        for p in plans:
            row = con.execute(
                "SELECT meta_json FROM strike_sr_ideas WHERE idea_id=?", (p["idea_id"],)
            ).fetchone()
            if row is None:
                continue
            meta = json.loads(row[0] or "{}")
            meta["exit_basis"] = "assumed_option_target"
            con.execute(
                "UPDATE strike_sr_ideas SET meta_json=? WHERE idea_id=?",
                (json.dumps(meta), p["idea_id"]),
            )
            n += 1
        con.commit()
    finally:
        con.close()
    return n


def plan_poc_heals(strike_db: Path) -> list[dict]:
    """Swept/run POCs whose mitigation stamp lies outside the cash session."""
    from analytics.level_ledger import in_session

    out: list[dict] = []
    with _ro(strike_db) as con:
        for r in con.execute(
            "SELECT id, symbol, level_type, price, status, mitigated_ts FROM strike_sr_pocs "
            "WHERE status IN ('swept','run') AND mitigated_ts IS NOT NULL ORDER BY symbol, id"
        ):
            ts = datetime.fromisoformat(str(r["mitigated_ts"]))
            if not in_session(ts):
                out.append(dict(r))
    return out


def plan_level_heals(strike_db: Path) -> list[dict]:
    """Swept/run strike levels whose invalidate stamp lies outside the cash session."""
    from analytics.level_ledger import in_session

    out: list[dict] = []
    with _ro(strike_db) as con:
        for r in con.execute(
            "SELECT symbol, strike, kind, session_date, status, invalidate_ts FROM strike_sr_levels "
            "WHERE status IN ('swept','run') AND invalidate_ts IS NOT NULL "
            "ORDER BY symbol, strike"
        ):
            ts = datetime.fromisoformat(str(r["invalidate_ts"]))
            if not in_session(ts):
                out.append(dict(r))
    return out


def _session_bars_from_sentinel(sentinel_db: Path, sym: str, since: str):
    from analytics.strike_reject_sr import OhlcBar

    bars = []
    with _ro(sentinel_db) as con:
        for r in con.execute(
            "SELECT start_ts, open, high, low, close FROM sentinel_bars "
            "WHERE instrument_id=? AND timeframe='15m' AND start_ts>=? ORDER BY start_ts",
            (sym, since),
        ):
            ts = datetime.fromisoformat(r["start_ts"])
            if ts.tzinfo is None:
                ts = ts.replace(tzinfo=IST)
            bars.append(OhlcBar(ts, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])))
    return bars


def apply_poc_heals(strike_db: Path, sentinel_db: Path, plans: list[dict]) -> list[dict]:
    """Reopen the planned POCs, then re-scan every ACTIVE POC of those symbols."""
    from analytics import level_ledger
    from data.journal import strike_sr_store as store

    store._DB_PATH = strike_db  # type: ignore[attr-defined]
    store._SCHEMA_READY = False  # type: ignore[attr-defined]
    events: list[dict] = []
    for sym in sorted({p["symbol"] for p in plans}):
        level_ledger.heal_out_of_session_poc_mitigations(sym)
        anchors = [
            str(p["anchor_ts"])[:10]
            for p in store.list_pocs(sym, statuses=("active",))
            if p.get("anchor_ts")
        ]
        if not anchors:
            continue
        since = min(anchors)
        bars = _session_bars_from_sentinel(sentinel_db, sym, since)
        for ev in level_ledger.apply_poc_mitigation(sym, bars):
            events.append({"symbol": sym, **ev})
    return events


def apply_level_heals(strike_db: Path, sentinel_db: Path, plans: list[dict]) -> list[dict]:
    """Reopen the planned levels, then re-scan ACTIVE levels of those symbols from session bars."""
    from analytics.level_ledger import heal_out_of_session_level_mitigations
    from analytics.strike_sr_live import _apply_breaks
    from data.journal import strike_sr_store as store

    store._DB_PATH = strike_db  # type: ignore[attr-defined]
    store._SCHEMA_READY = False  # type: ignore[attr-defined]
    events: list[dict] = []
    for sym in sorted({p["symbol"] for p in plans}):
        heal_out_of_session_level_mitigations(sym)
        sessions = [
            str(lv.get("session_date") or "")
            for lv in store.list_active_levels(sym, include_broken_today=False, session_date=None)
            if lv.get("session_date")
        ]
        if not sessions:
            continue
        bars = _session_bars_from_sentinel(sentinel_db, sym, min(sessions))
        n = _apply_breaks(sym, bars)
        events.append({"symbol": sym, "rescanned": n})
    return events


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=ROOT, help="worktree whose DBs to repair")
    ap.add_argument("--apply", action="store_true", help="write (default: dry run)")
    ap.add_argument(
        "--skip-pocs",
        action="store_true",
        help="repair ideas only. Use while the target still runs code without the session "
        "filter: its next scan would re-mitigate the POCs from the stored 09:00 bar.",
    )
    args = ap.parse_args(argv)

    root = args.root.resolve()
    strike_db = root / "data" / "journal" / "strike_sr.db"
    paper_db = root / "data" / "journal" / "paper_trades.db"
    sentinel_db = root / "data" / "sentinel.db"
    for p in (strike_db, paper_db, sentinel_db):
        if not p.exists():
            print(f"REFUSED: {p} not found", file=sys.stderr)
            return 2

    idea_plans = plan_idea_repairs(strike_db, paper_db)
    poc_plans = [] if args.skip_pocs else plan_poc_heals(strike_db)
    level_plans = [] if args.skip_pocs else plan_level_heals(strike_db)
    exit_plans = plan_assumed_exits(strike_db)
    print(f"[exits] {len(exit_plans)} TARGET_HIT exits booked at the target premium (not observed)")
    for p in exit_plans:
        print(f"  {p['idea_id']}: exit {p['exit_price']} -> meta.exit_basis=assumed_option_target")
    print(f"[ideas] {len(idea_plans)} to repair")
    for p in idea_plans:
        print(
            f"  {p['idea_id']}: tier {p['old_tier']} -> {p['new_tier']}, "
            f"reject_count {p['old_reject_count']} -> {p['new_reject_count']}"
        )
    print(f"[levels] {len(level_plans)} mitigated outside the session")
    for p in level_plans:
        print(
            f"  {p['symbol']} {p['strike']} {p['kind']}: {p['status']} at {p['invalidate_ts']}"
        )
    print(f"[pocs] {len(poc_plans)} mitigated outside the session")
    for p in poc_plans:
        print(f"  {p['symbol']} {p['level_type']} {p['price']}: {p['status']} at {p['mitigated_ts']}")

    if not args.apply:
        print("dry run: nothing written (add --apply)")
        return 0
    if not (idea_plans or poc_plans or level_plans or exit_plans):
        print("nothing to repair")
        return 0

    backup = strike_db.with_name(f"{strike_db.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}")
    src = sqlite3.connect(str(strike_db))
    dst = sqlite3.connect(str(backup))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    print(f"backup: {backup}")

    print(f"[ideas] repaired {apply_idea_repairs(strike_db, idea_plans)}")
    print(f"[exits] marked {apply_assumed_exits(strike_db, exit_plans)}")
    if level_plans:
        for ev in apply_level_heals(strike_db, sentinel_db, level_plans):
            print(f"[levels] rescan: {ev}")
        print("[levels] reopened and re-scanned from session bars")
    if poc_plans:
        for ev in apply_poc_heals(strike_db, sentinel_db, poc_plans):
            print(f"[pocs] rescan: {ev}")
        print("[pocs] reopened and re-scanned from session bars")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
