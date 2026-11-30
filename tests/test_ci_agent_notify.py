"""Notification router: routing, dedupe, storm control, quiet hours, redaction, acknowledgement."""

from datetime import datetime, timedelta

import pytest

from app.ci_agent import config, notify, store

IST = store.IST
T0 = datetime(2026, 11, 26, 10, 0, tzinfo=IST)  # a Thursday morning, outside quiet hours


class FakeChannels:
    def __init__(self, fail_webhook=False, fail_macos=False):
        self.macos_calls, self.webhook_calls = [], []
        self.fail_webhook, self.fail_macos = fail_webhook, fail_macos

    def macos(self, title, body, *, sound):
        if self.fail_macos:
            raise RuntimeError("osascript missing")
        self.macos_calls.append((title, body, sound))

    def webhook(self, text, meta):
        if self.fail_webhook:
            raise RuntimeError("http 500")
        self.webhook_calls.append((text, meta))


@pytest.fixture
def ch():
    fake = FakeChannels()
    prev = notify.set_channels(fake)
    yield fake
    notify.set_channels(prev)


def _send(event="incident.new", sev="P1", fp="LIVE|a", title="t", body="b", now=T0, **kw):
    return notify.notify(event, sev, fp, title, body, now=now, **kw)


def test_p0_goes_to_macos_with_sound_webhook_and_banner(ch):
    res = _send(sev="P0", fp="LIVE|reach.unreachable", title="Prod down")
    assert res["action"] == "sent"
    assert len(ch.macos_calls) == 1 and ch.macos_calls[0][2] is True  # sound on P0
    assert len(ch.webhook_calls) == 1
    banner = notify.banner_alerts()
    assert [b["fingerprint"] for b in banner] == ["LIVE|reach.unreachable"]
    row = notify.list_inbox()[0]
    assert row["delivered_json"] == '{"macos": true, "webhook": true, "banner": true}'


def test_p1_has_no_sound_and_p2_is_inbox_only(ch):
    _send(sev="P1", fp="LIVE|p1")
    assert ch.macos_calls[0][2] is False
    res = _send(sev="P2", fp="LIVE|p2")
    assert res["action"] == "inbox"
    assert len(ch.macos_calls) == 1 and len(ch.webhook_calls) == 1  # unchanged by the P2
    assert [b["fingerprint"] for b in notify.banner_alerts()] == ["LIVE|p1"]  # P2 is not a banner


def test_same_alert_inside_cooldown_is_suppressed_then_allowed(ch):
    first = _send()
    again = _send(now=T0 + timedelta(minutes=14))
    assert again["action"] == "suppressed_cooldown" and again["notif_id"] == first["notif_id"]
    assert len(ch.macos_calls) == 1
    assert notify.list_inbox()[0]["suppressed_count"] == 1
    later = _send(now=T0 + timedelta(minutes=16))
    assert later["action"] == "sent" and len(ch.macos_calls) == 2


def test_different_event_type_is_not_swallowed_by_cooldown(ch):
    _send(event="incident.new", sev="P2")
    res = _send(event="incident.escalated", sev="P0", now=T0 + timedelta(minutes=1))
    assert res["action"] == "sent"


def test_storm_collapses_sixth_alert_into_one_summary(ch):
    for i in range(5):
        assert _send(fp=f"LIVE|x{i}", now=T0 + timedelta(minutes=i))["action"] == "sent"
    assert len(ch.macos_calls) == 5
    sixth = _send(fp="LIVE|x5", now=T0 + timedelta(minutes=5), title="sixth")
    assert sixth["action"] == "suppressed_storm"
    assert len(ch.macos_calls) == 6  # one extra: the summary
    assert "6 alerts in 10 minutes" in ch.macos_calls[-1][0]  # 5 sent plus the collapsed sixth
    seventh = _send(fp="LIVE|x6", now=T0 + timedelta(minutes=6))
    assert seventh["action"] == "suppressed_storm"
    assert len(ch.macos_calls) == 6  # the summary has its own cooldown


def test_quiet_hours_hold_p1_but_not_p0_and_release_in_the_morning(ch):
    night = datetime(2026, 11, 26, 23, 0, tzinfo=IST)
    held = _send(sev="P1", fp="LIVE|n1", now=night)
    assert held["action"] == "held_quiet_hours" and ch.macos_calls == []
    assert notify.banner_alerts() == []  # held alerts are not shown as live
    assert _send(sev="P0", fp="LIVE|n0", now=night)["action"] == "sent"
    assert len(ch.macos_calls) == 1
    assert notify.release_held(datetime(2026, 11, 27, 7, 0, tzinfo=IST)) == 0  # still quiet
    assert notify.release_held(datetime(2026, 11, 27, 8, 31, tzinfo=IST)) == 1
    assert len(ch.macos_calls) == 2


def test_deadman_alerts_ignore_quiet_hours(ch):
    night = datetime(2026, 11, 26, 23, 0, tzinfo=IST)
    assert _send(event="deadman.monitor-stale", sev="P1", fp="deadman", now=night)["action"] == "sent"


def test_failed_webhook_is_recorded_and_macos_still_fires():
    fake = FakeChannels(fail_webhook=True)
    prev = notify.set_channels(fake)
    try:
        _send(sev="P0")
    finally:
        notify.set_channels(prev)
    assert len(fake.macos_calls) == 1
    row = notify.list_inbox()[0]
    assert '"webhook": false' in row["delivered_json"] and '"macos": true' in row["delivered_json"]
    assert "webhook" in row["error"]


def test_secrets_are_redacted_before_delivery_and_storage(ch):
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcDEF123456"
    _send(title="token access_token=SECRETVALUE99 leaked", body=f"Bearer abc123 {jwt} " + "x" * 50)
    sent_title, sent_body, _ = ch.macos_calls[0]
    for blob in (sent_title, sent_body, ch.webhook_calls[0][0]):
        assert "SECRETVALUE99" not in blob and jwt not in blob and "abc123" not in blob
        assert "x" * 50 not in blob
    row = notify.list_inbox()[0]
    assert "SECRETVALUE99" not in row["title"] and "[REDACTED]" in row["body"]


def test_p0_repeats_every_five_minutes_three_times_then_stops(ch):
    _send(sev="P0")
    assert notify.due_repeats(T0 + timedelta(minutes=4)) == 0
    assert notify.due_repeats(T0 + timedelta(minutes=5)) == 1
    assert notify.due_repeats(T0 + timedelta(minutes=9)) == 0  # 4 min after the last send
    assert notify.due_repeats(T0 + timedelta(minutes=10)) == 1
    assert notify.due_repeats(T0 + timedelta(minutes=15)) == 1
    assert notify.due_repeats(T0 + timedelta(minutes=20)) == 0  # three repeats is the cap
    assert len(ch.macos_calls) == 4
    assert ch.macos_calls[1][0].startswith("REMINDER")


def test_ack_stops_repeats_and_needs_a_named_operator(ch):
    res = _send(sev="P0")
    with pytest.raises(ValueError, match="named operator"):
        notify.ack(res["notif_id"], "agent")
    notify.ack(res["notif_id"], "jagadish", now=T0 + timedelta(minutes=2))
    assert notify.due_repeats(T0 + timedelta(minutes=6)) == 0
    assert notify.banner_alerts() == []
    assert notify.list_inbox(unacked_only=True) == []
    with pytest.raises(ValueError, match="not found"):
        notify.ack(9999, "jagadish")


def test_p1_gets_one_reminder_after_thirty_minutes(ch):
    _send(sev="P1")
    assert notify.due_repeats(T0 + timedelta(minutes=29)) == 0
    assert notify.due_repeats(T0 + timedelta(minutes=30)) == 1
    assert notify.due_repeats(T0 + timedelta(minutes=70)) == 0


def test_closing_an_incident_clears_its_banner_without_an_operator_ack(ch):
    _send(sev="P0", fp="LIVE|z")
    assert notify.close_for_fingerprint("LIVE|z", "resolved", now=T0 + timedelta(minutes=1)) == 1
    assert notify.banner_alerts() == []
    assert notify.list_inbox()[0]["acked_by"] == "auto:resolved"
    assert notify.due_repeats(T0 + timedelta(minutes=10)) == 0


def test_resolved_notice_is_information_not_a_banner(ch):
    _send(event="incident.resolved", sev="P1", fp="LIVE|z")
    assert notify.banner_alerts() == []
    assert notify.list_inbox(unacked_only=True) == []
    assert notify.due_repeats(T0 + timedelta(minutes=40)) == 0


def test_test_alert_is_marked_and_never_a_banner(ch):
    notify.send_test(now=T0)
    notify.send_test(now=T0 + timedelta(seconds=5))  # no cooldown for tests
    assert len(ch.macos_calls) == 2 and ch.macos_calls[0][0].startswith("TEST ")
    assert notify.banner_alerts() == []


def test_unknown_severity_fails_loud(ch):
    with pytest.raises(ValueError):
        _send(sev="P7")


def test_default_channels_never_notify_under_pytest(monkeypatch):
    called = []
    monkeypatch.setattr("subprocess.run", lambda *a, **k: called.append(a))
    notify.Channels().macos("t", "b", sound=True)
    assert called == []


# --- webhook URL source: launchd jobs have no shell environment ------------


def test_webhook_url_comes_from_the_env_then_the_file_beside_the_store(tmp_path, monkeypatch):
    monkeypatch.delenv("CUBERA_CI_WEBHOOK_URL", raising=False)
    assert notify.webhook_url() == ""
    config.ci_db_path().parent.mkdir(parents=True, exist_ok=True)
    (config.ci_db_path().parent / "ci_webhook_url").write_text("https://hooks.example/abc\nignored second line\n")
    assert notify.webhook_url() == "https://hooks.example/abc"
    monkeypatch.setenv("CUBERA_CI_WEBHOOK_URL", "https://env.example/x")
    assert notify.webhook_url() == "https://env.example/x"
    monkeypatch.setenv("CUBERA_CI_WEBHOOK_URL", "not-a-url")             # a set-but-wrong env is not papered over
    assert notify.webhook_url() == ""


def test_a_garbage_or_empty_webhook_file_means_no_webhook(monkeypatch):
    monkeypatch.delenv("CUBERA_CI_WEBHOOK_URL", raising=False)
    config.ci_db_path().parent.mkdir(parents=True, exist_ok=True)
    f = config.ci_db_path().parent / "ci_webhook_url"
    f.write_text("")
    assert notify.webhook_url() == ""
    f.write_text("token-without-scheme")
    assert notify.webhook_url() == ""
