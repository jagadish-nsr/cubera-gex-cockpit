"""Paths, enums, and transition rules for the continuous-improvement agent.

Everything an operator may need to change is named here. No secrets live in this
module or in any config file; provider keys are read from the environment by
name in later phases.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# The dev and prod worktrees sit side by side (docs/RELEASE_AND_CD_PIPELINE.md).
# The fixer may only ever write in DEV_DIR (via an isolated ci-fix worktree) and
# must refuse PROD_DIR. Both are overridable for tests.
DEV_DIR = Path(os.environ.get("CUBERA_DEV_DIR") or ROOT.parent / "cubera-gex-cockpit")
PROD_DIR = Path(os.environ.get("CUBERA_PROD_DIR") or ROOT.parent / "cubera-gex-cockpit-prod")

BACKLOG_MARKDOWN = ROOT / "docs" / "improvement-backlog.md"
EVAL_REPORT_DIR = ROOT / "docs" / "ci-evals"   # human-readable, hand-written session docs stay untouched


def ci_db_path() -> Path:
    """Shared store, outside both worktrees so :8640 and :8650 see the same approvals."""
    override = os.environ.get("CUBERA_CI_DB")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".cubera" / "ci_agent.db"


def docs_dir() -> Path:
    """Where generated reports land. ``CUBERA_CI_DOCS_DIR`` lets a test keep them out of the repo."""
    override = os.environ.get("CUBERA_CI_DOCS_DIR")
    return Path(override) if override else ROOT / "docs"


def eval_json_dir() -> Path:
    """Machine-readable evaluation JSON, beside the CI store so git never sees it."""
    return ci_db_path().parent / "ci_evals"


# ---------------------------------------------------------------------------
# Severity
# ---------------------------------------------------------------------------

SEVERITIES = ("P0", "P1", "P2", "P3")  # P0 is worst; index is the rank


def severity_rank(sev: str) -> int:
    return SEVERITIES.index(sev)


# ---------------------------------------------------------------------------
# Backlog status machine
# ---------------------------------------------------------------------------

PROPOSED = "PROPOSED"  # logged by monitor or evaluator; no plan, no action
PLANNED = "PLANNED"  # read-only plan drafted; waiting on the operator
APPROVED = "APPROVED"  # gate 1: operator approved this exact plan_hash
APPLYING = "APPLYING"  # fixer running in an isolated worktree
READY_FOR_PROMOTE = "READY_FOR_PROMOTE"  # tests passed; waiting for a human promote.sh
FIX_FAILED = "FIX_FAILED"
PROMOTED = "PROMOTED"  # gate 2: the operator ran promote.sh
VERIFIED = "VERIFIED"  # the success metric moved in a later session
NOT_EFFECTIVE = "NOT_EFFECTIVE"
REGRESSION = "REGRESSION"  # a promoted or verified fingerprint recurred
DEFERRED = "DEFERRED"
REJECTED = "REJECTED"

STATUSES = (
    PROPOSED, PLANNED, APPROVED, APPLYING, READY_FOR_PROMOTE, FIX_FAILED,
    PROMOTED, VERIFIED, NOT_EFFECTIVE, REGRESSION, DEFERRED, REJECTED,
)

AGENT = "agent"
OPERATOR = "operator"

# (from, to) -> actors allowed to make the move. APPROVED, PROMOTED, DEFERRED,
# REJECTED and every reopen are operator-only. The planner, monitor, evaluator
# and weekly job can never reach APPROVED.
TRANSITIONS: dict[tuple[str, str], frozenset[str]] = {
    (PROPOSED, PLANNED): frozenset({AGENT, OPERATOR}),
    (PROPOSED, DEFERRED): frozenset({OPERATOR}),
    (PROPOSED, REJECTED): frozenset({OPERATOR}),
    (PLANNED, APPROVED): frozenset({OPERATOR}),
    (PLANNED, DEFERRED): frozenset({OPERATOR}),
    (PLANNED, REJECTED): frozenset({OPERATOR}),
    (APPROVED, PLANNED): frozenset({AGENT, OPERATOR}),  # withdrawn or plan changed
    (APPROVED, APPLYING): frozenset({AGENT}),
    (APPLYING, READY_FOR_PROMOTE): frozenset({AGENT}),
    (APPLYING, FIX_FAILED): frozenset({AGENT}),
    (FIX_FAILED, PLANNED): frozenset({AGENT, OPERATOR}),
    (FIX_FAILED, REJECTED): frozenset({OPERATOR}),
    (READY_FOR_PROMOTE, PROMOTED): frozenset({OPERATOR}),
    (READY_FOR_PROMOTE, PLANNED): frozenset({OPERATOR}),
    (PROMOTED, VERIFIED): frozenset({AGENT}),
    (PROMOTED, NOT_EFFECTIVE): frozenset({AGENT}),
    (PROMOTED, REGRESSION): frozenset({AGENT}),
    (VERIFIED, REGRESSION): frozenset({AGENT}),
    (NOT_EFFECTIVE, PLANNED): frozenset({AGENT, OPERATOR}),
    (NOT_EFFECTIVE, REJECTED): frozenset({OPERATOR}),
    (REGRESSION, PLANNED): frozenset({AGENT, OPERATOR}),
    (REGRESSION, REJECTED): frozenset({OPERATOR}),
    (DEFERRED, PROPOSED): frozenset({OPERATOR}),
    (DEFERRED, REJECTED): frozenset({OPERATOR}),
    (REJECTED, PROPOSED): frozenset({OPERATOR}),
}

# Statuses where a plan may be (re)written.
PLANNABLE = frozenset({PROPOSED, PLANNED, APPROVED, FIX_FAILED, NOT_EFFECTIVE, REGRESSION})

# Operator names an automated component may not use. The approval gate rejects them,
# so the planner, monitor, evaluator or weekly job cannot sign as a human.
RESERVED_ACTOR_NAMES = frozenset({
    "", "agent", "planner", "fixer", "monitor", "evaluator", "weekly", "ci", "system", "bot",
})

DEFAULT_MAX_DIFF_LINES = 400
