"""SQLite store for the continuous-improvement agent (``~/.cubera/ci_agent.db``).

Separate from every market database. WAL with ``busy_timeout`` follows
``app/admin/db.py``. Each call opens a short-lived connection, so the file is safe
to use from both the :8640 and :8650 processes and from launchd jobs.

Schema changes are numbered migrations tracked by ``PRAGMA user_version``.
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator

from app.ci_agent import config

IST = timezone(timedelta(hours=5, minutes=30))

BUSY_TIMEOUT_MS = 5000

_BACKLOG_V1 = """
CREATE TABLE ci_backlog_items (
    seq                        INTEGER PRIMARY KEY AUTOINCREMENT,
    id                         TEXT NOT NULL UNIQUE,
    fingerprint                TEXT NOT NULL UNIQUE,
    workflow                   TEXT NOT NULL,
    severity                   TEXT NOT NULL CHECK (severity IN ('P0','P1','P2','P3')),
    category                   TEXT NOT NULL,
    title                      TEXT NOT NULL,
    status                     TEXT NOT NULL,
    occurrence_count           INTEGER NOT NULL DEFAULT 1,
    first_seen                 TEXT NOT NULL,
    last_seen                  TEXT NOT NULL,
    created_at                 TEXT NOT NULL,
    updated_at                 TEXT NOT NULL,
    implicated_files_json      TEXT NOT NULL DEFAULT '[]',
    suggested_checks_json      TEXT NOT NULL DEFAULT '[]',
    root_cause                 TEXT,
    fix_plan                   TEXT,
    test_plan                  TEXT,
    target_files_json          TEXT NOT NULL DEFAULT '[]',
    success_metric_json        TEXT,
    cursor_prompt              TEXT,
    plan_hash                  TEXT,
    planned_at                 TEXT,
    planner_provider           TEXT,
    planner_model              TEXT,
    approved_by                TEXT,
    approved_at                TEXT,
    approved_plan_hash         TEXT,
    approved_target_files_json TEXT,
    max_diff_lines             INTEGER,
    fixer_provider             TEXT,
    fixer_model                TEXT,
    fix_branch                 TEXT,
    diff_summary               TEXT,
    test_output                TEXT,
    agent_run_id               TEXT,
    promoted_at                TEXT,
    promoted_tag               TEXT,
    verified_at                TEXT,
    operator_note              TEXT
);
CREATE INDEX idx_ci_backlog_status ON ci_backlog_items (status, severity);

CREATE TABLE ci_backlog_evidence (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id       TEXT NOT NULL REFERENCES ci_backlog_items (id),
    session_date  TEXT NOT NULL,
    evidence_json TEXT NOT NULL,
    recorded_at   TEXT NOT NULL,
    UNIQUE (item_id, session_date)
);

CREATE TABLE ci_backlog_transitions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id     TEXT NOT NULL REFERENCES ci_backlog_items (id),
    from_status TEXT,
    to_status   TEXT NOT NULL,
    at          TEXT NOT NULL,
    actor       TEXT NOT NULL CHECK (actor IN ('agent','operator')),
    actor_name  TEXT NOT NULL,
    note        TEXT
);
CREATE INDEX idx_ci_transitions_item ON ci_backlog_transitions (item_id, id);

-- Append-only: the audit trail may not be rewritten or deleted.
CREATE TRIGGER ci_transitions_no_update BEFORE UPDATE ON ci_backlog_transitions
BEGIN SELECT RAISE(ABORT, 'ci_backlog_transitions is append-only'); END;
CREATE TRIGGER ci_transitions_no_delete BEFORE DELETE ON ci_backlog_transitions
BEGIN SELECT RAISE(ABORT, 'ci_backlog_transitions is append-only'); END;
"""

_MONITOR_V2 = """
-- One incident per (fingerprint, session). A recurrence inside the session reopens it.
CREATE TABLE ci_incidents (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint   TEXT NOT NULL,
    session_date  TEXT NOT NULL,
    severity      TEXT NOT NULL CHECK (severity IN ('P0','P1','P2','P3')),
    category      TEXT NOT NULL,
    workflow      TEXT NOT NULL,
    title         TEXT NOT NULL,
    description   TEXT,
    status        TEXT NOT NULL CHECK (status IN ('OPEN','RESOLVED')),
    first_seen_at TEXT NOT NULL,
    last_seen_at  TEXT NOT NULL,
    resolved_at   TEXT,
    tick_count    INTEGER NOT NULL DEFAULT 1,
    clear_ticks   INTEGER NOT NULL DEFAULT 0,
    flap_count    INTEGER NOT NULL DEFAULT 0,
    evidence_json TEXT NOT NULL DEFAULT '{}',
    backlog_item_id TEXT,
    UNIQUE (fingerprint, session_date)
);
CREATE INDEX idx_ci_incidents_session ON ci_incidents (session_date, status);

-- Compact per-tick metrics so the evaluator and weekly report need no log re-parse.
CREATE TABLE ci_live_snapshots (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           TEXT NOT NULL,
    session_date TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX idx_ci_live_session ON ci_live_snapshots (session_date, ts);

CREATE TABLE ci_job_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    job           TEXT NOT NULL,
    scheduled_for TEXT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL,
    error         TEXT
);
CREATE INDEX idx_ci_job_runs ON ci_job_runs (job, started_at);

CREATE TABLE ci_notifications (
    notif_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    event_type       TEXT NOT NULL,
    severity         TEXT NOT NULL CHECK (severity IN ('P0','P1','P2','P3')),
    fingerprint      TEXT NOT NULL,
    title            TEXT NOT NULL,
    body             TEXT NOT NULL,
    channels_json    TEXT NOT NULL DEFAULT '[]',
    delivered_json   TEXT NOT NULL DEFAULT '{}',
    error            TEXT,
    created_at       TEXT NOT NULL,
    last_sent_at     TEXT,
    repeat_count     INTEGER NOT NULL DEFAULT 0,
    suppressed_count INTEGER NOT NULL DEFAULT 0,
    suppressed_reason TEXT,
    is_test          INTEGER NOT NULL DEFAULT 0,
    acked_at         TEXT,
    acked_by         TEXT
);
CREATE INDEX idx_ci_notif_fp ON ci_notifications (fingerprint, event_type, created_at);
CREATE INDEX idx_ci_notif_open ON ci_notifications (acked_at, severity);
"""

_EVALUATOR_V3 = """
-- One post-session evaluation run per (session, run). Derived data, so reruns replace rows.
CREATE TABLE ci_eval_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date  TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    overall       TEXT,
    counts_json   TEXT NOT NULL DEFAULT '{}',
    prod_tag      TEXT,
    report_path   TEXT,
    error         TEXT
);
CREATE INDEX idx_ci_eval_runs ON ci_eval_runs (session_date, started_at);

CREATE TABLE ci_session_evals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_date  TEXT NOT NULL,
    workflow      TEXT NOT NULL,
    verdict       TEXT NOT NULL CHECK (verdict IN ('PASS','WARN','FAIL','NO_DATA','N/A','ERROR')),
    metrics_json  TEXT NOT NULL DEFAULT '{}',
    notes_json    TEXT NOT NULL DEFAULT '[]',
    findings_json TEXT NOT NULL DEFAULT '[]',
    created_at    TEXT NOT NULL,
    UNIQUE (session_date, workflow)
);
CREATE INDEX idx_ci_session_evals ON ci_session_evals (session_date);
"""

_RUNS_V4 = """
-- Every provider call the planner, fixer or narrator makes. Prompts are hashed, never stored.
CREATE TABLE ci_agent_runs (
    run_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id       TEXT,
    role          TEXT NOT NULL CHECK (role IN ('planner','fixer','narrator')),
    provider      TEXT NOT NULL,
    model         TEXT NOT NULL,
    prompt_hash   TEXT,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL,
    error         TEXT,
    tokens_in     INTEGER,
    tokens_out    INTEGER,
    cost_usd      REAL,
    fallback_from TEXT,
    redactions    INTEGER NOT NULL DEFAULT 0,
    external_json TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX idx_ci_agent_runs_week ON ci_agent_runs (role, provider, started_at);
CREATE INDEX idx_ci_agent_runs_item ON ci_agent_runs (item_id, run_id);
"""

_WEEKLY_OPS_V5 = """
-- Promotions and rollbacks seen in logs/releases.log (change management, DORA).
CREATE TABLE ci_changes (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    tag              TEXT NOT NULL,
    kind             TEXT NOT NULL CHECK (kind IN ('PROMOTED','ROLLBACK')),
    at               TEXT NOT NULL,
    commit_sha       TEXT,
    backlog_ids_json TEXT NOT NULL DEFAULT '[]',
    tests_json       TEXT NOT NULL DEFAULT '{}',
    rolled_back      INTEGER NOT NULL DEFAULT 0,
    UNIQUE (tag, kind, at)
);

-- One postmortem per ISO week. The narrative is always a DRAFT until an operator reviews it.
CREATE TABLE ci_weekly_reports (
    week             TEXT PRIMARY KEY,
    window_start     TEXT NOT NULL,
    window_end       TEXT NOT NULL,
    generated_at     TEXT NOT NULL,
    facts_json       TEXT NOT NULL,
    narrative        TEXT,
    narrative_source TEXT,
    status           TEXT NOT NULL DEFAULT 'DRAFT' CHECK (status IN ('DRAFT','REVIEWED')),
    reviewed_by      TEXT,
    reviewed_at      TEXT,
    report_path      TEXT
);

-- A lesson needs a prevention that names a test id, a gate, or a runbook step.
CREATE TABLE ci_lessons (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id        TEXT NOT NULL UNIQUE,
    week           TEXT,
    fingerprint    TEXT,
    root_cause     TEXT NOT NULL,
    prevention     TEXT,
    prevention_ref TEXT,
    status         TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN','DRAFT','ACTIVE','STALE')),
    created_at     TEXT NOT NULL,
    checked_at     TEXT,
    check_detail   TEXT
);

CREATE TABLE ci_ops_reports (
    period         TEXT PRIMARY KEY,
    generated_at   TEXT NOT NULL,
    scorecard_json TEXT NOT NULL,
    report_path    TEXT
);

-- Canary: a detector that no longer fires on its known-fault fixture is BROKEN.
CREATE TABLE ci_detector_status (
    detector   TEXT PRIMARY KEY,
    status     TEXT NOT NULL CHECK (status IN ('OK','BROKEN')),
    checked_at TEXT NOT NULL,
    detail     TEXT
);

ALTER TABLE ci_session_evals ADD COLUMN source TEXT NOT NULL DEFAULT 'live';
"""

# Index i is applied when user_version == i; user_version becomes i + 1.
MIGRATIONS: tuple[str, ...] = (_BACKLOG_V1, _MONITOR_V2, _EVALUATOR_V3, _RUNS_V4, _WEEKLY_OPS_V5)


def now_ist_iso() -> str:
    return datetime.now(IST).isoformat(timespec="seconds")


def _open(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=BUSY_TIMEOUT_MS / 1000.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > len(MIGRATIONS):
        raise RuntimeError(
            f"ci_agent.db schema v{version} is newer than this code (v{len(MIGRATIONS)}); "
            "refusing to run against it"
        )
    for idx in range(version, len(MIGRATIONS)):
        conn.execute("BEGIN IMMEDIATE")
        try:
            # executescript would COMMIT first; run statements one by one in our tx.
            for stmt in _split_sql(MIGRATIONS[idx]):
                conn.execute(stmt)
            conn.execute(f"PRAGMA user_version={idx + 1}")
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


def _split_sql(script: str) -> list[str]:
    """Split a migration into statements, keeping CREATE TRIGGER bodies whole."""
    out: list[str] = []
    buf: list[str] = []
    in_trigger = False
    for line in script.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buf.append(line)
        upper = stripped.upper()
        if upper.startswith("CREATE TRIGGER"):
            in_trigger = True
        if in_trigger:
            if upper.rstrip(";").endswith("END"):
                out.append("\n".join(buf))
                buf, in_trigger = [], False
        elif stripped.endswith(";"):
            out.append("\n".join(buf))
            buf = []
    if buf:
        out.append("\n".join(buf))
    return out


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    """Read connection. Schema is created or migrated on first use."""
    conn = _open(config.ci_db_path())
    try:
        _migrate(conn)
        yield conn
    finally:
        conn.close()


@contextmanager
def write_tx() -> Iterator[sqlite3.Connection]:
    """One immediate write transaction: commit on success, roll back on any error."""
    conn = _open(config.ci_db_path())
    try:
        _migrate(conn)
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        else:
            conn.execute("COMMIT")
    finally:
        conn.close()
