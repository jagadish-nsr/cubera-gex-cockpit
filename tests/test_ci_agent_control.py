"""Kill switch, release watch, dead-man switch, job wrapper, digest and effectiveness checks."""

import json
from datetime import datetime, timedelta

import pytest

from app.ci_agent import (backlog, config, control, deadman, digest, effectiveness, jobs, notify,
                          release_watch, session_monitor, store)

IST = store.IST
THU = datetime(2026, 11, 26, 11, 0, tzinfo=IST)   # live session day
SAT = datetime(2026, 11, 28, 11, 5, tzinfo=IST)


class FakeChannels:
    def __init__(self):
        self.macos_calls, self.webhook_calls = [], []

    def macos(self, title, body, *, sound):
        self.macos_calls.append((title, body, sound))

    def webhook(self, text, meta):
        self.webhook_calls.append(text)


@pytest.fixture
def ch():
    fake = FakeChannels()
    prev = notify.set_channels(fake)
    yield fake
    notify.set_channels(prev)


@pytest.fixture(autouse=True)
def no_holiday_fetch(monkeypatch):
    monkeypatch.setattr("data.holidays.is_holiday", lambda d: False)


def events(ch=None):
    return [(r["event_type"], r["severity"]) for r in notify.list_inbox()]


# --------------------------------------------------------------------------- kill switch

def test_pause_and_resume_need_a_named_operator_and_are_notified(ch):
    with pytest.raises(ValueError):
        control.pause("  ")
    assert not control.is_paused()
    st = control.pause("jagadish", "market is volatile", now=THU)
    assert st["paused"] and st["by"] == "jagadish" and st["reason"] == "market is volatile"
    assert control.is_paused()
    assert ("kill_switch.toggled", "P2") in events()
    control.resume("jagadish", now=THU + timedelta(minutes=5))
    assert not control.is_paused() and control.status() == {"paused": False}


def test_pause_reminder_only_after_a_day_and_only_once_per_day(ch):
    control.pause("jagadish", now=THU)
    assert control.remind_if_long_paused(THU + timedelta(hours=23)) is False
    assert control.remind_if_long_paused(THU + timedelta(hours=25)) is True
    assert control.remind_if_long_paused(THU + timedelta(hours=26)) is False      # inside the cooldown


def test_ensure_not_paused_raises_when_paused():
    control.ensure_not_paused("x")
    control.pause("jagadish")
    with pytest.raises(control.Paused):
        control.ensure_not_paused("planning")


# --------------------------------------------------------------------------- release watch

def _write_log(path, *lines):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        for ln in lines:
            fh.write(ln + "\n")


def test_release_lines_are_parsed_and_junk_ignored():
    ev = release_watch.parse_line("2026-11-26 16:12:09 | PROMOTED | v5.3.176 | PID: 77 | PROD_PORT: 8640")
    assert ev == {"at": "2026-11-26T16:12:09+05:30", "date": "2026-11-26", "kind": "PROMOTED", "tag": "v5.3.176"}
    assert release_watch.parse_line("garbage") is None
    assert release_watch.parse_line("2026-11-26 16:12:09 | ROLLBACK | v5.3.175 | PID: 9")["kind"] == "ROLLBACK"


def _baseline(log):
    """The first scan only records history silently; real events must come after it."""
    _write_log(log, "2026-10-01 10:00:00 | PROMOTED | v5.3.1 | PID: 1")
    assert [e["tag"] for e in release_watch.scan(path=log, now=THU)] == ["v5.3.1"]


def test_history_on_the_first_scan_is_recorded_but_never_announced(ch, tmp_path):
    log = tmp_path / "releases.log"
    _write_log(log, "2026-11-26 09:30:00 | ROLLBACK | v5.3.0 | PID: 1", "2026-11-26 10:30:00 | PROMOTED | v5.3.2 | PID: 2")
    assert len(release_watch.scan(path=log, now=THU)) == 2
    assert events() == []
    with store.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ci_changes").fetchone()[0] == 2


def test_an_old_line_added_later_is_recorded_but_not_announced(ch, tmp_path):
    log = tmp_path / "releases.log"
    _baseline(log)
    _write_log(log, "2026-11-20 10:00:00 | ROLLBACK | v5.3.0 | PID: 1")
    release_watch.scan(path=log, now=THU)
    assert events() == []


def test_rollback_is_p1_and_each_line_is_processed_once(ch, tmp_path):
    log = tmp_path / "releases.log"
    _baseline(log)
    _write_log(log, "2026-11-26 16:30:00 | PROMOTED | v5.3.176 | PID: 1", "2026-11-26 18:00:00 | ROLLBACK | v5.3.175 | PID: 2")
    first = release_watch.scan(path=log, now=THU)
    assert [e["kind"] for e in first] == ["PROMOTED", "ROLLBACK"]
    assert ("release.rollback", "P1") in events()
    assert release_watch.scan(path=log, now=THU) == []                       # offset remembered
    with store.connection() as conn:
        rows = conn.execute("SELECT kind, rolled_back FROM ci_changes ORDER BY id").fetchall()
    assert [(r["kind"], r["rolled_back"]) for r in rows] == [("PROMOTED", 0), ("PROMOTED", 0), ("ROLLBACK", 1)]


def test_promotion_inside_market_hours_is_a_freeze_violation_after_close_is_not(ch, tmp_path):
    log = tmp_path / "releases.log"
    _baseline(log)
    _write_log(log, "2026-11-26 11:30:00 | PROMOTED | v5.3.177 | PID: 1")
    release_watch.scan(path=log, now=THU)
    assert ("release.freeze_violation", "P1") in events()
    notify_count = len(events())
    _write_log(log, "2026-11-26 17:00:00 | PROMOTED | v5.3.178 | PID: 1")
    release_watch.scan(path=log, now=THU)
    assert len(events()) == notify_count                                      # after the close: no alert


def test_first_session_after_promotion_and_the_watch_label(tmp_path):
    assert release_watch.first_session_after("2026-11-26T11:00:00+05:30") == "2026-11-26"   # live that day
    assert release_watch.first_session_after("2026-11-26T17:00:00+05:30") == "2026-11-27"   # after close
    assert release_watch.first_session_after("2026-11-27T17:00:00+05:30") == "2026-11-30"   # skips the weekend
    log = tmp_path / "releases.log"
    _write_log(log, "2026-11-26 17:00:00 | PROMOTED | v5.3.178 | PID: 1")
    release_watch.scan(path=log, now=THU)
    assert "v5.3.178" in release_watch.watch_note("2026-11-27")
    assert release_watch.watch_note("2026-11-30") is None


def test_monitor_labels_a_new_p1_in_the_post_promotion_session(ch, tmp_path):
    log = tmp_path / "releases.log"
    _write_log(log, "2026-11-25 17:00:00 | PROMOTED | v5.3.176 | PID: 1")
    release_watch.scan(path=log, now=THU)
    sig = session_monitor.Signal("LIVE|x", "P1", "RELIABILITY", "topology", "Something broke", "desc", "check it", {})
    body = session_monitor._body(sig, "2026-11-26T10:00:00+05:30", "2026-11-26")
    assert "Post-promotion watch" in body and "v5.3.176" in body
    assert "Post-promotion" not in session_monitor._body(
        session_monitor.Signal("LIVE|y", "P2", "RELIABILITY", "topology", "t", "d", "a", {}), "x", "2026-11-26")


# --------------------------------------------------------------------------- jobs

def test_run_job_records_ok_and_failure_and_notifies_on_failure(ch):
    code, res = jobs.run_job("eval-close", lambda: {"x": 1}, scheduled_for="2026-11-26")
    assert code == 0 and res == {"x": 1}

    def boom():
        raise RuntimeError("db locked")

    code, res = jobs.run_job("weekly", boom)
    assert code == 1 and "db locked" in res["error"]
    runs = jobs.last_runs()
    assert runs["eval-close"][0]["status"] == "OK" and runs["weekly"][0]["status"] == "FAILED"
    assert ("job.failed", "P1") in events()


# --------------------------------------------------------------------------- dead-man

class Sink:
    def __init__(self):
        self.calls = []

    def __call__(self, event, severity, fingerprint, title, body, **kw):
        self.calls.append((event, severity, fingerprint))


def _beat(ts, session_date="2026-11-26"):
    p = session_monitor._heartbeat_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"ts": ts, "at": "x", "tick": 1, "session_date": session_date, "status": "ok"}))


def test_stale_heartbeat_in_session_alerts_and_a_fresh_one_does_not():
    sink = Sink()
    _beat(THU.timestamp() - 400)
    got = deadman.check(THU, send=sink)
    assert ("deadman.monitor_stale", "P1", "DEADMAN|monitor-heartbeat") in sink.calls
    assert any(a["event"] == "deadman.monitor_stale" for a in got)
    sink2 = Sink()
    _beat(THU.timestamp() - 60)
    deadman.check(THU, send=sink2)
    assert not [c for c in sink2.calls if c[0] == "deadman.monitor_stale"]


def test_no_heartbeat_gets_a_start_up_grace_then_alerts():
    sink = Sink()
    deadman.check(datetime(2026, 11, 26, 9, 1, tzinfo=IST), send=sink)
    assert not [c for c in sink.calls if c[0] == "deadman.monitor_stale"]
    deadman.check(datetime(2026, 11, 26, 9, 10, tzinfo=IST), send=sink)
    assert [c for c in sink.calls if c[0] == "deadman.monitor_stale"]


def test_missed_job_alerts_after_the_deadline_only_and_not_on_a_holiday(monkeypatch):
    sink = Sink()
    deadman.check(datetime(2026, 11, 26, 16, 20, tzinfo=IST), send=sink)       # before 16:30
    assert not [c for c in sink.calls if c[1] == "P1" and "eval-close" in c[2]]
    deadman.check(datetime(2026, 11, 26, 16, 31, tzinfo=IST), send=sink)
    assert any("DEADMAN|job|eval-close|2026-11-26" == c[2] for c in sink.calls)
    jobs.run_job("eval-close", lambda: None, now=datetime(2026, 11, 26, 16, 5, tzinfo=IST))
    sink3 = Sink()
    deadman.check(datetime(2026, 11, 26, 16, 40, tzinfo=IST), send=sink3)
    assert not any("eval-close" in c[2] for c in sink3.calls)                    # it ran today
    monkeypatch.setattr("data.holidays.is_holiday", lambda d: d == datetime(2026, 11, 26).date())
    sink4 = Sink()
    deadman.check(datetime(2026, 11, 26, 22, 0, tzinfo=IST), send=sink4)
    assert not any(c[2].startswith("DEADMAN|job|") for c in sink4.calls)


def test_weekly_job_deadline_is_saturday_11_00_and_monthly_is_the_first_trading_day():
    sink = Sink()
    deadman.check(SAT.replace(hour=10, minute=30), send=sink)
    assert not any("weekly" in c[2] for c in sink.calls)
    deadman.check(SAT, send=sink)
    assert any("DEADMAN|job|weekly|2026-11-28" == c[2] for c in sink.calls)
    sink2 = Sink()
    deadman.check(datetime(2026, 12, 1, 12, 30, tzinfo=IST), send=sink2)         # Tue, first trading day
    assert any("DEADMAN|job|monthly|2026-12-01" == c[2] for c in sink2.calls)
    sink3 = Sink()
    deadman.check(datetime(2026, 12, 2, 12, 30, tzinfo=IST), send=sink3)
    assert not any("monthly" in c[2] for c in sink3.calls)


def test_a_stuck_running_job_alerts():
    jobs.job_started("eval-eod", "2026-11-26", now=datetime(2026, 11, 26, 21, 15, tzinfo=IST))
    sink = Sink()
    deadman.check(datetime(2026, 11, 26, 21, 50, tzinfo=IST), send=sink)         # 35 min: still fine
    assert not any(c[0] == "deadman.job_stuck" for c in sink.calls)
    jobs.job_started("eval-close", "2026-11-26", now=datetime(2026, 11, 26, 16, 5, tzinfo=IST))
    deadman.check(datetime(2026, 11, 26, 18, 0, tzinfo=IST), send=sink)          # 115 min RUNNING
    assert any(c[0] == "deadman.job_stuck" and "eval-close" in c[2] for c in sink.calls)


def test_coverage_gap_is_reported_retroactively_once():
    with store.write_tx() as conn:
        for hhmm in ("09:00", "09:01", "09:02", "11:12", "11:13"):
            conn.execute("INSERT INTO ci_live_snapshots (ts, session_date, payload_json) VALUES (?,?,?)",
                         (f"2026-11-26T{hhmm}:00+05:30", "2026-11-26", "{}"))
    _beat(THU.timestamp() - 30)
    sink = Sink()
    deadman.check(datetime(2026, 11, 26, 11, 14, tzinfo=IST), send=sink)
    gaps = [c for c in sink.calls if c[0] == "deadman.coverage_gap"]
    assert gaps == [("deadman.coverage_gap", "P2", "DEADMAN|gap|2026-11-26|0902")]


def test_outside_the_dead_man_window_nothing_runs():
    assert deadman.check(datetime(2026, 11, 26, 23, 0, tzinfo=IST), send=Sink()) == []
    assert deadman.check(datetime(2026, 11, 26, 7, 0, tzinfo=IST), send=Sink()) == []


def test_dead_man_falls_back_to_a_direct_notification_when_the_router_fails(ch, monkeypatch):
    def broken_router(*a, **k):
        raise RuntimeError("ci_agent.db is locked")

    _beat(THU.timestamp() - 900)
    deadman.check(THU, send=broken_router)
    assert any("CI monitor is not running" in c[0] for c in ch.macos_calls)


def test_dead_man_step_failure_is_loud_not_silent(ch, monkeypatch):
    monkeypatch.setattr(deadman, "_check_jobs", lambda n, a: (_ for _ in ()).throw(RuntimeError("db gone")))
    got = deadman.check(THU, send=Sink())
    assert {"event": "deadman.check_failed", "step": "jobs"} in got
    assert any("dead-man check failed" in c[0] for c in ch.macos_calls)


# --------------------------------------------------------------------------- digest and reminders

def _planned_item(session="2026-11-24", sev="P1", planned_at="2026-11-25T10:00:00+05:30"):
    f = backlog.Finding.create(workflow="topology", category="reliability", key=f"k-{session}-{sev}",
                               severity=sev, title="Chain gate starves the watch", evidence={"n": 1})
    item = backlog.upsert_findings([f], session)[0].item_id
    with store.write_tx() as conn:
        conn.execute("UPDATE ci_backlog_items SET status='PLANNED', planned_at=? WHERE id=?", (planned_at, item))
    return item


def test_reminders_start_after_a_day_repeat_daily_and_stop_after_three(ch):
    item = _planned_item()
    assert digest.remind_pending_approvals(datetime(2026, 11, 26, 9, 0, tzinfo=IST)) == []   # 23 h
    assert digest.remind_pending_approvals(datetime(2026, 11, 26, 11, 0, tzinfo=IST)) == [item]
    assert digest.remind_pending_approvals(datetime(2026, 11, 26, 12, 0, tzinfo=IST)) == []  # cooldown
    assert digest.remind_pending_approvals(datetime(2026, 11, 27, 12, 0, tzinfo=IST)) == [item]
    assert digest.remind_pending_approvals(datetime(2026, 11, 28, 13, 0, tzinfo=IST)) == [item]
    assert digest.remind_pending_approvals(datetime(2026, 11, 29, 14, 0, tzinfo=IST)) == []  # max 3
    assert ("plan.reminder", "P1") in events()


def test_p2_item_reminders_are_digest_grade_p3(ch):
    _planned_item(sev="P2")
    digest.remind_pending_approvals(datetime(2026, 11, 26, 11, 0, tzinfo=IST))
    assert ("plan.reminder", "P3") in events()


def test_digest_counts_incidents_and_names_what_waits_on_the_operator(ch):
    item = _planned_item(sev="P2")
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_incidents (fingerprint, session_date, severity, category, workflow, title, "
                     "status, first_seen_at, last_seen_at) VALUES ('LIVE|a','2026-11-26','P1','R','topology','t',"
                     "'OPEN','2026-11-26T10:00:00+05:30','2026-11-26T10:05:00+05:30')")
    d = digest.send("intraday", "2026-11-26", now=datetime(2026, 11, 26, 15, 50, tzinfo=IST))
    assert d["incidents"] == {"P1": {"OPEN": 1}} and d["awaiting_approval"] == [item]
    text = digest.render(d)
    assert "P1: 1 open" in text and item in text
    assert ("digest.intraday", "P3") in events()


def test_digest_goes_p2_when_a_regression_or_a_delivery_failure_exists(ch):
    ch.webhook = lambda text, meta: (_ for _ in ()).throw(RuntimeError("http 500"))
    notify.notify("incident.new", "P1", "LIVE|x", "boom", "b", now=THU)
    d = digest.build("2026-11-26", now=THU + timedelta(minutes=1))
    assert d["delivery_failures_24h"] == 1 and d["unacked_p0_p1"] == 1
    digest.send("post_eval", "2026-11-26", now=THU + timedelta(minutes=2))
    assert ("digest.post_eval", "P2") in events()


# --------------------------------------------------------------------------- effectiveness

def _promoted_item(promoted_at, min_sample=2):
    item = _planned_item(sev="P1")
    metric = {"metric": "gate wait p95", "baseline": 3.1, "direction": "down", "min_sample": min_sample}
    with store.write_tx() as conn:
        conn.execute("UPDATE ci_backlog_items SET status='PROMOTED', promoted_at=?, promoted_tag='v5.3.177', "
                     "success_metric_json=? WHERE id=?", (promoted_at, json.dumps(metric), item))
    return item


def _eval_run(day, finished=True):
    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_eval_runs (session_date, started_at, finished_at, overall) VALUES (?,?,?,?)",
                     (day, f"{day}T16:05:00+05:30", f"{day}T16:09:00+05:30" if finished else None, "PASS"))


def test_a_promoted_fix_needs_min_sample_clean_sessions_after_promotion(ch):
    item = _promoted_item("2026-11-26T17:00:00+05:30", min_sample=2)
    _eval_run("2026-11-26")                                   # before the promoted code ran: not counted
    assert effectiveness.check_promoted() == [(item, "waiting: 0/2 sessions since promotion")]
    _eval_run("2026-11-27")
    assert effectiveness.check_promoted() == [(item, "waiting: 1/2 sessions since promotion")]
    _eval_run("2026-11-30", finished=False)                   # an unfinished run does not count
    assert effectiveness.check_promoted()[0][1].startswith("waiting")
    _eval_run("2026-12-01")
    assert effectiveness.check_promoted() == [(item, "VERIFIED")]
    row = backlog.get_item(item)
    assert row["status"] == config.VERIFIED and row["verified_at"]
    assert "not independently measured" in backlog.list_transitions(item)[-1]["note"]
    assert effectiveness.check_promoted() == []               # no longer PROMOTED


def test_evidence_on_the_promotion_session_is_not_a_clean_sample(ch):
    item = _promoted_item("2026-11-30T08:27:00+05:30", min_sample=1)
    _eval_run("2026-11-30")
    with store.write_tx() as conn:
        conn.execute(
            "INSERT INTO ci_backlog_evidence (item_id, session_date, evidence_json, recorded_at) "
            "VALUES (?,?,?,?)",
            (item, "2026-11-30", "{}", "2026-11-30T16:05:00+05:30"),
        )
    assert effectiveness.check_promoted() == [(item, "waiting: 0/1 sessions since promotion")]


def test_a_recurrence_after_promotion_is_a_regression_not_a_verification(ch):
    item = _promoted_item("2026-11-26T17:00:00+05:30", min_sample=1)
    f = backlog.Finding.create(workflow="topology", category="reliability", key="k-2026-11-24-P1", severity="P1",
                               title="Chain gate starves the watch", evidence={"n": 2})
    res = backlog.upsert_findings([f], "2026-11-27")
    assert res[0].regression and backlog.get_item(item)["status"] == config.REGRESSION
    _eval_run("2026-11-27")
    assert effectiveness.check_promoted() == []
