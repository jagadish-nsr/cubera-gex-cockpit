"""Scheduled-job wrapper. Every launchd job runs through :func:`run_job`.

It writes a ``ci_job_runs`` row (so the dead-man check can see the job ran), and on an exception
it raises a P1 notification and returns a non-zero exit code. A job that fails is never silent.
"""

from __future__ import annotations

import traceback
from datetime import datetime
from typing import Any, Callable, Optional

from app.ci_agent import notify, store


def job_started(job: str, scheduled_for: Optional[str] = None, *, now: Optional[datetime] = None) -> int:
    when = (now or datetime.now(store.IST)).astimezone(store.IST).isoformat(timespec="seconds")
    with store.write_tx() as conn:
        cur = conn.execute("INSERT INTO ci_job_runs (job, scheduled_for, started_at, status) "
                           "VALUES (?,?,?,'RUNNING')", (job, scheduled_for, when))
        return cur.lastrowid


def job_finished(job_id: int, status: str, error: Optional[str] = None, *, now: Optional[datetime] = None) -> None:
    when = (now or datetime.now(store.IST)).astimezone(store.IST).isoformat(timespec="seconds")
    with store.write_tx() as conn:
        conn.execute("UPDATE ci_job_runs SET finished_at = ?, status = ?, error = ? WHERE id = ?",
                     (when, status, (error or "")[:500] or None, job_id))


def run_job(job: str, fn: Callable[[], Any], *, scheduled_for: Optional[str] = None,
            now: Optional[datetime] = None) -> tuple:
    """Run ``fn``. Returns ``(exit_code, result)``. 0 = ok, 1 = the job raised."""
    job_id = job_started(job, scheduled_for, now=now)
    try:
        result = fn()
    except Exception as exc:  # noqa: BLE001 - every job failure must reach the operator
        err = f"{type(exc).__name__}: {exc}"
        job_finished(job_id, "FAILED", err)
        notify.notify("job.failed", "P1", f"JOB|{job}", f"CI job {job} failed", err[:300], cooldown_s=1800)
        return 1, {"error": err, "trace": traceback.format_exc()[-800:]}
    job_finished(job_id, "OK")
    return 0, result


def last_runs(limit_per_job: int = 3) -> dict:
    out: dict = {}
    with store.connection() as conn:
        for (job,) in conn.execute("SELECT DISTINCT job FROM ci_job_runs").fetchall():
            rows = conn.execute("SELECT * FROM ci_job_runs WHERE job = ? ORDER BY id DESC LIMIT ?",
                                (job, limit_per_job)).fetchall()
            out[job] = [dict(r) for r in rows]
    return out
