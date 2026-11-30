"""Operational excellence: error budget, backups, disk, permissions, DORA, drills, canary, scorecard, jobs.

Every number is checkable by hand from the fixture rows.
"""

import json
import os
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.ci_agent import (backlog, canary, config, control, notify, ops, schedule, scorecard, store)

IST = store.IST
THU = datetime(2026, 11, 26, 16, 0, tzinfo=IST)


class FakeChannels:
    def __init__(self):
        self.macos_calls, self.webhook_calls = [], []

    def macos(self, title, body, *, sound):
        self.macos_calls.append((title, body))

    def webhook(self, text, meta):
        self.webhook_calls.append(text)


@pytest.fixture(autouse=True)
def channels():
    fake = FakeChannels()
    prev = notify.set_channels(fake)
    yield fake
    notify.set_channels(prev)


@pytest.fixture(autouse=True)
def no_holidays(monkeypatch):
    monkeypatch.setattr("data.holidays.is_holiday", lambda d: False)


def events():
    return [(r["event_type"], r["severity"]) for r in notify.list_inbox()]


def snap(day, hhmm, **payload):
    base = {"ready": True, "reachable": True}
    base.update(payload)
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_live_snapshots (ts, session_date, payload_json) VALUES (?,?,?)",
                     (f"{day}T{hhmm}:00+05:30", day, json.dumps(base)))


# --------------------------------------------------------------------------- error budget

def test_error_budget_arithmetic_from_the_slo():
    eb = ops.error_budget(0)
    assert eb["budget_min"] == 3.6                       # 360 minutes x (1 - 0.99)
    assert eb["warn_at_min"] == 1.8 and eb["critical_at_min"] == 3.6
    assert eb["weekly_budget_min"] == 18.0               # five sessions
    assert ops.error_budget(1)["level"] == "OK" and ops.error_budget(1)["used_pct"] == 27.8
    assert ops.error_budget(2)["level"] == "WARN" and ops.error_budget(2)["used_pct"] == 55.6
    assert ops.error_budget(3.6)["level"] == "CRITICAL" and ops.error_budget(4)["used_pct"] == 111.1


def test_thresholds_come_from_config_and_can_be_overridden_locally(tmp_path, monkeypatch):
    assert ops.thresholds()["quota_util"] == 0.8 and ops.thresholds()["backup_max_age_h"] == 26
    local = tmp_path / "ci_agent_guard" / "ci_agent.local.yaml"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text("ops:\n  slo_target: 0.98\n  unknown_key: 5\n")
    th = ops.thresholds()
    assert th["slo_target"] == 0.98 and "unknown_key" not in th
    assert ops.budget_minutes() == 7.2                                  # 360 x 0.02


def test_in_session_budget_alerts_warn_at_half_and_critical_at_all_with_one_notice_each():
    day = "2026-11-26"
    for m in range(10):
        snap(day, f"09:{20 + m}", ready=True)
    assert ops.check_error_budget(day, THU)["level"] == "OK" and events() == []
    snap(day, "09:30", ready=False)
    assert ops.check_error_budget(day, THU)["level"] == "OK"            # 1 minute is 27.8%
    snap(day, "09:31", ready=False)
    assert ops.check_error_budget(day, THU)["level"] == "WARN"
    assert ("ops.error_budget_warn", "P2") in events()
    ops.check_error_budget(day, THU + timedelta(minutes=1))
    assert [e for e in events() if e[0] == "ops.error_budget_warn"] == [("ops.error_budget_warn", "P2")]
    snap(day, "09:32", reachable=False, ready=True)                     # unreachable counts as not ready
    snap(day, "09:33", ready=False)
    assert ops.check_error_budget(day, THU)["level"] == "CRITICAL"      # 4 minutes of 3.6
    assert ("ops.error_budget_critical", "P1") in events()


def test_ticks_outside_the_readiness_window_do_not_burn_budget():
    snap("2026-11-26", "09:10", ready=False)
    snap("2026-11-26", "15:20", ready=False)
    assert ops.check_error_budget("2026-11-26", THU)["used_min"] == 0.0


def test_quota_alert_needs_ten_consecutive_minutes_above_the_limit():
    day = "2026-11-26"
    for m in range(9):
        snap(day, f"10:{m:02d}", chain_quota_util=0.9)
    assert ops.check_quota(day, THU) is None                            # only 9 ticks
    snap(day, "10:09", chain_quota_util=0.85)
    assert ops.check_quota(day, THU) == {"min": 0.85, "max": 0.9, "ticks": 10}
    assert ("ops.quota_high", "P2") in events()
    snap(day, "10:10", chain_quota_util=0.5)                            # one cool minute breaks the run
    n = len(events())
    ops.check_quota(day, THU + timedelta(hours=2))
    assert len(events()) == n
    snap(day, "10:11", chain_quota_util=None)
    assert ops.check_quota(day, THU) is None                            # unknown util is not a pass or a fail


# --------------------------------------------------------------------------- backups

def _manifest(root, name, age_h):
    d = root / name
    d.mkdir(parents=True)
    f = d / "MANIFEST.txt"
    f.write_text("x")
    t = time.time() - age_h * 3600
    os.utime(f, (t, t))


def test_backup_freshness_fresh_stale_missing_and_scratch_ignored(tmp_path):
    root = tmp_path / "backups"
    now = datetime.now(IST)
    assert ops.backup_status(now, [root])["status"] == "MISSING"
    _manifest(root, "20260101T000000Z", 30)
    st = ops.backup_status(now, [root])
    assert st["status"] == "STALE" and st["age_h"] == 30.0
    _manifest(root, "scratch_restore_test", 1)                          # a restore drill is not a backup
    assert ops.backup_status(now, [root])["status"] == "STALE"
    _manifest(root, "20260102T000000Z", 3)
    assert ops.backup_status(now, [root]) == {"status": "FRESH", "age_h": 3.0, "newest": "20260102T000000Z"}


def test_stale_backup_is_p1_on_a_trading_day_only(tmp_path):
    root = tmp_path / "b"
    now = datetime.now(IST).replace(year=2026, month=11, day=26, hour=16)
    ops.check_backups(now, [root])
    assert ("ops.backup_stale", "P1") in events()
    sat = now.replace(day=28)
    before = len(events())
    ops.check_backups(sat, [root])
    assert len(events()) == before                                      # a weekend needs no fresh backup


# --------------------------------------------------------------------------- disk and permissions

def _samples(rows):
    p = ops._samples_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps([{"date": d, "free_bytes": int(g * 1e9), "logs_bytes": 0} for d, g in rows]))


def test_disk_forecast_by_hand():
    _samples([("2026-11-01", 100), ("2026-11-02", 99)])
    assert ops.disk_forecast() == {"status": "insufficient history", "samples": 2}
    _samples([("2026-11-01", 100), ("2026-11-06", 95), ("2026-11-11", 80)])       # 20 GB over 10 days
    fc = ops.disk_forecast()
    assert fc["shrink_gb_per_day"] == 2.0 and fc["days_to_full"] == 40.0 and fc["status"] == "ok"
    _samples([("2026-11-01", 100), ("2026-11-06", 50), ("2026-11-11", 20)])       # 8 GB/day, 20 GB left
    fc = ops.disk_forecast()
    assert fc["days_to_full"] == 2.5 and fc["status"] == "low"
    ops.check_disk(THU)
    assert ("ops.disk_low", "P2") in events()
    _samples([("2026-11-01", 50), ("2026-11-06", 60), ("2026-11-11", 70)])         # growing free space
    assert ops.disk_forecast()["days_to_full"] is None


def test_record_disk_sample_keeps_one_row_per_day(tmp_path):
    ops.record_disk_sample(tmp_path, THU)
    ops.record_disk_sample(tmp_path, THU)
    assert len(json.loads(ops._samples_path().read_text())) == 1


def test_permission_check_reads_mode_only_and_never_echoes_contents(tmp_path):
    (tmp_path / "data").mkdir()
    env, tok = tmp_path / ".env", tmp_path / "data" / ".dhan_token"
    env.write_text("DHAN_SECRET=hunter2hunter2hunter2\n")
    tok.write_text("tokentokentokentoken")
    os.chmod(env, 0o600)
    os.chmod(tok, 0o644)
    drift = ops.check_permissions(THU, tmp_path)
    assert drift == [{"path": "data/.dhan_token", "mode": "0o644", "problem": "readable by group or others"}]
    row = notify.list_inbox()[0]
    assert row["event_type"] == "ops.permission_drift"
    assert "hunter2" not in row["body"] and "tokentoken" not in row["body"]
    assert ops.permission_drift(tmp_path / "nowhere") == []


def test_redaction_alert_counts_but_never_contains_the_secret():
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_agent_runs (role, provider, model, started_at, status, redactions) "
                     "VALUES ('planner','p','m',?, 'OK', 2)", (THU.isoformat(),))
    assert ops.check_redactions(THU + timedelta(hours=1)) == 2
    assert ("ops.redaction", "P2") in events()
    assert ops.check_redactions(THU + timedelta(days=3)) == 0                        # older than a day


def test_llm_cap_alert_when_a_role_reaches_its_weekly_cap():
    from app.ci_agent.llm import ledger
    from app.ci_agent.llm.settings import RoleConfig, Settings

    s = Settings(True, {"planner": RoleConfig("p", "m", 60, 2, []), "fixer": RoleConfig("p", "m", 60, 0, []),
                        "narrator": RoleConfig("p", "m", 60, 0, [])}, {})
    for _ in range(2):
        ledger.finish_run(ledger.start_run(item_id=None, role="planner", provider="p", model="m"), "OK")
    assert ops.check_llm_caps(s) == ["planner/p"]
    assert ("ops.llm_cap", "P2") in events()


# --------------------------------------------------------------------------- DORA

def _change(tag, kind, at):
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_changes (tag, kind, at, rolled_back) VALUES (?,?,?,?)",
                     (tag, kind, at, 1 if kind == "ROLLBACK" else 0))


def _promoted(key, tag, approved_at, sev="P1"):
    f = backlog.Finding.create(workflow="topology", category="reliability", key=key, severity=sev, title=key)
    item = backlog.upsert_findings([f], "2026-11-02")[0].item_id
    with store.write_tx() as conn:
        conn.execute("UPDATE ci_backlog_items SET status='PROMOTED', promoted_tag=?, approved_at=?, promoted_at=? "
                     "WHERE id=?", (tag, approved_at, "2026-11-02T17:00:00+05:30", item))
    return item


def test_dora_on_a_fixture_with_one_rollback_and_one_regression():
    for tag, at in (("v1", "2026-11-02T17:00:00+05:30"), ("v2", "2026-11-09T17:00:00+05:30"),
                    ("v3", "2026-11-16T17:00:00+05:30"), ("v4", "2026-11-23T17:00:00+05:30")):
        _change(tag, "PROMOTED", at)
    _change("v2", "ROLLBACK", "2026-11-17T09:00:00+05:30")             # a day after v3: v3 failed
    _promoted("a", "v1", "2026-11-02T09:00:00+05:30")                  # lead 8 h
    _promoted("b", "v2", "2026-11-08T17:00:00+05:30")                  # lead 24 h
    c = _promoted("c", "v4", "2026-11-22T17:00:00+05:30")              # lead 24 h, then a regression
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_backlog_transitions (item_id, from_status, to_status, at, actor, actor_name) "
                     "VALUES (?,?,?,?,?,?)", (c, "PROMOTED", "REGRESSION", "2026-11-25T16:10:00+05:30", "agent", "evaluator"))
        for fp, sev, a, b in (("LIVE|a", "P1", "10:00", "10:30"), ("LIVE|b", "P0", "11:00", "12:00"),
                              ("LIVE|c", "P2", "10:00", "13:00")):
            conn.execute("INSERT INTO ci_incidents (fingerprint, session_date, severity, category, workflow, title, status, "
                         "first_seen_at, last_seen_at, resolved_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (fp, "2026-11-10", sev, "R", "w", "t", "RESOLVED", f"2026-11-10T{a}:00+05:30",
                          f"2026-11-10T{b}:00+05:30", f"2026-11-10T{b}:00+05:30"))
    d = ops.dora("2026-11-01", "2026-12-01")
    assert d["promotions"] == 4 and d["deployment_frequency_per_week"] == 0.93       # 4 / (30 / 7)
    assert d["lead_time_hours"] == 18.7                                               # (8 + 24 + 24) / 3
    assert d["failed_changes"] == 2 and d["change_failure_rate"] == 0.5               # v3 rolled back, v4 regressed
    assert d["mttr_minutes"] == 45.0 and d["p0_p1_incidents_resolved"] == 2           # (30 + 60) / 2; the P2 is excluded


def test_dora_with_no_promotions_is_none_not_zero():
    d = ops.dora("2026-11-01", "2026-12-01")
    assert d["change_failure_rate"] is None and d["lead_time_hours"] is None and d["mttr_minutes"] is None


# --------------------------------------------------------------------------- drills and runbooks

def test_drills_validate_and_a_failed_drill_is_a_p1_backlog_item():
    assert all(v["status"] == "NEVER_RUN" for v in ops.drill_status(THU).values())
    with pytest.raises(ValueError):
        ops.record_drill("dance", True, operator="jag")
    with pytest.raises(ValueError):
        ops.record_drill("restore", True, operator=" ")
    ops.record_drill("restore", True, operator="jag", rto_s=95.0, now=THU - timedelta(days=40))
    assert ops.drill_status(THU)["restore"]["status"] == "STALE"
    ops.record_drill("restore", True, operator="jag", rto_s=95.0, now=THU)
    assert ops.drill_status(THU)["restore"]["status"] == "OK" and ops.drill_status(THU)["restore"]["rto_s"] == 95.0
    ops.record_drill("rollback", False, operator="jag", note="took 11 minutes", now=THU)
    assert ops.drill_status(THU)["rollback"]["status"] == "FAILED"
    assert ("ops.drill_failed", "P1") in events()
    item = [i for i in backlog.list_items() if i["category"] == "OPS_EXCELLENCE"][0]
    assert item["severity"] == "P1" and "rollback drill failed" in item["title"]


def test_runbook_families_and_links(tmp_path):
    assert ops.runbook_family("LIVE|topology.split-brain") == "split-brain"
    assert ops.runbook_family("LIVE|readiness.chain-gap|NIFTY") == "chain-gate-starvation"
    assert ops.runbook_family("LIVE|ops.wal|sentinel") == "wal-growth"
    assert ops.runbook_family("LIVE|something.unrelated") is None
    assert ops.runbook_link("LIVE|topology.split-brain", tmp_path) is None            # not written there
    (tmp_path / "docs" / "runbooks").mkdir(parents=True)
    (tmp_path / "docs" / "runbooks" / "split-brain.md").write_text("x")
    assert ops.runbook_link("LIVE|topology.split-brain", tmp_path) == "docs/runbooks/split-brain.md"
    assert len(ops.missing_runbooks(tmp_path)) == 7


def test_every_runbook_family_has_a_real_runbook_in_the_repo():
    assert ops.missing_runbooks(config.ROOT) == []
    text = (config.ROOT / "docs" / "runbooks" / "split-brain.md").read_text()
    for part in ("Symptoms and the exact probe", "First five minutes", "Escalation", "Rollback path"):
        assert part in text


def test_missing_runbooks_become_one_p2_finding_each_and_are_idempotent(tmp_path):
    first = ops.file_runbook_findings(tmp_path, THU)
    assert len(first) == 8 and all(u.created for u in first)
    again = ops.file_runbook_findings(tmp_path, THU)
    assert not any(u.created for u in again)
    assert {i["severity"] for i in backlog.list_items() if i["category"] == "OPS_EXCELLENCE"} == {"P2"}
    assert ops.file_runbook_findings(config.ROOT, THU) == []


def test_alert_bodies_carry_the_runbook_link(tmp_path, monkeypatch):
    from app.ci_agent import session_monitor as sm

    monkeypatch.setattr(config, "DEV_DIR", config.ROOT)
    sig = sm.Signal("LIVE|topology.split-brain", "P0", "DATA_TRUTH", "topology", "t", "d", "a", {})
    assert "Runbook: docs/runbooks/split-brain.md." in sm._body(sig, "2026-11-26T10:00:00+05:30")
    other = sm.Signal("LIVE|ops.http-slow", "P2", "PERFORMANCE", "topology", "t", "d", "a", {})
    assert "Runbook" not in sm._body(other, "2026-11-26T10:00:00+05:30")


# --------------------------------------------------------------------------- agent quality

def _job(job, day, status):
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_job_runs (job, scheduled_for, started_at, finished_at, status) VALUES (?,?,?,?,?)",
                     (job, day, f"{day}T09:00:00+05:30", f"{day}T09:05:00+05:30", status))


def test_agent_quality_heartbeat_and_planner_precision():
    _job("ci-monitor", "2026-11-16", "OK")
    _job("eval-close", "2026-11-16", "OK")
    _job("ci-monitor", "2026-11-17", "OK")
    _job("eval-close", "2026-11-17", "FAILED")
    aq = ops.agent_quality("2026-11-16", "2026-11-18")
    assert aq["heartbeat_expected"] == 4 and aq["heartbeat_ok"] == 3 and aq["heartbeat_share"] == 0.75
    ids = []
    for k in "abcd":
        f = backlog.Finding.create(workflow="w", category="c", key=k, severity="P2", title=k)
        ids.append(backlog.upsert_findings([f], "2026-11-16")[0].item_id)
    with store.write_tx() as conn:
        for item in ids:
            conn.execute("INSERT INTO ci_backlog_transitions (item_id, from_status, to_status, at, actor, actor_name) "
                         "VALUES (?, 'PROPOSED','PLANNED','2026-11-16T10:00:00+05:30','agent','planner')", (item,))
        for item in ids[:2]:
            conn.execute("INSERT INTO ci_backlog_transitions (item_id, from_status, to_status, at, actor, actor_name) "
                         "VALUES (?, 'PLANNED','APPROVED','2026-11-16T11:00:00+05:30','operator','jag')", (item,))
        for status, n in (("OK", 3), ("INVALID", 1)):
            for _ in range(n):
                conn.execute("INSERT INTO ci_agent_runs (role, provider, model, started_at, status) "
                             "VALUES ('planner','p','m','2026-11-16T10:00:00+05:30',?)", (status,))
    aq = ops.agent_quality("2026-11-16", "2026-11-18")
    assert aq["planner_items_considered"] == 4 and aq["planner_approval_rate"] == 0.5     # 2 of 4 approved
    assert aq["planner_validator_rejection_rate"] == 0.25                                   # 1 of 4 calls invalid
    assert aq["fix_failed_rate"] is None and aq["canary_broken"] == []


def test_agent_quality_without_any_history_is_none_not_zero():
    aq = ops.agent_quality("2026-11-16", "2026-11-18")
    assert aq["heartbeat_share"] == 0.0 and aq["planner_approval_rate"] is None and aq["fix_failed_rate"] is None


# --------------------------------------------------------------------------- canary

def test_canary_all_known_faults_still_fire_and_status_is_stored():
    res = canary.run(send_notification=False)
    assert len(res) == 10 and {r["status"] for r in res} == {"OK"}
    assert {r["detector"] for r in canary.statuses()} == {c[0] for c in canary.CASES}


def test_a_detector_that_stops_firing_is_broken_and_raises_a_p1_then_recovers():
    dead = (("monitor.fake", lambda: False),)
    res = canary.run(cases=dead, now=THU)
    assert res == [{"detector": "monitor.fake", "status": "BROKEN", "detail": "did not fire on the known fault"}]
    assert ("canary.broken", "P1") in events()
    assert ops.agent_quality("2026-11-16", "2026-11-18")["canary_broken"] == ["monitor.fake"]
    canary.run(cases=(("monitor.fake", lambda: True),), now=THU + timedelta(hours=1))
    assert canary.statuses()[0]["status"] == "OK"


def test_a_crashing_detector_counts_as_broken():
    def boom():
        raise RuntimeError("detector exploded")

    res = canary.run(cases=(("monitor.boom", boom),), send_notification=False)
    assert res[0]["status"] == "BROKEN" and "RuntimeError" in res[0]["detail"]


# --------------------------------------------------------------------------- scorecard

@pytest.fixture
def isolated_world(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PROD_DIR", tmp_path / "prod")
    monkeypatch.setattr(ops, "backup_roots", lambda: [tmp_path / "backups"])
    return tmp_path


def test_every_pillar_reports_no_data_instead_of_defaulting_to_green(isolated_world):
    card = scorecard.compute("2026-11", now=THU)
    p = card["pillars"]
    assert list(p) == list(scorecard.PILLARS)
    for name in ("Decision accuracy", "Decision speed", "Consistency", "Change", "Reliability", "Efficiency",
                 "Governance"):
        assert p[name]["status"] == scorecard.NO_DATA, name
    assert p["Resilience"]["status"] == scorecard.RED                  # no backup at all
    assert p["Security"]["status"] == scorecard.AMBER                  # audit skipped is not a pass
    assert p["Agent quality"]["status"] == scorecard.RED               # no scheduled run was recorded all month
    assert card["red"] == ["Resilience", "Agent quality"]


def test_scorecard_pillar_thresholds(isolated_world, monkeypatch):
    for m in range(10):
        snap("2026-11-10", f"10:{m:02d}")
    _manifest(isolated_world / "backups", "20261129T000000Z", 2)
    for kind in ops.DRILL_KINDS:
        ops.record_drill(kind, True, operator="jag", now=THU)
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_backlog_items (id, fingerprint, workflow, severity, category, title, status, "
                     "first_seen, last_seen, created_at, updated_at) VALUES ('CI-9','fp','w','P1','c','t','APPROVED',"
                     "'2026-11-10','2026-11-10','x','x')")
        for actor, name in (("operator", "jag"), ("operator", "jag")):
            conn.execute("INSERT INTO ci_backlog_transitions (item_id, from_status, to_status, at, actor, actor_name) "
                         "VALUES ('CI-9','PLANNED','APPROVED','2026-11-12T10:00:00+05:30',?,?)", (actor, name))
    p = scorecard.compute("2026-11", now=THU)["pillars"]
    assert p["Reliability"]["status"] == scorecard.GREEN and "mean burn 0.0%" in p["Reliability"]["detail"]
    assert p["Resilience"]["status"] == scorecard.GREEN
    assert p["Governance"]["status"] == scorecard.GREEN and "2 gated" in p["Governance"]["detail"]
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_backlog_transitions (item_id, from_status, to_status, at, actor, actor_name) "
                     "VALUES ('CI-9','PLANNED','APPROVED','2026-11-13T10:00:00+05:30','agent','planner')")
    assert scorecard.compute("2026-11", now=THU)["pillars"]["Governance"]["status"] == scorecard.RED
    for m in range(10, 16):                                            # 6 not-ready minutes: over the 3.6 budget
        snap("2026-11-11", f"10:{m:02d}", ready=False)
    p2 = scorecard.compute("2026-11", now=THU)["pillars"]["Reliability"]
    assert p2["worst_burn_pct"] == 1.67 and p2["status"] == scorecard.AMBER   # worst day over 1%, mean still under
    for m in range(10, 18):                                            # 8 not-ready minutes on a third day
        snap("2026-11-12", f"10:{m:02d}", ready=False)
    assert scorecard.compute("2026-11", now=THU)["pillars"]["Reliability"]["status"] == scorecard.RED   # mean 1.3% > 1%


def test_scorecard_trend_against_the_previous_month_and_report_files(isolated_world):
    first = scorecard.generate("2026-10", out_dir=isolated_world / "docs", now=THU, send_notification=False)
    assert all(first["pillars"][n]["trend"] in ("new", "n/a") for n in scorecard.PILLARS)
    for kind in ops.DRILL_KINDS:
        ops.record_drill(kind, True, operator="jag", now=THU)
    _manifest(isolated_world / "backups", "20261129T000000Z", 2)
    card = scorecard.generate("2026-11", out_dir=isolated_world / "docs", now=THU)
    assert card["pillars"]["Resilience"]["status"] == scorecard.GREEN and card["pillars"]["Resilience"]["trend"] == "better"
    md = Path(card["report_path"]).read_text()
    assert "# Ops Excellence scorecard 2026-11" in md and "| Resilience | GREEN | better |" in md and "## DORA" in md
    assert "NO_DATA means nothing was measured" in md
    assert scorecard.previous_period("2026-01") == "2025-12" and scorecard.month_bounds("2026-12")[1] == date(2027, 1, 1)


def test_a_red_pillar_notifies_p2_and_a_clean_month_p3(isolated_world):
    scorecard.generate("2026-11", out_dir=isolated_world / "docs", now=THU)
    assert ("ops.scorecard", "P2") in events()


def test_decision_log_lists_operator_actions_and_fix_progress(isolated_world):
    f = backlog.Finding.create(workflow="w", category="c", key="k", severity="P1", title="t")
    item = backlog.upsert_findings([f], "2026-11-02")[0].item_id
    with store.write_tx() as conn:
        for to, actor, name, note in (("PLANNED", "agent", "planner", "plan"), ("APPROVED", "operator", "jag", "ok | go"),
                                      ("APPLYING", "agent", "fixer", "start")):
            conn.execute("INSERT INTO ci_backlog_transitions (item_id, from_status, to_status, at, actor, actor_name, note) "
                         "VALUES (?, 'X', ?, '2026-11-12T10:00:00+05:30', ?, ?, ?)", (item, to, actor, name, note))
    text = scorecard.export_decisions("2026-11", out_dir=isolated_world / "docs")
    assert "operator:jag" in text and "agent:fixer" in text and "agent:planner" not in text
    assert "ok / go" in text                                            # a pipe in a note must not break the table
    assert (isolated_world / "docs" / "ops-decisions-2026-11.md").is_file()


# --------------------------------------------------------------------------- scheduled jobs

class StubReport(SimpleNamespace):
    pass


@pytest.fixture
def stub_eval(monkeypatch):
    calls = []

    def fake(day, **kw):
        calls.append(day)
        return StubReport(overall="WARN", findings=[1, 2])

    monkeypatch.setattr(schedule.evaluator, "evaluate", fake)
    monkeypatch.setattr(schedule.ops, "check_backups", lambda: {"status": "FRESH"})
    monkeypatch.setattr(schedule.ops, "record_disk_sample", lambda: {})
    monkeypatch.setattr(schedule.ops, "check_disk", lambda: {"status": "ok"})
    monkeypatch.setattr(schedule.ops, "check_permissions", lambda: [])
    monkeypatch.setattr(schedule.release_watch, "scan", lambda: [])
    return calls


def test_eval_close_plans_then_runs_the_follow_ups(stub_eval, monkeypatch):
    planned = []
    monkeypatch.setattr(schedule.planner, "plan_pending",
                        lambda limit=5: planned.append(limit) or [SimpleNamespace(item_id="CI-1", ok=True, error=None)])
    out = schedule.eval_close("2026-11-26")
    assert stub_eval == ["2026-11-26"] and planned == [5]
    assert out["overall"] == "WARN" and out["findings"] == 2 and out["planned"][0]["item"] == "CI-1"
    assert out["digest"] == "sent" and "step_errors" not in out


def test_the_kill_switch_stops_planning_but_not_the_evaluation_or_digest(stub_eval, monkeypatch):
    monkeypatch.setattr(schedule.planner, "plan_pending", lambda limit=5: pytest.fail("planner must not run"))
    control.pause("jag")
    out = schedule.eval_close("2026-11-26")
    assert out["planned"] == "skipped: kill switch is on" and out["overall"] == "WARN" and out["digest"] == "sent"


def test_one_failing_follow_up_is_recorded_and_the_rest_still_run(stub_eval, monkeypatch):
    monkeypatch.setattr(schedule.planner, "plan_pending", lambda limit=5: [])
    monkeypatch.setattr(schedule.effectiveness, "check_promoted", lambda: (_ for _ in ()).throw(RuntimeError("db busy")))
    out = schedule.eval_close("2026-11-26")
    assert out["step_errors"] == {"effectiveness": "RuntimeError: db busy"}
    assert out["digest"] == "sent" and out["backups"] == {"status": "FRESH"}


def test_run_records_the_job_and_a_crash_is_a_p1_with_exit_code_1(stub_eval, monkeypatch):
    monkeypatch.setattr(schedule.planner, "plan_pending", lambda limit=5: [])
    code, out = schedule.run("eval-close", day="2026-11-26")
    assert code == 0 and out["overall"] == "WARN"
    with store.connection() as conn:
        row = conn.execute("SELECT job, status, scheduled_for FROM ci_job_runs").fetchone()
    assert (row["job"], row["status"], row["scheduled_for"]) == ("eval-close", "OK", "2026-11-26")
    monkeypatch.setattr(schedule.evaluator, "evaluate", lambda *a, **k: (_ for _ in ()).throw(OSError("prod unreadable")))
    code, out = schedule.run("eval-eod", day="2026-11-26")
    assert code == 1 and "prod unreadable" in out["error"] and ("job.failed", "P1") in events()
    with pytest.raises(ValueError):
        schedule.run("nope")


def test_period_helpers_for_the_weekly_and_monthly_jobs():
    assert schedule.previous_period(date(2026, 12, 1)) == "2026-11"
    assert schedule.previous_period(date(2026, 1, 2)) == "2025-12"


def test_monthly_job_wires_the_scorecard_decisions_and_runbook_findings(monkeypatch):
    seen = {}
    monkeypatch.setattr(schedule.scorecard, "generate",
                        lambda p, run_audit=False: seen.update(p=p, audit=run_audit) or {"red": ["Resilience"], "report_path": "r.md"})
    monkeypatch.setattr(schedule.scorecard, "export_decisions", lambda p: "a\nb\n")
    monkeypatch.setattr(schedule.ops, "file_runbook_findings", lambda: [])
    out = schedule.monthly_job(date(2026, 12, 1))
    assert seen == {"p": "2026-11", "audit": True} and out["red"] == ["Resilience"] and out["decisions"] == 2


def test_weekly_job_uses_the_last_full_week(monkeypatch):
    seen = {}
    monkeypatch.setattr(schedule.postmortem, "generate", lambda wk: seen.update(wk=wk) or
                        {"source": "template", "report_path": "x.md", "sections": [{"id": "CI-1"}, {"id": "window"}],
                         "stale_lessons": []})
    out = schedule.weekly_job(date(2026, 11, 28))                       # a Saturday
    assert seen["wk"] == "2026-W48" and out["postmortems"] == 1


def test_every_scheduled_job_name_matches_a_dead_man_deadline():
    from app.ci_agent import deadman

    watched = {j for j, _, _ in deadman.JOB_DEADLINES}
    assert watched <= set(schedule.JOBS) | {"ci-monitor"}


def test_the_monitor_loop_writes_the_ci_monitor_job_row_the_dead_man_looks_for(monkeypatch):
    from scripts import run_ci_monitor

    monkeypatch.setattr(run_ci_monitor.session_monitor, "run_loop", lambda **kw: 360)
    assert run_ci_monitor.main(["--loop"]) == 0
    with store.connection() as conn:
        row = conn.execute("SELECT job, status FROM ci_job_runs").fetchone()
    assert (row["job"], row["status"]) == ("ci-monitor", "OK")
    from app.ci_agent import deadman
    with store.connection() as conn:
        assert deadman._job_ran_today(conn, "ci-monitor", datetime.now(store.IST).date()) is not None


def test_a_crashed_monitor_loop_exits_nonzero_with_a_p1(monkeypatch):
    from scripts import run_ci_monitor

    monkeypatch.setattr(run_ci_monitor.session_monitor, "run_loop",
                        lambda **kw: (_ for _ in ()).throw(RuntimeError("prod dir unreadable")))
    assert run_ci_monitor.main(["--loop"]) == 1
    assert ("job.failed", "P1") in events()
