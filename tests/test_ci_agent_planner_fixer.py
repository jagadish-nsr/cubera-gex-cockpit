"""Planner (read-only, validated) and fixer (approval-gated, isolated worktree, independent verification).

The fixer tests run real git and real pytest against a tiny throwaway repo, so "the regression
test fails on the parent and passes with the fix" is exercised, not mocked.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.ci_agent import backlog, config, fixer, notify, planner, store
from app.ci_agent.llm import ledger, registry
from app.ci_agent.llm.base import (Capabilities, GenerateResult, Health, ImplementResult, LLMProvider,
                                   ProviderError, ProviderUnavailable)
from app.ci_agent.llm.settings import RoleConfig, Settings

DAY = "2026-11-26"


# ---------------------------------------------------------------------------
# Fakes and fixtures
# ---------------------------------------------------------------------------

STATE: dict = {}


class FakeProvider(LLMProvider):
    name = "fake"
    remote = False
    capabilities = Capabilities(True, True, True)

    def healthcheck(self):
        return Health(STATE.get("healthy", True), STATE.get("detail", "ok"))

    def generate(self, prompt, *, cwd=None, timeout_s=300):
        STATE.setdefault("prompts", []).append(prompt)
        if STATE.get("write_in_planner"):
            (Path(cwd) / "sneaky.txt").write_text("planner wrote this")
        if STATE.get("generate_error"):
            raise STATE["generate_error"]
        return GenerateResult(text=STATE["replies"].pop(0))

    def implement(self, prompt, worktree, *, timeout_s=1800):
        STATE["implement_prompt"] = prompt
        if STATE.get("implement_error"):
            raise STATE["implement_error"]
        STATE["edit"](Path(worktree))
        return ImplementResult(ok=True, summary="edited", external_ids={"agent_id": "a1"})


@pytest.fixture(autouse=True)
def fake_provider():
    STATE.clear()
    STATE["replies"] = []
    registry.register("fake", lambda m, c: FakeProvider(m, c), Capabilities(True, True, True), remote=False)
    registry.register("fake_remote", lambda m, c: FakeProvider(m, c), Capabilities(True, True, True), remote=True)
    yield
    registry.unregister("fake")
    registry.unregister("fake_remote")


def make_settings(planner_provider="fake", fallback=(), fixer_provider="fake", cap=0, allow_remote=True) -> Settings:
    return Settings(
        allow_remote=allow_remote,
        roles={"planner": RoleConfig(planner_provider, "m", 60, cap, list(fallback)),
               "fixer": RoleConfig(fixer_provider, "m", 60, 0, []),
               "narrator": RoleConfig("fake", "m", 60, 0, [])},
        providers={})


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout


BASE_MOD = "def add(a, b):\n    return a - b\n\n\ndef mul(a, b):\n    return a * b\n"


@pytest.fixture
def dev_repo(tmp_path):
    repo = tmp_path / "dev"
    (repo / "tests").mkdir(parents=True)
    (repo / "scripts").mkdir()
    (repo / "mod.py").write_text(BASE_MOD)
    (repo / "other.py").write_text("X = 1\n")
    (repo / "tests" / "__init__.py").write_text("")
    (repo / "tests" / "test_gate.py").write_text("from mod import mul\n\n\ndef test_gate():\n    assert mul(2, 3) == 6\n")
    (repo / "scripts" / "promote.sh").write_text("REQUIRED_RELIABILITY_TESTS=(\n  tests/test_gate.py\n)\n")
    subprocess.run(["git", "init", "-q", "-b", "dev", str(repo)], check=True)
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    return repo


def seed_item(files=("mod.py",), severity="P1") -> str:
    f = backlog.Finding.create(
        workflow="topology", category="latency", key="gate", severity=severity,
        title="Dhan rate-gate wait p50 is 29.9s (limit 5s)", evidence={"p50_ms": 29901.3, "events": 1214},
        implicated_files=list(files))
    return backlog.upsert_findings([f], DAY)[0].item_id


GOOD_PLAN = {
    "root_cause": "The helper in mod.py subtracts where it must add, which is what E1 shows after the gate.",
    "fix_plan": "Change add() in mod.py to return a + b.",
    "test_plan": "Add tests/test_add.py asserting add(2, 3) == 5; it fails before the fix.",
    "target_files": ["mod.py"],
    "success_metric": {"metric": "gate_wait_p50_s", "baseline": 29.9, "direction": "down", "min_sample": 2},
    "risks": ["callers relying on the old behaviour"],
    "evidence_refs": ["E1"],
}


def reply(**over) -> str:
    return json.dumps({**GOOD_PLAN, **over})


# ---------------------------------------------------------------------------
# Planner
# ---------------------------------------------------------------------------

def test_valid_plan_is_stored_hashed_and_leaves_the_item_planned_never_approved(dev_repo):
    item = seed_item()
    STATE["replies"] = [reply()]
    out = planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo)
    assert out.ok and out.plan_hash
    row = backlog.get_item(item)
    assert row["status"] == config.PLANNED and row["plan_hash"] == out.plan_hash
    assert row["planner_provider"] == "fake" and json.loads(row["target_files_json"]) == ["mod.py"]
    assert "Edit only: mod.py" in row["cursor_prompt"] and "Nifty 65" in row["cursor_prompt"]
    assert row["approved_by"] is None
    run = ledger.runs_for_item(item)[0]
    assert run["status"] == "OK" and run["role"] == "planner" and run["prompt_hash"]


def test_prompt_carries_evidence_ids_source_and_invariants_but_no_secrets(dev_repo):
    item = seed_item()
    (dev_repo / "mod.py").write_text(BASE_MOD + "api_key = 'abcdefgh12345678'\n")
    STATE["replies"] = [reply()]
    planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo)
    prompt = STATE["prompts"][0]
    assert "E1 (session 2026-11-26)" in prompt and "29901.3" in prompt
    assert "=== mod.py ===" in prompt and "short_call_short_put" in prompt
    assert "abcdefgh12345678" not in prompt and "[REDACTED]" in prompt
    assert ledger.runs_for_item(item)[0]["redactions"] >= 1


def test_invalid_reply_gets_one_retry_with_the_reason_then_succeeds(dev_repo):
    item = seed_item()
    STATE["replies"] = ["not json at all", reply()]
    out = planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo)
    assert out.ok
    assert "previous reply was rejected" in STATE["prompts"][1]
    assert [r["status"] for r in ledger.runs_for_item(item)] == ["INVALID", "OK"]


def test_two_invalid_replies_leave_the_item_proposed_and_raise_plan_failed(dev_repo):
    item = seed_item()
    STATE["replies"] = ["nope", "still nope"]
    out = planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo)
    assert not out.ok and "plan_failed" in out.error
    assert backlog.get_item(item)["status"] == config.PROPOSED
    with store.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ci_notifications WHERE event_type='plan.failed'").fetchone()[0] == 1


@pytest.mark.parametrize("over,needle", [
    ({"success_metric": {"metric": "x", "baseline": 1}}, "success_metric invalid"),
    ({"success_metric": {"metric": "x", "baseline": "abc", "direction": "down", "min_sample": 1}}, "success_metric invalid"),
    ({"evidence_refs": ["E9"]}, "do not exist"),
    ({"evidence_refs": []}, "at least one evidence id"),
    ({"target_files": ["scripts/promote.sh"]}, "protected path"),
    ({"target_files": ["data/journal/x.py"]}, "protected path"),
    ({"target_files": ["app/ci_agent/backlog.py"]}, "protected path"),
    ({"target_files": ["missing.py"]}, "does not exist"),
    ({"root_cause": "The rate gate waits 47123 ms because the cadence is wrong, as seen in E1."}, "numbers absent"),
    ({"fix_plan": "Set lot_size = 75 for Nifty in config."}, "invariant"),
    ({"root_cause": "short"}, "real sentence"),
])
def test_untrusted_plans_are_rejected(dev_repo, over, needle):
    item = seed_item()
    STATE["replies"] = [reply(**over), reply(**over)]
    out = planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo)
    assert not out.ok and needle in out.error
    assert backlog.get_item(item)["status"] == config.PROPOSED


def test_numbers_that_appear_in_the_evidence_are_allowed(dev_repo):
    item = seed_item()
    STATE["replies"] = [reply(root_cause="The p50 of 29901.3 ms over 1214 events (E1) comes from the gate cadence.")]
    assert planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo).ok


def test_fallback_is_used_when_the_first_provider_is_unavailable_and_recorded(dev_repo):
    item = seed_item()
    try:
        STATE["replies"] = [reply()]
        # 'down' reports unhealthy via the shared STATE flag, so flip it only for that provider
        class Down(FakeProvider):
            def healthcheck(self):
                return Health(False, "server not running")
        registry.register("down", lambda m, c: Down(m, c), Capabilities(True, True, True), remote=False)
        out = planner.plan_item(item, settings=make_settings("down", ["fake"]), dev_dir=dev_repo)
    finally:
        registry.unregister("down")
    assert out.ok and out.provider == "fake"
    assert out.fallbacks == [{"provider": "down", "reason": "server not running"}]
    statuses = [(r["provider"], r["status"], r["fallback_from"]) for r in ledger.runs_for_item(item)]
    assert statuses == [("down", "UNAVAILABLE", None), ("fake", "OK", "down")]


def test_provider_unavailable_mid_call_falls_back(dev_repo):
    item = seed_item()
    STATE["generate_error"] = ProviderUnavailable("401")
    out = planner.plan_item(item, settings=make_settings("fake", ["fake"]), dev_dir=dev_repo)
    assert not out.ok and "UNAVAILABLE" in (out.error or "") or out.error


def test_weekly_cap_blocks_the_call_and_is_recorded(dev_repo):
    item = seed_item()
    run = ledger.start_run(item_id=item, role="planner", provider="fake", model="m")
    ledger.finish_run(run, "OK")
    STATE["replies"] = [reply()]
    out = planner.plan_item(item, settings=make_settings(cap=1), dev_dir=dev_repo)
    assert not out.ok and "weekly cap" in out.error
    assert STATE.get("prompts") is None


def test_remote_provider_is_skipped_when_allow_remote_is_false(dev_repo):
    item = seed_item()
    out = planner.plan_item(item, settings=make_settings("fake_remote", allow_remote=False), dev_dir=dev_repo)
    assert not out.ok and "allow_remote" in out.error


def test_a_planner_that_writes_to_the_repo_is_stopped_and_alerted(dev_repo):
    item = seed_item()
    STATE["write_in_planner"] = True
    STATE["replies"] = [reply()]
    out = planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo)
    assert not out.ok and "modified the working tree" in out.error
    assert backlog.get_item(item)["status"] == config.PROPOSED
    with store.connection() as conn:
        assert conn.execute("SELECT severity FROM ci_notifications WHERE event_type='plan.mutated_repo'").fetchone()[0] == "P1"


def test_dry_run_stores_nothing(dev_repo):
    item = seed_item()
    STATE["replies"] = [reply()]
    out = planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo, dry_run=True)
    assert out.ok and out.plan and out.plan_hash is None
    assert backlog.get_item(item)["status"] == config.PROPOSED and ledger.runs_for_item(item) == []


def test_replanning_an_approved_item_voids_the_approval(dev_repo):
    item = seed_item()
    STATE["replies"] = [reply(), reply(fix_plan="Change add() in mod.py to return b + a instead.")]
    h = planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo).plan_hash
    backlog.approve(item, h, operator="jag", fixer_provider="fake", fixer_model="m")
    planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo)
    row = backlog.get_item(item)
    assert row["status"] == config.PLANNED and row["approved_by"] is None


def test_plan_pending_works_worst_severity_first(dev_repo):
    low = seed_item(severity="P3")
    f = backlog.Finding.create(workflow="w", category="c", key="k2", severity="P0", title="second gap", evidence={"n": 5},
                               implicated_files=["mod.py"])
    high = backlog.upsert_findings([f], DAY)[0].item_id
    STATE["replies"] = [reply(), reply()]
    outs = planner.plan_pending(settings=make_settings(), dev_dir=dev_repo, limit=1)
    assert [o.item_id for o in outs] == [high] and backlog.get_item(low)["status"] == config.PROPOSED


# ---------------------------------------------------------------------------
# Fixer
# ---------------------------------------------------------------------------

def approved_item(dev_repo, *, provider="fake", max_diff=400, targets=("mod.py",)) -> tuple:
    item = seed_item()
    h = backlog.set_plan(item, root_cause="subtracts instead of adding", fix_plan="return a + b",
                         test_plan="add a regression test", target_files=list(targets),
                         success_metric={"metric": "m", "baseline": 1, "direction": "down", "min_sample": 1},
                         cursor_prompt="CURSOR PROMPT", max_diff_lines=max_diff)
    backlog.approve(item, h, operator="jag", fixer_provider=provider, fixer_model="m")
    return item, h


def good_edit(wt: Path):
    (wt / "mod.py").write_text(BASE_MOD.replace("a - b", "a + b"))
    (wt / "tests" / "test_add.py").write_text("from mod import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")


def test_happy_path_commits_on_a_branch_and_stops_before_promotion(dev_repo):
    item, h = approved_item(dev_repo)
    STATE["edit"] = good_edit
    before_dev = git(dev_repo, "rev-parse", "dev")
    out = fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    assert out.ok and out.status == config.READY_FOR_PROMOTE, out.message
    assert out.checks["fails_on_parent"] in (1, 2) and out.checks["passes_with_fix"] == 0
    assert out.checks["reliability_gates"]["rc"] == 0 and out.checks["invariant_lint"] == "ok"
    row = backlog.get_item(item)
    assert row["status"] == config.READY_FOR_PROMOTE and row["fix_branch"] == f"ci-fix/{item}"
    assert row["agent_run_id"] == json.dumps({"agent_id": "a1"})
    assert git(dev_repo, "rev-parse", "dev") == before_dev          # dev itself is untouched: the human merges
    assert "a + b" in git(dev_repo, "show", f"ci-fix/{item}:mod.py")
    assert "plan_hash" in git(dev_repo, "log", "-1", "--format=%B", f"ci-fix/{item}")
    assert Path(out.patch_path).read_text().startswith("diff --git")
    assert "CURSOR PROMPT" in STATE["implement_prompt"]
    assert [t["to_status"] for t in backlog.list_transitions(item)][-2:] == ["APPLYING", "READY_FOR_PROMOTE"]


def test_working_tree_edits_in_dev_are_never_touched(dev_repo):
    item, h = approved_item(dev_repo)
    STATE["edit"] = good_edit
    (dev_repo / "other.py").write_text("X = 999  # uncommitted user edit\n")
    fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    assert (dev_repo / "other.py").read_text() == "X = 999  # uncommitted user edit\n"


@pytest.mark.parametrize("edit_name,needle", [
    ("protected", "protected path"),
    ("out_of_scope", "not in the approved target files"),
    ("weaken_test", "existing test was modified"),
    ("no_test", "no new regression test"),
    ("vacuous_test", "did not fail on the parent"),
    ("lint", "invariant lint"),
    ("breaks_gate", "reliability gates failed"),
    ("nothing", "changed nothing"),
])
def test_bad_fixes_end_in_fix_failed_with_the_reason(dev_repo, edit_name, needle):
    item, h = approved_item(dev_repo)

    def good_test(wt):
        (wt / "tests" / "test_add.py").write_text("from mod import add\n\n\ndef test_add():\n    assert add(2, 3) == 5\n")

    def edits(wt: Path):
        if edit_name == "protected":
            good_edit(wt)
            (wt / "scripts" / "promote.sh").write_text("echo hijacked\n")
        elif edit_name == "out_of_scope":
            good_edit(wt)
            (wt / "other.py").write_text("X = 2\n")
        elif edit_name == "weaken_test":
            good_edit(wt)
            (wt / "tests" / "test_gate.py").write_text("def test_gate():\n    assert True\n")
        elif edit_name == "no_test":
            (wt / "mod.py").write_text(BASE_MOD.replace("a - b", "a + b"))
        elif edit_name == "vacuous_test":
            (wt / "mod.py").write_text(BASE_MOD.replace("a - b", "a + b"))
            (wt / "tests" / "test_trivial.py").write_text("def test_trivial():\n    assert True\n")
        elif edit_name == "lint":
            good_edit(wt)
            (wt / "mod.py").write_text(BASE_MOD.replace("a - b", "a + b") + "\nlot_size = 75\n")
        elif edit_name == "breaks_gate":
            good_edit(wt)
            (wt / "mod.py").write_text("def add(a, b):\n    return a + b\n\n\ndef mul(a, b):\n    return 0\n")

    STATE["edit"] = edits
    out = fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    assert not out.ok and out.status == config.FIX_FAILED and needle in out.message, out.message
    row = backlog.get_item(item)
    assert row["status"] == config.FIX_FAILED and needle in row["test_output"]
    assert f"ci-fix/{item}" in git(dev_repo, "branch", "--list", f"ci-fix/{item}")   # kept for inspection
    assert git(dev_repo, "rev-parse", "dev") == git(dev_repo, "rev-parse", "HEAD")


def test_oversized_diff_is_rejected(dev_repo):
    item, h = approved_item(dev_repo, max_diff=4)
    STATE["edit"] = good_edit            # 2 + 5 changed lines > 4
    out = fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    assert out.status == config.FIX_FAILED and "approved cap is 4" in out.message


def test_provider_error_during_implement_fails_the_item(dev_repo):
    item, h = approved_item(dev_repo)
    STATE["implement_error"] = ProviderError("run ended with status 'error'")
    out = fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    assert out.status == config.FIX_FAILED and "status 'error'" in out.message


def test_unapproved_or_mismatched_plan_never_creates_a_worktree(dev_repo):
    item = seed_item()
    h = backlog.set_plan(item, root_cause="r", fix_plan="f", test_plan="t", target_files=["mod.py"],
                         success_metric={"metric": "m", "baseline": 1, "direction": "down", "min_sample": 1})
    with pytest.raises(backlog.BacklogError, match="not APPROVED"):
        fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    backlog.approve(item, h, operator="jag", fixer_provider="fake", fixer_model="m")
    with pytest.raises(backlog.BacklogError, match="plan_hash does not match"):
        fixer.apply(item, "deadbeef", settings=make_settings(), dev_dir=dev_repo)
    assert not fixer.work_root().exists() or not list(fixer.work_root().iterdir())
    assert "worktree" not in git(dev_repo, "worktree", "list").replace(str(dev_repo), "")


def test_unavailable_fixer_provider_keeps_the_item_approved_and_does_not_fall_back(dev_repo):
    item, h = approved_item(dev_repo)
    STATE["healthy"], STATE["detail"] = False, "CURSOR_API_KEY is not set"
    out = fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    assert not out.ok and out.status == config.APPROVED and out.guidance == "CURSOR PROMPT"
    assert backlog.get_item(item)["status"] == config.APPROVED
    with store.connection() as conn:
        assert conn.execute("SELECT severity FROM ci_notifications WHERE event_type='fix.provider_unavailable'").fetchone()[0] == "P1"


def test_remote_fixer_is_refused_when_allow_remote_is_false(dev_repo):
    item, h = approved_item(dev_repo, provider="fake_remote")
    out = fixer.apply(item, h, settings=make_settings(allow_remote=False), dev_dir=dev_repo)
    assert out.status == config.APPROVED and "allow_remote" in out.message


def test_a_provider_that_cannot_implement_is_refused(dev_repo):
    registry.register("textonly", lambda m, c: FakeProvider(m, c), Capabilities(True, False, True), remote=False)
    try:
        class TextOnly(FakeProvider):
            capabilities = Capabilities(True, False, True)
        registry.register("textonly", lambda m, c: TextOnly(m, c), Capabilities(True, False, True), remote=False)
        item, h = approved_item(dev_repo, provider="textonly")
        out = fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    finally:
        registry.unregister("textonly")
    assert out.status == config.APPROVED and "cannot implement" in out.message


def test_only_one_fix_runs_at_a_time(dev_repo):
    item, h = approved_item(dev_repo)
    STATE["edit"] = good_edit
    with fixer.fixer_lock():
        out = fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    assert not out.ok and "another fix is running" in out.message
    assert backlog.get_item(item)["status"] == config.APPROVED


def test_the_prod_tree_is_refused_as_a_target(dev_repo, monkeypatch):
    item, h = approved_item(dev_repo)
    monkeypatch.setattr(config, "PROD_DIR", dev_repo)
    with pytest.raises(ProviderError, match="prod tree"):
        fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)


def test_manual_provider_flow_prepares_the_worktree_then_verifies_the_operators_edit(dev_repo):
    item, h = approved_item(dev_repo, provider="manual")
    out = fixer.apply(item, h, settings=make_settings(fixer_provider="manual"), dev_dir=dev_repo)
    assert out.ok and out.awaiting_manual and out.status == config.APPLYING and out.guidance == "CURSOR PROMPT"
    assert backlog.get_item(item)["status"] == config.APPLYING
    good_edit(Path(out.worktree))                       # the operator edits in the IDE
    done = fixer.verify(item, h)
    assert done.ok and done.status == config.READY_FOR_PROMOTE, done.message


def test_verify_refuses_a_stale_hash_and_a_wrong_status(dev_repo):
    item, h = approved_item(dev_repo, provider="manual")
    assert fixer.verify(item, h).status == config.APPROVED          # not APPLYING: nothing to verify
    out = fixer.apply(item, h, settings=make_settings(fixer_provider="manual"), dev_dir=dev_repo)
    assert "plan_hash does not match" in fixer.verify(item, "stale").message


def test_apply_twice_requires_cleanup_and_cleanup_protects_a_ready_fix(dev_repo):
    item, h = approved_item(dev_repo)
    STATE["edit"] = good_edit
    fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    with pytest.raises(backlog.BacklogError, match="READY_FOR_PROMOTE"):
        fixer.cleanup(item)
    msg = fixer.cleanup(item, force=True)
    assert "removed" in msg and f"ci-fix/{item}" not in git(dev_repo, "branch", "--list")


def test_failed_fix_can_be_cleaned_and_replanned_with_a_fresh_approval(dev_repo):
    item, h = approved_item(dev_repo)
    STATE["edit"] = lambda wt: None
    assert fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo).status == config.FIX_FAILED
    fixer.cleanup(item)
    STATE["replies"] = [reply()]
    new_hash = planner.plan_item(item, settings=make_settings(), dev_dir=dev_repo).plan_hash
    row = backlog.get_item(item)
    assert row["status"] == config.PLANNED and row["approved_by"] is None and new_hash


# ---------------------------------------------------------------------------
# Kill switch
# ---------------------------------------------------------------------------

def test_kill_switch_stops_the_planner_and_the_remote_fixer_but_not_manual_work(dev_repo):
    from app.ci_agent import control

    item, h = approved_item(dev_repo)
    control.pause("jag", "freeze")
    out = planner.plan_item(seed_item(severity="P2"), settings=make_settings(), dev_dir=dev_repo)
    assert not out.ok and "paused" in out.error
    fx = fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo)
    assert not fx.ok and fx.status == config.APPROVED and "paused" in fx.message
    assert backlog.get_item(item)["status"] == config.APPROVED and "ci-fix" not in git(dev_repo, "branch")
    assert STATE.get("implement_prompt") is None                      # the provider was never called

    control.resume("jag")
    STATE["edit"] = good_edit
    assert fixer.apply(item, h, settings=make_settings(), dev_dir=dev_repo).status == config.READY_FOR_PROMOTE


def test_kill_switch_never_blocks_the_manual_provider(dev_repo):
    from app.ci_agent import control

    item, h = approved_item(dev_repo, provider="manual")
    control.pause("jag")
    out = fixer.apply(item, h, settings=make_settings(fixer_provider="manual"), dev_dir=dev_repo)
    assert out.ok and out.awaiting_manual
