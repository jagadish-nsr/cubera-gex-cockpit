"""``/api/admin/ci/*``: reads, the approve gate, 409s, the prod write block, kill switch, inbox."""
from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastapi import FastAPI

from app.admin.ci_routes import register_ci_routes
from datetime import datetime

from app.ci_agent import api, backlog, config, fixer, notify, postmortem, store

P = "/api/admin/ci"
DAY = "2026-11-26"
METRIC = {"metric": "m", "baseline": 1, "direction": "down", "min_sample": 1}


class Resp:
    def __init__(self, status_code: int, raw: bytes):
        self.status_code, self._raw = status_code, raw

    def json(self):
        return json.loads(self._raw)


class Client:
    """Raw ASGI, like tests/test_obs.py: the repo does not install httpx."""

    def __init__(self, app):
        self.app = app

    def _call(self, method: str, url: str, payload=None) -> Resp:
        path, _, query = url.partition("?")
        raw = json.dumps(payload).encode() if payload is not None else b""
        headers = [(b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode())]
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method, "path": path,
                 "raw_path": path.encode(), "query_string": query.encode(), "headers": headers}
        out: dict = {"body": []}

        async def receive():
            return {"type": "http.request", "body": raw, "more_body": False}

        async def send(msg):
            if msg["type"] == "http.response.start":
                out["status"] = msg["status"]
            elif msg["type"] == "http.response.body":
                out["body"].append(msg.get("body", b""))

        asyncio.run(self.app(scope, receive, send))
        return Resp(out["status"], b"".join(out["body"]))

    def get(self, url: str) -> Resp:
        return self._call("GET", url)

    def post(self, url: str, json=None) -> Resp:        # noqa: A002 - mirrors the requests API
        return self._call("POST", url, {} if json is None else json)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("COCKPIT_ENV", "dev")
    app = FastAPI()
    register_ci_routes(app)
    api._apply_state.clear()
    return Client(app)


def seed(key="gate", severity="P1") -> str:
    f = backlog.Finding.create(workflow="topology", category="latency", key=key, severity=severity,
                               title=f"Dhan rate-gate wait {key}", evidence={"p50_ms": 29901.3},
                               implicated_files=["mod.py"])
    return backlog.upsert_findings([f], DAY)[0].item_id


def planned(key="gate") -> tuple:
    item = seed(key)
    h = backlog.set_plan(item, root_cause="r", fix_plan="f", test_plan="t", target_files=["mod.py"],
                         success_metric=METRIC, cursor_prompt="CURSOR PROMPT")
    return item, h


# --------------------------------------------------------------------------- reads

def test_every_read_endpoint_answers_on_an_empty_store(client):
    ov = client.get(f"{P}/overview").json()
    assert ov["control"] == {"paused": False} and ov["banner_count"] == 0 and ov["backlog"]["needs_approval"] == 0
    assert client.get(f"{P}/evals").json() == {"evals": []}
    assert client.get(f"{P}/backlog").json()["items"] == []
    assert client.get(f"{P}/weekly").json() == {"reports": []}
    assert client.get(f"{P}/notifications").json() == {"notifications": []}
    ops = client.get(f"{P}/ops-excellence").json()
    assert {"backups", "disk", "drills", "dora", "agent_quality", "scorecard"} <= set(ops)
    assert set(client.get(f"{P}/providers").json()["roles"]) == {"planner", "fixer", "narrator"}


def test_bad_inputs_are_400_or_404_not_500(client):
    assert client.get(f"{P}/evals/not-a-date").status_code == 400
    assert client.get(f"{P}/evals/2026-11-26").status_code == 404
    assert client.get(f"{P}/backlog/CI-9999").status_code == 404
    assert client.get(f"{P}/backlog?status=BOGUS").status_code == 400
    assert client.get(f"{P}/weekly/garbage").status_code == 400
    assert client.get(f"{P}/weekly/2026-W48").status_code == 404


def test_backlog_detail_parses_the_plan_and_marks_approvable(client):
    item, h = planned()
    d = client.get(f"{P}/backlog/{item}").json()
    assert d["plan_hash"] == h and d["approvable"] is True
    assert d["target_files"] == ["mod.py"] and d["success_metric"]["metric"] == "m"
    assert "target_files_json" not in d and d["evidence"] and d["transitions"]
    assert client.get(f"{P}/backlog?status=PLANNED").json()["items"][0]["id"] == item


# --------------------------------------------------------------------------- the approve gate

def test_approve_needs_an_operator_the_hash_and_a_real_name(client):
    item, h = planned()
    url = f"{P}/backlog/{item}/decision/approve"
    assert client.post(url, json={"plan_hash": h}).status_code == 400                      # no operator
    assert client.post(url, json={"operator": "jag"}).status_code == 400                   # no hash
    assert client.post(url, json={"operator": "planner", "plan_hash": h}).status_code == 409   # reserved name
    assert client.post(url, json={"operator": "jag", "plan_hash": "0" * 64}).status_code == 409   # stale hash
    assert backlog.get_item(item)["status"] == config.PLANNED
    ok = client.post(url, json={"operator": "jag", "plan_hash": h, "fixer_provider": "manual", "fixer_model": "m"})
    assert ok.status_code == 200 and ok.json()["status"] == config.APPROVED
    assert ok.json()["approved_by"] == "jag" and ok.json()["fixer_provider"] == "manual"
    assert client.post(url, json={"operator": "jag", "plan_hash": h}).status_code == 409   # already approved


def test_withdraw_defer_reject_reopen_and_unknown_action(client):
    item, h = planned()
    base = f"{P}/backlog/{item}/decision"
    client.post(f"{base}/approve", json={"operator": "jag", "plan_hash": h, "fixer_provider": "manual",
                                         "fixer_model": "m"})
    assert client.post(f"{base}/withdraw", json={"operator": "jag"}).json()["status"] == config.PLANNED
    assert client.post(f"{base}/defer", json={"operator": "jag", "note": "later"}).json()["status"] == config.DEFERRED
    assert client.post(f"{base}/reopen", json={"operator": "jag"}).json()["status"] == config.PROPOSED
    assert client.post(f"{base}/reject", json={"operator": "jag"}).json()["status"] == config.REJECTED
    assert client.post(f"{base}/explode", json={"operator": "jag"}).status_code == 400
    assert client.post(f"{base}/defer", json={}).status_code == 400
    assert client.post(f"{base}/promoted", json={"operator": "jag"}).status_code == 400    # tag required
    other = seed("other")
    assert client.post(f"{P}/backlog/{other}/decision/reject", json={"operator": "system"}).status_code == 409


def test_every_change_is_attributed_in_the_transition_log(client):
    item, h = planned()
    client.post(f"{P}/backlog/{item}/decision/approve",
                json={"operator": "jag", "plan_hash": h, "fixer_provider": "manual", "fixer_model": "m"})
    last = client.get(f"{P}/backlog/{item}").json()["transitions"][-1]
    assert (last["to_status"], last["actor"], last["actor_name"]) == (config.APPROVED, "operator", "jag")


# --------------------------------------------------------------------------- apply

def test_apply_stale_hash_and_unapproved_item_are_409_and_create_nothing(client):
    item, h = planned()
    assert client.post(f"{P}/backlog/{item}/apply", json={"plan_hash": h}).status_code == 409   # not approved
    backlog.approve(item, h, operator="jag", fixer_provider="manual", fixer_model="m")
    assert client.post(f"{P}/backlog/{item}/apply", json={"plan_hash": "f" * 64}).status_code == 409
    assert client.post(f"{P}/backlog/{item}/apply", json={"plan_hash": ""}).status_code == 400
    assert api._apply_state == {}


def test_apply_while_another_fix_holds_the_lock_is_409(client):
    item, h = planned()
    backlog.approve(item, h, operator="jag", fixer_provider="manual", fixer_model="m")
    with fixer.fixer_lock():
        r = client.post(f"{P}/backlog/{item}/apply", json={"plan_hash": h})
    assert r.status_code == 409 and "ci_fix.lock" in r.json()["detail"]
    assert backlog.get_item(item)["status"] == config.APPROVED


def test_apply_with_an_unavailable_provider_keeps_the_item_approved_and_returns_the_prompt(client):
    item, h = planned()
    backlog.approve(item, h, operator="jag", fixer_provider="no_such_provider", fixer_model="m")
    r = client.post(f"{P}/backlog/{item}/apply", json={"plan_hash": h})
    assert r.status_code == 200
    out = r.json()["outcome"]
    assert out["ok"] is False and out["status"] == config.APPROVED and out["guidance"] == "CURSOR PROMPT"
    assert backlog.get_item(item)["status"] == config.APPROVED
    assert client.get(f"{P}/backlog/{item}").json()["apply"]["outcome"]["guidance"] == "CURSOR PROMPT"


def test_a_slow_apply_returns_running_then_the_outcome_is_visible(client, monkeypatch):
    item, h = planned()
    backlog.approve(item, h, operator="jag", fixer_provider="manual", fixer_model="m")

    class Out:
        ok, status, message = True, config.READY_FOR_PROMOTE, "done"
        branch = worktree = patch_path = log_path = guidance = None
        awaiting_manual, checks = False, {}

    def slow(*_a, **_k):
        time.sleep(0.4)
        return Out()

    monkeypatch.setattr(fixer, "apply", slow)
    monkeypatch.setattr(api, "_APPLY_WAIT_S", 0.05)
    first = client.post(f"{P}/backlog/{item}/apply", json={"plan_hash": h})
    assert first.json()["running"] is True
    assert client.post(f"{P}/backlog/{item}/apply", json={"plan_hash": h}).status_code == 409   # already running
    for _ in range(40):
        st = client.get(f"{P}/backlog/{item}").json()["apply"]
        if not st["running"]:
            break
        time.sleep(0.05)
    assert st["outcome"]["status"] == config.READY_FOR_PROMOTE


# --------------------------------------------------------------------------- prod is read-only

def test_the_prod_server_refuses_every_state_change_but_serves_reads(client, monkeypatch):
    item, h = planned()
    monkeypatch.setenv("COCKPIT_ENV", "prod")
    writes = [(f"{P}/pause", {"operator": "jag"}), (f"{P}/resume", {"operator": "jag"}),
              (f"{P}/backlog/{item}/decision/approve", {"operator": "jag", "plan_hash": h}),
              (f"{P}/backlog/{item}/apply", {"plan_hash": h}), (f"{P}/evals/run", {"session_date": DAY}),
              (f"{P}/weekly/run", {}), (f"{P}/weekly/2026-W48/review", {"operator": "jag"}),
              (f"{P}/notifications/test", {}), (f"{P}/notifications/1/ack", {"operator": "jag"}),
              (f"{P}/backlog/{item}/plan", {}), (f"{P}/backlog/{item}/cleanup", {})]
    for url, body in writes:
        assert client.post(url, json=body).status_code == 403, url
    assert backlog.get_item(item)["status"] == config.PLANNED
    assert client.get(f"{P}/overview").status_code == 200 and client.get(f"{P}/backlog").status_code == 200


# --------------------------------------------------------------------------- kill switch and inbox

def test_pause_and_resume_need_a_named_operator(client):
    assert client.post(f"{P}/pause", json={}).status_code == 400
    assert client.post(f"{P}/pause", json={"operator": "jag", "reason": "ollama is thrashing"}).json()["paused"] is True
    assert client.get(f"{P}/overview").json()["control"]["by"] == "jag"
    assert client.post(f"{P}/resume", json={"operator": "jag"}).json() == {"paused": False}


def test_inbox_ack_and_test_alert(client):
    midday = datetime(2026, 11, 26, 11, 0, tzinfo=store.IST)           # outside quiet hours whatever the real time
    notify.notify("monitor.test", "P1", "FP|1", "Chain gap", "NIFTY silent for 200s", now=midday, cooldown_s=1)
    rows = client.get(f"{P}/notifications?unacked_only=true").json()["notifications"]
    assert [r["title"] for r in rows] == ["Chain gap"]
    assert client.get(f"{P}/overview").json()["banner_count"] == 1
    nid = rows[0]["notif_id"]
    assert client.post(f"{P}/notifications/{nid}/ack", json={}).status_code == 400
    assert client.post(f"{P}/notifications/{nid}/ack", json={"operator": "agent"}).status_code == 400
    assert client.post(f"{P}/notifications/{nid}/ack", json={"operator": "jag"}).status_code == 200
    assert client.get(f"{P}/overview").json()["banner_count"] == 0
    assert client.post(f"{P}/notifications/99999/ack", json={"operator": "jag"}).status_code == 404
    assert client.post(f"{P}/notifications/test", json={}).status_code == 200


def test_weekly_run_review_round_trip_and_eval_dry_run(client, monkeypatch):
    monkeypatch.setattr(postmortem, "narrate",                       # no real LLM call in a unit test
                        lambda facts, settings, build=None: (postmortem.template_narrative(facts), "template", []))
    r = client.post(f"{P}/weekly/run", json={"week": "2026-W48"})
    assert r.status_code == 200 and r.json()["status"] == "DRAFT"
    assert client.get(f"{P}/weekly/2026-W48").json()["status"] == "DRAFT"
    assert client.post(f"{P}/weekly/2026-W48/review", json={}).status_code == 400
    rv = client.post(f"{P}/weekly/2026-W48/review", json={"operator": "jag"})
    assert rv.status_code == 200 and rv.json()["reviewed_by"] == "jag"
    assert client.get(f"{P}/weekly").json()["reports"][0]["status"] == "REVIEWED"
    dry = client.post(f"{P}/evals/run", json={"session_date": "2026-11-28", "dry_run": True})   # a Saturday
    assert dry.status_code == 200 and dry.json()["overall"] == "N/A"
    assert client.get(f"{P}/evals").json() == {"evals": []}                  # dry run stores nothing
