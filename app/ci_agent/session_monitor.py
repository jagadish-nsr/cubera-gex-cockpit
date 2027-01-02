"""Intraday session monitor: read-only observation of the production cockpit.

Per tick (every 60 s, 09:00-15:45 IST on live session days) it reads, never writes:

* ``GET`` on a fixed allowlist of prod endpoints (health, admin ops, session checklist),
* the listener process cwd for the prod port and the prod git tag,
* newly appended bytes of the prod ``logs/ingest.jsonl`` and ``logs/web.jsonl``.

It never calls Dhan, never opens a prod database, and never writes under the prod tree.
Findings go to ``ci_incidents`` (and the notification router) in the shared CI store.

``detect`` is a pure function over an :class:`Observation`, so every rule is testable with
a hand-built dict. A group of signals that could not be observed this tick (for example
health when the server is down) never counts toward clearing an open incident.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from app.admin.db import safe_json_dumps
from app.ci_agent import config, notify, store

log = logging.getLogger("ci_agent.monitor")

# --- thresholds (named; the SLO values come from docs/sli-slo.md) --------------------------
HEALTH_FAIL_TICKS = 3  # consecutive failed health probes before "unreachable" is a P0
NOT_READY_STREAK_CRIT = 3  # same as app/slo_monitor.py
CHAIN_STALE_S = 120.0
SPOT_STALE_S = 45.0
GATE_WAIT_P95_WARN_MS = 15_000.0
# One slow chain.timing is a lone tail fetch: 22-24 Dec logged 2-6 a day at 5-min tape ticks while
# publishes kept a 35 s cadence. A repeat inside the window is a congested gate.
GATE_SLOW_REPEAT = 3
GATE_SLOW_WINDOW_S = 1800.0
LOOP_LAG_P95_WARN_MS = 5_000.0
WAL_WARN_MB = 25.0
HTTP_5XX_P1_COUNT = 5
HTTP_SLOW_BURST = 5
BOOK_STALE_LAG_S = 120.0
LOG_HTTP_ERROR_BURST = 3
CLEAR_TICKS = 2  # consecutive observed ticks without a signal before an incident resolves
FLAP_NOTICE_AT = 4  # reopen count that triggers the single "flapping" notice
TOPOLOGY_EVERY_TICKS = 5
MAX_LOG_READ_BYTES = 2_000_000

DEFAULT_BASE_URL = "http://localhost:8640"
ADMIN_HINT = "Admin tab at http://localhost:8640"

# The only paths this monitor will GET. Anything else raises, so a typo can never hit a
# route that writes or spends Dhan quota.
READ_ONLY_PATHS = frozenset({
    "/api/health", "/api/admin/ops", "/api/admin/session-checklist",
})
LOG_FILES = ("ingest.jsonl", "web.jsonl")


# ---------------------------------------------------------------------------
# Data shapes
# ---------------------------------------------------------------------------


@dataclass
class Signal:
    fingerprint: str  # "LIVE|<group>.<key>[|<SYMBOL>]"
    severity: str
    category: str
    workflow: str
    title: str
    description: str
    action: str
    evidence: dict = field(default_factory=dict)

    @property
    def group(self) -> str:
        return group_of(self.fingerprint)


def group_of(fingerprint: str) -> str:
    return fingerprint.split("|")[1].split(".")[0] if fingerprint.count("|") >= 1 else ""


@dataclass
class LogDigest:
    watchdog_restart: int = 0
    watchdog_stall: int = 0
    http_error: int = 0
    book_stale: list = field(default_factory=list)  # [{symbol, lag_s}]
    chain_timing_slow: list = field(default_factory=list)  # [{symbol, gate_ms}]
    lines: int = 0


@dataclass
class Observation:
    now: datetime
    session_date: str
    health: Optional[dict]
    ops: Optional[dict]
    checklist: Optional[dict]
    topology: Optional[dict]  # None when not probed this tick
    prod_tag: Optional[str]
    logs: LogDigest
    state: dict
    prod_dir: Path = field(default_factory=lambda: config.PROD_DIR)


@dataclass
class Detection:
    signals: list
    observed: set  # groups actually observed this tick


# ---------------------------------------------------------------------------
# Window
# ---------------------------------------------------------------------------


def session_date_of(now: datetime) -> str:
    return now.astimezone(store.IST).date().isoformat()


def window_bounds(now: datetime) -> Optional[tuple]:
    """``(start, end)`` of today's monitor window, or None when it is not a live session day.

    Start is the pre-open minute; end is five minutes after the F&O close, so a regular
    day is 09:00 to 15:45 IST. Muhurat days use their own clock from the session calendar.
    """
    from data.session_calendar import clock_for, is_live_session_day

    t = now.astimezone(store.IST)
    if not is_live_session_day(t.date()):
        return None
    clock = clock_for(t.date())
    midnight = t.replace(hour=0, minute=0, second=0, microsecond=0)
    return (midnight + timedelta(minutes=clock.preopen_min),
            midnight + timedelta(minutes=clock.fno_close_min + 5))


def in_monitor_window(now: datetime) -> bool:
    bounds = window_bounds(now)
    return bool(bounds) and bounds[0] <= now.astimezone(store.IST) < bounds[1]


# ---------------------------------------------------------------------------
# Probes (read-only)
# ---------------------------------------------------------------------------


class ProdProbe:
    def __init__(self, base_url: str = DEFAULT_BASE_URL, timeout_s: float = 5.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_s = timeout_s

    def get(self, path: str, params: Optional[dict] = None) -> Optional[dict]:
        if path not in READ_ONLY_PATHS:
            raise ValueError(f"{path!r} is not on the read-only allowlist")
        import requests

        try:
            resp = requests.get(self.base_url + path, params=params, timeout=self.timeout_s)
            if resp.status_code != 200:
                return None
            data = resp.json()
            return data if isinstance(data, dict) else None
        except Exception:  # noqa: BLE001 - an unreachable server is a signal, not a crash
            return None


def probe_listener_cwd(port: int) -> dict:
    """Working directory of whatever listens on ``port``. Read-only (``lsof``)."""
    try:
        out = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fp"],
            capture_output=True, text=True, timeout=8,
        ).stdout
        pids = sorted({int(l[1:]) for l in out.splitlines() if l.startswith("p") and l[1:].isdigit()})
        if not pids:
            return {"pids": [], "cwds": [], "error": f"nothing listening on {port}"}
        cwds = []
        for pid in pids:
            res = subprocess.run(["lsof", "-nP", "-p", str(pid), "-a", "-d", "cwd", "-Fn"],
                                 capture_output=True, text=True, timeout=8).stdout
            cwds += [l[1:] for l in res.splitlines() if l.startswith("n")]
        return {"pids": pids, "cwds": cwds, "error": None if cwds else "cwd unreadable"}
    except Exception as exc:  # noqa: BLE001
        return {"pids": [], "cwds": [], "error": f"{type(exc).__name__}: {exc}"}


def probe_prod_tag(prod_dir: Path) -> Optional[str]:
    try:
        out = subprocess.run(["git", "-C", str(prod_dir), "describe", "--tags", "--abbrev=0"],
                             capture_output=True, text=True, timeout=8)
        tag = out.stdout.strip()
        return tag or None
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------------
# Log tail (incremental, byte offset)
# ---------------------------------------------------------------------------


def tail_new_lines(path: Path, entry: Optional[dict]) -> tuple:
    """Return ``(complete_lines, new_entry)`` for bytes appended since ``entry``.

    First sight of a file starts at its end (no replay of history). A rotated file
    (different inode, or smaller than the offset) is read from the start.
    """
    try:
        st = path.stat()
    except OSError:
        return [], entry
    if entry is None:
        return [], {"inode": st.st_ino, "offset": st.st_size}
    offset = entry.get("offset", 0)
    if entry.get("inode") != st.st_ino or st.st_size < offset:
        offset = 0
    if st.st_size == offset:
        return [], {"inode": st.st_ino, "offset": offset}
    with open(path, "rb") as fh:
        fh.seek(offset)
        chunk = fh.read(MAX_LOG_READ_BYTES)
    cut = chunk.rfind(b"\n")
    if cut < 0:
        return [], {"inode": st.st_ino, "offset": offset}  # no complete line yet
    lines = chunk[: cut + 1].decode("utf-8", errors="replace").splitlines()
    return lines, {"inode": st.st_ino, "offset": offset + cut + 1}


def digest_lines(lines: list, into: Optional[LogDigest] = None) -> LogDigest:
    d = into or LogDigest()
    for raw in lines:
        raw = raw.strip()
        if not raw:
            continue
        d.lines += 1
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        ev = rec.get("event")
        if ev == "watchdog.restart":
            d.watchdog_restart += 1
        elif ev == "watchdog.stall":
            d.watchdog_stall += 1
        elif ev == "http.error":
            d.http_error += 1
        elif ev == "book.stale":
            lag = rec.get("lag_s")
            if isinstance(lag, (int, float)) and lag >= BOOK_STALE_LAG_S:
                d.book_stale.append({"symbol": rec.get("symbol"), "lag_s": lag})
        elif ev == "chain.timing":
            gate = rec.get("gate_ms")
            if isinstance(gate, (int, float)) and gate > GATE_WAIT_P95_WARN_MS:
                d.chain_timing_slow.append({"symbol": rec.get("symbol"), "gate_ms": gate})
    return d


# ---------------------------------------------------------------------------
# Detection (pure)
# ---------------------------------------------------------------------------


def _g(d: Any, *path: str, default: Any = None) -> Any:
    for key in path:
        if not isinstance(d, dict):
            return default
        d = d.get(key)
    return default if d is None else d


def detect(obs: Observation) -> Detection:
    sigs: list = []
    observed = {"reach", "logs"}
    st = obs.state
    h = obs.health

    if h is None:
        st["health_failures"] = int(st.get("health_failures", 0)) + 1
        if st["health_failures"] >= HEALTH_FAIL_TICKS:
            sigs.append(Signal(
                "LIVE|reach.unreachable", "P0", "RELIABILITY", "topology",
                "Production cockpit is not answering /api/health",
                f"{st['health_failures']} consecutive health probes failed.",
                "Check run_prod.sh, logs/prod.log, and the launchd job for :8640.",
                {"failed_ticks": st["health_failures"]},
            ))
    else:
        st["health_failures"] = 0

    # --- readiness group: only meaningful when health answered -------------------------
    if h is not None:
        observed.add("readiness")
        ready = _g(h, "readiness", "ready", default=bool(h.get("ready", True)))
        market_open = bool(_g(h, "readiness", "market_open", default=h.get("market_open", False)))
        probes = _g(h, "readiness", "probes", default={}) or {}
        th = _g(h, "readiness", "thresholds", default={}) or {}
        chain_stale = float(th.get("chain_stale_s", CHAIN_STALE_S))
        spot_stale = float(th.get("spot_stale_s", SPOT_STALE_S))

        if market_open and not ready:
            st["not_ready_streak"] = int(st.get("not_ready_streak", 0)) + 1
        else:
            st["not_ready_streak"] = 0
        if st["not_ready_streak"] >= NOT_READY_STREAK_CRIT:
            sigs.append(Signal(
                "LIVE|readiness.not-ready", "P0", "RELIABILITY", "topology",
                "Readiness is false during the session",
                f"ready=false for {st['not_ready_streak']} consecutive minutes "
                f"(degrade_mode={_g(h, 'readiness', 'degrade_mode')}).",
                "Open the Admin session checklist and clear the first failing probe.",
                {"reasons": _g(h, "readiness", "reasons", default=[]),
                 "degrade_mode": _g(h, "readiness", "degrade_mode")},
            ))

        token = probes.get("token") or {}
        if token and token.get("ok") is False:
            sigs.append(Signal(
                "LIVE|readiness.token", "P0" if market_open else "P1", "RELIABILITY", "topology",
                "Dhan token is expired or inside the 2 hour floor",
                f"hours_left={token.get('hours_left')}, reason={token.get('reason')}.",
                "Refresh the Dhan token now; no chain, spot, or feed data without it.",
                {"hours_left": token.get("hours_left"), "reason": token.get("reason")},
            ))

        ingest = probes.get("ingest") or {}
        if ingest.get("required") and ingest.get("ok") is False:
            sigs.append(Signal(
                "LIVE|readiness.ingest-heartbeat", "P0" if market_open else "P1", "RELIABILITY", "topology",
                "Ingest heartbeat is stale",
                f"age_s={ingest.get('age_s')}, reason={ingest.get('reason')}.",
                "Check scripts/run_ingest.py and logs/ingest.log; restart via run_prod.sh if dead.",
                {"age_s": ingest.get("age_s"), "reason": ingest.get("reason")},
            ))

        if market_open:
            for sym, c in sorted((probes.get("chains") or {}).items()):
                if c.get("degraded"):
                    sigs.append(Signal(
                        f"LIVE|readiness.lkgs-degraded|{sym}", "P1", "DATA_TRUTH", "market_data",
                        f"{sym} is serving a last-known-good book",
                        f"Degraded book, age_s={c.get('age_s')}.",
                        "Check the chain publish loop and the Dhan gate wait.",
                        {"symbol": sym, "age_s": c.get("age_s")},
                    ))
                elif not c.get("has_snapshot") or (c.get("age_s") or 0) > chain_stale:
                    sigs.append(Signal(
                        f"LIVE|readiness.chain-gap|{sym}", "P1", "RELIABILITY", "market_data",
                        f"{sym} chain has not published for over {int(chain_stale)}s",
                        f"age_s={c.get('age_s')}, reason={c.get('reason')}.",
                        "Check logs/ingest.jsonl for chain.timing and the circuit state.",
                        {"symbol": sym, "age_s": c.get("age_s"), "reason": c.get("reason")},
                    ))
            for sym, s in sorted((probes.get("spots") or {}).items()):
                if s.get("ok") is False and (s.get("age_s") or 0) > spot_stale:
                    sigs.append(Signal(
                        f"LIVE|readiness.spot-stale|{sym}", "P1", "RELIABILITY", "market_data",
                        f"{sym} spot is older than {int(spot_stale)}s",
                        f"age_s={s.get('age_s')}, source={s.get('source')}.",
                        "Check the spot WebSocket and the REST fallback.",
                        {"symbol": sym, "age_s": s.get("age_s"), "source": s.get("source")},
                    ))
            feed = probes.get("feed") or {}
            if feed.get("ok") is False:
                sigs.append(Signal(
                    "LIVE|readiness.feed-silence", "P1", "RELIABILITY", "market_data",
                    "Spot WebSocket feed is silent or disconnected",
                    f"reason={feed.get('reason')}, last_tick_age_s={feed.get('last_tick_age_s')}, "
                    f"ws_error={feed.get('ws_error')}.",
                    "Check the ingest process and the Dhan WebSocket connection.",
                    {"reason": feed.get("reason"), "last_tick_age_s": feed.get("last_tick_age_s")},
                ))
            for sym, c in sorted((probes.get("circuits") or {}).items()):
                if str(c.get("state", "CLOSED")).upper() == "OPEN":
                    sigs.append(Signal(
                        f"LIVE|readiness.circuit-open|{sym}", "P1", "RELIABILITY", "market_data",
                        f"{sym} circuit breaker is OPEN",
                        f"consecutive_failures={c.get('consecutive_failures')}, "
                        f"cooldown_remaining={c.get('cooldown_remaining')}.",
                        "Check Dhan errors in logs/ingest.jsonl; the breaker will retry after cooldown.",
                        {"symbol": sym, "failures": c.get("consecutive_failures")},
                    ))
            nse = probes.get("nse_fallback") or {}
            if nse.get("active"):
                sigs.append(Signal(
                    "LIVE|readiness.nse-fallback", "P1", "DATA_TRUTH", "market_data",
                    "A book is coming from the NSE scrape, not Dhan",
                    f"symbols={nse.get('symbols')}.",
                    "Treat these books as lower trust until Dhan chains resume.",
                    {"symbols": nse.get("symbols")},
                ))

    # --- ops group ---------------------------------------------------------------------
    ops = obs.ops
    if ops is not None:
        observed.add("ops")
        gate = _g(ops, "external", "rate_gate", "chain", default={}) or {}
        if (gate.get("calls") or 0) > 0 and (gate.get("wait_p95_ms") or 0) > GATE_WAIT_P95_WARN_MS:
            sigs.append(Signal(
                "LIVE|ops.gate-wait", "P2", "PERFORMANCE", "topology",
                "Dhan chain rate-gate wait is high",
                f"wait_p95_ms={gate.get('wait_p95_ms')} over the last window.",
                "Check for a second /optionchain caller holding the chain-quota lease.",
                {"wait_p95_ms": gate.get("wait_p95_ms"), "calls": gate.get("calls")},
            ))
        lag = _g(ops, "http", "loop_lag_p95_ms", default=0) or 0
        if lag >= LOOP_LAG_P95_WARN_MS:
            sigs.append(Signal(
                "LIVE|ops.loop-lag", "P2", "PERFORMANCE", "topology",
                "Event loop lag p95 is high",
                f"loop_lag_p95_ms={lag}.", "Look for a blocking call on the serve loop.",
                {"loop_lag_p95_ms": lag},
            ))
        for name, mb in sorted((_g(ops, "infra", "wal_mb", default={}) or {}).items()):
            if isinstance(mb, (int, float)) and mb > WAL_WARN_MB:
                sigs.append(Signal(
                    f"LIVE|ops.wal|{name}", "P2", "PERFORMANCE", "topology",
                    f"{name} WAL is over {int(WAL_WARN_MB)} MB",
                    f"wal_mb={mb}.", "A long reader may be blocking checkpoints.",
                    {"db": name, "wal_mb": mb},
                ))
        err5 = _g(ops, "http", "window_by_class", "5xx", default=0) or 0
        if err5 > 0:
            sigs.append(Signal(
                "LIVE|ops.http-5xx", "P1" if err5 >= HTTP_5XX_P1_COUNT else "P2", "RELIABILITY", "topology",
                "Server errors (5xx) in the last window",
                f"{err5} responses with 5xx.", "Check logs/web.jsonl for http.error.",
                {"count_5xx": err5},
            ))
        slow = _g(ops, "http", "window_slow", default=0) or 0
        if slow >= HTTP_SLOW_BURST:
            routes = _g(ops, "http", "top_slow_routes", default=[]) or []
            sigs.append(Signal(
                "LIVE|ops.http-slow", "P2", "PERFORMANCE", "topology",
                "Burst of slow HTTP responses",
                f"{slow} slow responses in the window; top route "
                f"{(routes[0] or {}).get('route') if routes else 'n/a'}.",
                "Profile the slow route; check lock contention.",
                {"window_slow": slow, "top_slow_routes": routes[:3]},
            ))
        wd = _g(ops, "infra", "watchdog_restarts", default=None)
        if isinstance(wd, (int, float)):
            base = st.setdefault("watchdog_baseline", wd)
            if wd > base:
                sigs.append(Signal(
                    "LIVE|ops.watchdog-restart", "P0", "RELIABILITY", "topology",
                    "Watchdog restarted the serve process mid-session",
                    f"watchdog_restarts rose from {base} to {wd}. The SLO is zero.",
                    "Read the stack in logs/web.jsonl (watchdog.restart) and file the blocking call.",
                    {"before": base, "after": wd},
                ))

    # --- checklist group ---------------------------------------------------------------
    if obs.checklist is not None:
        observed.add("checklist")
        for chk in obs.checklist.get("checks") or []:
            if chk.get("skipped") or chk.get("ok", True):
                continue
            cid = chk.get("id")
            if cid in ("ideas_vwap", "vwap_refuse_burn"):
                sigs.append(Signal(
                    f"LIVE|checklist.{cid}", "P1", "CORRECTNESS", "recommendations",
                    "Ideas are blocked by a missing session VWAP",
                    f"{chk.get('label')}: {chk.get('detail')}.",
                    "Fix the VWAP wiring; do not lower the gate (docs/sli-slo.md).",
                    {"check": cid, "detail": chk.get("detail")},
                ))
            elif cid == "tape_completeness":
                sigs.append(Signal(
                    "LIVE|checklist.tape-completeness", "P2", "DATA_TRUTH", "order_flow",
                    "Sentinel 1m tape is behind the expected bar count",
                    f"{chk.get('detail')}.", "Check the Sentinel resync lane.",
                    {"check": cid, "detail": chk.get("detail")},
                ))

    # --- topology group (probed every few ticks) ---------------------------------------
    if obs.topology is not None:
        observed.add("topology")
        topo = obs.topology
        prod = str(Path(obs.prod_dir).resolve())
        cwds = [str(Path(c).resolve()) for c in topo.get("cwds") or []]
        if topo.get("error") and not cwds:
            sigs.append(Signal(
                "LIVE|topology.unverified", "P2", "RELIABILITY", "topology",
                "Cannot verify which tree serves :8640",
                f"{topo.get('error')}.", "Run lsof by hand to confirm the serve cwd.",
                {"error": topo.get("error")},
            ))
        elif cwds and any(c != prod for c in cwds):
            sigs.append(Signal(
                "LIVE|topology.split-brain", "P0", "DATA_TRUTH", "topology",
                "The :8640 listener is not running from the prod tree",
                f"cwd={cwds}, expected {prod}. Dev code may be serving the live cockpit.",
                "Stop it and start prod with run_prod.sh before trading on this screen.",
                {"cwds": cwds, "expected": prod},
            ))
        version = (obs.health or {}).get("version")
        if version and obs.prod_tag and obs.prod_tag.lstrip("v") != str(version).lstrip("v"):
            sigs.append(Signal(
                "LIVE|topology.version-drift", "P2", "RELIABILITY", "topology",
                "Running version differs from the prod git tag",
                f"health reports {version}, prod tag is {obs.prod_tag}.",
                "Check the last promote.sh run and logs/releases.log.",
                {"running": version, "tag": obs.prod_tag},
            ))

    # --- logs group --------------------------------------------------------------------
    lg = obs.logs
    market_open_now = bool(_g(h or {}, "readiness", "market_open", default=False))
    if lg.watchdog_restart:
        sigs.append(Signal(
            "LIVE|logs.watchdog-restart", "P0", "RELIABILITY", "topology",
            "watchdog.restart logged", f"{lg.watchdog_restart} restart event(s) in new log lines.",
            "Read the stack trace in logs/web.jsonl.", {"count": lg.watchdog_restart}))
    if lg.watchdog_stall:
        sigs.append(Signal(
            "LIVE|logs.watchdog-stall", "P1", "RELIABILITY", "topology",
            "watchdog.stall logged (soft watchdog)", f"{lg.watchdog_stall} stall event(s).",
            "Read the stack trace in logs/web.jsonl.", {"count": lg.watchdog_stall}))
    if lg.http_error >= LOG_HTTP_ERROR_BURST:
        sigs.append(Signal(
            "LIVE|logs.http-error-burst", "P2", "RELIABILITY", "topology",
            "Burst of http.error events", f"{lg.http_error} in one tick.",
            "Check logs/web.jsonl for the failing routes.", {"count": lg.http_error}))
    if market_open_now:
        for item in lg.book_stale:
            sym = item.get("symbol") or "UNKNOWN"
            sigs.append(Signal(
                f"LIVE|logs.book-stale|{sym}", "P1", "DATA_TRUTH", "market_data",
                f"{sym} book served stale in session",
                f"book.stale lag_s={item.get('lag_s')}.",
                "Confirm the cockpit shows the degraded banner for this index.",
                {"symbol": sym, "lag_s": item.get("lag_s")}))
    now_s = obs.now.timestamp()
    slow = st.setdefault("gate_slow", {})
    for item in lg.chain_timing_slow:
        slow.setdefault(item.get("symbol") or "UNKNOWN", []).append([now_s, item.get("gate_ms")])
    for sym in sorted(slow):
        slow[sym] = [e for e in slow[sym] if now_s - e[0] <= GATE_SLOW_WINDOW_S]
        if len(slow[sym]) >= GATE_SLOW_REPEAT:
            waits = [e[1] for e in slow[sym]]
            sigs.append(Signal(
                f"LIVE|logs.chain-gate-slow|{sym}", "P2", "PERFORMANCE", "market_data",
                f"{sym} chain waited over {int(GATE_WAIT_P95_WARN_MS / 1000)}s at the Dhan gate",
                f"{len(waits)} slow fetches in {int(GATE_SLOW_WINDOW_S / 60)} min, gate_ms={waits}.",
                "Check for competing /optionchain callers.",
                {"symbol": sym, "slow_fetches": len(waits), "gate_ms": max(waits)}))

    return Detection(signals=sigs, observed=observed)


# ---------------------------------------------------------------------------
# Incident lifecycle
# ---------------------------------------------------------------------------


def _state_path() -> Path:
    return config.ci_db_path().parent / "ci_monitor_state.json"


def _heartbeat_path() -> Path:
    return config.ci_db_path().parent / "ci_monitor.heartbeat"


def load_state(session_date: str) -> dict:
    try:
        st = json.loads(_state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    if st.get("session_date") != session_date:
        st = {"session_date": session_date, "tick": 0, "logs": {}}  # new day: counters reset
    return st


def save_state(state: dict) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    os.replace(tmp, path)


def write_heartbeat(now: datetime, tick: int, session_date: str, status: str) -> None:
    path = _heartbeat_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"ts": time.time(), "at": now.astimezone(store.IST).isoformat(timespec="seconds"),
                               "tick": tick, "session_date": session_date, "status": status}),
                   encoding="utf-8")
    os.replace(tmp, path)


def _body(sig: Signal, since: str, session_date: Optional[str] = None) -> str:
    text = f"{sig.description} Since {since[11:16]} IST. Next: {sig.action} ({ADMIN_HINT})"
    from app.ci_agent import ops

    book = ops.runbook_link(sig.fingerprint)
    if book:
        text += f" Runbook: {book}."
    if session_date and sig.severity in ("P0", "P1"):
        from app.ci_agent import release_watch

        note = release_watch.watch_note(session_date)
        if note:
            text += f" {note}"
    return text


def apply_signals(detection: Detection, session_date: str, now: datetime) -> dict:
    """Persist signals as incidents and route notifications. Returns a summary."""
    stamp = now.astimezone(store.IST).isoformat(timespec="seconds")
    present = {s.fingerprint: s for s in detection.signals}
    summary = {"new": [], "reopened": [], "resolved": [], "open": []}
    to_notify: list = []
    to_close: list = []

    with store.write_tx() as conn:
        for fp, sig in present.items():
            row = conn.execute("SELECT * FROM ci_incidents WHERE fingerprint = ? AND session_date = ?",
                               (fp, session_date)).fetchone()
            evidence = safe_json_dumps(sig.evidence, max_chars=4000)
            if row is None:
                conn.execute(
                    "INSERT INTO ci_incidents (fingerprint, session_date, severity, category, workflow, "
                    "title, description, status, first_seen_at, last_seen_at, evidence_json) "
                    "VALUES (?,?,?,?,?,?,?,'OPEN',?,?,?)",
                    (fp, session_date, sig.severity, sig.category, sig.workflow, sig.title,
                     sig.description, stamp, stamp, evidence))
                summary["new"].append(fp)
                to_notify.append(("incident.new", sig, stamp))
                continue
            updates = {"last_seen_at": stamp, "tick_count": row["tick_count"] + 1, "clear_ticks": 0,
                       "evidence_json": evidence, "description": sig.description}
            rank_new, rank_old = config.severity_rank(sig.severity), config.severity_rank(row["severity"])
            escalated = rank_new < rank_old
            if escalated:
                updates["severity"] = sig.severity
            if row["status"] == "RESOLVED":
                updates.update({"status": "OPEN", "resolved_at": None, "flap_count": row["flap_count"] + 1})
                summary["reopened"].append(fp)
                if updates["flap_count"] == FLAP_NOTICE_AT:
                    to_notify.append(("incident.flapping", sig, row["first_seen_at"]))
                elif updates["flap_count"] < FLAP_NOTICE_AT:
                    to_notify.append(("incident.new", sig, stamp))
            elif escalated:
                # Own event type: the cooldown on "incident.new" must not swallow an escalation.
                to_notify.append(("incident.escalated", sig, row["first_seen_at"]))
            cols = ", ".join(f"{k} = ?" for k in updates)
            conn.execute(f"UPDATE ci_incidents SET {cols} WHERE id = ?", (*updates.values(), row["id"]))

        # Clearing: only incidents whose group was actually observed this tick count.
        for row in conn.execute("SELECT * FROM ci_incidents WHERE session_date = ? AND status = 'OPEN'",
                                (session_date,)).fetchall():
            fp = row["fingerprint"]
            if fp in present or group_of(fp) not in detection.observed:
                continue
            clear = row["clear_ticks"] + 1
            if clear >= CLEAR_TICKS:
                conn.execute("UPDATE ci_incidents SET status='RESOLVED', resolved_at=?, clear_ticks=? "
                             "WHERE id = ?", (stamp, clear, row["id"]))
                summary["resolved"].append(fp)
                to_close.append((row, stamp))
            else:
                conn.execute("UPDATE ci_incidents SET clear_ticks = ? WHERE id = ?", (clear, row["id"]))
        summary["open"] = [r["fingerprint"] for r in conn.execute(
            "SELECT fingerprint FROM ci_incidents WHERE session_date = ? AND status = 'OPEN'",
            (session_date,)).fetchall()]

    # Notifications go out after the DB transaction so a slow channel never holds the lock.
    for event, sig, since in to_notify:
        title = sig.title if event != "incident.flapping" else f"Flapping: {sig.title}"
        body = _body(sig, since, session_date) if event != "incident.flapping" else (
            f"This alert reopened {FLAP_NOTICE_AT} times today; further reopens are not notified. "
            f"Latest: {sig.description}")
        notify.notify(event, sig.severity, sig.fingerprint, title, body, now=now)
    for row, stamp_closed in to_close:
        notify.close_for_fingerprint(row["fingerprint"], "resolved", now=now)
        if row["severity"] in ("P0", "P1"):
            notify.notify("incident.resolved", row["severity"], row["fingerprint"],
                          f"Resolved: {row['title']}",
                          f"Cleared at {stamp_closed[11:16]} IST after opening at {row['first_seen_at'][11:16]} IST.",
                          now=now, cooldown_s=60)
    return summary


def _quota_util(ops: Optional[dict]) -> Optional[float]:
    """Chain calls in the last minute over the per-minute ceiling (None when either is unknown)."""
    calls = _g(ops or {}, "external", "rate_gate", "chain", "calls")
    limit = _g(ops or {}, "external", "rate_gate", "chain", "limit_per_min")
    if isinstance(calls, (int, float)) and isinstance(limit, (int, float)) and limit > 0:
        return round(calls / limit, 3)
    return None


def snapshot_payload(obs: Observation) -> dict:
    h = obs.health or {}
    probes = _g(h, "readiness", "probes", default={}) or {}
    ops = obs.ops or {}
    return {
        "reachable": obs.health is not None,
        "version": h.get("version"),
        "ready": _g(h, "readiness", "ready"),
        "market_open": _g(h, "readiness", "market_open"),
        "degrade_mode": _g(h, "readiness", "degrade_mode"),
        "chain_age_s": {k: v.get("age_s") for k, v in (probes.get("chains") or {}).items()},
        "spot_age_s": {k: v.get("age_s") for k, v in (probes.get("spots") or {}).items()},
        "feed_last_tick_age_s": _g(probes, "feed", "last_tick_age_s"),
        "ingest_age_s": _g(probes, "ingest", "age_s"),
        "token_hours_left": _g(probes, "token", "hours_left"),
        "open_circuits": [k for k, v in (probes.get("circuits") or {}).items()
                          if str(v.get("state", "CLOSED")).upper() == "OPEN"],
        "gate_wait_p95_ms": _g(ops, "external", "rate_gate", "chain", "wait_p95_ms"),
        "chain_quota_util": _quota_util(ops),
        "http_rpm": _g(ops, "http", "rpm"),
        "http_p95_ms": _g(ops, "http", "p95_ms"),
        "loop_lag_p95_ms": _g(ops, "http", "loop_lag_p95_ms"),
        "rss_mb": _g(ops, "infra", "rss_mb"),
        "wal_mb": _g(ops, "infra", "wal_mb"),
        "watchdog_restarts": _g(ops, "infra", "watchdog_restarts"),
        "not_ready_streak": obs.state.get("not_ready_streak", 0),
        "log_lines": obs.logs.lines,
    }


# ---------------------------------------------------------------------------
# Tick and loop
# ---------------------------------------------------------------------------


@dataclass
class TickResult:
    ran: bool
    reason: str
    session_date: str
    tick: int = 0
    signals: list = field(default_factory=list)
    summary: dict = field(default_factory=dict)
    snapshot: dict = field(default_factory=dict)


def run_tick(
    *,
    now: Optional[datetime] = None,
    probe: Optional[ProdProbe] = None,
    prod_dir: Optional[Path] = None,
    force: bool = False,
    dry_run: bool = False,
    port: int = 8640,
) -> TickResult:
    """One observation pass. ``dry_run`` reads prod but writes nothing and sends nothing."""
    now = now or datetime.now(store.IST)
    sdate = session_date_of(now)
    if not force and not in_monitor_window(now):
        return TickResult(False, "outside monitor window", sdate)

    prod_dir = Path(prod_dir or config.PROD_DIR)
    probe = probe or ProdProbe()
    state = load_state(sdate) if not dry_run else {"session_date": sdate, "tick": 0, "logs": {}}
    state["tick"] = int(state.get("tick", 0)) + 1

    health = probe.get("/api/health")
    ops = probe.get("/api/admin/ops", {"window": "15m"})
    checklist = probe.get("/api/admin/session-checklist")

    topology, tag = None, None
    if state["tick"] % TOPOLOGY_EVERY_TICKS == 1 or force:
        topology = probe_listener_cwd(port)
        tag = probe_prod_tag(prod_dir)

    digest = LogDigest()
    for name in LOG_FILES:
        lines, entry = tail_new_lines(prod_dir / "logs" / name, state["logs"].get(name))
        state["logs"][name] = entry
        digest_lines(lines, digest)

    obs = Observation(now=now, session_date=sdate, health=health, ops=ops, checklist=checklist,
                      topology=topology, prod_tag=tag, logs=digest, state=state, prod_dir=prod_dir)
    detection = detect(obs)
    payload = snapshot_payload(obs)
    result = TickResult(True, "ok", sdate, tick=state["tick"], signals=detection.signals, snapshot=payload)

    if dry_run:
        return result

    with store.write_tx() as conn:
        conn.execute("INSERT INTO ci_live_snapshots (ts, session_date, payload_json) VALUES (?,?,?)",
                     (now.astimezone(store.IST).isoformat(timespec="seconds"), sdate,
                      safe_json_dumps(payload, max_chars=6000)))
    result.summary = apply_signals(detection, sdate, now)
    try:
        from app.ci_agent import ops

        ops.check_error_budget(sdate, now)
        ops.check_quota(sdate, now)
    except Exception:  # noqa: BLE001 - an ops-check bug must not stop the monitor tick
        log.exception("ops checks failed")
    notify.due_repeats(now)
    notify.release_held(now)
    try:
        from app.ci_agent import release_watch

        release_watch.scan(now=now)
    except Exception:  # noqa: BLE001 - release-log trouble must not stop the monitor tick
        log.exception("release watch failed")
    save_state(state)
    write_heartbeat(now, state["tick"], sdate, "ok")
    return result


def run_loop(*, interval_s: float = 60.0, prod_dir: Optional[Path] = None, base_url: str = DEFAULT_BASE_URL,
             port: int = 8640, sleep=time.sleep) -> int:
    """Tick once a minute until the monitor window closes. Returns the tick count."""
    started = datetime.now(store.IST)
    bounds = window_bounds(started)
    if bounds is None:
        return 0  # not a live session day: nothing to monitor, and no job row to confuse the dead-man check
    job_id = _job_start("ci-monitor", started)
    ticks, error = 0, None
    try:
        while True:
            now = datetime.now(store.IST)
            if now >= bounds[1]:
                break
            if now < bounds[0]:
                sleep(min(30.0, (bounds[0] - now).total_seconds()))  # early start: wait for the window
                continue
            try:
                run_tick(now=now, probe=ProdProbe(base_url), prod_dir=prod_dir, port=port)
                ticks += 1
            except Exception as exc:  # noqa: BLE001 - one bad tick must not end the day's monitoring
                error = f"{type(exc).__name__}: {exc}"
                notify.notify("monitor.tick-failed", "P1", "monitor.tick-failed",
                              "CI monitor tick failed", error[:300], now=now, cooldown_s=900)
            sleep(interval_s)
    finally:
        _job_finish(job_id, "ERROR" if error else "OK", error)
    return ticks


def _job_start(job: str, started: datetime) -> int:
    with store.write_tx() as conn:
        cur = conn.execute("INSERT INTO ci_job_runs (job, started_at, status) VALUES (?,?,'RUNNING')",
                           (job, started.isoformat(timespec="seconds")))
        return cur.lastrowid


def _job_finish(job_id: int, status: str, error: Optional[str]) -> None:
    with store.write_tx() as conn:
        conn.execute("UPDATE ci_job_runs SET finished_at = ?, status = ?, error = ? WHERE id = ?",
                     (store.now_ist_iso(), status, error, job_id))


def open_incidents(session_date: Optional[str] = None) -> list:
    with store.connection() as conn:
        if session_date:
            rows = conn.execute("SELECT * FROM ci_incidents WHERE session_date = ? ORDER BY id",
                                (session_date,)).fetchall()
        else:
            rows = conn.execute("SELECT * FROM ci_incidents WHERE status = 'OPEN' ORDER BY id").fetchall()
    return [dict(r) for r in rows]
