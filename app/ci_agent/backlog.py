"""Backlog register: deduplicated findings, plans, and the two human gates.

Rules enforced here, not in the UI:

* A finding is keyed by a deterministic fingerprint. A recurrence adds dated
  evidence and bumps ``occurrence_count``; it never creates a second ticket.
  Re-running the same session date is idempotent.
* A fingerprint that recurs on a session after promotion reopens the item as
  ``REGRESSION``.
* Only an operator can move an item to ``APPROVED`` (gate 1) or ``PROMOTED``
  (gate 2). The approval is bound to the ``plan_hash`` of the exact plan. Any
  change to the plan or its target files voids the approval.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence

from app.admin.db import safe_json_dumps
from app.ci_agent import config
from app.ci_agent import store

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class BacklogError(ValueError):
    """An illegal backlog operation. Always loud; never swallowed."""


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------


def make_fingerprint(workflow: str, category: str, key: str) -> str:
    """Stable id for a gap. ``key`` names the defect, not the day it was seen."""
    norm = "|".join(part.strip().lower() for part in (workflow, category, key))
    return hashlib.sha1(norm.encode("utf-8")).hexdigest()[:16]


@dataclass
class Finding:
    fingerprint: str
    workflow: str
    severity: str
    category: str
    title: str
    evidence: dict = field(default_factory=dict)
    implicated_files: list = field(default_factory=list)
    suggested_checks: list = field(default_factory=list)

    @classmethod
    def create(
        cls,
        *,
        workflow: str,
        category: str,
        key: str,
        severity: str,
        title: str,
        evidence: Optional[dict] = None,
        implicated_files: Optional[Sequence[str]] = None,
        suggested_checks: Optional[Sequence[str]] = None,
    ) -> "Finding":
        return cls(
            fingerprint=make_fingerprint(workflow, category, key),
            workflow=workflow,
            severity=severity,
            category=category,
            title=title,
            evidence=dict(evidence or {}),
            implicated_files=list(implicated_files or []),
            suggested_checks=list(suggested_checks or []),
        )

    def validate(self) -> None:
        if self.severity not in config.SEVERITIES:
            raise BacklogError(f"severity {self.severity!r} not in {config.SEVERITIES}")
        for name in ("fingerprint", "workflow", "category", "title"):
            if not str(getattr(self, name) or "").strip():
                raise BacklogError(f"finding {name} is required")


@dataclass
class UpsertResult:
    item_id: str
    fingerprint: str
    created: bool
    regression: bool
    occurrence_count: int
    duplicate_session: bool  # same session date seen again; count not bumped


def _check_date(session_date: str) -> None:
    if not _DATE_RE.match(session_date or ""):
        raise BacklogError(f"session_date must be YYYY-MM-DD, got {session_date!r}")


def _next_item_id(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM ci_backlog_items").fetchone()
    return f"CI-{int(row[0]):04d}"


def _record_transition(
    conn: sqlite3.Connection,
    item_id: str,
    from_status: Optional[str],
    to_status: str,
    actor: str,
    actor_name: str,
    note: Optional[str],
    at: str,
) -> None:
    conn.execute(
        "INSERT INTO ci_backlog_transitions "
        "(item_id, from_status, to_status, at, actor, actor_name, note) VALUES (?,?,?,?,?,?,?)",
        (item_id, from_status, to_status, at, actor, actor_name, note),
    )


def _get_row(conn: sqlite3.Connection, item_id: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM ci_backlog_items WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise BacklogError(f"backlog item {item_id!r} not found")
    return row


def _move(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    to_status: str,
    actor: str,
    actor_name: str,
    note: Optional[str],
    at: str,
    extra: Optional[dict] = None,
) -> None:
    """Apply one legal transition and write the audit row. Raises on an illegal one."""
    if actor not in (config.AGENT, config.OPERATOR):
        raise BacklogError(f"actor must be 'agent' or 'operator', got {actor!r}")
    allowed = config.TRANSITIONS.get((row["status"], to_status))
    if allowed is None:
        raise BacklogError(f"{row['id']}: {row['status']} -> {to_status} is not a legal transition")
    if actor not in allowed:
        raise BacklogError(
            f"{row['id']}: {row['status']} -> {to_status} requires {sorted(allowed)}, not {actor!r}"
        )
    sets = {"status": to_status, "updated_at": at}
    sets.update(extra or {})
    cols = ", ".join(f"{k} = ?" for k in sets)
    conn.execute(f"UPDATE ci_backlog_items SET {cols} WHERE id = ?", (*sets.values(), row["id"]))
    _record_transition(conn, row["id"], row["status"], to_status, actor, actor_name, note, at)


def upsert_findings(
    findings: Iterable[Finding],
    session_date: str,
    *,
    now: Optional[str] = None,
) -> list:
    """Log findings for one session date. Deduplicates by fingerprint.

    Returns one :class:`UpsertResult` per finding. Idempotent per
    ``(fingerprint, session_date)``: a rerun refreshes the evidence only.
    """
    _check_date(session_date)
    now = now or store.now_ist_iso()
    results: list = []
    batch = list(findings)
    for f in batch:
        f.validate()

    with store.write_tx() as conn:
        for f in batch:
            evidence_json = safe_json_dumps(f.evidence, max_chars=8000)
            row = conn.execute(
                "SELECT * FROM ci_backlog_items WHERE fingerprint = ?", (f.fingerprint,)
            ).fetchone()

            if row is None:
                item_id = _next_item_id(conn)
                conn.execute(
                    "INSERT INTO ci_backlog_items "
                    "(id, fingerprint, workflow, severity, category, title, status, occurrence_count, "
                    " first_seen, last_seen, created_at, updated_at, implicated_files_json, "
                    " suggested_checks_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        item_id, f.fingerprint, f.workflow, f.severity, f.category, f.title,
                        config.PROPOSED, 1, session_date, session_date, now, now,
                        json.dumps(list(f.implicated_files)), json.dumps(list(f.suggested_checks)),
                    ),
                )
                conn.execute(
                    "INSERT INTO ci_backlog_evidence (item_id, session_date, evidence_json, recorded_at) "
                    "VALUES (?,?,?,?)",
                    (item_id, session_date, evidence_json, now),
                )
                _record_transition(conn, item_id, None, config.PROPOSED, config.AGENT, "evaluator",
                                   "logged", now)
                results.append(UpsertResult(item_id, f.fingerprint, True, False, 1, False))
                continue

            item_id = row["id"]
            seen = conn.execute(
                "SELECT 1 FROM ci_backlog_evidence WHERE item_id = ? AND session_date = ?",
                (item_id, session_date),
            ).fetchone()

            if seen:
                # Rerun of the same session: refresh evidence, leave counts and status alone.
                conn.execute(
                    "UPDATE ci_backlog_evidence SET evidence_json = ?, recorded_at = ? "
                    "WHERE item_id = ? AND session_date = ?",
                    (evidence_json, now, item_id, session_date),
                )
                results.append(UpsertResult(item_id, f.fingerprint, False, False,
                                            row["occurrence_count"], True))
                continue

            conn.execute(
                "INSERT INTO ci_backlog_evidence (item_id, session_date, evidence_json, recorded_at) "
                "VALUES (?,?,?,?)",
                (item_id, session_date, evidence_json, now),
            )
            updates = {
                "occurrence_count": row["occurrence_count"] + 1,
                "first_seen": min(row["first_seen"], session_date),
                "last_seen": max(row["last_seen"], session_date),
                "updated_at": now,
            }
            # Severity only escalates. A quieter day does not downgrade a P0.
            if config.severity_rank(f.severity) < config.severity_rank(row["severity"]):
                updates["severity"] = f.severity
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE ci_backlog_items SET {cols} WHERE id = ?", (*updates.values(), item_id))

            regression = False
            if row["status"] in (config.PROMOTED, config.VERIFIED):
                # A session that actually ran the promoted code proves whether the fix held.
                # Comparing calendar dates with ">" ignored 30 Nov: promoted at 08:27, the
                # session still showed the fingerprint, and the item was then marked verified.
                from app.ci_agent import release_watch
                if release_watch.session_ran_promoted_code(session_date, row["promoted_at"] or ""):
                    fresh = conn.execute("SELECT * FROM ci_backlog_items WHERE id = ?", (item_id,)).fetchone()
                    _move(conn, fresh, config.REGRESSION, config.AGENT, "evaluator",
                          f"recurred on {session_date} after promotion at {row['promoted_at']}", now)
                    regression = True
            results.append(UpsertResult(item_id, f.fingerprint, False, regression,
                                        row["occurrence_count"] + 1, False))
    return results


# ---------------------------------------------------------------------------
# Plans and the approval gate
# ---------------------------------------------------------------------------


def compute_plan_hash(
    *,
    fix_plan: str,
    test_plan: str,
    target_files: Sequence[str],
    success_metric: Optional[dict],
    max_diff_lines: int,
) -> str:
    """Hash of everything the operator approves. Order of target files does not matter."""
    canon = {
        "fix_plan": (fix_plan or "").strip(),
        "test_plan": (test_plan or "").strip(),
        "target_files": sorted(set(target_files)),
        "success_metric": success_metric or None,
        "max_diff_lines": int(max_diff_lines),
    }
    blob = json.dumps(canon, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _validate_success_metric(metric: Optional[dict]) -> dict:
    """A plan with no measurable success metric is not a plan (Core Principle 6)."""
    if not isinstance(metric, dict):
        raise BacklogError("success_metric is required")
    for key in ("metric", "baseline", "direction", "min_sample"):
        if metric.get(key) in (None, ""):
            raise BacklogError(f"success_metric.{key} is required")
    if metric["direction"] not in ("up", "down"):
        raise BacklogError("success_metric.direction must be 'up' or 'down'")
    if int(metric["min_sample"]) < 1:
        raise BacklogError("success_metric.min_sample must be >= 1")
    return metric


def set_plan(
    item_id: str,
    *,
    root_cause: str,
    fix_plan: str,
    test_plan: str,
    target_files: Sequence[str],
    success_metric: dict,
    cursor_prompt: str = "",
    max_diff_lines: int = config.DEFAULT_MAX_DIFF_LINES,
    planner_provider: Optional[str] = None,
    planner_model: Optional[str] = None,
    actor: str = config.AGENT,
    actor_name: str = "planner",
    now: Optional[str] = None,
) -> str:
    """Store a read-only plan and return its ``plan_hash``.

    A new or changed plan on an ``APPROVED`` item voids the approval and returns
    the item to ``PLANNED``. Writing a plan never reaches ``APPROVED``.
    """
    metric = _validate_success_metric(success_metric)
    if not fix_plan.strip() or not test_plan.strip():
        raise BacklogError("fix_plan and test_plan are required")
    files = sorted(set(target_files))
    if not files:
        raise BacklogError("target_files must name at least one file")
    now = now or store.now_ist_iso()
    new_hash = compute_plan_hash(
        fix_plan=fix_plan, test_plan=test_plan, target_files=files,
        success_metric=metric, max_diff_lines=max_diff_lines,
    )

    with store.write_tx() as conn:
        row = _get_row(conn, item_id)
        if row["status"] not in config.PLANNABLE:
            raise BacklogError(f"{item_id}: cannot write a plan while {row['status']}")
        fields = {
            "root_cause": root_cause,
            "fix_plan": fix_plan,
            "test_plan": test_plan,
            "target_files_json": json.dumps(files),
            "success_metric_json": json.dumps(metric, sort_keys=True),
            "cursor_prompt": cursor_prompt,
            "plan_hash": new_hash,
            "planned_at": now,
            "planner_provider": planner_provider,
            "planner_model": planner_model,
            "max_diff_lines": int(max_diff_lines),
            "updated_at": now,
        }
        status = row["status"]
        clear_approval = {
            "approved_by": None, "approved_at": None, "approved_plan_hash": None,
            "approved_target_files_json": None, "fixer_provider": None, "fixer_model": None,
        }
        if status == config.APPROVED:
            if row["approved_plan_hash"] == new_hash:
                return new_hash  # identical plan; the approval stands
            # Plan changed under an approval: void it.
            fields.update(clear_approval)
            fields_cols = ", ".join(f"{k} = ?" for k in fields)
            conn.execute(f"UPDATE ci_backlog_items SET {fields_cols} WHERE id = ?", (*fields.values(), item_id))
            _move(conn, _get_row(conn, item_id), config.PLANNED, actor, actor_name,
                  "plan changed; approval voided", now)
            return new_hash

        if status in (config.FIX_FAILED, config.NOT_EFFECTIVE, config.REGRESSION):
            fields.update(clear_approval)  # a re-plan needs a fresh approval
        fields_cols = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE ci_backlog_items SET {fields_cols} WHERE id = ?", (*fields.values(), item_id))
        if status != config.PLANNED:
            _move(conn, _get_row(conn, item_id), config.PLANNED, actor, actor_name, "plan drafted", now)
    return new_hash


def approve(
    item_id: str,
    plan_hash: str,
    *,
    operator: str,
    fixer_provider: str,
    fixer_model: str,
    note: Optional[str] = None,
    now: Optional[str] = None,
) -> None:
    """Gate 1: an operator approves this exact plan. Never callable by an automated role."""
    name = (operator or "").strip()
    if name.lower() in config.RESERVED_ACTOR_NAMES:
        raise BacklogError(f"approval must come from a named operator, not {operator!r}")
    if not (fixer_provider or "").strip() or not (fixer_model or "").strip():
        raise BacklogError("approval binds the fixer provider and model; both are required")
    now = now or store.now_ist_iso()

    with store.write_tx() as conn:
        row = _get_row(conn, item_id)
        if row["status"] != config.PLANNED:
            raise BacklogError(f"{item_id}: only a PLANNED item can be approved (is {row['status']})")
        if not row["plan_hash"] or row["plan_hash"] != plan_hash:
            raise BacklogError(f"{item_id}: plan_hash does not match the stored plan; re-read the plan")
        _move(
            conn, row, config.APPROVED, config.OPERATOR, name, note, now,
            extra={
                "approved_by": name,
                "approved_at": now,
                "approved_plan_hash": plan_hash,
                "approved_target_files_json": row["target_files_json"],
                "fixer_provider": fixer_provider.strip(),
                "fixer_model": fixer_model.strip(),
            },
        )


def withdraw_approval(item_id: str, *, operator: str, note: Optional[str] = None,
                      now: Optional[str] = None) -> None:
    name = (operator or "").strip()
    if name.lower() in config.RESERVED_ACTOR_NAMES:
        raise BacklogError(f"withdrawal must come from a named operator, not {operator!r}")
    now = now or store.now_ist_iso()
    with store.write_tx() as conn:
        row = _get_row(conn, item_id)
        _move(conn, row, config.PLANNED, config.OPERATOR, name, note or "approval withdrawn", now,
              extra={"approved_by": None, "approved_at": None, "approved_plan_hash": None,
                     "approved_target_files_json": None, "fixer_provider": None, "fixer_model": None})


def assert_ready_to_apply(item_id: str, plan_hash: str) -> sqlite3.Row:
    """The fixer calls this at the start of a run and again before the first write.

    Raises unless the item is ``APPROVED``, the caller's hash matches the stored
    plan, and that hash is the one the operator approved.
    """
    with store.connection() as conn:
        row = _get_row(conn, item_id)
    if row["status"] != config.APPROVED:
        raise BacklogError(f"{item_id}: status is {row['status']}, not APPROVED; refusing to write")
    if not plan_hash or plan_hash != row["plan_hash"] or plan_hash != row["approved_plan_hash"]:
        raise BacklogError(f"{item_id}: plan_hash does not match the approved plan; refusing to write")
    if not row["approved_by"]:
        raise BacklogError(f"{item_id}: no recorded operator approval; refusing to write")
    return row


def transition(
    item_id: str,
    to_status: str,
    *,
    actor: str,
    actor_name: str,
    note: Optional[str] = None,
    extra: Optional[dict] = None,
    now: Optional[str] = None,
) -> None:
    """Generic guarded move (fixer progress, defer, reject, reopen).

    ``APPROVED`` cannot be reached here: it needs :func:`approve`, which checks the
    plan hash. ``PROMOTED`` goes through :func:`mark_promoted` so the date is set.
    """
    if to_status in (config.APPROVED, config.PROMOTED):
        raise BacklogError(f"use approve() / mark_promoted() to reach {to_status}")
    allowed_cols = {"fix_branch", "diff_summary", "test_output", "agent_run_id",
                    "operator_note", "verified_at"}
    bad = set(extra or {}) - allowed_cols
    if bad:
        raise BacklogError(f"transition may not set columns {sorted(bad)}")
    if actor == config.OPERATOR and (actor_name or "").strip().lower() in (*config.RESERVED_ACTOR_NAMES, ""):
        raise BacklogError(f"an operator move must come from a named operator, not {actor_name!r}")
    now = now or store.now_ist_iso()
    with store.write_tx() as conn:
        _move(conn, _get_row(conn, item_id), to_status, actor, actor_name, note, now, extra)


def mark_promoted(item_id: str, tag: str, *, operator: str, promoted_at: Optional[str] = None,
                  note: Optional[str] = None) -> None:
    """Gate 2 record: the operator ran ``promote.sh`` and the fix is live under ``tag``."""
    name = (operator or "").strip()
    if name.lower() in config.RESERVED_ACTOR_NAMES:
        raise BacklogError(f"promotion must be recorded by a named operator, not {operator!r}")
    if not (tag or "").strip():
        raise BacklogError("promoted tag is required")
    at = promoted_at or store.now_ist_iso()
    with store.write_tx() as conn:
        _move(conn, _get_row(conn, item_id), config.PROMOTED, config.OPERATOR, name, note, at,
              extra={"promoted_at": at, "promoted_tag": tag.strip()})


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


def get_item(item_id: str) -> dict:
    with store.connection() as conn:
        return dict(_get_row(conn, item_id))


def list_items(status: Optional[str] = None, severity: Optional[str] = None) -> list:
    clauses, params = [], []
    if status:
        clauses.append("status = ?")
        params.append(status)
    if severity:
        clauses.append("severity = ?")
        params.append(severity)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with store.connection() as conn:
        rows = conn.execute(
            f"SELECT * FROM ci_backlog_items {where} "
            "ORDER BY severity ASC, last_seen DESC, seq ASC", params,
        ).fetchall()
    return [dict(r) for r in rows]


def list_evidence(item_id: str) -> list:
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT session_date, evidence_json, recorded_at FROM ci_backlog_evidence "
            "WHERE item_id = ? ORDER BY session_date", (item_id,),
        ).fetchall()
    return [{"session_date": r["session_date"], "evidence": json.loads(r["evidence_json"]),
             "recorded_at": r["recorded_at"]} for r in rows]


def list_transitions(item_id: str) -> list:
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM ci_backlog_transitions WHERE item_id = ? ORDER BY id", (item_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def counts_by_status() -> dict:
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT status, severity, COUNT(*) AS n FROM ci_backlog_items GROUP BY status, severity"
        ).fetchall()
    out: dict = {}
    for r in rows:
        out.setdefault(r["status"], {})[r["severity"]] = r["n"]
    return out


# ---------------------------------------------------------------------------
# Markdown export
# ---------------------------------------------------------------------------

_OPEN_ORDER = (
    config.REGRESSION, config.READY_FOR_PROMOTE, config.APPLYING, config.APPROVED,
    config.PLANNED, config.PROPOSED, config.FIX_FAILED, config.NOT_EFFECTIVE,
    config.DEFERRED, config.PROMOTED, config.VERIFIED, config.REJECTED,
)


def render_backlog_markdown(path: Optional[Path] = None) -> str:
    """Render the register deterministically. Same DB state gives the same bytes."""
    items = list_items()
    rank = {s: i for i, s in enumerate(_OPEN_ORDER)}
    items.sort(key=lambda r: (rank.get(r["status"], 99), config.severity_rank(r["severity"]), r["id"]))

    lines = [
        "# Improvement backlog",
        "",
        "Generated from `~/.cubera/ci_agent.db`. Do not edit by hand.",
        "Two human gates apply to every item: approval to implement, then a manual `scripts/promote.sh`.",
        "",
    ]
    counts: dict = {}
    for it in items:
        counts[it["status"]] = counts.get(it["status"], 0) + 1
    if counts:
        lines.append("Status counts: " + ", ".join(
            f"{s} {counts[s]}" for s in _OPEN_ORDER if s in counts))
    else:
        lines.append("No items logged.")
    lines.append("")

    current = None
    for it in items:
        if it["status"] != current:
            current = it["status"]
            lines += [f"## {current}", ""]
        lines.append(f"### {it['id']} [{it['severity']}] {it['title']}")
        lines.append("")
        lines.append(f"- Workflow: {it['workflow']}; category: {it['category']}")
        lines.append(f"- Seen {it['occurrence_count']} time(s), first {it['first_seen']}, last {it['last_seen']}")
        lines.append(f"- Fingerprint: `{it['fingerprint']}`")
        if it["root_cause"]:
            lines.append(f"- Root cause: {it['root_cause']}")
        if it["fix_plan"]:
            lines.append(f"- Fix plan: {it['fix_plan']}")
        if it["test_plan"]:
            lines.append(f"- Test plan: {it['test_plan']}")
        targets = json.loads(it["target_files_json"] or "[]")
        if targets:
            lines.append("- Target files: " + ", ".join(f"`{t}`" for t in targets))
        if it["success_metric_json"]:
            m = json.loads(it["success_metric_json"])
            lines.append(
                f"- Success metric: {m['metric']} (baseline {m['baseline']}, expect {m['direction']}, "
                f"min sample {m['min_sample']})"
            )
        if it["plan_hash"]:
            lines.append(f"- Plan hash: `{it['plan_hash'][:12]}`")
        if it["approved_by"]:
            lines.append(
                f"- Approved by {it['approved_by']} at {it['approved_at']} "
                f"(fixer {it['fixer_provider']}/{it['fixer_model']})"
            )
        if it["promoted_tag"]:
            lines.append(f"- Promoted as {it['promoted_tag']} at {it['promoted_at']}")
        lines.append("")

    text = "\n".join(lines).rstrip() + "\n"
    target = Path(path) if path is not None else config.BACKLOG_MARKDOWN
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return text
