"""Run ledger: one row per provider call, for the weekly cap and the provider scorecard."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Optional

from app.ci_agent import store
from app.ci_agent.llm.base import Usage


def prompt_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def start_run(*, item_id: Optional[str], role: str, provider: str, model: str, prompt: str = "",
              fallback_from: Optional[str] = None, redactions: int = 0, now: Optional[str] = None) -> int:
    with store.write_tx() as conn:
        cur = conn.execute(
            "INSERT INTO ci_agent_runs (item_id, role, provider, model, prompt_hash, started_at, status, "
            "fallback_from, redactions) VALUES (?,?,?,?,?,?, 'RUNNING', ?, ?)",
            (item_id, role, provider, model, prompt_hash(prompt) if prompt else None,
             now or store.now_ist_iso(), fallback_from, redactions))
        return cur.lastrowid


def finish_run(run_id: int, status: str, *, error: Optional[str] = None, usage: Optional[Usage] = None,
               external_ids: Optional[dict] = None, now: Optional[str] = None) -> None:
    usage = usage or Usage()
    with store.write_tx() as conn:
        conn.execute(
            "UPDATE ci_agent_runs SET finished_at=?, status=?, error=?, tokens_in=?, tokens_out=?, cost_usd=?, "
            "external_json=? WHERE run_id=?",
            (now or store.now_ist_iso(), status, (error or "")[:500] or None, usage.tokens_in, usage.tokens_out,
             usage.cost_usd, json.dumps(external_ids or {}), run_id))


def record_skip(*, item_id: Optional[str], role: str, provider: str, model: str, status: str, reason: str,
                fallback_from: Optional[str] = None) -> int:
    run_id = start_run(item_id=item_id, role=role, provider=provider, model=model, fallback_from=fallback_from)
    finish_run(run_id, status, error=reason)
    return run_id


def week_start(now: Optional[datetime] = None) -> str:
    n = now or datetime.now(store.IST)
    monday = (n - timedelta(days=n.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    return monday.isoformat(timespec="seconds")


def calls_this_week(role: str, provider: str, now: Optional[datetime] = None) -> int:
    """Calls that actually reached the provider (skips and unavailable starts do not count)."""
    with store.connection() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM ci_agent_runs WHERE role=? AND provider=? AND started_at >= ? "
            "AND status IN ('RUNNING','OK','ERROR','INVALID')", (role, provider, week_start(now))).fetchone()
    return int(row[0])


def runs_for_item(item_id: str) -> list:
    with store.connection() as conn:
        rows = conn.execute("SELECT * FROM ci_agent_runs WHERE item_id=? ORDER BY run_id", (item_id,)).fetchall()
    return [dict(r) for r in rows]
