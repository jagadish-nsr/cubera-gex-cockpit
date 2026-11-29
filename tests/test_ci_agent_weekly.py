"""Weekly metrics on a hand-checkable week, the narrative grounding validator, lessons and review.

Week 2026-W47 is Mon 16-Nov to Fri 20-Nov. Holidays are patched off so all five weekdays are trading days.
"""

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from app.ci_agent import backlog, config, lessons, notify, postmortem, store, weekly
from app.ci_agent.llm import registry
from app.ci_agent.llm.base import Capabilities, GenerateResult, Health, LLMProvider
from app.ci_agent.llm.settings import RoleConfig, Settings

IST = store.IST
WEEK = "2026-W47"
DAYS = ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20"]


@pytest.fixture(autouse=True)
def no_holidays(monkeypatch):
    monkeypatch.setattr("data.holidays.is_holiday", lambda d: False)


class Quiet:
    def macos(self, *a, **k):
        pass

    def webhook(self, *a, **k):
        pass


@pytest.fixture(autouse=True)
def quiet_channels():
    prev = notify.set_channels(Quiet())
    yield
    notify.set_channels(prev)


# --------------------------------------------------------------------------- weeks

def test_week_parsing_and_the_saturday_rule():
    assert weekly.parse_week("2026-W47") == (date(2026, 11, 16), date(2026, 11, 20))
    with pytest.raises(ValueError):
        weekly.parse_week("2026-47")
    assert weekly.week_label(date(2026, 11, 20)) == "2026-W47"
    assert weekly.last_full_week(date(2026, 11, 21)) == "2026-W47"       # Saturday: this week
    assert weekly.last_full_week(date(2026, 11, 22)) == "2026-W47"       # Sunday
    assert weekly.last_full_week(date(2026, 11, 25)) == "2026-W47"       # Wednesday: the previous week
    assert weekly.trading_days(WEEK) == DAYS


def test_holiday_week_reports_only_the_trading_days_that_happened(monkeypatch):
    monkeypatch.setattr("data.holidays.is_holiday", lambda d: d == date(2026, 11, 18))
    assert weekly.trading_days(WEEK) == [d for d in DAYS if d != "2026-11-18"]


# --------------------------------------------------------------------------- fixture week

def _snap(day, hhmm, *, ready=True, reachable=True, chain=None, gate=None, circuits=(), restarts=0):
    payload = {"ready": ready, "reachable": reachable, "chain_age_s": chain or {"NIFTY": 10.0},
               "gate_wait_p95_ms": gate, "open_circuits": list(circuits), "watchdog_restarts": restarts}
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_live_snapshots (ts, session_date, payload_json) VALUES (?,?,?)",
                     (f"{day}T{hhmm}:00+05:30", day, json.dumps(payload)))


def _build_week():
    # Mon: 10 ticks in the window, 2 not ready; one tick at 09:10 is outside the window and ignored.
    _snap(DAYS[0], "09:10", ready=False)
    for m in range(10):
        _snap(DAYS[0], f"09:{20 + m}", ready=(m >= 2))
    # Tue: 10 ready ticks.
    for m in range(10):
        _snap(DAYS[1], f"10:{m:02d}")
    # Wed: 4 ticks, one unreachable (counts as not ready).
    for m in range(4):
        _snap(DAYS[2], f"11:{m:02d}", ready=(m != 1), reachable=(m != 1))
    # Thu: 20 ticks, 5 not ready; chain age reaches 130 s; gate waits 100..400 on four ticks; a circuit; a restart.
    for m in range(20):
        _snap(DAYS[3], f"12:{m:02d}", ready=(m >= 5),
              chain={"NIFTY": 130.0 if m == 7 else 20.0}, gate=[100, 200, 300, 400][m] if m < 4 else None,
              circuits=["chain"] if m == 6 else (), restarts=1 if m >= 10 else 0)
    # Fri: the monitor never ran.
    with store.write_tx() as conn:
        for d in DAYS[:4]:
            conn.execute("INSERT INTO ci_eval_runs (session_date, started_at, finished_at, overall) VALUES (?,?,?,?)",
                         (d, f"{d}T16:05:00+05:30", f"{d}T16:09:00+05:30", "WARN"))
        conn.execute("INSERT INTO ci_eval_runs (session_date, started_at, overall) VALUES (?,?,?)",
                     (DAYS[4], f"{DAYS[4]}T16:05:00+05:30", "WARN"))          # unfinished: not evaluated
        for wf, verdicts in (("topology", ["PASS", "PASS", "WARN", "FAIL"]), ("market_data", ["PASS"] * 4)):
            for d, v in zip(DAYS, verdicts):
                conn.execute("INSERT INTO ci_session_evals (session_date, workflow, verdict, created_at) "
                             "VALUES (?,?,?,?)", (d, wf, v, f"{d}T16:09:00+05:30"))
        conn.execute("INSERT INTO ci_session_evals (session_date, workflow, verdict, metrics_json, created_at) "
                     "VALUES (?,?,?,?,?)", (DAYS[3], "go_paper", "PASS", json.dumps({"trades": 2, "net_pnl_inr": 40.0}),
                                            f"{DAYS[3]}T16:09:00+05:30"))


def _item(key, sev, days, title=None):
    out = None
    for d in days:
        f = backlog.Finding.create(workflow="topology", category="reliability", key=key, severity=sev,
                                   title=title or f"Issue {key}", evidence={"d": d})
        out = backlog.upsert_findings([f], d, now=f"{d}T16:10:00+05:30")[0].item_id
    return out


def test_reliability_numbers_match_a_hand_count():
    _build_week()
    facts = weekly.compute(WEEK)
    rel = facts["reliability"]
    mon, tue, wed, thu = (rel["per_day"][d] for d in DAYS[:4])
    assert mon["observed_minutes"] == 10 and mon["not_ready_minutes"] == 2 and mon["ready_minutes"] == 8
    assert mon["burn_pct"] == 0.56                                  # 2 / 360 * 100
    assert tue["burn_pct"] == 0.0 and tue["not_ready_minutes"] == 0
    assert wed["not_ready_minutes"] == 1 and wed["unreachable_ticks"] == 1 and wed["burn_pct"] == 0.28
    assert thu["not_ready_minutes"] == 5 and thu["burn_pct"] == 1.39
    assert rel["per_day"][DAYS[4]]["burn_pct"] is None              # unobserved is not "ready"
    assert rel["per_day"][DAYS[4]]["unobserved_minutes"] == 360
    assert rel["mean_burn_pct"] == 0.56 and rel["worst_burn_pct"] == 1.39   # mean of .56 .0 .28 1.39 = .5575
    assert rel["chain_max_age_s"] == {"NIFTY": 130.0}
    assert rel["gate_wait_p95_ms_series"] == {"p50": 200.0, "p95": 400.0, "ticks": 4}   # nearest rank
    assert rel["circuit_open_ticks"] == 1 and rel["watchdog_restarts"] == 1
    assert facts["coverage"] == {"trading_days": 5, "evaluated": 4, "monitored": 4, "evaluated_pct": 80.0}


def test_workflow_matrix_and_pass_rates():
    _build_week()
    wm = weekly.compute(WEEK)["workflow_matrix"]
    assert wm["workflows"]["topology"]["pass_rate_pct"] == 50.0 and wm["workflows"]["topology"]["scored"] == 4
    assert wm["workflows"]["market_data"]["pass_rate_pct"] == 100.0
    assert wm["overall_pass_rate_pct"] == 77.8 and wm["scored_cells"] == 9      # 2 + 4 + 1 passes of 9 cells


def test_recurring_chronic_and_regression_lists():
    a = _item("gate", "P1", ["2026-11-04", "2026-11-11", DAYS[0], DAYS[1], DAYS[3]])   # 3 sessions in W47, 3 weeks
    b = _item("once", "P2", [DAYS[2]])
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_backlog_transitions (item_id, from_status, to_status, at, actor, actor_name, note) "
                     "VALUES (?, 'VERIFIED', 'REGRESSION', ?, 'agent', 'evaluator', 'recurred on 2026-11-19')",
                     (a, "2026-11-19T16:10:00+05:30"))
    facts = weekly.compute(WEEK)
    assert [r["id"] for r in facts["recurring"]] == [a] and facts["recurring"][0]["sessions"] == [DAYS[0], DAYS[1], DAYS[3]]
    assert b not in [r["id"] for r in facts["recurring"]]
    assert [c["id"] for c in facts["chronic"]] == [a] and len(facts["chronic"][0]["weeks"]) == 3
    assert facts["chronic"][0]["occurrences"] == 5
    assert [r["id"] for r in facts["regressions"]] == [a]


def test_week_with_two_weeks_of_evidence_is_recurring_but_not_chronic():
    a = _item("gate", "P1", ["2026-11-11", DAYS[0], DAYS[1]])
    facts = weekly.compute(WEEK)
    assert [r["id"] for r in facts["recurring"]] == [a] and facts["chronic"] == []


def test_throughput_counts_the_transitions_in_the_window_only():
    a = _item("gate", "P1", [DAYS[0]])
    with store.write_tx() as conn:
        for to, at in (("APPROVED", "2026-11-17T10:00:00+05:30"), ("PROMOTED", "2026-11-18T17:00:00+05:30"),
                       ("FIX_FAILED", "2026-11-19T11:00:00+05:30"), ("APPROVED", "2026-11-25T10:00:00+05:30")):
            conn.execute("INSERT INTO ci_backlog_transitions (item_id, from_status, to_status, at, actor, actor_name) "
                         "VALUES (?, 'X', ?, ?, 'operator', 'jag')", (a, to, at))
        conn.execute("INSERT INTO ci_changes (tag, kind, at, rolled_back) VALUES ('v5.3.1','ROLLBACK',?,1)",
                     ("2026-11-19T18:00:00+05:30",))
    t = weekly.compute(WEEK)["throughput"]
    assert t == {"proposed": 1, "approved": 1, "promoted": 1, "fix_failed": 1, "regression": 0, "verified": 0,
                 "rollbacks": 1}


def test_noise_precision_flapping_and_rejections():
    a = _item("gate", "P1", [DAYS[0]])
    with store.write_tx() as conn:
        for i, (linked, flaps) in enumerate(((a, 0), (a, 0), (a, 4), (None, 0))):
            conn.execute("INSERT INTO ci_incidents (fingerprint, session_date, severity, category, workflow, title, "
                         "status, first_seen_at, last_seen_at, flap_count, backlog_item_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (f"LIVE|x{i}", DAYS[1], "P1", "R", "topology", "t", "RESOLVED", f"{DAYS[1]}T10:00:00+05:30",
                          f"{DAYS[1]}T10:05:00+05:30", flaps, linked))
        for note in ("Not a defect: expected", "accepted risk for now", "duplicate of CI-0001", "meh"):
            conn.execute("INSERT INTO ci_backlog_transitions (item_id, from_status, to_status, at, actor, actor_name, note) "
                         "VALUES (?, 'PROPOSED', 'REJECTED', ?, 'operator', 'jag', ?)", (a, "2026-11-18T10:00:00+05:30", note))
    n = weekly.compute(WEEK)["noise"]
    assert n["incidents"] == 4 and n["alert_precision_pct"] == 75.0 and n["flapping_incidents"] == 1
    assert n["rejections_by_reason"] == {"not a defect": 1, "accepted risk": 1, "duplicate": 1, "other": 1}


def test_alert_lag_from_incident_open_to_first_alert():
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_incidents (fingerprint, session_date, severity, category, workflow, title, status, "
                     "first_seen_at, last_seen_at) VALUES ('LIVE|lag',?,'P1','R','topology','t','OPEN',?,?)",
                     (DAYS[1], f"{DAYS[1]}T10:00:00+05:30", f"{DAYS[1]}T10:01:00+05:30"))
    notify.notify("incident.new", "P1", "LIVE|lag", "t", "b", now=datetime(2026, 11, 17, 10, 0, 20, tzinfo=IST))
    d = weekly.compute(WEEK)["detection"]
    assert d["alert_lag_s"] == {"mean": 20.0, "max": 20.0, "incidents": 1}
    assert d["mttd"]["status"] == "not_measured"


def test_unmeasurable_things_are_declared_not_guessed():
    facts = weekly.compute(WEEK)
    assert facts["decision_metrics"]["status"] == "not_measured"
    assert facts["noise"]["log_noise"]["status"] == "not_measured"
    assert facts["reliability"]["mean_burn_pct"] is None and facts["coverage"]["evaluated"] == 0


def test_market_outcomes_are_labelled_and_kept_apart_from_quality_metrics():
    _build_week()
    facts = weekly.compute(WEEK)
    mo = facts["market_outcomes"]
    assert mo["label"] == "decision outcome, not an engineering metric"
    assert mo["by_workflow"]["go_paper"][DAYS[3]] == {"trades": 2, "net_pnl_inr": 40.0}
    assert "net_pnl_inr" not in json.dumps({k: v for k, v in facts.items() if k != "market_outcomes"})


def test_postmortem_triggers_cover_burn_chain_silence_restart_rollback_and_p1_items():
    _build_week()
    a = _item("gate", "P1", [DAYS[1]])
    _item("minor", "P2", [DAYS[1]])
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_changes (tag, kind, at, rolled_back) VALUES ('v5.3.9','ROLLBACK',?,1)",
                     ("2026-11-19T18:00:00+05:30",))
    majors = weekly.compute(WEEK)["major_incidents"]
    ids = [m["id"] for m in majors if "id" in m]
    assert ids == [a]                                              # the P2 item has no postmortem of its own
    flags = {(m["window_flag"]["trigger"]) for m in majors if "window_flag" in m}
    assert flags == {"readiness_burn", "watchdog_restart", "chain_silence", "rollback"}
    burn = [m["window_flag"] for m in majors if m.get("window_flag", {}).get("trigger") == "readiness_burn"]
    assert burn == [{"trigger": "readiness_burn", "session": DAYS[3], "burn_pct": 1.39}]   # only Thursday is above 1%


def test_trend_needs_two_prior_weeks_then_compares_with_their_mean():
    _build_week()
    assert weekly.compute(WEEK)["trend"]["status"] == "insufficient history"
    with store.write_tx() as conn:
        for wk, end, burn in (("2026-W45", "2026-11-06", 1.0), ("2026-W46", "2026-11-13", 2.0)):
            conn.execute("INSERT INTO ci_weekly_reports (week, window_start, window_end, generated_at, facts_json) "
                         "VALUES (?,?,?,?,?)", (wk, "x", end, "x", json.dumps(
                             {"reliability": {"mean_burn_pct": burn, "worst_burn_pct": burn},
                              "workflow_matrix": {"overall_pass_rate_pct": 80.0}, "noise": {"alert_precision_pct": None}})))
    tr = weekly.compute(WEEK)["trend"]
    assert tr["status"] == "ok" and tr["prior_weeks"] == 2
    assert tr["metrics"]["reliability.mean_burn_pct"] == {"now": 0.56, "prior_mean": 1.5, "delta": -0.94, "weeks": 2}
    assert tr["metrics"]["noise.alert_precision_pct"] == {"status": "insufficient history"}


# --------------------------------------------------------------------------- narrative grounding

def _facts():
    _build_week()
    _item("gate", "P1", [DAYS[1]])
    return weekly.compute(WEEK)


def test_validator_accepts_text_made_only_of_fact_numbers_dates_and_ids():
    facts = _facts()
    cov = facts["coverage"]
    ok = (f"In {facts['week']}, {cov['evaluated']} of {cov['trading_days']} trading days were evaluated. "
          f"Worst readiness burn was {facts['reliability']['worst_burn_pct']} percent on {DAYS[3]}. See CI-0001.")
    assert postmortem.validate_narrative(ok, facts) == []


@pytest.mark.parametrize("text,needle", [
    ("Burn was 7.5 percent this week.", "number 7.5"),
    ("We evaluated 777 trading days.", "number 777"),
    ("It happened on 2026-11-03.", "date/week 2026-11-03"),
    ("See CI-0042 for details.", "item id CI-0042"),
    ("", "empty"),
    ("x" * 2000, "longer than"),
])
def test_validator_rejects_invented_numbers_dates_ids_and_empty_or_long_text(text, needle):
    problems = postmortem.validate_narrative(text, _facts())
    assert any(needle in p for p in problems), problems


def test_the_template_fallback_always_passes_its_own_validator():
    facts = _facts()
    assert postmortem.validate_narrative(postmortem.template_narrative(facts), facts) == []
    empty = weekly.compute("2026-W40")
    assert postmortem.validate_narrative(postmortem.template_narrative(empty), empty) == []


class FakeNarrator(LLMProvider):
    name = "fake"
    remote = False
    capabilities = Capabilities(True, True, True)
    TEXT = ""
    HEALTHY = True

    def healthcheck(self):
        return Health(FakeNarrator.HEALTHY, "ok")

    def generate(self, prompt, *, cwd=None, timeout_s=300):
        FakeNarrator.prompt = prompt
        return GenerateResult(text=FakeNarrator.TEXT)


@pytest.fixture
def narrator():
    registry.register("fake", lambda m, c: FakeNarrator(m, c), Capabilities(True, True, True), remote=False)
    registry.register("fake_remote", lambda m, c: FakeNarrator(m, c), Capabilities(True, True, True), remote=True)
    FakeNarrator.HEALTHY = True
    yield FakeNarrator
    registry.unregister("fake")
    registry.unregister("fake_remote")


def _settings(provider="fake", fallback=(), allow_remote=True, cap=0):
    return Settings(allow_remote=allow_remote,
                    roles={"planner": RoleConfig("fake", "m", 60, 0, []), "fixer": RoleConfig("fake", "m", 60, 0, []),
                           "narrator": RoleConfig(provider, "m", 60, cap, list(fallback))}, providers={})


def test_a_grounded_draft_is_used_and_an_ungrounded_one_falls_back_to_the_template(narrator):
    facts = _facts()
    narrator.TEXT = f"In {facts['week']} {facts['coverage']['evaluated']} trading days were evaluated."
    text, source, _ = postmortem.narrate(facts, _settings())
    assert source == "fake/m" and text == narrator.TEXT
    narrator.TEXT = "Burn reached 42.5 percent."
    text, source, notes = postmortem.narrate(facts, _settings())
    assert source == "template" and text == postmortem.template_narrative(facts)
    assert "rejected" in notes[0]
    with store.connection() as conn:
        statuses = [r["status"] for r in conn.execute("SELECT status FROM ci_agent_runs ORDER BY run_id")]
    assert statuses == ["OK", "INVALID"]


def test_narrator_unavailable_remote_blocked_or_capped_uses_the_template(narrator):
    facts = _facts()
    narrator.HEALTHY = False
    assert postmortem.narrate(facts, _settings())[1] == "template"
    narrator.HEALTHY = True
    assert postmortem.narrate(facts, _settings("fake_remote", allow_remote=False))[1] == "template"
    narrator.TEXT = f"{facts['week']} was evaluated."
    assert postmortem.narrate(facts, _settings(cap=1))[1] == "fake/m"
    text, source, notes = postmortem.narrate(facts, _settings(cap=1))
    assert source == "template" and "weekly cap" in notes[0]


def test_the_prompt_sent_out_has_secrets_redacted(narrator):
    facts = _facts()
    facts["secret"] = "access_token=abcdef0123456789abcdef0123456789abcdef01"
    narrator.TEXT = f"{facts['week']} done."
    postmortem.narrate(facts, _settings())
    assert "abcdef0123456789abcdef0123456789abcdef01" not in narrator.prompt


# --------------------------------------------------------------------------- generate, review, lessons

def _closed_item(key="gate", test_plan="Add tests/test_gate_wait.py::test_wait asserting p50 under 5s",
                 status="PROMOTED", sev="P1"):
    item = _item(key, sev, [DAYS[0]])
    with store.write_tx() as conn:
        conn.execute("UPDATE ci_backlog_items SET status=?, root_cause=?, test_plan=? WHERE id=?",
                     (status, "the rate gate serialises every chain fetch", test_plan, item))
    return item


def _repo(tmp_path, with_test=True):
    (tmp_path / "tests").mkdir(parents=True, exist_ok=True)
    (tmp_path / "scripts").mkdir(exist_ok=True)
    (tmp_path / "scripts" / "promote.sh").write_text("REQUIRED_RELIABILITY_TESTS=(\n  tests/test_readiness.py\n)\n")
    if with_test:
        (tmp_path / "tests" / "test_gate_wait.py").write_text("def test_wait():\n    assert True\n")
    return tmp_path


def test_lessons_need_a_named_prevention_and_become_active_only_after_review(tmp_path):
    repo = _repo(tmp_path)
    item = _closed_item()
    open_item = _closed_item(key="other", test_plan="make it better")
    assert sorted(lessons.create_for_closed(WEEK)) == sorted([item, open_item])
    assert lessons.create_for_closed(WEEK) == []                              # idempotent
    rows = {r["item_id"]: r for r in lessons.list_lessons()}
    assert rows[item]["status"] == "DRAFT" and rows[item]["prevention_ref"] == "tests/test_gate_wait.py::test_wait"
    assert rows[open_item]["status"] == "OPEN" and rows[open_item]["prevention_ref"] is None
    assert lessons.for_planner(backlog.get_item(item)) == []                  # DRAFT is not carried forward
    postmortem.generate(WEEK, settings=_settings(), build=registry.build, write=False, root=repo, send_notification=False)
    assert lessons.activate_reviewed(WEEK, root=repo) == [item]
    got = lessons.for_planner(backlog.get_item(item))
    assert len(got) == 1 and "tests/test_gate_wait.py::test_wait" in got[0] and "rate gate" in got[0]


def test_only_closed_p0_p1_items_with_a_root_cause_make_lessons():
    _closed_item(status="PROPOSED", key="a")
    _closed_item(sev="P2", key="b")
    item = _item("c", "P1", [DAYS[0]])
    with store.write_tx() as conn:
        conn.execute("UPDATE ci_backlog_items SET status='PROMOTED' WHERE id=?", (item,))    # no root cause
    assert lessons.create_for_closed(WEEK) == []


def test_set_prevention_accepts_a_test_runbook_or_gate_and_rejects_prose(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(config, "DEV_DIR", repo)
    item = _closed_item(test_plan="improve it")
    lessons.create_for_closed(WEEK)
    with pytest.raises(ValueError):
        lessons.set_prevention(item, "be careful", "be careful next time", operator="jag")
    with pytest.raises(ValueError):
        lessons.set_prevention(item, "x", "tests/test_gate_wait.py", operator="")
    lessons.set_prevention(item, "gate wait test", "tests/test_gate_wait.py", operator="jag")
    assert lessons.list_lessons()[0]["status"] == "DRAFT"
    (repo / "tests" / "test_readiness.py").write_text("def test_x():\n    pass\n")
    lessons.set_prevention(item, "gate", "tests/test_readiness.py", operator="jag")      # a current gate
    assert lessons.check_one("tests/test_readiness.py", repo) == (
        True, "tests/test_readiness.py exists and is in REQUIRED_RELIABILITY_TESTS")
    lessons.set_prevention(item, "runbook", "docs/runbooks/chain-gate.md", operator="jag")
    assert lessons.check_one("docs/runbooks/chain-gate.md", repo)[0] is False          # named but not written


def test_lessons_whose_prevention_disappears_become_stale(tmp_path):
    repo = _repo(tmp_path)
    item = _closed_item()
    lessons.create_for_closed(WEEK)
    assert lessons.recheck(repo) == []
    (repo / "tests" / "test_gate_wait.py").write_text("def test_other():\n    pass\n")    # the named test is gone
    assert lessons.recheck(repo) == [item]
    row = lessons.list_lessons()[0]
    assert row["status"] == "STALE" and "test_wait is not defined" in row["check_detail"]
    assert lessons.check_one("tests/missing.py", repo) == (False, "'tests/missing.py' is not a test, runbook or current gate")
    (repo / "tests" / "test_gate_wait.py").unlink()
    assert lessons.check_one("tests/test_gate_wait.py", repo) == (False, "tests/test_gate_wait.py no longer exists")


def test_generate_stores_a_draft_review_needs_a_named_operator_and_rebuild_resets_it(narrator, tmp_path):
    repo = _repo(tmp_path)
    _build_week()
    out = postmortem.generate(WEEK, settings=_settings("nope"), write=False, root=repo, send_notification=False)
    assert out["source"] == "template"                                    # unknown provider: template, not a crash
    rep = postmortem.get_report(WEEK)
    assert rep["status"] == "DRAFT" and rep["reviewed_by"] is None and rep["facts"]["week"] == WEEK
    for bad in ("", "agent", "SYSTEM"):
        with pytest.raises(ValueError):
            postmortem.review(WEEK, bad)
    with pytest.raises(ValueError):
        postmortem.review("2026-W40", "jag")
    res = postmortem.review(WEEK, "jag", root=repo)
    assert res["reviewed_by"] == "jag" and postmortem.get_report(WEEK)["status"] == "REVIEWED"
    postmortem.generate(WEEK, settings=_settings("nope"), write=False, root=repo, send_notification=False)
    again = postmortem.get_report(WEEK)
    assert again["status"] == "DRAFT" and again["reviewed_by"] is None       # a rebuild must be reviewed again
    assert [r["week"] for r in postmortem.list_reports()] == [WEEK]


def test_generate_writes_the_markdown_with_every_section_and_notifies(narrator, tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    monkeypatch.setattr(postmortem, "report_dir", lambda: tmp_path / "docs")
    monkeypatch.setattr(postmortem, "json_dir", lambda: tmp_path / "json")
    _build_week()
    _closed_item()
    narrator.TEXT = f"{WEEK} narrative."
    out = postmortem.generate(WEEK, settings=_settings(), write=True, root=repo)
    md = Path(out["report_path"]).read_text()
    for heading in ("# Weekly postmortem 2026-W47 (DRAFT)", "## Narrative (draft)", "## Quality metrics",
                    "### Workflow health matrix", "## Recurring and chronic issues", "## Noise",
                    "## Market outcomes (decision outcome, not an engineering metric)", "## Postmortems", "## Lessons"):
        assert heading in md, heading
    assert (tmp_path / "json" / f"{WEEK}.json").is_file()
    assert [r["event_type"] for r in notify.list_inbox()][:1] == ["weekly.ready"]
    assert "Window-level triggers" in md and "readiness_burn" in md
    section = [s for s in out["sections"] if s["id"] != "window"][0]
    assert section["root_cause"] == "the rate gate serialises every chain fetch"
    assert section["impact"]["sessions"] == [DAYS[0]] and section["detection"]["note"] == "post-session finding only"
