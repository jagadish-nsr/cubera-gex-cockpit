"""Post-session evaluator: auditors on a synthetic prod tree, persistence, read-only guarantee.

Every number asserted here can be checked by hand from the rows the fixture writes.
"""
from __future__ import annotations

import csv
import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from app.ci_agent import backlog, config, evaluator, store
from app.ci_agent.auditors import (commentary, gamma_blast, go_paper, log_errors, market_data, order_flow,
                                   premarket, recommendations, topology, watch)
from app.ci_agent.auditors.base import (FAIL, NOT_APPLICABLE, NO_DATA, PASS, WARN, AuditContext, percentile)

DAY = "2026-11-26"


# ---------------------------------------------------------------------------
# Synthetic prod tree
# ---------------------------------------------------------------------------

@pytest.fixture
def prod(tmp_path):
    root = tmp_path / "prod"
    (root / "data" / "journal").mkdir(parents=True)
    (root / "logs").mkdir()
    return root


def ctx_for(prod, **kw) -> AuditContext:
    return AuditContext(session_date=DAY, prod_root=prod, **kw)


def ops_db(prod) -> sqlite3.Connection:
    p = prod / "data" / "journal" / "admin_ops.db"
    conn = sqlite3.connect(p)
    conn.execute("CREATE TABLE IF NOT EXISTS ops_events (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, process TEXT, "
                 "event TEXT, level TEXT, trace_id TEXT, symbol TEXT, duration_ms REAL, message TEXT, fields_json TEXT)")
    return conn


def put_ev(conn, ts, event, *, process="ingest", symbol=None, level="INFO", **fields):
    conn.execute("INSERT INTO ops_events (ts, process, event, level, symbol, message, fields_json) VALUES (?,?,?,?,?,?,?)",
                 (f"{DAY}T{ts}+05:30", process, event, level, symbol, event, json.dumps(fields)))


def write_csv(path: Path, header: list, rows: list):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(header)
        w.writerows(rows)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def test_percentile_nearest_rank():
    assert percentile([1, 2, 3, 4], 50) == 2
    assert percentile([1, 2, 3, 4], 95) == 4
    assert percentile([], 50) is None


def test_normalise_collapses_digits():
    assert log_errors.normalise("timeout after 30s on 5 strikes") == "timeout after #s on # strikes"


def test_expiry_symbols_follow_confirmed_weekdays():
    always = lambda d: True  # noqa: E731
    assert gamma_blast.expiry_symbols(date(2026, 11, 26), always) == ["SENSEX"]          # Thursday
    assert gamma_blast.expiry_symbols(date(2026, 11, 24), always) == ["NIFTY", "BANKNIFTY"]  # last Tuesday
    assert gamma_blast.expiry_symbols(date(2026, 11, 17), always) == ["NIFTY"]           # Tuesday, not last
    assert gamma_blast.expiry_symbols(date(2026, 11, 25), always) == []                  # Wednesday


def test_expiry_rolls_back_over_a_holiday():
    holiday = date(2026, 11, 26)
    is_trading = lambda d: d.weekday() < 5 and d != holiday  # noqa: E731
    assert gamma_blast.expiry_symbols(date(2026, 11, 25), is_trading) == ["SENSEX"]
    assert gamma_blast.expiry_symbols(date(2026, 11, 26), is_trading) == []


# ---------------------------------------------------------------------------
# Topology
# ---------------------------------------------------------------------------

def _healthy_publish(conn, ts, sym="NIFTY", lot=65, model="short_call_short_put", stale=False):
    put_ev(conn, ts, "chain.published", symbol=sym, contract_size=lot, dealer_sign_model=model, spot_stale=stale)


def test_topology_flags_slow_gate_and_degraded_but_ready(prod):
    c = ops_db(prod)
    for m in range(21, 31):  # 10 in-window minutes, all CHAIN_DEGRADED yet ready
        put_ev(c, f"09:{m}:10", "slo.readiness.minute", process="web", market_open=True, ready=True,
               degrade_mode="CHAIN_DEGRADED")
    for ts, gate in (("09:30:00", 20000), ("09:31:00", 30000), ("09:32:00", 40000)):
        put_ev(c, ts, "chain.timing", symbol="NIFTY", gate_ms=gate)
    for m in range(15, 31):
        _healthy_publish(c, f"09:{m}:00")
    c.commit()
    r = topology.audit(ctx_for(prod))
    titles = " | ".join(f.title for f in r.findings)
    assert r.verdict == FAIL
    assert r.metrics["dhan_gate_ms"]["p50"] == 30000
    assert r.metrics["readiness"]["degraded_but_ready"] == 10
    assert "CHAIN_DEGRADED but still reported ready" in titles
    assert "rate-gate wait p50" in titles


def test_topology_rare_slow_fetches_are_not_a_gate_p50(prod):
    """24-Dec: chain.timing only logs fetches >= 20 s. 4 slow of 400 publishes is 1.0 %, under
    the 5 % share, so their 17.8 s median is not the gate p50. 21 slow of 400 is 5.25 %: flagged."""
    c = ops_db(prod)
    for i in range(400):
        _healthy_publish(c, f"{9 + (i // 60) % 6:02d}:{i % 60:02d}:{i % 50:02d}")
    for ts in ("12:20:11", "12:43:31", "13:03:30", "14:40:15"):
        put_ev(c, ts, "chain.timing", symbol="NIFTY", gate_ms=17783.8)
    c.commit()
    r = topology.audit(ctx_for(prod))
    gate = r.metrics["dhan_gate_ms"]
    assert gate["slow_fetches"] == 4 and gate["published"] == 400 and gate["slow_share_pct"] == 1.0
    assert not any("rate-gate" in f.title for f in r.findings)

    for m in range(17):
        put_ev(c, f"10:{m:02d}:30", "chain.timing", symbol="NIFTY", gate_ms=18000)
    c.commit()
    r = topology.audit(ctx_for(prod))
    assert r.metrics["dhan_gate_ms"]["slow_share_pct"] == 5.25
    assert any("rate-gate wait p50" in f.title and f.severity == "P1" for f in r.findings)


def test_topology_wrong_lot_is_p0_and_exact_symbol_lookup(prod):
    c = ops_db(prod)
    _healthy_publish(c, "09:20:00", sym="BANKNIFTY", lot=65)   # Nifty's lot on Bank Nifty
    _healthy_publish(c, "09:21:00", sym="SENSEX", lot=20)
    c.commit()
    r = topology.audit(ctx_for(prod))
    lot = [f for f in r.findings if f.category == "data-truth" and "lot size" in f.title]
    assert lot and lot[0].severity == "P0"
    assert lot[0].evidence["seen"] == {"BANKNIFTY": 65}


def test_topology_second_sign_model_is_p0(prod):
    c = ops_db(prod)
    _healthy_publish(c, "09:20:00", model="long_call_short_put")
    c.commit()
    r = topology.audit(ctx_for(prod))
    assert any(f.severity == "P0" and "sign model" in f.title for f in r.findings)


def test_topology_publish_gap_inside_session(prod):
    c = ops_db(prod)
    for ts in ("09:20:00", "09:21:00", "09:40:00"):
        _healthy_publish(c, ts)
    c.commit()
    r = topology.audit(ctx_for(prod))
    gap = [f for f in r.findings if f.fingerprint.startswith("") and "paused" in f.title]
    assert gap and "19 min" in gap[0].title


def test_topology_clean_session_passes(prod):
    c = ops_db(prod)
    for m in range(15, 60):
        _healthy_publish(c, f"09:{m}:00")
    for m in range(20, 40):
        put_ev(c, f"09:{m}:10", "slo.readiness.minute", process="web", market_open=True, ready=True, degrade_mode="OK")
    c.commit()
    assert topology.audit(ctx_for(prod)).verdict == PASS


def test_topology_missing_source_is_no_data_with_a_finding(prod):
    r = topology.audit(ctx_for(prod))
    assert r.verdict == NO_DATA and r.findings and r.findings[0].category == "evidence"


# ---------------------------------------------------------------------------
# Market data
# ---------------------------------------------------------------------------

TAPE_HEADER = ["timestamp_utc", "time_ist", "stale"]
OI_HEADER = ["timestamp_utc", "strike", "call_oi", "put_oi", "spot_stale"]


def _tape(prod, sym, times):
    write_csv(prod / "data/journal/timeseries" / sym / f"{DAY}.csv", TAPE_HEADER, [[f"t{i}", t, "False"] for i, t in enumerate(times)])


def test_tape_that_stops_early_is_p1(prod):
    for sym in market_data.SYMBOLS:
        _tape(prod, sym, [f"{9 + i // 12:02d}:{(i % 12) * 5:02d}" for i in range(15, 40)])  # 25 rows, ends ~12:15
    r = market_data.audit(ctx_for(prod))
    assert r.verdict == FAIL
    assert sum("tape has" in f.title for f in r.findings) == 3


def test_oi_unit_jump_on_common_strikes_is_p0_but_partial_snapshot_is_not(prod):
    strikes = [25000 + 50 * i for i in range(21)]
    rows = []
    for ts, mult in (("t1", 1), ("t2", 1), ("t3", 100)):  # lots -> contracts jump at t3
        rows += [[ts, k, 10 * mult, 10 * mult, 0] for k in strikes]
    write_csv(prod / "data/journal/oi_strikes_dhan/NIFTY" / f"{DAY}.csv", OI_HEADER, rows)
    partial = [[ts, k, 10, 10, 0] for ts in ("t1", "t2") for k in strikes] + [["t3", strikes[0], 10, 10, 0]]
    write_csv(prod / "data/journal/oi_strikes_dhan/SENSEX" / f"{DAY}.csv", OI_HEADER, partial)
    _tape(prod, "NIFTY", [f"{9 + i // 12:02d}:{(i % 12) * 5:02d}" for i in range(3, 75)])
    r = market_data.audit(ctx_for(prod))
    unit = [f for f in r.findings if "moved" in f.title]
    assert [f.severity for f in unit] == ["P0"] and "NIFTY" in unit[0].title
    assert r.metrics["oi_strikes"]["SENSEX"]["max_common_oi_ratio"] == 1.0  # t3 shares 1 strike (< 5): ignored
    assert r.metrics["oi_strikes"]["SENSEX"]["partial_snapshots"] == 1


# ---------------------------------------------------------------------------
# Pre-market
# ---------------------------------------------------------------------------

def test_digest_sealed_after_open_is_p1(prod):
    (prod / "data/journal" / f"pre_open_digest_{DAY}.json").write_text(json.dumps(
        {"status": "OK", "sealed": True, "sealed_at_ist": f"{DAY} 13:13:25 IST", "narrative_source": "genai"}))
    r = premarket.audit(ctx_for(prod))
    assert any(f.severity == "P1" and "after the open" in f.title for f in r.findings)


def test_digest_sealed_before_open_is_clean(prod):
    (prod / "data/journal" / f"pre_open_digest_{DAY}.json").write_text(json.dumps(
        {"status": "OK", "sealed": True, "sealed_at_ist": f"{DAY} 09:05:00 IST"}))
    r = premarket.audit(ctx_for(prod))
    assert not [f for f in r.findings if f.category == "timeliness"]


def test_missing_digest_on_session_day_is_p1(prod):
    r = premarket.audit(ctx_for(prod))
    assert any("No pre-open digest" in f.title for f in r.findings)


# ---------------------------------------------------------------------------
# Order flow
# ---------------------------------------------------------------------------

def _sentinel_db(prod, bars=()):
    p = prod / "data" / "sentinel.db"
    conn = sqlite3.connect(p)
    conn.executescript(
        "CREATE TABLE sentinel_bars (instrument_id TEXT, timeframe TEXT, start_ts TEXT);"
        "CREATE TABLE sentinel_signals (event_id TEXT, instrument_id TEXT, bar_start_ts TEXT, type TEXT);"
        "CREATE TABLE signal_outcomes (event_id TEXT, target_hit INT, stopped_out INT);")
    conn.executemany("INSERT INTO sentinel_bars VALUES (?,?,?)", bars)
    return conn


def test_order_flow_counts_bars_and_scores_outcomes(prod):
    bars = [("NIFTY-FUT", "1m", f"{DAY}T{(555 + i) // 60:02d}:{(555 + i) % 60:02d}:00+05:30") for i in range(376)]
    conn = _sentinel_db(prod, bars)
    conn.executemany("INSERT INTO sentinel_signals VALUES (?,?,?,?)",
                     [("a", "NIFTY-FUT", f"{DAY}T10:00:00+05:30", "X"), ("b", "NIFTY-FUT", f"{DAY}T10:01:00+05:30", "X")])
    conn.executemany("INSERT INTO signal_outcomes VALUES (?,?,?)", [("a", 1, 0), ("b", 0, 1)])
    conn.commit()
    r = order_flow.audit(ctx_for(prod))
    assert r.metrics["bars"]["NIFTY-FUT"]["bars"] == 376
    assert r.metrics["signals"]["NIFTY-FUT"]["hit_rate_pct"] == 50.0
    assert r.verdict == PASS


def test_order_flow_sparse_bars_fail(prod):
    bars = [("NIFTY-FUT", "1m", f"{DAY}T09:{15 + i}:00+05:30") for i in range(30)]
    _sentinel_db(prod, bars).commit()
    r = order_flow.audit(ctx_for(prod))
    assert r.verdict == FAIL and "in-session 1m bars" in r.findings[0].title


# ---------------------------------------------------------------------------
# Recommendations, GO, commentary, watch
# ---------------------------------------------------------------------------

def test_recommendations_stale_open_rows_and_vwap_refusals(prod):
    p = prod / "data/journal/recommendations.db"
    conn = sqlite3.connect(p)
    conn.execute("CREATE TABLE recommendation_records (rec_id TEXT, status TEXT, triggered_at TEXT)")
    conn.executemany("INSERT INTO recommendation_records VALUES (?,?,?)", [
        ("1", "ACTIVE", "2026-11-25 10:00:00"), ("2", "TGT1_HIT", f"{DAY} 10:00:00"), ("3", "SL_HIT", f"{DAY} 11:00:00")])
    conn.commit()
    ops = ops_db(prod)
    for i in range(25):
        put_ev(ops, f"10:{i:02d}:00", "rec.refused", symbol="NIFTY", reason="Missing session VWAP")
    ops.commit()
    r = recommendations.audit(ctx_for(prod))
    assert r.metrics["triggered"] == 2 and r.metrics["target_share_pct"] == 50.0
    assert r.metrics["stale_open_from_earlier_days"] == 1
    sev = {f.title: f.severity for f in r.findings}
    assert any("still not terminal" in t for t in sev) and any("missing VWAP" in t for t in sev)


def _paper_db(prod, trades):
    conn = sqlite3.connect(prod / "data/journal/paper_trades.db")
    conn.executescript(
        "CREATE TABLE paper_trades (trade_id TEXT, symbol TEXT, strategy_type TEXT, status TEXT, entry_ts TEXT, exit_ts TEXT, "
        "legs_json TEXT, entry_net_premium REAL, net_realized_pnl REAL, exit_reason TEXT);"
        "CREATE TABLE go_skips (source TEXT, reason TEXT, skipped_at TEXT);")
    conn.executemany("INSERT INTO paper_trades VALUES (?,?,?,?,?,?,?,?,?,?)", trades)
    conn.commit()


def test_go_paper_flags_sub_rupee_buy_late_entry_and_orphans(prod):
    leg = lambda ltp: json.dumps([{"action": "BUY", "type": "C", "strike": 25000, "ltp": ltp}])  # noqa: E731
    _paper_db(prod, [
        ("t1", "NIFTY", "NAKED_LONG", "CLOSED", f"{DAY}T10:00:00+05:30", None, leg(0.4), -0.4, -10.0, "TRAIL_STOP"),
        ("t2", "NIFTY", "NAKED_LONG", "CLOSED", f"{DAY}T15:31:00+05:30", None, leg(120.0), -120.0, 50.0, "SESSION_END"),
        ("t3", "SENSEX", "NAKED_LONG", "OPEN", "2026-11-25T10:00:00+05:30", None, leg(100.0), -100.0, None, None),
    ])
    r = go_paper.audit(ctx_for(prod))
    assert r.metrics["trades"] == 2 and r.metrics["wins"] == 1 and r.metrics["net_pnl_inr"] == 40.0
    sev = {f.title: f.severity for f in r.findings}
    assert any("below Rs 1" in t and s == "P1" for t, s in sev.items())
    assert any("at or after 15:30" in t for t in sev)
    assert any("earlier days are still open" in t and s == "P1" for t, s in sev.items())


def test_go_paper_same_second_counts_the_leg_not_just_the_clock(prod):
    """7 Dec 13:00:00 Bank Nifty: a 63900 put and a 63800 call are two trades."""
    pe = json.dumps([{"action": "BUY", "type": "PE", "strike": 63900, "ltp": 946.0}])
    ce = json.dumps([{"action": "BUY", "type": "CE", "strike": 63800, "ltp": 1266.35}])
    _paper_db(prod, [
        ("pe", "BANKNIFTY", "STRIKE_SR", "CLOSED", f"{DAY}T13:00:00+05:30", None, pe, -946.0, -10.0, "SPOT_INVAL"),
        ("ce", "BANKNIFTY", "STRIKE_SR", "CLOSED", f"{DAY}T13:00:00+05:30", None, ce, -1266.35, 20.0, "TARGET"),
    ])
    r = go_paper.audit(ctx_for(prod))
    assert r.metrics["same_second_duplicates"] == 0
    assert not any("duplicate" in f.title for f in r.findings)


def test_go_paper_same_second_same_leg_is_a_duplicate(prod):
    same = json.dumps([{"action": "BUY", "type": "PE", "strike": 63900, "ltp": 900.0}])
    _paper_db(prod, [
        ("a", "BANKNIFTY", "STRIKE_SR", "CLOSED", f"{DAY}T13:00:00+05:30", None, same, -900.0, -10.0, "SPOT_INVAL"),
        ("b", "BANKNIFTY", "STRIKE_SR", "CLOSED", f"{DAY}T13:00:00+05:30", None, same, -900.0, -5.0, "TARGET"),
    ])
    r = go_paper.audit(ctx_for(prod))
    assert r.metrics["same_second_duplicates"] == 1
    assert any("duplicate" in f.title for f in r.findings)


def _commentary_db(prod, rows):
    conn = sqlite3.connect(prod / "data/journal/commentary.db")
    conn.execute("CREATE TABLE commentary_entries (entry_id TEXT, ts TEXT, symbol TEXT, phase TEXT, headline TEXT, "
                 "body TEXT, facts_json TEXT)")
    conn.executemany("INSERT INTO commentary_entries VALUES (?,?,?,?,?,?,?)", rows)
    conn.commit()


def test_commentary_fallback_dominance_and_banned_claim(prod):
    rows = [(f"e{i}", f"{DAY}T10:{i:02d}:00+05:30", "NIFTY", "mid", f"headline {i}", "calm",
             json.dumps({"text_source": "heuristic"})) for i in range(30)]
    rows.append(("bad", f"{DAY}T11:00:00+05:30", "NIFTY", "mid", "Wall", "Dealers will defend 26000", json.dumps({"text_source": "genai"})))
    _commentary_db(prod, rows)
    r = commentary.audit(ctx_for(prod))
    assert r.metrics["text_source"] == {"heuristic": 30, "genai": 1}
    keys = {f.category: f.severity for f in r.findings}
    assert keys["rules"] == "P1" and keys["reliability"] == "P2"


def test_watch_side_stance_mismatch_and_foreign_resolution_stamp(prod):
    d = prod / "data/journal/watch_episodes"
    d.mkdir(parents=True)
    base = {"symbol": "SENSEX", "status": "EXPIRED", "triggered_at": f"{DAY} 12:00:00 IST"}
    (d / "a.json").write_text(json.dumps({**base, "episode_id": "a", "side": "CALL", "stance": "PUT WATCH",
                                          "resolved_at": f"{DAY} 15:30:00 IST"}))
    (d / "b.json").write_text(json.dumps({**base, "episode_id": "b", "side": "PUT", "stance": "PUT WATCH",
                                          "resolved_at": "2026-11-27 20:19:29 IST"}))
    (d / "c.json.bak-x").write_text("not json")
    r = watch.audit(ctx_for(prod))
    assert r.metrics["episodes"] == 2 and r.metrics["side_stance_mismatch"] == 1 and r.metrics["late_resolution_stamps"] == 1


# ---------------------------------------------------------------------------
# Gamma blast, log errors
# ---------------------------------------------------------------------------

def test_gamma_blast_not_applicable_off_expiry(prod):
    r = gamma_blast.audit(AuditContext("2026-11-25", prod))
    assert r.verdict == NOT_APPLICABLE


def test_gamma_blast_clock_shift_and_missing_ticks(prod):
    header = ["epoch", "time_ist", "symbol"]
    rows = [[i, f"{7 + (i // 100):02d}:30:00", "SENSEX"] for i in range(600)]   # 07:30..12:30, shifted
    write_csv(prod / "data/journal/blast_ticks/SENSEX" / f"{DAY}.csv", header, rows)
    r = gamma_blast.audit(ctx_for(prod))
    assert any("outside the session" in f.title and f.severity == "P1" for f in r.findings)


def test_log_errors_group_by_message_and_escalate_by_count(prod):
    lines = []
    for i in range(120):
        lines.append(json.dumps({"ts": f"{DAY}T10:00:00+05:30", "level": "ERROR", "process": "ingest",
                                 "logger": "narrator", "msg": f"failed after {i}s"}))
    for i in range(25):
        lines.append(json.dumps({"ts": f"{DAY}T10:00:00+05:30", "level": "ERROR", "process": "web", "logger": "other", "msg": "boom"}))
    lines.append(json.dumps({"ts": "2026-11-25T10:00:00+05:30", "level": "ERROR", "process": "web", "logger": "other", "msg": "boom"}))
    (prod / "logs" / "ingest.jsonl").write_text("\n".join(lines) + "\n")
    r = log_errors.audit(ctx_for(prod))
    sev = {f.evidence["logger"]: f.severity for f in r.findings}
    assert sev == {"narrator": "P1", "other": "P2"}
    assert r.metrics["error_lines"] == 145  # the 25-Nov line is excluded


# ---------------------------------------------------------------------------
# Evaluator: persistence, idempotence, safety
# ---------------------------------------------------------------------------

@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "BACKLOG_MARKDOWN", tmp_path / "backlog.md")
    monkeypatch.setattr(evaluator, "is_session_day", lambda d: True)
    return tmp_path


def _tree_state(root: Path) -> dict:
    return {str(p.relative_to(root)): p.stat().st_mtime_ns for p in sorted(root.rglob("*")) if p.is_file()}


def test_evaluate_persists_findings_and_is_idempotent(prod, isolated):
    ops = ops_db(prod)
    for ts, gate in (("09:30:00", 30000), ("09:31:00", 31000)):
        put_ev(ops, ts, "chain.timing", symbol="NIFTY", gate_ms=gate)
    ops.commit()
    kw = dict(prod_root=prod, out_dir=isolated / "reports", json_dir=isolated / "json")
    first = evaluator.evaluate(DAY, **kw)
    assert first.overall == FAIL and Path(first.report_path).is_file() and Path(first.json_path).is_file()
    gate_fp = next(f.fingerprint for f in first.findings if "rate-gate" in f.title)
    assert backlog.get_item(next(u.item_id for u in first.upserts if u.fingerprint == gate_fp))["occurrence_count"] == 1
    evaluator.evaluate(DAY, **kw)
    item = backlog.get_item(next(u.item_id for u in first.upserts if u.fingerprint == gate_fp))
    assert item["occurrence_count"] == 1  # same session rerun does not double count
    with store.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM ci_session_evals WHERE session_date=?", (DAY,)).fetchone()[0] == len(evaluator.AUDITORS)
        assert conn.execute("SELECT COUNT(*) FROM ci_eval_runs").fetchone()[0] == 2
    assert "rate-gate" in Path(first.report_path).read_text()


def test_next_day_recurrence_bumps_occurrences(prod, isolated):
    ops = ops_db(prod)
    put_ev(ops, "09:30:00", "chain.timing", symbol="NIFTY", gate_ms=30000)
    ops.commit()
    kw = dict(prod_root=prod, out_dir=isolated / "r", json_dir=isolated / "j")
    r1 = evaluator.evaluate(DAY, **kw)
    # Same fixture rows relabelled to the next day
    with sqlite3.connect(prod / "data/journal/admin_ops.db") as conn:
        conn.execute("UPDATE ops_events SET ts = replace(ts, '2026-11-26', '2026-11-27')")
    r2 = evaluator.evaluate("2026-11-27", **kw)
    fp = next(f.fingerprint for f in r1.findings if "rate-gate" in f.title)
    assert backlog.get_item(next(u.item_id for u in r2.upserts if u.fingerprint == fp))["occurrence_count"] == 2


def test_dry_run_writes_nothing_and_never_touches_prod(prod, isolated):
    ops = ops_db(prod)
    put_ev(ops, "09:30:00", "chain.timing", symbol="NIFTY", gate_ms=30000)
    ops.commit()
    ops.close()
    before = _tree_state(prod)
    report = evaluator.evaluate(DAY, prod_root=prod, persist=False)
    assert report.findings and report.report_path is None
    assert _tree_state(prod) == before
    assert not config.ci_db_path().exists()


def test_real_run_is_read_only_on_prod(prod, isolated):
    ops = ops_db(prod)
    put_ev(ops, "09:30:00", "chain.timing", symbol="NIFTY", gate_ms=30000)
    ops.commit()
    ops.close()
    before = _tree_state(prod)
    evaluator.evaluate(DAY, prod_root=prod, out_dir=isolated / "r", json_dir=isolated / "j")
    assert _tree_state(prod) == before


def test_auditor_crash_is_loud_not_a_pass(prod, isolated, monkeypatch):
    def boom(ctx):
        raise RuntimeError("kaput")
    monkeypatch.setattr(topology, "audit", boom)
    report = evaluator.evaluate(DAY, prod_root=prod, persist=False)
    top = next(r for r in report.results if r.workflow == "topology")
    assert top.verdict == "ERROR" and top.findings[0].category == "evaluator"
    assert report.overall != PASS


def test_non_trading_day_is_not_applicable(prod, monkeypatch):
    monkeypatch.setattr(evaluator, "is_session_day", lambda d: False)
    report = evaluator.evaluate("2026-11-28", prod_root=prod)
    assert report.overall == NOT_APPLICABLE and not report.findings


def test_live_incidents_fold_into_backlog_and_link(prod, isolated):
    with store.write_tx() as conn:
        conn.execute(
            "INSERT INTO ci_incidents (fingerprint, session_date, severity, category, workflow, title, status, "
            "first_seen_at, last_seen_at, evidence_json) VALUES ('LIVE|readiness.token', ?, 'P1', 'RELIABILITY', 'topology', "
            "'Dhan token expired', 'RESOLVED', 'a', 'b', '{}')", (DAY,))
    report = evaluator.evaluate(DAY, prod_root=prod, out_dir=isolated / "r", json_dir=isolated / "j")
    assert [f.title for f in report.incident_findings] == ["Dhan token expired"]
    with store.connection() as conn:
        linked = conn.execute("SELECT backlog_item_id FROM ci_incidents").fetchone()[0]
    assert linked and backlog.get_item(linked)["title"] == "Dhan token expired"


def test_implicated_files_exist_in_this_repo(prod):
    """A fix plan pointing at a file that does not exist wastes the fixer's time."""
    repo = config.ROOT
    missing = set()
    import re
    for mod in evaluator.AUDITORS:
        src = Path(mod.__file__).read_text()
        for rel in re.findall(r'"([\w/]+\.(?:py|sh))"', src):
            if "ci_agent" in rel or rel.startswith(("data/journal", "data/sentinel")) or rel.endswith(".db"):
                continue
            if not (repo / rel).exists():
                missing.add((mod.WORKFLOW, rel))
    assert not missing, sorted(missing)


def test_audit_context_ro_opens_wal_busy_db_via_fallback(tmp_path, monkeypatch):
    """15-Dec: go_efficiency.db mode=ro failed while live held WAL — copy/immutable must work."""
    import sqlite3 as _sq

    root = tmp_path / "prod"
    j = root / "data" / "journal"
    j.mkdir(parents=True)
    db = j / "go_efficiency.db"
    w = _sq.connect(str(db))
    w.execute("CREATE TABLE go_events (event_type TEXT, ts TEXT)")
    w.execute("INSERT INTO go_events VALUES ('EMIT', '2026-11-26T10:00:00+05:30')")
    w.execute("PRAGMA journal_mode=WAL")
    w.commit()
    # Keep writer open so a strict ro open can fail on some hosts.
    ctx = AuditContext(session_date=DAY, prod_root=str(root))

    opens = {"n": 0}
    real_connect = _sq.connect

    def _connect(*a, **k):
        opens["n"] += 1
        uri = a[0] if a else ""
        # First plain mode=ro attempt fails; later immutable/copy succeed.
        if opens["n"] == 1 and isinstance(uri, str) and "mode=ro" in uri and "immutable" not in uri:
            raise _sq.OperationalError("unable to open database file")
        return real_connect(*a, **k)

    monkeypatch.setattr("app.ci_agent.auditors.base.sqlite3.connect", _connect)
    conn = ctx.ro("data/journal/go_efficiency.db")
    try:
        n = conn.execute("SELECT COUNT(*) AS n FROM go_events").fetchone()["n"]
        assert n == 1
    finally:
        conn.close()
        w.close()
