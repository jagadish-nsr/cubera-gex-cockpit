"""Intraday monitor: every rule on a hand-built observation, plus incident lifecycle and read-only guards."""

import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.ci_agent import notify, session_monitor as sm, store

IST = store.IST
THU = datetime(2026, 11, 26, 11, 0, tzinfo=IST)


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


def health(*, market_open=True, ready=True, chain_age=10.0, spot_age=5.0, feed_ok=True, circuits=None,
           nse_active=False, ingest_ok=True, token_ok=True, degraded=False, version="5.3.176"):
    syms = ("NIFTY", "BANKNIFTY", "SENSEX")
    age = chain_age if isinstance(chain_age, dict) else {s: chain_age for s in syms}
    return {
        "version": version,
        "readiness": {
            "ready": ready, "market_open": market_open, "degrade_mode": "OK" if ready else "NOT_READY",
            "reasons": [] if ready else ["chain_age"],
            "thresholds": {"chain_stale_s": 120.0, "spot_stale_s": 45.0, "feed_stale_s": 30.0},
            "probes": {
                "chains": {s: {"has_snapshot": True, "age_s": age[s], "degraded": degraded and s == "NIFTY",
                               "ok": True, "reason": ""} for s in syms},
                "spots": {s: {"age_s": spot_age, "ok": spot_age <= 45, "source": "ws"} for s in syms},
                "feed": {"ok": feed_ok, "reason": "" if feed_ok else "ws_disconnected",
                         "last_tick_age_s": 2.0, "ws_error": None},
                "circuits": {s: {"state": (circuits or {}).get(s, "CLOSED"), "consecutive_failures": 0,
                                 "cooldown_remaining": 0} for s in syms},
                "nse_fallback": {"active": nse_active, "symbols": ["NIFTY"] if nse_active else []},
                "ingest": {"required": True, "ok": ingest_ok, "age_s": 3.0 if ingest_ok else 200.0,
                           "reason": "" if ingest_ok else "ingest_heartbeat_stale"},
                "token": {"ok": token_ok, "hours_left": 5.0 if token_ok else -9.0,
                          "reason": "" if token_ok else "token_dead"},
            },
        },
    }


def ops(*, gate_calls=10, gate_p95=1000.0, lag=2.0, wal=None, err5=0, slow=0, restarts=0):
    return {
        "external": {"rate_gate": {"chain": {"calls": gate_calls, "wait_p95_ms": gate_p95}}},
        "http": {"loop_lag_p95_ms": lag, "window_by_class": {"5xx": err5}, "window_slow": slow,
                 "top_slow_routes": [{"route": "/api/liquidation", "p95_ms": 5000}], "rpm": 4, "p95_ms": 30},
        "infra": {"wal_mb": wal or {"sentinel": 1.0}, "watchdog_restarts": restarts, "rss_mb": 400},
    }


def obs(h=None, o=None, checklist=None, topology=None, tag=None, logs=None, state=None, now=THU,
        prod_dir="/prod"):
    return sm.Observation(
        now=now, session_date="2026-11-26", health=h, ops=o, checklist=checklist, topology=topology,
        prod_tag=tag, logs=logs or sm.LogDigest(), state=state if state is not None else {},
        prod_dir=Path(prod_dir),
    )


def fps(det, severity=None):
    return {s.fingerprint for s in det.signals if severity is None or s.severity == severity}


# --- readiness group ----------------------------------------------------------------------


def test_healthy_session_has_no_signals():
    det = sm.detect(obs(health(), ops(), {"checks": []}))
    assert det.signals == [] and {"reach", "readiness", "ops", "checklist", "logs"} <= det.observed


def test_unreachable_needs_three_consecutive_failures_and_blinds_the_other_groups():
    state = {}
    for _ in range(2):
        det = sm.detect(obs(None, state=state))
        assert det.signals == []
    det = sm.detect(obs(None, state=state))
    assert fps(det, "P0") == {"LIVE|reach.unreachable"}
    assert "readiness" not in det.observed and "ops" not in det.observed
    sm.detect(obs(health(), state=state))
    assert state["health_failures"] == 0


def test_not_ready_streak_is_p0_on_the_third_minute_only_in_session():
    state = {}
    for i in range(2):
        assert "LIVE|readiness.not-ready" not in fps(sm.detect(obs(health(ready=False), state=state)))
    assert "LIVE|readiness.not-ready" in fps(sm.detect(obs(health(ready=False), state=state)), "P0")
    sm.detect(obs(health(ready=True), state=state))
    assert state["not_ready_streak"] == 0
    off = {}
    for _ in range(5):
        det = sm.detect(obs(health(ready=False, market_open=False), state=off))
    assert "LIVE|readiness.not-ready" not in fps(det)


@pytest.mark.parametrize("age,expect", [(119.0, False), (121.0, True)])
def test_chain_gap_uses_the_120s_slo_per_symbol(age, expect):
    det = sm.detect(obs(health(chain_age={"NIFTY": age, "BANKNIFTY": 10.0, "SENSEX": 10.0})))
    assert (("LIVE|readiness.chain-gap|NIFTY") in fps(det, "P1")) is expect
    assert not any("BANKNIFTY" in f for f in fps(det))


def test_degraded_lkgs_book_is_a_data_truth_p1():
    det = sm.detect(obs(health(degraded=True)))
    sig = [s for s in det.signals if s.fingerprint == "LIVE|readiness.lkgs-degraded|NIFTY"][0]
    assert sig.severity == "P1" and sig.category == "DATA_TRUTH"


def test_spot_stale_feed_circuit_and_nse_fallback_are_p1():
    det = sm.detect(obs(health(spot_age=50.0, feed_ok=False, circuits={"SENSEX": "OPEN", "NIFTY": "HALF_OPEN"},
                               nse_active=True)))
    got = fps(det, "P1")
    assert {"LIVE|readiness.spot-stale|NIFTY", "LIVE|readiness.feed-silence",
            "LIVE|readiness.circuit-open|SENSEX", "LIVE|readiness.nse-fallback"} <= got
    assert "LIVE|readiness.circuit-open|NIFTY" not in got  # HALF_OPEN is not OPEN


def test_off_session_stale_chains_are_not_alerted():
    det = sm.detect(obs(health(market_open=False, chain_age=54000.0, spot_age=190000.0, feed_ok=False)))
    assert det.signals == []


def test_token_and_ingest_severity_depends_on_market_state():
    pre = sm.detect(obs(health(market_open=False, token_ok=False, ingest_ok=False)))
    assert fps(pre, "P1") == {"LIVE|readiness.token", "LIVE|readiness.ingest-heartbeat"}
    live = sm.detect(obs(health(market_open=True, token_ok=False, ingest_ok=False)))
    assert {"LIVE|readiness.token", "LIVE|readiness.ingest-heartbeat"} <= fps(live, "P0")


# --- ops, checklist, topology, logs ------------------------------------------------------------


def test_ops_thresholds_are_exact():
    quiet = sm.detect(obs(health(), ops(gate_p95=15000.0, lag=4999.0, wal={"sentinel": 25.0}, slow=4)))
    assert quiet.signals == []
    loud = sm.detect(obs(health(), ops(gate_p95=15001.0, lag=5000.0, wal={"sentinel": 25.1}, slow=5, err5=1)))
    assert fps(loud, "P2") == {"LIVE|ops.gate-wait", "LIVE|ops.loop-lag", "LIVE|ops.wal|sentinel",
                               "LIVE|ops.http-slow", "LIVE|ops.http-5xx"}
    assert fps(sm.detect(obs(health(), ops(err5=5))), "P1") == {"LIVE|ops.http-5xx"}


def test_gate_wait_ignored_when_the_gate_made_no_calls():
    assert sm.detect(obs(health(), ops(gate_calls=0, gate_p95=99999.0))).signals == []


def test_watchdog_restart_is_a_p0_relative_to_the_first_reading_of_the_day():
    state = {}
    assert sm.detect(obs(health(), ops(restarts=3), state=state)).signals == []  # baseline 3
    assert sm.detect(obs(health(), ops(restarts=3), state=state)).signals == []
    det = sm.detect(obs(health(), ops(restarts=4), state=state))
    assert fps(det, "P0") == {"LIVE|ops.watchdog-restart"}


def test_checklist_vwap_blackout_is_p1_and_skipped_checks_are_ignored():
    checks = {"checks": [
        {"id": "ideas_vwap", "label": "Ideas", "ok": False, "detail": "Missing session VWAP"},
        {"id": "vwap_refuse_burn", "ok": False, "skipped": True, "detail": "off_session"},
        {"id": "tape_completeness", "label": "Tape", "ok": False, "detail": "200/376"},
        {"id": "version", "ok": False, "detail": "ignored by this monitor"},
    ]}
    det = sm.detect(obs(health(), checklist=checks))
    assert fps(det) == {"LIVE|checklist.ideas_vwap", "LIVE|checklist.tape-completeness"}
    assert fps(det, "P1") == {"LIVE|checklist.ideas_vwap"}


def test_split_brain_is_p0_and_matching_cwd_is_clean():
    bad = sm.detect(obs(health(), topology={"pids": [1], "cwds": ["/Users/x/dev"], "error": None},
                        prod_dir="/Users/x/prod"))
    assert fps(bad, "P0") == {"LIVE|topology.split-brain"}
    ok = sm.detect(obs(health(), topology={"pids": [1], "cwds": ["/Users/x/prod"], "error": None},
                       prod_dir="/Users/x/prod", tag="v5.3.176"))
    assert ok.signals == [] and "topology" in ok.observed


def test_topology_unknown_and_version_drift_are_p2_and_not_observed_when_not_probed():
    unk = sm.detect(obs(health(), topology={"pids": [], "cwds": [], "error": "nothing listening"}))
    assert fps(unk, "P2") == {"LIVE|topology.unverified"}
    drift = sm.detect(obs(health(version="5.3.176"), topology={"pids": [1], "cwds": ["/prod"], "error": None},
                          tag="v5.3.177", prod_dir="/prod"))
    assert fps(drift, "P2") == {"LIVE|topology.version-drift"}
    assert "topology" not in sm.detect(obs(health())).observed


def test_log_signals_watchdog_book_stale_only_in_session_and_slow_gate():
    lg = sm.LogDigest(watchdog_restart=1, watchdog_stall=2, http_error=3,
                      book_stale=[{"symbol": "NIFTY", "lag_s": 300.0}],
                      chain_timing_slow=[{"symbol": "BANKNIFTY", "gate_ms": 21717.0}] * 3)
    det = sm.detect(obs(health(), logs=lg))
    assert fps(det, "P0") == {"LIVE|logs.watchdog-restart"}
    assert {"LIVE|logs.watchdog-stall", "LIVE|logs.book-stale|NIFTY"} <= fps(det, "P1")
    assert {"LIVE|logs.http-error-burst", "LIVE|logs.chain-gate-slow|BANKNIFTY"} <= fps(det, "P2")
    off = sm.detect(obs(health(market_open=False), logs=lg))
    assert "LIVE|logs.book-stale|NIFTY" not in fps(off)


def test_lone_slow_gate_fetches_need_a_repeat_inside_30_min():
    """22-24 Dec: 2-6 lone slow fetches a day while publishes kept a 35 s cadence.

    Hand check: slow at 09:30, 10:20, 10:45. At 10:45 the 09:30 one is 75 min old and drops,
    leaving 10:20 and 10:45: no signal. 10:50 is the third inside 30 min of 10:20: signal.
    """
    one = lambda: sm.LogDigest(chain_timing_slow=[{"symbol": "NIFTY", "gate_ms": 18000.0}])
    st = {}
    at = lambda hh, mm: THU.replace(hour=hh, minute=mm, second=0)
    for hh, mm in ((9, 30), (10, 20), (10, 45)):
        det = sm.detect(obs(health(), logs=one(), state=st, now=at(hh, mm)))
        assert "LIVE|logs.chain-gate-slow|NIFTY" not in fps(det)
    assert len(st["gate_slow"]["NIFTY"]) == 2
    det = sm.detect(obs(health(), logs=one(), state=st, now=at(10, 50)))
    assert "LIVE|logs.chain-gate-slow|NIFTY" in fps(det, "P2")
    assert len(st["gate_slow"]["NIFTY"]) == 3


# --- log tail ---------------------------------------------------------------------------------


def _line(**kw):
    return json.dumps(kw) + "\n"


def test_tail_starts_at_the_end_reads_only_complete_lines_and_survives_rotation(tmp_path):
    f = tmp_path / "web.jsonl"
    f.write_text(_line(event="http.error") * 3)
    lines, entry = sm.tail_new_lines(f, None)
    assert lines == []  # first sight: history is not replayed
    with open(f, "a") as fh:
        fh.write(_line(event="watchdog.restart"))
        fh.write('{"event": "http.er')  # partial line
    lines, entry = sm.tail_new_lines(f, entry)
    assert [json.loads(l)["event"] for l in lines] == ["watchdog.restart"]
    with open(f, "a") as fh:
        fh.write('ror"}\n')
    lines, entry = sm.tail_new_lines(f, entry)
    assert [json.loads(l)["event"] for l in lines] == ["http.error"]
    f.unlink()
    f.write_text(_line(event="watchdog.stall"))  # rotated: new inode, smaller file
    lines, entry = sm.tail_new_lines(f, entry)
    assert [json.loads(l)["event"] for l in lines] == ["watchdog.stall"]
    assert sm.tail_new_lines(tmp_path / "missing.jsonl", None) == ([], None)


def test_digest_counts_events_and_applies_thresholds():
    d = sm.digest_lines([
        _line(event="watchdog.restart"), _line(event="http.error"), "not json\n",
        _line(event="book.stale", symbol="NIFTY", lag_s=119.0),   # under the 120s floor
        _line(event="book.stale", symbol="SENSEX", lag_s=120.0),
        _line(event="chain.timing", symbol="NIFTY", gate_ms=15000.0),   # not over
        _line(event="chain.timing", symbol="NIFTY", gate_ms=15001.0),
    ])
    assert (d.watchdog_restart, d.http_error, d.lines) == (1, 1, 7)  # 7 non-empty lines, one unparsable
    assert [b["symbol"] for b in d.book_stale] == ["SENSEX"]
    assert [c["gate_ms"] for c in d.chain_timing_slow] == [15001.0]


# --- read-only guard and window ----------------------------------------------------------------


@pytest.mark.parametrize("path", ["/api/admin/tasks/run", "/api/admin/alerts/refresh", "/api/chain",
                                  "/api/admin/verify-exchange", "/api/health/../admin"])
def test_probe_refuses_any_path_off_the_allowlist(path):
    with pytest.raises(ValueError, match="allowlist"):
        sm.ProdProbe().get(path)


def test_window_bounds_regular_day_and_non_session_days():
    assert sm.in_monitor_window(datetime(2026, 11, 26, 9, 0, tzinfo=IST))
    assert not sm.in_monitor_window(datetime(2026, 11, 26, 8, 59, tzinfo=IST))
    assert sm.in_monitor_window(datetime(2026, 11, 26, 15, 44, tzinfo=IST))
    assert not sm.in_monitor_window(datetime(2026, 11, 26, 15, 45, tzinfo=IST))
    assert sm.window_bounds(datetime(2026, 11, 29, 10, 0, tzinfo=IST)) is None  # Sunday


# --- incident lifecycle --------------------------------------------------------------------------


def _sig(fp="LIVE|readiness.feed-silence", sev="P1", title="Feed silent"):
    return sm.Signal(fp, sev, "RELIABILITY", "market_data", title, "desc", "do this", {"k": 1})


def _apply(sigs, observed, minute):
    det = sm.Detection(signals=sigs, observed=set(observed))
    return sm.apply_signals(det, "2026-11-26", THU + timedelta(minutes=minute))


def test_incident_opens_once_counts_ticks_and_resolves_after_two_clear_ticks(ch):
    s1 = _apply([_sig()], {"readiness"}, 0)
    assert s1["new"] == ["LIVE|readiness.feed-silence"]
    _apply([_sig()], {"readiness"}, 1)
    inc = sm.open_incidents("2026-11-26")[0]
    assert (inc["status"], inc["tick_count"]) == ("OPEN", 2)
    assert len(ch.macos_calls) == 1  # no second notification for the same open incident
    assert _apply([], {"readiness"}, 2)["resolved"] == []  # one clear tick is not enough
    assert sm.open_incidents("2026-11-26")[0]["clear_ticks"] == 1
    res = _apply([], {"readiness"}, 3)
    assert res["resolved"] == ["LIVE|readiness.feed-silence"]
    inc = sm.open_incidents("2026-11-26")[0]
    assert inc["status"] == "RESOLVED" and inc["resolved_at"]
    assert notify.banner_alerts() == []
    assert any(r["event_type"] == "incident.resolved" for r in notify.list_inbox())


def test_a_blind_group_never_clears_an_incident(ch):
    _apply([_sig()], {"readiness"}, 0)
    for m in range(1, 6):
        _apply([], {"reach", "logs"}, m)  # health unreachable: readiness not observed
    assert sm.open_incidents("2026-11-26")[0]["status"] == "OPEN"


def test_clear_counter_resets_if_the_signal_returns(ch):
    _apply([_sig()], {"readiness"}, 0)
    _apply([], {"readiness"}, 1)
    _apply([_sig()], {"readiness"}, 2)
    assert sm.open_incidents("2026-11-26")[0]["clear_ticks"] == 0


def test_escalation_notifies_even_inside_the_new_incident_cooldown(ch):
    _apply([_sig(sev="P2")], {"readiness"}, 0)
    assert ch.macos_calls == []  # P2 is inbox only
    _apply([_sig(sev="P0")], {"readiness"}, 1)
    assert len(ch.macos_calls) == 1
    assert sm.open_incidents("2026-11-26")[0]["severity"] == "P0"
    _apply([_sig(sev="P2")], {"readiness"}, 2)  # severity never downgrades within a session
    assert sm.open_incidents("2026-11-26")[0]["severity"] == "P0"


def test_flapping_gets_one_notice_then_goes_quiet(ch):
    minute = 0
    for cycle in range(7):
        _apply([_sig()], {"readiness"}, minute)
        _apply([], {"readiness"}, minute + 1)
        _apply([], {"readiness"}, minute + 2)
        minute += 20  # beyond the cooldown so only the flap rule decides
    events = [r["event_type"] for r in notify.list_inbox()]
    assert events.count("incident.flapping") == 1
    assert sm.open_incidents("2026-11-26")[0]["flap_count"] == 6


# --- whole tick ----------------------------------------------------------------------------------


class FakeProbe:
    def __init__(self, h, o, c):
        self.data = {"/api/health": h, "/api/admin/ops": o, "/api/admin/session-checklist": c}
        self.seen = []

    def get(self, path, params=None):
        self.seen.append(path)
        assert path in sm.READ_ONLY_PATHS
        return self.data[path]


@pytest.fixture
def prod_tree(tmp_path, monkeypatch):
    prod = tmp_path / "prod"
    (prod / "logs").mkdir(parents=True)
    monkeypatch.setattr(sm, "probe_listener_cwd", lambda port: {"pids": [1], "cwds": [str(prod)], "error": None})
    monkeypatch.setattr(sm, "probe_prod_tag", lambda d: "v5.3.176")
    return prod


def test_tick_outside_the_window_does_nothing(prod_tree):
    res = sm.run_tick(now=datetime(2026, 11, 26, 20, 0, tzinfo=IST), probe=FakeProbe(None, None, None),
                      prod_dir=prod_tree)
    assert not res.ran and res.reason == "outside monitor window"


def test_dry_run_reads_but_writes_nothing(prod_tree, guard_live_ci_agent_db):
    res = sm.run_tick(now=THU, probe=FakeProbe(health(token_ok=False), ops(), {"checks": []}),
                      prod_dir=prod_tree, dry_run=True)
    assert [s.fingerprint for s in res.signals] == ["LIVE|readiness.token"]
    assert not guard_live_ci_agent_db.exists()
    assert not (guard_live_ci_agent_db.parent / "ci_monitor_state.json").exists()


def test_full_tick_persists_snapshot_incident_notification_state_and_heartbeat(prod_tree, ch,
                                                                              guard_live_ci_agent_db):
    probe = FakeProbe(health(feed_ok=False, chain_age={"NIFTY": 200.0, "BANKNIFTY": 5.0, "SENSEX": 5.0}),
                      ops(), {"checks": []})
    res = sm.run_tick(now=THU, probe=probe, prod_dir=prod_tree)
    assert res.ran and sorted(set(probe.seen)) == sorted(sm.READ_ONLY_PATHS)
    assert {"LIVE|readiness.feed-silence", "LIVE|readiness.chain-gap|NIFTY"} == set(res.summary["new"])
    with store.connection() as conn:
        snap = json.loads(conn.execute("SELECT payload_json FROM ci_live_snapshots").fetchone()[0])
    assert snap["chain_age_s"]["NIFTY"] == 200.0 and snap["reachable"] is True
    assert len(ch.macos_calls) == 2
    state = json.loads((guard_live_ci_agent_db.parent / "ci_monitor_state.json").read_text())
    assert state["tick"] == 1 and state["session_date"] == "2026-11-26"
    hb = json.loads((guard_live_ci_agent_db.parent / "ci_monitor.heartbeat").read_text())
    assert hb["tick"] == 1 and hb["status"] == "ok"
    # second tick: state carries over, topology is only probed every 5th tick
    res2 = sm.run_tick(now=THU + timedelta(minutes=1), probe=probe, prod_dir=prod_tree)
    assert res2.tick == 2 and res2.summary["new"] == []


def test_a_new_session_day_resets_the_counters(prod_tree, ch, guard_live_ci_agent_db):
    probe = FakeProbe(health(), ops(), {"checks": []})
    sm.run_tick(now=THU, probe=probe, prod_dir=prod_tree)
    next_day = sm.run_tick(now=THU + timedelta(days=1), probe=probe, prod_dir=prod_tree)
    assert next_day.tick == 1


def test_tick_appends_nothing_under_the_prod_tree(prod_tree, ch):
    (prod_tree / "logs" / "web.jsonl").write_text(_line(event="http.error"))
    probe = FakeProbe(health(), ops(), {"checks": []})
    before = {p: p.stat().st_mtime_ns for p in prod_tree.rglob("*") if p.is_file()}
    sm.run_tick(now=THU, probe=probe, prod_dir=prod_tree)
    sm.run_tick(now=THU + timedelta(minutes=1), probe=probe, prod_dir=prod_tree)
    after = {p: p.stat().st_mtime_ns for p in prod_tree.rglob("*") if p.is_file()}
    assert before == after and set(before) == set(after)
