"""Safety checks on provider output. They live here, not in an adapter, so they hold for any provider.

- Plans and diffs may not touch protected paths.
- A diff stays inside the approved target files (plus new regression tests) and size cap.
- A CLAUDE.md invariant lint runs on the lines a diff adds.
"""
from __future__ import annotations

import re
from typing import Iterable, Optional

# Prefixes (directories end with "/") and exact paths a fix may never change. The CI agent
# protects its own approval gates and this lint. Note: `data/` is also a Python source package
# (`data/dhan.py`, `data/dhan_live.py`, etc.), so we protect runtime data dirs and dotfiles under
# `data/`, not the Python modules themselves.
PROTECTED = (
    ".env", ".git/", "data/journal/", "data/.cache/", "data/fixtures/",
    "logs/", "crypto/", "config/crypto.yaml",
    "scripts/promote.sh", "scripts/rollback.sh", "scripts/sync_prod_to_dev.py",
    "app/ci_agent/", "config/ci_agent.yaml",
)
TEST_PATH = re.compile(r"^tests/(?:[\w]+/)*test_[\w]+\.py$")
CODE_SUFFIXES = (".py", ".js", ".html", ".css", ".sh", ".yaml", ".yml", ".md")


def normalise(path: str) -> str:
    p = str(path).replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p


def is_protected(path: str, prod_dir: Optional[str] = None) -> bool:
    p = normalise(path)
    if p.startswith("/") or ".." in p.split("/"):
        return True
    if prod_dir and p.startswith(str(prod_dir).rstrip("/") + "/"):
        return True
    name = p.rsplit("/", 1)[-1]
    if (name == ".env" or name.startswith(".env.")
            or name.endswith((".db", ".db-wal", ".db-shm", ".sqlite", ".sqlite3", ".pem", ".key"))
            or "dhan_token" in name or "dhan_client_id" in name):
        return True
    if p.startswith("data/") and name.startswith("."):
        return True
    return any(p == pre.rstrip("/") or p.startswith(pre) for pre in PROTECTED)


def is_test_path(path: str) -> bool:
    return bool(TEST_PATH.match(normalise(path)))


def check_target_files(files: Iterable[str], exists) -> list:
    """Problems with a plan's target files. ``exists(rel)`` tells whether the file is in the repo."""
    problems = []
    files = list(files)
    if not files:
        return ["target_files is empty"]
    for f in files:
        p = normalise(f)
        if is_protected(p):
            problems.append(f"{p}: protected path")
        elif not p.endswith(CODE_SUFFIXES):
            problems.append(f"{p}: not a source file")
        elif not exists(p) and not is_test_path(p):
            problems.append(f"{p}: does not exist (only new regression tests may be new files)")
    return problems


def check_changed_paths(changed: Iterable[str], approved_targets: Iterable[str], prod_dir: Optional[str] = None,
                        new_files: Optional[Iterable[str]] = None) -> list:
    """Every changed path must be an approved target or a NEW regression test, and none protected.

    When ``new_files`` is given, editing an existing test is refused unless it is an approved
    target: a fix may add a test but may not weaken one that already guards behaviour.
    """
    approved = {normalise(p) for p in approved_targets}
    added = None if new_files is None else {normalise(p) for p in new_files}
    problems = []
    for c in changed:
        p = normalise(c)
        if is_protected(p, prod_dir):
            problems.append(f"{p}: protected path changed")
        elif p in approved:
            continue
        elif is_test_path(p) and (added is None or p in added):
            continue
        elif is_test_path(p):
            problems.append(f"{p}: an existing test was modified; only new regression tests may be added")
        else:
            problems.append(f"{p}: not in the approved target files")
    return problems


# CLAUDE.md invariants: lot sizes 65/30/20 only, no substring symbol choice, one sign model,
# no crypto package. Applied to ADDED lines only.
_LINT = (
    (re.compile(r"(?i)(lot_?size|contract_?size|lots?)\s*[:=]\s*(75|35|10|100)\b(?!\.)"), "retired lot size (CLAUDE.md: Nifty 65, Bank Nifty 30, Sensex 20)"),
    (re.compile(r"""["'](?:NIFTY|BANKNIFTY|SENSEX)["']\s+(?:not\s+)?in\s+\w+"""), "substring symbol check ('NIFTY' in 'BANKNIFTY' is true)"),
    (re.compile(r"long_call_short_put|DEALER_SIGN_MODEL\s*="), "second sign model (only short_call_short_put exists)"),
    (re.compile(r"(?i)\b(import|from)\s+crypto\b|\bcrypto/"), "crypto package (index options only)"),
    (re.compile(r"(?i)place_order|submit_order|\.place\(|auto_?execut"), "order placement (no auto-execution)"),
)


def lint_diff(patch: str) -> list:
    """Violations on added lines of a unified diff, as ``file:line: message``."""
    out, current, lineno = [], "?", 0
    for line in patch.splitlines():
        if line.startswith("+++ "):
            current = line[4:].strip()
            current = current[2:] if current.startswith("b/") else current
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) - 1 if m else 0
        elif line.startswith("+") and not line.startswith("+++"):
            lineno += 1
            if current.startswith("tests/"):
                continue  # tests may name a retired constant to prove it is rejected
            for pat, msg in _LINT:
                if pat.search(line):
                    out.append(f"{current}:{lineno}: {msg}")
        elif not line.startswith("-"):
            lineno += 1
    return out
