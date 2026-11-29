"""Shared plumbing for the post-session workflow auditors.

Every auditor is a pure function ``audit(ctx) -> AuditResult``. It reads the prod
journals through :meth:`AuditContext.ro` (SQLite ``mode=ro`` plus ``query_only``)
and plain files. It never writes under the prod tree.

Verdict rule (one place, so every workflow reads the same):
    any P0/P1 finding -> FAIL, any P2/P3 finding -> WARN, otherwise PASS.
A workflow whose source is missing on a live session day is NO_DATA and carries a
finding, so silence cannot pass as health.
"""
from __future__ import annotations

import csv
import json
import math
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable, Optional

from app.ci_agent.backlog import Finding

PASS, WARN, FAIL, NO_DATA, NOT_APPLICABLE, ERROR = "PASS", "WARN", "FAIL", "NO_DATA", "N/A", "ERROR"

# Session grid, minutes since midnight IST. Regular day: 09:15-15:30 cash/F&O.
OPEN_MIN = 9 * 60 + 15
CLOSE_MIN = 15 * 60 + 30
# SLO readiness window (docs/sli-slo.md): 09:20-15:20.
SLO_START_MIN = 9 * 60 + 20
SLO_END_MIN = 15 * 60 + 20


class SourceMissing(Exception):
    """A required journal file or table is absent."""


@dataclass
class AuditContext:
    session_date: str  # YYYY-MM-DD
    prod_root: Path
    is_session_day: bool = True
    session_over: bool = True      # False when the evaluator runs mid-session (dry runs)

    @property
    def day(self) -> date:
        return date.fromisoformat(self.session_date)

    @property
    def next_day(self) -> str:
        return (self.day + timedelta(days=1)).isoformat()

    @property
    def journal(self) -> Path:
        return Path(self.prod_root) / "data" / "journal"

    def path(self, rel: str) -> Path:
        return Path(self.prod_root) / rel

    def ro(self, rel: str) -> sqlite3.Connection:
        """Read-only connection to a prod SQLite file, or raise SourceMissing."""
        p = self.path(rel)
        if not p.is_file():
            raise SourceMissing(f"{rel} not found")
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return conn


@dataclass
class AuditResult:
    workflow: str
    title: str
    verdict: str = PASS
    metrics: dict = field(default_factory=dict)
    notes: list = field(default_factory=list)
    findings: list = field(default_factory=list)

    def add(self, *, category: str, key: str, severity: str, title: str,
            evidence: Optional[dict] = None, files: Iterable[str] = (),
            checks: Iterable[str] = ()) -> Finding:
        f = Finding.create(
            workflow=self.workflow, category=category, key=key, severity=severity, title=title,
            evidence=evidence, implicated_files=list(files), suggested_checks=list(checks),
        )
        self.findings.append(f)
        return f

    def finalize(self) -> "AuditResult":
        if self.verdict in (NO_DATA, NOT_APPLICABLE, ERROR):
            return self
        sev = {f.severity for f in self.findings}
        if sev & {"P0", "P1"}:
            self.verdict = FAIL
        elif sev:
            self.verdict = WARN
        else:
            self.verdict = PASS
        return self

    def to_dict(self) -> dict:
        return {
            "workflow": self.workflow, "title": self.title, "verdict": self.verdict,
            "metrics": self.metrics, "notes": list(self.notes),
            "findings": [
                {"fingerprint": f.fingerprint, "severity": f.severity, "category": f.category,
                 "title": f.title, "evidence": f.evidence}
                for f in self.findings
            ],
        }


def no_data(result: AuditResult, why: str, *, severity: str = "P2", files: Iterable[str] = ()) -> AuditResult:
    """Mark a workflow as unauditable. On a session day this is itself a finding."""
    result.verdict = NO_DATA
    result.notes.append(why)
    if severity:
        result.add(category="evidence", key="source-missing", severity=severity,
                   title=f"{result.title}: evidence missing, cannot audit ({why})",
                   evidence={"reason": why}, files=files)
    return result


def percentile(values: list, pct: float) -> Optional[float]:
    """Nearest-rank percentile; hand-checkable (p50 of [1,2,3,4] is 2)."""
    xs = sorted(float(v) for v in values if v is not None and not (isinstance(v, float) and math.isnan(v)))
    if not xs:
        return None
    rank = max(1, math.ceil(pct / 100.0 * len(xs)))
    return xs[min(rank, len(xs)) - 1]


def hhmm_to_min(text: str) -> Optional[int]:
    """'09:15' or '09:15:30' or an ISO timestamp -> minutes since midnight (as written)."""
    s = str(text or "")
    if "T" in s:
        s = s.split("T", 1)[1]
    elif " " in s:
        s = s.split(" ", 1)[1]
    try:
        h, m = s[:5].split(":")
        return int(h) * 60 + int(m)
    except (ValueError, IndexError):
        return None


def fmt_min(minute: Optional[int]) -> str:
    return "-" if minute is None else f"{minute // 60:02d}:{minute % 60:02d}"


def safe_json(text: Any) -> dict:
    try:
        out = json.loads(text) if isinstance(text, (str, bytes)) else (text or {})
    except (TypeError, ValueError):
        return {}
    return out if isinstance(out, dict) else {}


def read_csv_rows(path: Path) -> list:
    if not path.is_file():
        raise SourceMissing(f"{path.name} not found")
    with path.open(newline="") as fh:
        return list(csv.DictReader(fh))


def max_gap_min(minutes: list) -> int:
    xs = sorted(set(m for m in minutes if m is not None))
    return max((b - a for a, b in zip(xs, xs[1:])), default=0)


def as_dt(text: str) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(text))
    except ValueError:
        return None
