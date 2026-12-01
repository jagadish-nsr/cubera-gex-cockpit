"""Backlog register: dedupe, regression reopen, status guards, and the approval gate.

Every expected number below is countable by hand from the fixture.
"""

import sqlite3

import pytest

from app.ci_agent import backlog, config, store
from app.ci_agent.backlog import BacklogError, Finding

METRIC = {"metric": "readiness_burn_pct", "baseline": 2.5, "direction": "down", "min_sample": 5}


def _finding(key="spot-silence", severity="P1", **kw):
    return Finding.create(
        workflow="topology", category="RELIABILITY", key=key, severity=severity,
        title=kw.pop("title", f"gap {key}"), evidence=kw.pop("evidence", {"max_gap_s": 41}), **kw,
    )


def _plan(item_id, **kw):
    args = dict(
        root_cause="rc", fix_plan="fix it", test_plan="test it",
        target_files=["app/readiness.py"], success_metric=METRIC,
    )
    args.update(kw)
    return backlog.set_plan(item_id, **args)


def _approved_item():
    res = backlog.upsert_findings([_finding()], "2026-11-26")[0]
    h = _plan(res.item_id)
    backlog.approve(res.item_id, h, operator="jagadish", fixer_provider="cursor_sdk", fixer_model="auto")
    return res.item_id, h


# --- store ---------------------------------------------------------------


def test_schema_created_wal_and_version(guard_live_ci_agent_db):
    with store.connection() as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA user_version").fetchone()[0] == len(store.MIGRATIONS)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"ci_backlog_items", "ci_backlog_evidence", "ci_backlog_transitions"} <= names


def test_transitions_are_append_only():
    res = backlog.upsert_findings([_finding()], "2026-11-26")[0]
    with store.write_tx() as conn:
        with pytest.raises(sqlite3.DatabaseError):
            conn.execute("UPDATE ci_backlog_transitions SET note='x' WHERE item_id=?", (res.item_id,))


def test_refuses_schema_newer_than_code(guard_live_ci_agent_db):
    with store.connection():
        pass
    raw = sqlite3.connect(str(guard_live_ci_agent_db))
    raw.execute(f"PRAGMA user_version={len(store.MIGRATIONS) + 1}")
    raw.close()
    with pytest.raises(RuntimeError, match="newer than this code"):
        with store.connection():
            pass


# --- dedupe --------------------------------------------------------------


def test_same_gap_on_three_days_is_one_item_with_count_three():
    ids = set()
    for day in ("2026-11-24", "2026-11-25", "2026-11-26"):
        res = backlog.upsert_findings([_finding(evidence={"day": day})], day)[0]
        ids.add(res.item_id)
    assert len(ids) == 1
    item = backlog.get_item(ids.pop())
    assert item["occurrence_count"] == 3
    assert item["first_seen"] == "2026-11-24" and item["last_seen"] == "2026-11-26"
    assert [e["session_date"] for e in backlog.list_evidence(item["id"])] == [
        "2026-11-24", "2026-11-25", "2026-11-26"]


def test_rerun_of_same_session_is_idempotent_but_refreshes_evidence():
    backlog.upsert_findings([_finding(evidence={"v": 1})], "2026-11-26")
    res = backlog.upsert_findings([_finding(evidence={"v": 2})], "2026-11-26")[0]
    assert res.duplicate_session and not res.created
    item = backlog.get_item(res.item_id)
    assert item["occurrence_count"] == 1
    assert backlog.list_evidence(res.item_id)[0]["evidence"] == {"v": 2}


def test_severity_only_escalates():
    backlog.upsert_findings([_finding(severity="P2")], "2026-11-24")
    backlog.upsert_findings([_finding(severity="P0")], "2026-11-25")
    res = backlog.upsert_findings([_finding(severity="P3")], "2026-11-26")[0]
    assert backlog.get_item(res.item_id)["severity"] == "P0"


def test_fingerprint_is_stable_and_case_insensitive():
    a = backlog.make_fingerprint("Topology", "RELIABILITY", "Spot-Silence")
    b = backlog.make_fingerprint("topology", "reliability", "spot-silence")
    assert a == b and len(a) == 16
    assert a != backlog.make_fingerprint("topology", "reliability", "other")


def test_invalid_finding_and_date_fail_loud():
    with pytest.raises(BacklogError):
        backlog.upsert_findings([_finding(severity="P9")], "2026-11-26")
    with pytest.raises(BacklogError):
        backlog.upsert_findings([_finding()], "26-11-2026")


def test_bad_finding_in_batch_writes_nothing():
    bad = Finding(fingerprint="x", workflow="w", severity="P9", category="c", title="t")
    with pytest.raises(BacklogError):
        backlog.upsert_findings([_finding(), bad], "2026-11-26")
    assert backlog.list_items() == []


# --- plans and the approval gate ------------------------------------------


def test_plan_requires_measurable_success_metric():
    res = backlog.upsert_findings([_finding()], "2026-11-26")[0]
    with pytest.raises(BacklogError, match="success_metric"):
        _plan(res.item_id, success_metric=None)
    with pytest.raises(BacklogError, match="direction"):
        _plan(res.item_id, success_metric={**METRIC, "direction": "sideways"})
    with pytest.raises(BacklogError, match="min_sample"):
        _plan(res.item_id, success_metric={**METRIC, "min_sample": 0})
    assert backlog.get_item(res.item_id)["status"] == config.PROPOSED


def test_plan_moves_proposed_to_planned_and_never_approves():
    res = backlog.upsert_findings([_finding()], "2026-11-26")[0]
    h = _plan(res.item_id)
    item = backlog.get_item(res.item_id)
    assert item["status"] == config.PLANNED and item["plan_hash"] == h
    assert item["approved_by"] is None


def test_plan_hash_ignores_target_file_order():
    a = backlog.compute_plan_hash(fix_plan="f", test_plan="t", target_files=["b.py", "a.py"],
                                  success_metric=METRIC, max_diff_lines=400)
    b = backlog.compute_plan_hash(fix_plan="f", test_plan="t", target_files=["a.py", "b.py"],
                                  success_metric=METRIC, max_diff_lines=400)
    assert a == b
    c = backlog.compute_plan_hash(fix_plan="f2", test_plan="t", target_files=["a.py", "b.py"],
                                  success_metric=METRIC, max_diff_lines=400)
    assert a != c


@pytest.mark.parametrize("name", ["", "  ", "agent", "Planner", "fixer", "monitor", "evaluator", "weekly", "SYSTEM"])
def test_automated_roles_cannot_approve(name):
    res = backlog.upsert_findings([_finding()], "2026-11-26")[0]
    h = _plan(res.item_id)
    with pytest.raises(BacklogError, match="named operator"):
        backlog.approve(res.item_id, h, operator=name, fixer_provider="cursor_sdk", fixer_model="auto")
    assert backlog.get_item(res.item_id)["status"] == config.PLANNED


def test_generic_transition_cannot_reach_approved_or_promoted():
    res = backlog.upsert_findings([_finding()], "2026-11-26")[0]
    _plan(res.item_id)
    with pytest.raises(BacklogError):
        backlog.transition(res.item_id, config.APPROVED, actor=config.OPERATOR, actor_name="jagadish")
    with pytest.raises(BacklogError):
        backlog.transition(res.item_id, config.PROMOTED, actor=config.OPERATOR, actor_name="jagadish")


def test_agent_actor_cannot_make_operator_only_moves():
    res = backlog.upsert_findings([_finding()], "2026-11-26")[0]
    _plan(res.item_id)
    with pytest.raises(BacklogError, match="requires"):
        backlog.transition(res.item_id, config.REJECTED, actor=config.AGENT, actor_name="planner")


def test_approve_needs_planned_item_and_matching_hash():
    res = backlog.upsert_findings([_finding()], "2026-11-26")[0]
    with pytest.raises(BacklogError, match="only a PLANNED"):
        backlog.approve(res.item_id, "abc", operator="jagadish", fixer_provider="p", fixer_model="m")
    _plan(res.item_id)
    with pytest.raises(BacklogError, match="plan_hash"):
        backlog.approve(res.item_id, "stale", operator="jagadish", fixer_provider="p", fixer_model="m")


def test_approval_binds_provider_model_and_operator():
    item_id, h = _approved_item()
    item = backlog.get_item(item_id)
    assert item["status"] == config.APPROVED
    assert (item["approved_by"], item["approved_plan_hash"]) == ("jagadish", h)
    assert (item["fixer_provider"], item["fixer_model"]) == ("cursor_sdk", "auto")
    with pytest.raises(BacklogError, match="provider and model"):
        res = backlog.upsert_findings([_finding("other")], "2026-11-26")[0]
        h2 = _plan(res.item_id)
        backlog.approve(res.item_id, h2, operator="jagadish", fixer_provider="", fixer_model="")


def test_assert_ready_to_apply_accepts_only_the_approved_hash():
    item_id, h = _approved_item()
    assert backlog.assert_ready_to_apply(item_id, h)["id"] == item_id
    with pytest.raises(BacklogError, match="plan_hash"):
        backlog.assert_ready_to_apply(item_id, "0" * 64)


def test_fixer_refuses_proposed_and_planned_items():
    res = backlog.upsert_findings([_finding()], "2026-11-26")[0]
    with pytest.raises(BacklogError, match="not APPROVED"):
        backlog.assert_ready_to_apply(res.item_id, "x")
    h = _plan(res.item_id)
    with pytest.raises(BacklogError, match="not APPROVED"):
        backlog.assert_ready_to_apply(res.item_id, h)


def test_editing_the_plan_voids_the_approval():
    item_id, h = _approved_item()
    h2 = _plan(item_id, fix_plan="a different fix")
    assert h2 != h
    item = backlog.get_item(item_id)
    assert item["status"] == config.PLANNED
    assert item["approved_by"] is None and item["approved_plan_hash"] is None
    assert item["fixer_provider"] is None
    with pytest.raises(BacklogError, match="not APPROVED"):
        backlog.assert_ready_to_apply(item_id, h)
    last = backlog.list_transitions(item_id)[-1]
    assert (last["from_status"], last["to_status"], last["actor"]) == ("APPROVED", "PLANNED", "agent")


def test_changing_target_files_voids_the_approval():
    item_id, _ = _approved_item()
    _plan(item_id, target_files=["app/readiness.py", "app/slo_monitor.py"])
    assert backlog.get_item(item_id)["status"] == config.PLANNED


def test_identical_replan_keeps_the_approval():
    item_id, h = _approved_item()
    assert _plan(item_id) == h
    assert backlog.get_item(item_id)["status"] == config.APPROVED


def test_withdraw_requires_named_operator_and_clears_approval():
    item_id, _ = _approved_item()
    with pytest.raises(BacklogError):
        backlog.withdraw_approval(item_id, operator="agent")
    backlog.withdraw_approval(item_id, operator="jagadish")
    item = backlog.get_item(item_id)
    assert item["status"] == config.PLANNED and item["approved_by"] is None


# --- full path, regression, audit trail --------------------------------------


def _run_to_promoted(item_id):
    backlog.transition(item_id, config.APPLYING, actor=config.AGENT, actor_name="fixer")
    backlog.transition(item_id, config.READY_FOR_PROMOTE, actor=config.AGENT, actor_name="fixer",
                       extra={"fix_branch": f"ci-fix/{item_id}", "diff_summary": "1 file"})
    backlog.mark_promoted(item_id, "v5.3.177", operator="jagadish", promoted_at="2026-11-27T18:00:00+05:30")


def test_full_path_records_every_step_in_order():
    item_id, _ = _approved_item()
    _run_to_promoted(item_id)
    backlog.transition(item_id, config.VERIFIED, actor=config.AGENT, actor_name="evaluator",
                       extra={"verified_at": "2026-12-04T16:30:00+05:30"})
    steps = [(t["from_status"], t["to_status"], t["actor"]) for t in backlog.list_transitions(item_id)]
    assert steps == [
        (None, "PROPOSED", "agent"),
        ("PROPOSED", "PLANNED", "agent"),
        ("PLANNED", "APPROVED", "operator"),
        ("APPROVED", "APPLYING", "agent"),
        ("APPLYING", "READY_FOR_PROMOTE", "agent"),
        ("READY_FOR_PROMOTE", "PROMOTED", "operator"),
        ("PROMOTED", "VERIFIED", "agent"),
    ]
    item = backlog.get_item(item_id)
    assert item["promoted_tag"] == "v5.3.177" and item["fix_branch"] == f"ci-fix/{item_id}"


def test_promotion_recorded_only_by_named_operator():
    item_id, _ = _approved_item()
    backlog.transition(item_id, config.APPLYING, actor=config.AGENT, actor_name="fixer")
    backlog.transition(item_id, config.READY_FOR_PROMOTE, actor=config.AGENT, actor_name="fixer")
    with pytest.raises(BacklogError, match="named operator"):
        backlog.mark_promoted(item_id, "v1", operator="agent")
    with pytest.raises(BacklogError, match="tag"):
        backlog.mark_promoted(item_id, " ", operator="jagadish")


def test_recurrence_after_promotion_reopens_as_regression():
    item_id, _ = _approved_item()  # logged 2026-11-26
    _run_to_promoted(item_id)  # promoted 2026-11-27
    res = backlog.upsert_findings([_finding()], "2026-11-30")[0]
    assert res.regression and res.item_id == item_id
    item = backlog.get_item(item_id)
    assert item["status"] == config.REGRESSION and item["occurrence_count"] == 2


def test_recurrence_the_same_day_reopens_when_the_promote_was_before_the_close():
    """30 Nov: promoted at 08:27, the session still showed the fingerprint, and it was verified."""
    item_id, _ = _approved_item()
    backlog.transition(item_id, config.APPLYING, actor=config.AGENT, actor_name="fixer")
    backlog.transition(item_id, config.READY_FOR_PROMOTE, actor=config.AGENT, actor_name="fixer")
    backlog.mark_promoted(item_id, "v5.3.177", operator="jagadish", promoted_at="2026-11-30T08:27:00+05:30")
    res = backlog.upsert_findings([_finding()], "2026-11-30")[0]
    assert res.regression
    assert backlog.get_item(item_id)["status"] == config.REGRESSION


def test_rerun_of_a_pre_promotion_session_does_not_reopen():
    item_id, _ = _approved_item()
    _run_to_promoted(item_id)  # promoted 2026-11-27
    res = backlog.upsert_findings([_finding()], "2026-11-27")[0]  # same day as promotion, not after
    assert not res.regression
    assert backlog.get_item(item_id)["status"] == config.PROMOTED


def test_regression_requires_a_fresh_plan_and_approval():
    item_id, _ = _approved_item()
    _run_to_promoted(item_id)
    backlog.upsert_findings([_finding()], "2026-11-30")
    h = _plan(item_id, fix_plan="second attempt")
    item = backlog.get_item(item_id)
    assert item["status"] == config.PLANNED and item["approved_by"] is None
    backlog.approve(item_id, h, operator="jagadish", fixer_provider="cursor_sdk", fixer_model="auto")
    assert backlog.assert_ready_to_apply(item_id, h)["id"] == item_id


def test_deferred_item_still_collects_evidence_without_changing_status():
    res = backlog.upsert_findings([_finding()], "2026-11-24")[0]
    backlog.transition(res.item_id, config.DEFERRED, actor=config.OPERATOR, actor_name="jagadish")
    backlog.upsert_findings([_finding()], "2026-11-25")
    item = backlog.get_item(res.item_id)
    assert item["status"] == config.DEFERRED and item["occurrence_count"] == 2


def test_illegal_transition_is_rejected():
    res = backlog.upsert_findings([_finding()], "2026-11-26")[0]
    with pytest.raises(BacklogError, match="not a legal"):
        backlog.transition(res.item_id, config.READY_FOR_PROMOTE, actor=config.AGENT, actor_name="fixer")


# --- markdown export -------------------------------------------------------


def test_markdown_is_deterministic_and_lists_approval(tmp_path):
    item_id, h = _approved_item()
    backlog.upsert_findings([_finding("other", severity="P3")], "2026-11-26")
    out = tmp_path / "improvement-backlog.md"
    first = backlog.render_backlog_markdown(out)
    second = backlog.render_backlog_markdown(out)
    assert first == second == out.read_text(encoding="utf-8")
    assert f"### {item_id} [P1]" in first
    assert "Approved by jagadish" in first
    assert f"Plan hash: `{h[:12]}`" in first
    assert first.index("## APPROVED") < first.index("## PROPOSED")


def test_markdown_for_empty_register(tmp_path):
    text = backlog.render_backlog_markdown(tmp_path / "b.md")
    assert "No items logged." in text
