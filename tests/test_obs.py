"""Structured logs, workflow events, HTTP counters, and stale-process alerts."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from datetime import datetime, timedelta

import pytest
from fastapi import FastAPI, Response

import data.holidays as holidays
from app.admin import db
from app.admin.clock import IST
from app.admin.health_daemon import evaluate_alerts
from app.admin.routes import register_admin_routes
from app.obs import (
    bind,
    book_fields,
    configure,
    current,
    event,
    heartbeat,
    install,
    observe_request,
    process_name,
    redact_mapping,
    redact_text,
    reset,
)
from app.obs import metrics


@pytest.fixture(autouse=True)
def ledger(tmp_path, monkeypatch):
    cache: dict[int, set] = {}

    def load(year: int):
        if year not in cache:
            from datetime import date
            found = set()
            names = {}
            for iso, name in holidays.NSE_HOLIDAY_NAMES.items():
                day = date.fromisoformat(iso)
                if day.year == year:
                    found.add(day)
                    names[day] = name
            cache[year] = found
            holidays._calendar_names_cache[year] = names
        return cache[year]

    monkeypatch.setattr(holidays, "_load_or_fetch", load)
    db.set_db_path(tmp_path / "admin_ops.db")
    reset(tmp_path)
    metrics.reset()
    configure("test", log_dir=tmp_path)
    yield tmp_path
    reset()
    metrics.reset()
    db.set_db_path(None)


def _asgi(app, method: str, path: str, query: str = ""):
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": query.encode(),
        "headers": [],
    }
    body = []
    status = [None]
    headers = {}

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        if message["type"] == "http.response.start":
            status[0] = message["status"]
            for key, value in message.get("headers", []):
                headers[key.decode().lower()] = value.decode()
        elif message["type"] == "http.response.body":
            body.append(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    return status[0], headers, b"".join(body)


def _handlers():
    return [h for h in logging.getLogger().handlers if getattr(h, "_cubera_obs", False)]


def _token(hours: float) -> dict:
    return {"present": True, "hours_left": hours, "expired": False, "source": "file"}


def _feed() -> dict:
    return {"ws_connected": True, "last_tick_age_s": 1.0, "is_live": True}


def test_redaction_drops_token_and_bearer():
    hidden = redact_mapping({"token": "super-secret", "symbol": "NIFTY"})
    assert hidden["token"] == "[redacted]"
    assert hidden["symbol"] == "NIFTY"
    bearer = redact_text("Authorization: Bearer abcdefghijklmnop")
    assert "abcdefghijklmnop" not in bearer
    jwt = (
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
        "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
        "dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U"
    )
    assert "eyJ" not in redact_text(jwt)


def test_configure_is_idempotent_and_writes_one_json_line(tmp_path):
    before = len(_handlers())
    configure("other", log_dir=tmp_path)
    logging.getLogger("cubera.probe").info("hello")
    assert len(_handlers()) == before
    for handler in _handlers():
        handler.flush()
    lines = (tmp_path / "test.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["msg"] == "hello"
    assert payload["process"] == "test"
    assert "ts" in payload


def test_event_keeps_lot_and_sign_and_drops_the_token():
    trace = event(
        "chain.published",
        symbol="NIFTY",
        contract_size=65,
        dealer_sign_model="short_call_short_put",
        token="secret-value",
        message="saw Bearer abcdefghijklmnop",
    )
    rows = db.list_ops_events()
    assert len(rows) == 1
    row = rows[0]
    assert row["trace_id"] == trace
    assert row["fields"]["contract_size"] == 65
    assert row["fields"]["dealer_sign_model"] == "short_call_short_put"
    assert row["fields"]["token"] == "[redacted]"
    blob = json.dumps(row)
    assert "secret-value" not in blob
    assert "abcdefghijklmnop" not in blob
    for handler in _handlers():
        handler.flush()


def test_book_fields_name_the_sign():
    class Levels:
        spot = 24000.0
        call_wall = 24200.0
        put_wall = 23800.0
        flip = 24100.0
        total_net_gex = -5.0
        dealer_sign_model = "short_call_short_put"
        oi_timestamp = "2026-10-27T10:00:00+05:30"
        oi_stale = False

    class Book:
        symbol = "NIFTY"
        levels = Levels()

    import config
    fields = book_fields(Book())
    assert fields["sign"] == "put-heavy"
    assert fields["contract_size"] == config.INDICES["NIFTY"].lot_size
    assert fields["dealer_sign_model"] == "short_call_short_put"
    assert "per_strike" not in fields
    assert fields["degraded"] is False and fields["circuit_state"] is None


def test_book_fields_carry_lkgs_degraded_state():
    """An LKGS republish must not read as a live book in chain.published (7-Dec SENSEX)."""
    class Levels:
        spot = 84164.28
        total_net_gex = -1.0
        oi_stale = False

    class Book:
        symbol = "SENSEX"
        levels = Levels()
        is_degraded = True
        degraded_reason = "Live feed error: chain spot missing"
        circuit_state = "open"

    fields = book_fields(Book())
    assert fields["oi_stale"] is False
    assert fields["degraded"] is True
    assert fields["degraded_reason"].startswith("Live feed error")
    assert fields["circuit_state"] == "open"


def test_trace_id_does_not_cross_threads():
    seen = {}

    def worker():
        seen["trace"] = current()["trace_id"]

    with bind(trace_id="abc123"):
        thread = threading.Thread(target=worker)
        thread.start()
        thread.join()
        assert current()["trace_id"] == "abc123"
    assert seen["trace"] is None


def test_fast_http_200_is_a_counter_and_a_500_is_an_event():
    app = FastAPI()
    install(app)

    @app.get("/ok")
    def ok():
        return {"ok": True}

    @app.get("/bad")
    def bad():
        return Response(status_code=500)

    status, headers, _body = _asgi(app, "GET", "/ok")
    assert status == 200
    assert headers.get("x-request-id")
    assert db.list_ops_events(event="http.error") == []
    assert metrics.snapshot()["by_class"]["2xx"] == 1

    observe_request("GET", "/static/js/admin.js", 200, 1.0, "asset")
    assert metrics.snapshot()["count"] == 1

    observe_request("GET", "/api/cockpit-data", 200, 12.0, "poll")
    assert db.list_ops_events() == []
    assert metrics.snapshot()["count"] == 2

    _asgi(app, "GET", "/bad")
    rows = db.list_ops_events(event="http.error")
    assert len(rows) == 1
    assert rows[0]["level"] == "ERROR"
    assert metrics.snapshot()["by_class"]["5xx"] == 1


def test_prune_drops_events_older_than_seven_days(tmp_path):
    old = (datetime.now(IST) - timedelta(days=8)).isoformat(timespec="seconds")
    db.insert_ops_event({
        "ts": old,
        "process": "test",
        "event": "old.row",
        "level": "INFO",
        "trace_id": "old",
        "symbol": None,
        "duration_ms": None,
        "message": "old",
        "fields_json": "{}",
    })
    event("fresh.row", message="fresh")
    now = datetime.now(IST)
    evaluate_alerts(
        root=tmp_path,
        now=now,
        token_fn=lambda: _token(10.0),
        feed_fn=_feed,
        include_gaps=False,
    )
    names = [row["event"] for row in db.list_ops_events(limit=20)]
    assert "old.row" not in names
    assert "fresh.row" in names


def test_stale_heartbeat_alerts_only_for_a_process_that_beat_today(tmp_path):
    now = datetime(2026, 10, 23, 12, 0, tzinfo=IST)
    quiet = evaluate_alerts(
        root=tmp_path,
        now=now,
        token_fn=lambda: _token(10.0),
        feed_fn=_feed,
        include_gaps=False,
    )
    assert quiet["badge_count"] == 0

    yesterday = datetime(2026, 10, 22, 12, 0, tzinfo=IST)
    db.upsert_ops_status(
        process="replay",
        name="heartbeat",
        now_iso=yesterday.isoformat(timespec="seconds"),
        beat=True,
        pid=9,
    )
    still = evaluate_alerts(
        root=tmp_path,
        now=now,
        token_fn=lambda: _token(10.0),
        feed_fn=_feed,
        include_gaps=False,
    )
    assert still["badge_count"] == 0

    stale_at = datetime(2026, 10, 23, 11, 56, tzinfo=IST)
    db.upsert_ops_status(
        process="web",
        name="heartbeat",
        now_iso=stale_at.isoformat(timespec="seconds"),
        beat=True,
        pid=42,
    )
    raised = evaluate_alerts(
        root=tmp_path,
        now=now,
        token_fn=lambda: _token(10.0),
        feed_fn=_feed,
        include_gaps=False,
    )
    assert raised["badge_count"] == 1
    rows = db.list_alerts()
    assert len(rows) == 1
    assert rows[0]["fingerprint"] == "PROCESS|web"
    assert rows[0]["severity"] == "WARNING"

    fresh = datetime(2026, 10, 23, 11, 58, tzinfo=IST)
    db.upsert_ops_status(
        process="web",
        name="heartbeat",
        now_iso=fresh.isoformat(timespec="seconds"),
        beat=True,
        pid=42,
    )
    cleared = evaluate_alerts(
        root=tmp_path,
        now=now,
        token_fn=lambda: _token(10.0),
        feed_fn=_feed,
        include_gaps=False,
    )
    assert cleared["badge_count"] == 0
    assert db.list_alerts() == []


def test_admin_ops_route_returns_events_and_heartbeats():
    event(
        "chain.published",
        symbol="NIFTY",
        contract_size=65,
        dealer_sign_model="short_call_short_put",
        duration_ms=1200.0,
        network_ms=1000.0,
        compute_ms=200.0,
    )
    heartbeat()
    app = FastAPI()
    register_admin_routes(app)
    status, _headers, raw = _asgi(app, "GET", "/api/admin/ops", "event=chain.published&limit=10")
    assert status == 200
    body = json.loads(raw)
    assert body["events"][0]["event"] == "chain.published"
    assert body["events"][0]["fields"]["dealer_sign_model"] == "short_call_short_put"
    assert any(row["name"] == "heartbeat" and row["process"] == process_name() for row in body["heartbeats"])
    assert any(row["name"] == "chain.published" for row in body["workflows"])
    assert "rpm" in body["http"]
    assert "p95_ms" in body["http"]
    assert "in_flight" in body["http"]
    assert "external" in body and "rate_gate" in body["external"]
    assert "infra" in body and "wal_mb" in body["infra"]
    assert "resilience" in body and "NIFTY" in body["resilience"]
    assert "events_summary" in body
    assert "chain" in body and "ALL" in body["chain"]
    _status, _headers, empty_raw = _asgi(app, "GET", "/api/admin/ops", "process=missing")
    assert json.loads(empty_raw)["events"] == []


def test_http_ring_rpm_percentiles_and_inflight():
    metrics.reset()
    metrics.begin_request()
    assert metrics.snapshot()["in_flight"] == 1
    metrics.end_request()
    for i in range(20):
        metrics.note(200, 10.0 + i, route="/api/gex")
    metrics.note(500, 50.0, route="/api/gex")
    metrics.note_loop_lag(12.0)
    snap = metrics.snapshot()
    assert snap["count"] == 21
    assert snap["rpm"] == 21
    assert snap["error_rpm"] == 1
    assert snap["p50_ms"] > 0
    assert snap["p95_ms"] >= snap["p50_ms"]
    assert snap["top_routes"][0]["route"] == "/api/gex"
    assert snap["loop_lag_p95_ms"] >= 12.0
    assert snap["in_flight"] == 0


def test_chain_latency_rollup_reads_network_compute():
    now = datetime.now(IST).isoformat(timespec="seconds")
    db.insert_ops_event({
        "ts": now,
        "process": "web",
        "event": "chain.published",
        "level": "INFO",
        "trace_id": "t1",
        "symbol": "NIFTY",
        "duration_ms": 20000.0,
        "message": "chain.published",
        "fields_json": json.dumps({"network_ms": 18000.0, "compute_ms": 2000.0}),
    })
    db.insert_ops_event({
        "ts": now,
        "process": "web",
        "event": "chain.published",
        "level": "INFO",
        "trace_id": "t2",
        "symbol": "NIFTY",
        "duration_ms": 22000.0,
        "message": "chain.published",
        "fields_json": json.dumps({"network_ms": 20000.0, "compute_ms": 2000.0}),
    })
    since = (datetime.now(IST) - timedelta(minutes=15)).isoformat(timespec="seconds")
    summary = db.summarize_chain_latency(since)
    assert summary["NIFTY"]["n"] == 2
    assert summary["NIFTY"]["network_avg_ms"] == 19000.0
    assert summary["ALL"]["n"] == 2


def test_huge_event_fields_stay_valid_json_and_event_ts_index_exists():
    huge_stack = "Frame line -> some/deep/path.py:123\n" * 400  # >14,000 chars
    event("watchdog.stall", level="ERROR", ok=False, stack=huge_stack)
    rows = db.list_ops_events(event="watchdog.stall", limit=5)
    assert len(rows) == 1
    assert rows[0]["fields"].get("_truncated") is True
    assert "stack" in rows[0]["fields"] or "preview" in rows[0]["fields"]

    # Verify composite (event, ts) index exists for fast SLO/admin rollups.
    import sqlite3
    con = sqlite3.connect(str(db.db_path()))
    idx_names = {
        r[1] for r in con.execute("PRAGMA index_list('ops_events')").fetchall()
    }
    con.close()
    assert "idx_ops_events_event_ts" in idx_names


def test_obs_http_middleware_does_not_stall_loop_when_db_lock_is_held():
    import time

    app = FastAPI()
    install(app)

    @app.get("/boom")
    def boom():
        return Response(status_code=503)

    # Ensure DB schema is initialized before holding write lock.
    event("boot.probe")
    released = threading.Event()
    acquired = threading.Event()

    def hold_db_write_lock():
        with db._lock:
            acquired.set()
            released.wait(timeout=2.0)

    blocker = threading.Thread(target=hold_db_write_lock, daemon=True)
    blocker.start()
    assert acquired.wait(timeout=1.0)
    try:
        t0 = time.perf_counter()
        status, _headers, _body = _asgi(app, "GET", "/boom")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        assert status == 503
        # Middleware must enqueue without waiting on db._lock!
        assert elapsed_ms < 150.0
    finally:
        released.set()
        blocker.join(timeout=1.0)

    rows = db.list_ops_events(event="http.error")
    assert any(r["fields"].get("route") == "/boom" for r in rows)


def test_slow_event_records_the_server_timing_split():
    """The route's ContextVar does not survive the middleware, so the header is the record."""
    from app.obs.http import stages_from_server_timing

    parsed = stages_from_server_timing("load;dur=40.0, build;dur=2400.5")
    assert parsed == {"load": 40.0, "build": 2400.5}
    observe_request(
        "GET", "/api/cockpit-data", 200, 2440.0, "trace",
        stages=parsed,
    )
    rows = db.list_ops_events(event="http.slow")
    assert rows[0]["fields"]["stages_ms"] == {"load": 40.0, "build": 2400.5}


def test_middleware_journals_server_timing_even_without_the_contextvar(monkeypatch):
    captured = {}

    def spy(method, path, status, duration_ms, trace_id, *, async_journal=False, stages=None):
        captured["stages"] = stages
        captured["route"] = path

    monkeypatch.setattr("app.obs.http.observe_request", spy)
    app = FastAPI()
    install(app)

    @app.get("/api/cockpit-data")
    def cockpit():
        return Response(
            content=b"{}",
            media_type="application/json",
            headers={"Server-Timing": "load;dur=40.0, build;dur=2400.0"},
        )

    status, _headers, _body = _asgi(app, "GET", "/api/cockpit-data")
    assert status == 200
    assert captured["stages"] == {"load": 40.0, "build": 2400.0}


def test_book_fields_name_the_chain_spot_origin():
    class Levels:
        spot = 84164.28
        total_net_gex = -1.0

    class Book:
        symbol = "SENSEX"
        levels = Levels()
        chain_spot_origin = "ws_tick"

    assert book_fields(Book())["chain_spot_origin"] == "ws_tick"
