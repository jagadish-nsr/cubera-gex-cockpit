"""W1 topology + SLO: ingest cadence, Dhan gate wait, readiness truth, restarts.

Source: ``admin_ops.db`` ``ops_events``. Thresholds are named constants and cite
``docs/sli-slo.md`` where they come from.
"""
from __future__ import annotations

import collections
from typing import Optional

from .base import (CLOSE_MIN, OPEN_MIN, SLO_END_MIN, SLO_START_MIN, AuditContext, AuditResult,
                   SourceMissing, fmt_min, hhmm_to_min, max_gap_min, no_data, percentile, safe_json)

WORKFLOW = "topology"
TITLE = "Topology and SLO"
DB = "data/journal/admin_ops.db"

# Same lot/model truth as CLAUDE.md and app/verify_exchange.py. Exact dict lookup, never a substring.
EXPECTED_LOTS = {"NIFTY": 65, "BANKNIFTY": 30, "SENSEX": 20}
EXPECTED_SIGN_MODEL = "short_call_short_put"

CHAIN_GAP_MAX_S = 120          # sli-slo: chain age <= 120 s
GATE_P50_MAX_MS = 5_000        # Dhan rate-gate wait p50; 26-Nov ran 27-34 s
GATE_P95_MAX_MS = 15_000
# chain.timing is only written for fetches that took >= 20 s (app/data_access.py), so its median
# is the median of the slow tail by construction. 24-Dec: 4 slow fetches of ~2,360 publishes read
# as "p50 17.8 s" while the live per-call gate p95 sat at 3.05 s all day. Judge how often.
GATE_SLOW_SHARE_MAX_PCT = 5.0
READINESS_BURN_MAX_PCT = 1.0   # sli-slo: readiness >= 99 % of minutes
SPOT_HELD_MAX_PCT = 5.0
HTTP_SLOW_ROUTE_MAX = 200
HTTP_ERROR_MAX = 10
INSESSION_RESTARTS_MAX = 1


def _minute(ts: str) -> Optional[int]:
    return hhmm_to_min(ts)


def audit(ctx: AuditContext) -> AuditResult:
    r = AuditResult(WORKFLOW, TITLE)
    try:
        conn = ctx.ro(DB)
    except SourceMissing as exc:
        return no_data(r, str(exc), files=["app/live_fetcher.py"]).finalize()
    d0, d1 = ctx.session_date, ctx.next_day
    try:
        rows = conn.execute(
            "SELECT ts, process, event, level, symbol, duration_ms, fields_json FROM ops_events "
            "WHERE ts >= ? AND ts < ? AND event IN "
            "('chain.published','chain.timing','slo.readiness.minute','http.slow','http.error',"
            "'process.started','sentinel.silence_resync','watchdog.restart')",
            (d0, d1),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return no_data(r, f"no ops_events for {d0}", files=["app/live_fetcher.py"]).finalize()

    by_event = collections.defaultdict(list)
    for row in rows:
        by_event[row["event"]].append(row)

    _chain_publish(ctx, r, by_event["chain.published"])
    _gate_wait(r, by_event["chain.timing"], n_published=len(by_event["chain.published"]))
    _readiness(r, by_event["slo.readiness.minute"])
    _http(r, by_event["http.slow"], by_event["http.error"])
    _restarts(r, by_event["process.started"], by_event["watchdog.restart"])
    return r.finalize()


def _chain_publish(ctx: AuditContext, r: AuditResult, pubs: list) -> None:
    per_sym = collections.defaultdict(list)
    bad_lot, bad_model = {}, {}
    held = 0
    for row in pubs:
        f = safe_json(row["fields_json"])
        sym = row["symbol"] or f.get("symbol")
        per_sym[sym].append((row["ts"], f))
        if EXPECTED_LOTS.get(sym) != f.get("contract_size"):
            bad_lot[sym] = f.get("contract_size")
        if f.get("dealer_sign_model") != EXPECTED_SIGN_MODEL:
            bad_model[sym] = f.get("dealer_sign_model")
        if f.get("spot_stale"):
            held += 1
    r.metrics["chain_published"] = {s: len(v) for s, v in sorted(per_sym.items(), key=lambda kv: str(kv[0]))}
    total = sum(len(v) for v in per_sym.values())
    r.metrics["spot_held_pct"] = round(100.0 * held / total, 2) if total else None

    if ctx.is_session_day and not pubs:
        r.add(category="availability", key="no-chain-published", severity="P0",
              title="No chain.published events on a session day",
              evidence={"session_date": ctx.session_date}, files=["app/live_fetcher.py", "app/ingest_heartbeat.py"])
        return

    # CLAUDE.md invariants: a wrong lot or a second sign model is a P0 data-truth failure.
    if bad_lot:
        r.add(category="data-truth", key="lot-size-mismatch", severity="P0",
              title="chain.published carried a lot size that differs from the confirmed lot",
              evidence={"seen": bad_lot, "expected": EXPECTED_LOTS}, files=["config.py", "app/verify_exchange.py"])
    if bad_model:
        r.add(category="data-truth", key="sign-model-drift", severity="P0",
              title="chain.published carried a sign model other than short_call_short_put",
              evidence={"seen": bad_model}, files=["config.py", "config.py"])
    if held and r.metrics["spot_held_pct"] > SPOT_HELD_MAX_PCT:
        r.add(category="data-quality", key="spot-held-share", severity="P2",
              title=f"Spot was held on {r.metrics['spot_held_pct']}% of chain publishes",
              evidence={"held": held, "total": total, "max_pct": SPOT_HELD_MAX_PCT}, files=["app/spot_ticker.py"])

    # Cadence: longest gap between publishes inside the session, per symbol.
    gaps = {}
    for sym, items in per_sym.items():
        mins = [m for m in (_minute(ts) for ts, _ in items) if m is not None and OPEN_MIN <= m <= CLOSE_MIN]
        gaps[sym] = {"max_gap_min": max_gap_min(mins), "first": fmt_min(min(mins)) if mins else "-",
                     "last": fmt_min(max(mins)) if mins else "-"}
    r.metrics["chain_cadence"] = {str(s): g for s, g in gaps.items()}
    for sym, g in gaps.items():
        if g["max_gap_min"] * 60 > CHAIN_GAP_MAX_S + 60:  # minute resolution adds up to 60 s of slack
            r.add(category="availability", key=f"chain-gap-{sym}", severity="P1",
                  title=f"{sym} chain publishing paused for {g['max_gap_min']} min inside the session",
                  evidence=g, files=["app/live_fetcher.py"], checks=["Dhan rate gate", "ingest heartbeat"])


def _gate_wait(r: AuditResult, timings: list, *, n_published: int) -> None:
    gate = []
    for row in timings:
        if row["process"] != "ingest":
            continue
        v = safe_json(row["fields_json"]).get("gate_ms")
        if isinstance(v, (int, float)):
            gate.append(v)
    if not gate:
        return
    p50, p95 = percentile(gate, 50), percentile(gate, 95)
    share = round(100.0 * len(gate) / max(n_published, len(gate)), 2)
    r.metrics["dhan_gate_ms"] = {"n": len(gate), "p50": p50, "p95": p95, "max": max(gate),
                                 "slow_fetches": len(gate), "published": n_published,
                                 "slow_share_pct": share, "sample": "fetches >= 20 s only"}
    if share <= GATE_SLOW_SHARE_MAX_PCT:
        return
    if p50 is not None and p50 > GATE_P50_MAX_MS:
        r.add(category="latency", key="dhan-gate-wait-p50", severity="P1",
              title=(f"{share:.1f}% of chain fetches were slow; their Dhan rate-gate wait p50 is "
                     f"{p50 / 1000:.1f}s (limit {GATE_P50_MAX_MS / 1000:.0f}s)"),
              evidence=r.metrics["dhan_gate_ms"], files=["data/dhan_live.py", "app/live_fetcher.py"],
              checks=["rate-gate cadence vs OI refresh need"])
    elif p95 is not None and p95 > GATE_P95_MAX_MS:
        r.add(category="latency", key="dhan-gate-wait-p95", severity="P2",
              title=f"Dhan rate-gate wait p95 is {p95 / 1000:.1f}s (limit {GATE_P95_MAX_MS / 1000:.0f}s)",
              evidence=r.metrics["dhan_gate_ms"], files=["data/dhan_live.py"])


def _readiness(r: AuditResult, mins: list) -> None:
    seen = {}
    for row in mins:
        m = _minute(row["ts"])
        if m is None or not (SLO_START_MIN <= m <= SLO_END_MIN):
            continue
        f = safe_json(row["fields_json"])
        if not f.get("market_open"):
            continue
        seen[row["ts"][:16]] = f  # one verdict per minute (last wins)
    total = len(seen)
    if not total:
        r.metrics["readiness"] = {"minutes": 0}
        r.notes.append("no readiness minutes recorded inside the SLO window")
        return
    not_ready = sum(1 for f in seen.values() if not f.get("ready"))
    degraded = sum(1 for f in seen.values() if f.get("degrade_mode") not in (None, "", "OK", "OFF_SESSION"))
    degraded_ready = sum(1 for f in seen.values()
                         if f.get("ready") and f.get("degrade_mode") not in (None, "", "OK", "OFF_SESSION"))
    modes = collections.Counter(f.get("degrade_mode") for f in seen.values())
    burn = 100.0 * not_ready / total
    r.metrics["readiness"] = {
        "minutes": total, "not_ready": not_ready, "degraded": degraded,
        "degraded_but_ready": degraded_ready, "burn_pct": round(burn, 2),
        "degraded_pct": round(100.0 * degraded / total, 2), "modes": dict(modes),
    }
    if burn > READINESS_BURN_MAX_PCT:
        r.add(category="slo", key="readiness-burn", severity="P1",
              title=f"Readiness SLO breached: {not_ready}/{total} minutes not ready ({burn:.1f}%)",
              evidence=r.metrics["readiness"], files=["app/slo_monitor.py", "web_server.py"])
    if degraded_ready:
        # A degraded book that still says ready is the "stale shown as live" failure.
        r.add(category="data-truth", key="degraded-reported-ready", severity="P1",
              title=f"{degraded_ready} minutes were CHAIN_DEGRADED but still reported ready",
              evidence=r.metrics["readiness"], files=["app/slo_monitor.py"],
              checks=["readiness must be false whenever degrade_mode is not OK"])
    elif degraded and 100.0 * degraded / total > READINESS_BURN_MAX_PCT:
        r.add(category="reliability", key="chain-degraded-share", severity="P1",
              title=f"Chains were degraded for {degraded}/{total} in-window minutes",
              evidence=r.metrics["readiness"], files=["app/live_fetcher.py", "data/dhan_live.py"])


def _http(r: AuditResult, slow: list, errors: list) -> None:
    routes = collections.Counter(safe_json(row["fields_json"]).get("route") for row in slow)
    r.metrics["http_slow_top"] = dict(routes.most_common(5))
    r.metrics["http_errors"] = len(errors)
    for route, n in routes.most_common(3):
        if route and n > HTTP_SLOW_ROUTE_MAX:
            r.add(category="latency", key=f"http-slow-{route}", severity="P2",
                  title=f"{route} logged {n} slow responses in one session",
                  evidence={"route": route, "count": n, "limit": HTTP_SLOW_ROUTE_MAX}, files=["web_server.py"])
    if len(errors) >= HTTP_ERROR_MAX:
        by_route = collections.Counter(safe_json(row["fields_json"]).get("route") for row in errors)
        r.add(category="reliability", key="http-error-volume", severity="P2",
              title=f"{len(errors)} HTTP errors in one session",
              evidence={"by_route": dict(by_route.most_common(5))}, files=["web_server.py"])


def _restarts(r: AuditResult, starts: list, watchdog: list) -> None:
    inside = collections.Counter()
    for row in starts:
        m = _minute(row["ts"])
        if row["process"] in ("web", "ingest") and m is not None and OPEN_MIN <= m <= CLOSE_MIN:
            inside[row["process"]] += 1
    r.metrics["in_session_starts"] = dict(inside)
    r.metrics["watchdog_restarts"] = len(watchdog)
    if watchdog:
        r.add(category="reliability", key="watchdog-restart", severity="P1",
              title=f"Watchdog restarted a process {len(watchdog)} time(s) during the session",
              evidence={"count": len(watchdog)}, files=["app/event_loop_watchdog.py"])
    for proc, n in inside.items():
        if n > INSESSION_RESTARTS_MAX:
            r.add(category="reliability", key=f"in-session-restarts-{proc}", severity="P2",
                  title=f"{proc} started {n} times inside the session window",
                  evidence={"process": proc, "starts": n}, files=["run_ingest.sh"])
