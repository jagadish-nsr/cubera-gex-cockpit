"""Lessons learned from closed P0/P1 root causes.

A lesson is only worth keeping if it names how the fault is now prevented: a test file (optionally
``::test_name``), a gate (a name in ``REQUIRED_RELIABILITY_TESTS``) or a runbook step. Status:

* ``OPEN``   no prevention named yet, so it is not carried forward.
* ``DRAFT``  a prevention is named; waits for the weekly report to be REVIEWED by an operator.
* ``ACTIVE`` reviewed and its prevention still exists. Active lessons feed the planner prompt.
* ``STALE``  the named test, gate or runbook no longer exists. Re-checked every week.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from app.ci_agent import backlog, config, store

TEST_REF_RE = re.compile(r"\b(tests/[\w./-]*test_[\w.-]+\.py)(?:::(\w+))?")
RUNBOOK_RE = re.compile(r"\b(docs/runbooks/[\w.-]+\.md)\b")
CLOSED = (config.PROMOTED, config.VERIFIED)


def find_prevention_ref(*texts: str) -> Optional[str]:
    """First test file or runbook named in the given texts, else None."""
    for text in texts:
        for rx in (TEST_REF_RE, RUNBOOK_RE):
            m = rx.search(text or "")
            if m:
                return m.group(0)
    return None


def create_for_closed(week: Optional[str] = None, *, now: Optional[str] = None) -> list:
    """One lesson per closed P0/P1 item that has a root cause. Idempotent per item."""
    made = []
    stamp = now or store.now_ist_iso()
    for item in backlog.list_items():
        if item["status"] not in CLOSED or item["severity"] not in ("P0", "P1") or not item["root_cause"]:
            continue
        ref = find_prevention_ref(item["test_plan"], item["diff_summary"], item["fix_plan"])
        with store.write_tx() as conn:
            if conn.execute("SELECT 1 FROM ci_lessons WHERE item_id = ?", (item["id"],)).fetchone():
                continue
            conn.execute(
                "INSERT INTO ci_lessons (item_id, week, fingerprint, root_cause, prevention, prevention_ref, status, "
                "created_at) VALUES (?,?,?,?,?,?,?,?)",
                (item["id"], week, item["fingerprint"], item["root_cause"], item["test_plan"], ref,
                 "DRAFT" if ref else "OPEN", stamp))
        made.append(item["id"])
    return made


def set_prevention(item_id: str, prevention: str, ref: str, *, operator: str) -> None:
    """The operator names the prevention for an OPEN lesson. The ref must be a test, a gate or a runbook."""
    if not (operator or "").strip():
        raise ValueError("an operator name is required")
    if not (TEST_REF_RE.search(ref or "") or RUNBOOK_RE.search(ref or "") or _is_gate(ref)):
        raise ValueError("prevention ref must name a tests/test_*.py file, a docs/runbooks/*.md step or a gate")
    with store.write_tx() as conn:
        cur = conn.execute("UPDATE ci_lessons SET prevention = ?, prevention_ref = ?, status = 'DRAFT' "
                           "WHERE item_id = ? AND status IN ('OPEN','DRAFT','STALE')", (prevention, ref, item_id))
        if cur.rowcount == 0:
            raise ValueError(f"no editable lesson for {item_id}")


def _gates(root: Path) -> set:
    """Names in promote.sh REQUIRED_RELIABILITY_TESTS."""
    try:
        text = (root / "scripts" / "promote.sh").read_text(encoding="utf-8")
    except OSError:
        return set()
    m = re.search(r"REQUIRED_RELIABILITY_TESTS=\(([^)]*)\)", text, re.S)
    return set(m.group(1).split()) if m else set()


def _is_gate(ref: str, root: Optional[Path] = None) -> bool:
    return (ref or "").strip() in _gates(Path(root or config.DEV_DIR))


def check_one(ref: Optional[str], root: Path) -> tuple:
    """(still_valid, detail). Never invents: a missing file or test name is stale."""
    if not ref:
        return False, "no prevention named"
    m = TEST_REF_RE.search(ref)
    if m:
        path = root / m.group(1)
        if not path.is_file():
            return False, f"{m.group(1)} no longer exists"
        if m.group(2) and not re.search(rf"def {re.escape(m.group(2))}\b", path.read_text(encoding="utf-8")):
            return False, f"{m.group(2)} is not defined in {m.group(1)}"
        gate = " and is in REQUIRED_RELIABILITY_TESTS" if m.group(1) in _gates(root) else ""
        return True, f"{m.group(0)} exists{gate}"
    m = RUNBOOK_RE.search(ref)
    if m:
        ok = (root / m.group(1)).is_file()
        return ok, f"{m.group(1)} {'exists' if ok else 'no longer exists'}"
    if ref.strip() in _gates(root):
        return True, f"gate {ref.strip()} is still in REQUIRED_RELIABILITY_TESTS"
    return False, f"{ref!r} is not a test, runbook or current gate"


def recheck(root: Optional[Path] = None, *, now: Optional[str] = None) -> list:
    """Re-verify every DRAFT/ACTIVE lesson. A failed one becomes STALE. Returns the stale item ids."""
    root = Path(root or config.DEV_DIR)
    stamp = now or store.now_ist_iso()
    stale = []
    with store.write_tx() as conn:
        for row in conn.execute("SELECT * FROM ci_lessons WHERE status IN ('DRAFT','ACTIVE')").fetchall():
            ok, detail = check_one(row["prevention_ref"], root)
            status = row["status"] if ok else "STALE"
            conn.execute("UPDATE ci_lessons SET status = ?, checked_at = ?, check_detail = ? WHERE id = ?",
                         (status, stamp, detail, row["id"]))
            if not ok:
                stale.append(row["item_id"])
    return stale


def activate_reviewed(week: str, *, root: Optional[Path] = None) -> list:
    """Called when the weekly report is REVIEWED: valid DRAFT lessons become ACTIVE."""
    root = Path(root or config.DEV_DIR)
    out = []
    with store.write_tx() as conn:
        for row in conn.execute("SELECT * FROM ci_lessons WHERE status = 'DRAFT'").fetchall():
            ok, detail = check_one(row["prevention_ref"], root)
            if ok:
                conn.execute("UPDATE ci_lessons SET status = 'ACTIVE', checked_at = ?, check_detail = ? WHERE id = ?",
                             (store.now_ist_iso(), detail, row["id"]))
                out.append(row["item_id"])
    return out


def list_lessons(status: Optional[str] = None) -> list:
    with store.connection() as conn:
        rows = conn.execute("SELECT * FROM ci_lessons " + ("WHERE status = ? " if status else "") + "ORDER BY id",
                            (status,) if status else ()).fetchall()
    return [dict(r) for r in rows]


def for_planner(item: dict, limit: int = 3) -> list:
    """ACTIVE lessons from the same workflow, as short strings for the planner prompt."""
    out = []
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT l.item_id, l.root_cause, l.prevention_ref FROM ci_lessons l "
            "JOIN ci_backlog_items i ON i.id = l.item_id "
            "WHERE l.status = 'ACTIVE' AND (i.workflow = ? OR i.fingerprint = ?) ORDER BY l.id DESC LIMIT ?",
            (item["workflow"], item["fingerprint"], limit)).fetchall()
    for r in rows:
        out.append(f"{r['item_id']}: {r['root_cause'][:240]} (prevented by {r['prevention_ref']})")
    return out

