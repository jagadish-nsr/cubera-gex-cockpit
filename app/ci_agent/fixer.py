"""Approval-gated fix runner. Works only in an isolated git worktree of the dev repo.

Preconditions are hard and re-checked: the item is APPROVED, the stored plan hash equals the
approved hash, the target is the dev checkout (never prod), and one fix runs at a time. The
provider's output is untrusted; verification is done here, independently:

  1. changed paths are the approved targets plus new regression tests, none protected;
  2. the diff is within the approved size and passes the CLAUDE.md invariant lint;
  3. the new regression test FAILS on the parent commit and PASSES with the fix;
  4. the reliability gates promote.sh requires still pass.

On success the fix is committed on branch ``ci-fix/<item>`` and the item is READY_FOR_PROMOTE.
The fixer never merges and never runs ``promote.sh``. Those are the human's gate 2.
"""
from __future__ import annotations

import fcntl
import importlib.util
import json
import logging
import re
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from app.ci_agent import backlog, config, control, guards, notify
from app.ci_agent.llm import ledger, outbound, registry
from app.ci_agent.llm.base import NotConfigured, ProviderError, ProviderUnavailable
from app.ci_agent.llm.settings import Settings, load_settings

log = logging.getLogger("ci_agent.fixer")

BASE_REF = "dev"
TEST_TIMEOUT_S = 900
GIT_TIMEOUT_S = 60
TRUNCATE = 6000


class FixerBusy(Exception):
    """Another fix holds the lock."""


@dataclass
class FixOutcome:
    ok: bool
    status: str                      # item status after this call
    message: str
    branch: Optional[str] = None
    worktree: Optional[str] = None
    awaiting_manual: bool = False
    patch_path: Optional[str] = None
    log_path: Optional[str] = None
    checks: dict = field(default_factory=dict)
    guidance: Optional[str] = None


# ---------------------------------------------------------------------------
# Plumbing
# ---------------------------------------------------------------------------

def run_cmd(cmd: list, cwd: Path, timeout: int = GIT_TIMEOUT_S) -> tuple:
    try:
        p = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s: {' '.join(cmd)}"


def work_root() -> Path:
    return config.ci_db_path().parent / "worktrees"


def log_dir() -> Path:
    return config.ci_db_path().parent / "fix_logs"


def lock_path() -> Path:
    return config.ci_db_path().parent / "ci_fix.lock"


@contextmanager
def fixer_lock():
    path = lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = open(path, "w")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise FixerBusy("another fix is running (ci_fix.lock is held)") from exc
        yield
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def branch_name(item_id: str) -> str:
    return f"ci-fix/{item_id}"


def _state_path(item_id: str) -> Path:
    return work_root() / f"{item_id}.json"


def _read_state(item_id: str) -> Optional[dict]:
    p = _state_path(item_id)
    return json.loads(p.read_text()) if p.is_file() else None


def _check_dev_dir(dev_dir: Path) -> None:
    dev, prod = dev_dir.resolve(), Path(config.PROD_DIR).resolve()
    if dev == prod or prod in dev.parents or dev in prod.parents:
        raise ProviderError(f"refusing to work in or around the prod tree: {dev}")
    if not (dev / ".git").exists():
        raise ProviderError(f"{dev} is not a git checkout")


def _urgent(item: dict) -> str:
    return "P1" if item["severity"] in ("P0", "P1") else "P2"


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------

def apply(item_id: str, plan_hash: str, *, settings: Optional[Settings] = None, build=registry.build,
          dev_dir: Optional[Path] = None, run: Callable = run_cmd, base_ref: str = BASE_REF) -> FixOutcome:
    settings = settings or load_settings()
    dev_dir = Path(dev_dir or config.DEV_DIR)
    row = backlog.assert_ready_to_apply(item_id, plan_hash)          # check 1: before anything is created
    _check_dev_dir(dev_dir)

    name, model = row["fixer_provider"], row["fixer_model"]
    if control.is_paused() and name != "manual":      # manual work is never blocked by the kill switch
        return FixOutcome(False, config.APPROVED,
                          "the CI agent is paused (kill switch); the item stays APPROVED. Resume it, or use the "
                          "manual provider", guidance=row["cursor_prompt"])
    provider, why = _resolve_fixer(settings, name, model, build)
    if provider is None:                                            # no silent fallback: stay APPROVED
        notify.notify("fix.provider_unavailable", "P1", f"FIXPROV|{item_id}",
                      f"Fixer provider unavailable for {item_id}",
                      f"{name}/{model}: {why}. The item stays APPROVED. Use the plan's cursor_prompt in the "
                      "Cursor IDE, or re-approve with a different provider.")
        return FixOutcome(False, config.APPROVED, f"fixer provider {name}/{model} unavailable: {why}",
                          guidance=row["cursor_prompt"])
    try:
        with fixer_lock():
            return _apply_locked(item_id, plan_hash, row, provider, name, model, settings, dev_dir, run, base_ref)
    except FixerBusy as exc:
        return FixOutcome(False, config.APPROVED, str(exc))


def _resolve_fixer(settings: Settings, name: str, model: str, build):
    if registry.is_remote(name) and not settings.allow_remote:
        return None, f"{name} is remote and allow_remote is false"
    try:
        provider = build(name, model, settings.provider_cfg(name))
    except NotConfigured as exc:
        return None, str(exc)
    if not provider.capabilities.can_implement:
        return None, f"{name} cannot implement changes"
    health = provider.healthcheck()
    if not health.ok:
        return None, health.detail
    return provider, ""


def _apply_locked(item_id, plan_hash, row, provider, name, model, settings, dev_dir, run, base_ref) -> FixOutcome:
    branch, wt = branch_name(item_id), work_root() / item_id
    if _state_path(item_id).exists() or wt.exists():
        return FixOutcome(False, config.APPROVED,
                          f"a worktree or branch for {item_id} already exists; run `scripts/ci_agent.py cleanup {item_id}`")
    rc, out = run(["git", "-C", str(dev_dir), "rev-parse", base_ref], dev_dir)
    if rc != 0:
        return FixOutcome(False, config.APPROVED, f"base ref {base_ref!r} not found: {out.strip()[:200]}")
    base_sha = out.strip().splitlines()[-1]
    wt.parent.mkdir(parents=True, exist_ok=True)
    rc, out = run(["git", "-C", str(dev_dir), "worktree", "add", "-b", branch, str(wt), base_sha], dev_dir)
    if rc != 0:
        return FixOutcome(False, config.APPROVED, f"could not create the worktree: {out.strip()[:300]}")
    _state_path(item_id).write_text(json.dumps({"branch": branch, "worktree": str(wt), "base_sha": base_sha,
                                                "dev_dir": str(dev_dir), "provider": name, "model": model}))

    backlog.assert_ready_to_apply(item_id, plan_hash)               # check 2: right before the first write
    backlog.transition(item_id, config.APPLYING, actor=config.AGENT, actor_name="fixer",
                       note=f"worktree {wt} from {base_sha[:10]} via {name}/{model}")
    prompt, redactions = outbound.scan(_implement_prompt(row))
    run_id = ledger.start_run(item_id=item_id, role="fixer", provider=name, model=model, prompt=prompt,
                              redactions=redactions)
    role = settings.roles["fixer"]
    try:
        res = provider.implement(prompt, wt, timeout_s=role.timeout_s)
    except ProviderError as exc:
        ledger.finish_run(run_id, "ERROR", error=str(exc))
        return _fail(item_id, row, f"{name} failed: {exc}", branch, wt, {})
    ledger.finish_run(run_id, "OK" if res.ok else "ERROR", error=res.error, usage=res.usage,
                      external_ids=res.external_ids)
    if not res.ok:
        return _fail(item_id, row, f"{name} reported failure: {res.error}", branch, wt, {})
    if res.awaiting_operator:
        return FixOutcome(True, config.APPLYING, res.summary, branch=branch, worktree=str(wt), awaiting_manual=True,
                          guidance=row["cursor_prompt"])
    return _verify_locked(item_id, plan_hash, run, agent_run=json.dumps(res.external_ids))


def _implement_prompt(row) -> str:
    return (
        f"{row['cursor_prompt']}\n\nYou are working in an isolated git worktree. Write the regression test first, "
        "confirm it fails, then make the minimal fix and run the tests. Do not commit; do not leave this directory."
    )


# ---------------------------------------------------------------------------
# verify
# ---------------------------------------------------------------------------

def verify(item_id: str, plan_hash: str, *, run: Callable = run_cmd) -> FixOutcome:
    """Run verification on an existing fix worktree (the manual flow, or a rerun)."""
    row = backlog.get_item(item_id)
    if row["status"] != config.APPLYING:
        return FixOutcome(False, row["status"], f"{item_id} is {row['status']}, not APPLYING; nothing to verify")
    if plan_hash != row["plan_hash"] or plan_hash != row["approved_plan_hash"]:
        return FixOutcome(False, row["status"], "plan_hash does not match the approved plan; refusing")
    try:
        with fixer_lock():
            return _verify_locked(item_id, plan_hash, run)
    except FixerBusy as exc:
        return FixOutcome(False, row["status"], str(exc))


def _required_tests(wt: Path) -> list:
    promote = wt / "scripts" / "promote.sh"
    tests = []
    if promote.is_file():
        m = re.search(r"REQUIRED_RELIABILITY_TESTS=\((.*?)\)", promote.read_text(), re.S)
        if m:
            tests = [t for t in m.group(1).split() if t.endswith(".py")]
    if (wt / "tests" / "test_web_server_endpoints.py").is_file():
        tests.append("tests/test_web_server_endpoints.py")
    return tests


def _pytest(files: list, cwd: Path, run: Callable) -> tuple:
    cmd = [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"]
    if importlib.util.find_spec("pytest_timeout"):
        cmd.append("--timeout=120")
    return run(cmd + files, cwd, TEST_TIMEOUT_S)


def _verify_locked(item_id: str, plan_hash: str, run: Callable, agent_run: Optional[str] = None) -> FixOutcome:
    row = backlog.get_item(item_id)
    state = _read_state(item_id)
    if not state:
        return _fail(item_id, row, "no worktree state found", None, None, {})
    wt, branch, base = Path(state["worktree"]), state["branch"], state["base_sha"]
    dev_dir = Path(state["dev_dir"])
    checks, logs = {}, []

    def fail(msg: str) -> FixOutcome:
        return _fail(item_id, row, msg, branch, wt, checks, "\n".join(logs))

    rc, out = run(["git", "add", "-A"], wt)
    if rc != 0:
        return fail(f"git add failed: {out[:200]}")
    rc, names = run(["git", "diff", "--cached", "--name-status", base], wt)
    paths, added = [], []   # renames list both names; both must pass the path guard
    for ln in names.strip().splitlines():
        parts = ln.split("\t")
        paths += [guards.normalise(part) for part in parts[1:]]
        if parts[0].startswith("A"):
            added.append(guards.normalise(parts[-1]))
    checks["changed_files"] = paths
    if not paths:
        return fail("the fix changed nothing")
    approved = json.loads(row["approved_target_files_json"] or row["target_files_json"] or "[]")
    bad = guards.check_changed_paths(paths, approved, prod_dir=str(config.PROD_DIR), new_files=added)
    if bad:
        checks["paths"] = bad
        return fail("changed paths rejected: " + "; ".join(bad))
    checks["paths"] = "ok"

    rc, numstat = run(["git", "diff", "--cached", "--numstat", base], wt)
    lines = 0
    for ln in numstat.splitlines():
        a, d, *_ = ln.split("\t")
        lines += (int(a) if a.isdigit() else 0) + (int(d) if d.isdigit() else 0)
    cap = int(row["max_diff_lines"] or config.DEFAULT_MAX_DIFF_LINES)
    checks["diff_lines"] = lines
    if lines > cap:
        return fail(f"diff is {lines} changed lines; the approved cap is {cap}")
    rc, patch = run(["git", "diff", "--cached", base], wt)
    lint = guards.lint_diff(patch)
    checks["invariant_lint"] = lint or "ok"
    if lint:
        return fail("CLAUDE.md invariant lint failed: " + "; ".join(lint[:5]))

    tests = sorted(p for p in added if guards.is_test_path(p))
    if not tests:
        return fail("no new regression test was added under tests/")
    checks["regression_tests"] = tests

    rc, out = _fails_on_parent(dev_dir, base, wt, tests, run)
    checks["fails_on_parent"] = rc
    logs.append(f"--- regression test on parent (expect failure) rc={rc}\n{out[-TRUNCATE:]}")
    if rc not in (1, 2):
        return fail(f"the regression test did not fail on the parent commit (pytest rc={rc}); it proves nothing")
    rc, out = _pytest(tests, wt, run)
    checks["passes_with_fix"] = rc
    logs.append(f"--- regression test with fix (expect pass) rc={rc}\n{out[-TRUNCATE:]}")
    if rc != 0:
        return fail("the regression test does not pass with the fix")

    gates = _required_tests(wt)
    missing = [g for g in gates if not (wt / g).is_file()]
    if missing:
        return fail(f"required reliability test missing: {missing}")
    rc, out = _pytest(gates, wt, run)
    checks["reliability_gates"] = {"files": len(gates), "rc": rc}
    logs.append(f"--- reliability gates ({len(gates)} files) rc={rc}\n{out[-TRUNCATE:]}")
    if rc != 0:
        return fail("the reliability gates failed with the fix applied")

    msg = f"[{item_id}] {row['title']}\n\nplan_hash: {plan_hash}\napproved_by: {row['approved_by']}"
    rc, out = run(["git", "-c", "user.name=cubera-ci-fixer", "-c", "user.email=ci-fixer@localhost",
                   "commit", "-q", "-m", msg], wt)
    if rc != 0:
        return fail(f"commit failed: {out[:200]}")
    logd = log_dir()
    logd.mkdir(parents=True, exist_ok=True)
    patch_path, log_path = logd / f"{item_id}.patch", logd / f"{item_id}.log"
    patch_path.write_text(patch)
    log_text = "\n\n".join(logs)
    log_path.write_text(log_text)
    summary = f"{len(paths)} files, {lines} changed lines; regression test failed on parent and passes; gates ok"
    backlog.transition(item_id, config.READY_FOR_PROMOTE, actor=config.AGENT, actor_name="fixer", note=summary,
                       extra={"fix_branch": branch, "diff_summary": summary, "test_output": log_text[-TRUNCATE:],
                              **({"agent_run_id": agent_run} if agent_run else {})})
    notify.notify("fix.ready", "P1" if row["severity"] in ("P0", "P1") else "P3", f"FIXREADY|{item_id}",
                  f"Fix ready for review: {item_id}",
                  f"Branch {branch} ({summary}). Review, merge into dev, then run scripts/promote.sh yourself.")
    return FixOutcome(True, config.READY_FOR_PROMOTE, summary, branch=branch, worktree=str(wt),
                      patch_path=str(patch_path), log_path=str(log_path), checks=checks)


def _fails_on_parent(dev_dir: Path, base: str, wt: Path, tests: list, run: Callable) -> tuple:
    """Copy only the new test files onto a clean checkout of the parent and run them."""
    with tempfile.TemporaryDirectory(prefix="ci-parent-") as tmp:
        probe = Path(tmp) / "parent"
        rc, out = run(["git", "-C", str(dev_dir), "worktree", "add", "--detach", str(probe), base], dev_dir)
        if rc != 0:
            return 99, f"could not create the parent checkout: {out[:200]}"
        try:
            for rel in tests:
                dst = probe / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes((wt / rel).read_bytes())
            return _pytest(tests, probe, run)
        finally:
            run(["git", "-C", str(dev_dir), "worktree", "remove", "--force", str(probe)], dev_dir)


def _fail(item_id: str, row, message: str, branch, wt, checks: dict, log_text: str = "") -> FixOutcome:
    body = f"{message}\nchecks: {json.dumps(checks, default=str)}\n{log_text}"[-TRUNCATE:]
    try:
        backlog.transition(item_id, config.FIX_FAILED, actor=config.AGENT, actor_name="fixer", note=message[:300],
                           extra={"test_output": body, **({"fix_branch": branch} if branch else {})})
    except backlog.BacklogError:
        log.exception("could not record FIX_FAILED for %s", item_id)
    notify.notify("fix.failed", _urgent(row), f"FIXFAIL|{item_id}", f"Fix failed: {item_id}", message[:300])
    return FixOutcome(False, config.FIX_FAILED, message, branch=branch, worktree=str(wt) if wt else None, checks=checks)


# ---------------------------------------------------------------------------
# cleanup
# ---------------------------------------------------------------------------

def cleanup(item_id: str, *, force: bool = False, run: Callable = run_cmd) -> str:
    """Remove the fix worktree and branch. Refuses while the fix is READY_FOR_PROMOTE unless forced."""
    row = backlog.get_item(item_id)
    if row["status"] == config.READY_FOR_PROMOTE and not force:
        raise backlog.BacklogError(f"{item_id} is READY_FOR_PROMOTE; the branch holds the fix. Use force to discard it")
    if row["status"] == config.APPLYING and not force:
        raise backlog.BacklogError(f"{item_id} is APPLYING; use force to discard the in-progress worktree")
    state = _read_state(item_id)
    if not state:
        return "nothing to clean"
    dev_dir = Path(state["dev_dir"])
    run(["git", "-C", str(dev_dir), "worktree", "remove", "--force", state["worktree"]], dev_dir)
    run(["git", "-C", str(dev_dir), "branch", "-D", state["branch"]], dev_dir)
    _state_path(item_id).unlink(missing_ok=True)
    return f"removed {state['worktree']} and {state['branch']}"
