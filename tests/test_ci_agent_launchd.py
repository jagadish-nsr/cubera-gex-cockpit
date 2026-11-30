"""launchd schedule: it covers every dead-man deadline, the plists are valid, install is idempotent and quiet in a dry run."""
from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path
from types import SimpleNamespace

from app.ci_agent import deadman, launchd

ROOT = Path("/repo")
LOGS = Path("/logs")


def test_the_schedule_covers_every_dead_man_deadline_before_it_fires():
    assert launchd.coverage_problems() == []
    names = {s.name for s in launchd.SPECS}
    assert {"monitor", "deadman", "eval-close", "eval-eod", "weekly", "monthly", "digest-intraday", "canary"} <= names


def test_a_job_scheduled_after_its_deadline_is_reported(monkeypatch):
    monkeypatch.setattr(deadman, "JOB_DEADLINES", (("eval-close", "session", (16, 0)),))
    assert launchd.coverage_problems() == ["eval-close: scheduled (16, 5) is not before its dead-man deadline (16, 0)"]
    monkeypatch.setattr(deadman, "JOB_DEADLINES", (("eval-close", "session", (16, 30)), ("ghost", "session", (9, 0))))
    assert launchd.coverage_problems() == ["ghost: no scheduled launchd entry"]


def test_plists_are_valid_and_point_at_the_dev_tree_scripts():
    for spec in launchd.SPECS:
        d = plistlib.loads(launchd.plist_bytes(spec, python="/usr/bin/python3", root=ROOT, log_dir=LOGS))
        assert d["Label"] == "com.jagadish.cubera-ci-" + spec.name
        py, script, *rest = d["ProgramArguments"]
        assert py == "/usr/bin/python3" and script == f"/repo/scripts/{spec.script}" and tuple(rest) == spec.args
        assert d["WorkingDirectory"] == "/repo" and d["StandardOutPath"] == f"/logs/{spec.name}.log"
        assert ("StartCalendarInterval" in d) != ("StartInterval" in d)           # exactly one trigger
        assert "ANTHROPIC" not in str(d) and "TOKEN" not in str(d)                # no secret ever lands in a plist


def test_weekday_saturday_and_daily_calendars():
    by = {s.name: launchd.calendar(s) for s in launchd.SPECS}
    assert [e["Weekday"] for e in by["eval-close"]] == [1, 2, 3, 4, 5] and by["eval-close"][0]["Hour"] == 16
    assert by["weekly"] == [{"Weekday": 6, "Hour": 10, "Minute": 0}]
    assert by["canary"] == [{"Hour": 22, "Minute": 0}]                          # every day: no Weekday key
    assert by["deadman"] is None


def test_the_monitor_restarts_only_after_a_crash_and_the_dead_man_runs_from_load():
    mon = launchd.render(next(s for s in launchd.SPECS if s.name == "monitor"), python="p", root=ROOT, log_dir=LOGS)
    assert mon["KeepAlive"] == {"SuccessfulExit": False} and mon["ThrottleInterval"] == 30
    dm = launchd.render(next(s for s in launchd.SPECS if s.name == "deadman"), python="p", root=ROOT, log_dir=LOGS)
    assert dm["StartInterval"] == 120 and dm["RunAtLoad"] is True and "KeepAlive" not in dm


def test_monthly_asks_for_the_first_trading_day_instead_of_assuming_it():
    monthly = next(s for s in launchd.SPECS if s.name == "monthly")
    assert "--if-first-trading-day" in monthly.args and monthly.days == launchd.WEEKDAYS


class FakeLaunchctl:
    def __init__(self, fail_bootstrap=False):
        self.calls, self.fail = [], fail_bootstrap

    def __call__(self, cmd):
        self.calls.append(cmd)
        bad = self.fail and cmd[1] == "bootstrap"
        return SimpleNamespace(returncode=1 if bad else 0, stdout="", stderr="Bootstrap failed: 5" if bad else "")


def test_dry_run_writes_and_runs_nothing(tmp_path):
    lc = FakeLaunchctl()
    res = launchd.install(root=ROOT, python="p", agents_dir=tmp_path / "agents", log_dir=tmp_path / "logs", uid=501,
                          dry_run=True, run=lc)
    assert lc.calls == [] and not (tmp_path / "agents").exists() and not (tmp_path / "logs").exists()
    assert len(res.actions) == 2 * len(launchd.SPECS)


def test_install_writes_each_plist_and_replaces_a_loaded_job(tmp_path):
    lc = FakeLaunchctl()
    res = launchd.install(root=ROOT, python="p", agents_dir=tmp_path / "agents", log_dir=tmp_path / "logs", uid=501,
                          run=lc, only=["deadman", "weekly"])
    assert sorted(p.name for p in (tmp_path / "agents").iterdir()) == [
        "com.jagadish.cubera-ci-deadman.plist", "com.jagadish.cubera-ci-weekly.plist"]
    assert (tmp_path / "logs").is_dir() and res.errors == []
    verbs = [c[1] for c in lc.calls]
    assert verbs == ["bootout", "bootstrap", "bootout", "bootstrap"]            # bootout first: idempotent re-install
    assert lc.calls[0][2] == "gui/501/com.jagadish.cubera-ci-deadman"


def test_a_failed_bootstrap_is_reported_not_swallowed(tmp_path):
    res = launchd.install(root=ROOT, python="p", agents_dir=tmp_path, log_dir=tmp_path, uid=1,
                          run=FakeLaunchctl(fail_bootstrap=True), only=["deadman"])
    assert res.errors and "Bootstrap failed" in res.errors[0]


def test_uninstall_removes_plists_and_status_reports_loaded_state(tmp_path):
    lc = FakeLaunchctl()
    launchd.install(root=ROOT, python="p", agents_dir=tmp_path, log_dir=tmp_path, uid=1, run=lc, only=["canary"])
    rows = launchd.status(agents_dir=tmp_path, uid=1, run=lc)
    canary = next(r for r in rows if r["job"] == "canary")
    assert canary["installed"] is True and canary["loaded"] is True
    assert next(r for r in rows if r["job"] == "weekly")["installed"] is False
    launchd.uninstall(agents_dir=tmp_path, uid=1, run=lc)
    assert list(tmp_path.glob("*.plist")) == []


def test_the_installer_script_plan_runs_and_refuses_a_foreign_zone(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    plan = subprocess.run(["/usr/bin/python3", str(root / "scripts" / "setup_ci_agent_launchd.py"), "plan"],
                          capture_output=True, text=True, cwd=root)
    assert plan.returncode == 0 and "eval-close" in plan.stdout and "Mon-Fri" in plan.stdout
    monkeypatch.setattr(launchd, "zone_ok", lambda: False)
    from scripts import setup_ci_agent_launchd as cli
    assert cli.main(["install", "--dry-run"]) == 1
    assert cli.main(["install", "--dry-run", "--allow-non-ist"]) == 0
