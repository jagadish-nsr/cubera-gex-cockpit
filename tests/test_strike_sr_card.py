"""Strike S/R card, toast feed and the one-off repair script.

* alert feed: an old unacknowledged alert must not ride along on every poll;
* card / toast JS: run the real functions from cockpit.js under macOS JavaScriptCore;
* scripts/repair_strike_sr.py: idea tier / reject_count restored from the paper trade.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COCKPIT_JS = ROOT / "app" / "static" / "js" / "cockpit.js"
IST = timezone(timedelta(hours=5, minutes=30))

JSC_CANDIDATES = (
    "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc",
    shutil.which("jsc") or "",
)
JSC = next((p for p in JSC_CANDIDATES if p and Path(p).exists()), None)
needs_jsc = pytest.mark.skipif(JSC is None, reason="JavaScriptCore jsc not available")


@pytest.fixture
def store(tmp_path, monkeypatch):
    import data.journal.strike_sr_store as s

    monkeypatch.setattr(s, "_DB_PATH", tmp_path / "strike_sr.db")
    monkeypatch.setattr(s, "_SCHEMA_READY", False)
    s.ensure_schema()
    return s


# ── alert feed ──────────────────────────────────────────────────────────────

def test_alert_feed_drops_alerts_older_than_the_cap(store, monkeypatch):
    now = datetime(2026, 12, 7, 11, 0, tzinfo=IST)
    clock = {"t": now - timedelta(days=3)}
    monkeypatch.setattr(store, "_now_ist", lambda: clock["t"])
    store.record_alert(symbol="NIFTY", strike=25700, tier="GOLD", side="S", message="old", event_id="old")
    clock["t"] = now - timedelta(minutes=5)
    store.record_alert(symbol="NIFTY", strike=25750, tier="GOLD", side="R", message="new", event_id="new")
    clock["t"] = now

    assert {a["event_id"] for a in store.list_recent_alerts("NIFTY")} == {"old", "new"}
    capped = store.list_recent_alerts("NIFTY", max_age_min=store.ALERT_FEED_MAX_AGE_MIN)
    assert [a["event_id"] for a in capped] == ["new"]
    # the cockpit payload uses the cap
    assert [a["event_id"] for a in store.cockpit_payload("NIFTY", 25740.0)["alerts"]] == ["new"]


def _idea(idea_id, **over):
    base = {
        "idea_id": idea_id, "symbol": "NIFTY", "sr_strike": 25750.0, "kind": "upper",
        "sr_side": "R", "tier": "PROMOTE", "opt_type": "PE", "opt_strike": 25750.0,
        "status": "ACTIVE", "session_date": "2026-12-07", "spot_entry": 25745.0,
        "spot_target": 25650.0, "spot_invalidation": 25800.0, "option_entry": 100.0,
        "option_target": 150.0, "option_sl": 70.0, "max_loss_inr": 1950.0, "lot_size": 65,
        "expiry": "2026-12-08", "meta": {"reject_count": 2},
    }
    base.update(over)
    return base


def test_payload_keeps_every_closed_idea_for_the_session(store, monkeypatch):
    monkeypatch.setattr(store, "_now_ist", lambda: datetime(2026, 12, 7, 15, 10, tzinfo=IST))
    for i in range(10):
        store.upsert_idea(_idea(f"sri_{i}", sr_strike=25000.0 + i * 50, opt_strike=25000.0 + i * 50))
        store.update_idea_outcome(f"sri_{i}", status="TARGET_HIT", exit_price=130.0, exit_reason="TARGET")
    store.upsert_idea(_idea("sri_live", sr_strike=26000.0, opt_strike=26000.0))
    p = store.cockpit_payload("NIFTY", 25745.0)
    assert [i["idea_id"] for i in p["ideas"]] == ["sri_live"]
    assert len(p["ideas_done"]) == 10  # was capped at 8
    assert all(i["outcome_ts"] for i in p["ideas_done"])


# ── JS under JavaScriptCore ─────────────────────────────────────────────────

def _extract_function(src: str, name: str) -> str:
    m = re.search(rf"^  function {name}\(", src, re.M)
    assert m, f"function {name} not found in cockpit.js"
    i = src.index("{", src.index(")", m.end()))
    depth = 0
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                return src[m.start(): j + 1]
    raise AssertionError(f"unbalanced braces in {name}")


def _extract_const(src: str, name: str) -> str:
    m = re.search(rf"^  const {name} = .*;$", src, re.M)
    assert m, f"const {name} not found in cockpit.js"
    return m.group(0)


NOW_ISO = "2026-12-07T11:00:00+05:30"


def _run_js(tmp_path: Path, body: str):
    src = COCKPIT_JS.read_text(encoding="utf-8")
    parts = [
        _extract_const(src, "STRIKE_SR_ALERT_FRESH_MS"),
        _extract_const(src, "STRIKE_SR_SEEN_KEY"),
        _extract_const(src, "STRIKE_SR_SEEN_KEEP_MS"),
        _extract_const(src, "STRIKE_SR_SEEN_MAX"),
    ]
    for fn in (
        "strikeSrHm", "strikeSrIdeaStatus", "strikeSrIdeaHtml",
        "strikeSrAlertAgeMs", "pickFreshStrikeSrAlerts",
        "isStrikeSrRecommendationAlert",
    ):
        parts.append(_extract_function(src, fn))
    script = "\n".join(parts) + f"\nconst NOW = Date.parse('{NOW_ISO}');\n" + body
    f = tmp_path / "card.js"
    f.write_text(script, encoding="utf-8")
    out = subprocess.run([JSC, str(f)], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stdout + out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


@needs_jsc
def test_refresh_does_not_replay_alerts_and_stale_ones_never_toast(tmp_path):
    res = _run_js(tmp_path, """
const alerts = [
  { event_id: "fresh", created_ts: "2026-12-07T10:58:00.302925+05:30" },
  { event_id: "stale_dec4", created_ts: "2026-12-04T11:00:00.100000+05:30" },
  { event_id: "no_ts" },
  { event_id: "future", created_ts: "2026-12-07T12:00:00+05:30" },
];
const first = pickFreshStrikeSrAlerts(alerts, {}, NOW);
// page refresh: the persisted seen-map comes back, same feed is re-sent
const second = pickFreshStrikeSrAlerts(alerts, JSON.parse(JSON.stringify(first.seen)), NOW + 5000);
// a genuinely new alert after the refresh still toasts
const third = pickFreshStrikeSrAlerts(
  alerts.concat([{ event_id: "new", created_ts: "2026-12-07T11:00:10+05:30" }]),
  second.seen, NOW + 15000);
print(JSON.stringify({
  first: first.fresh.map(a => a.event_id),
  second: second.fresh.map(a => a.event_id),
  third: third.fresh.map(a => a.event_id),
  marked: Object.keys(first.seen).sort(),
}));
""")
    assert res["first"] == ["fresh"]          # stale / no-timestamp / future never toast
    assert res["second"] == []                # refresh replays nothing
    assert res["third"] == ["new"]
    assert res["marked"] == ["fresh", "future", "no_ts", "stale_dec4"]


@needs_jsc
def test_seen_map_expires_and_is_capped(tmp_path):
    res = _run_js(tmp_path, """
const H = 3600 * 1000;
const seenIn = { old: NOW - 40 * H, recent: NOW - 1 * H };
const a = pickFreshStrikeSrAlerts([], seenIn, NOW);
const big = {};
for (let i = 0; i < 400; i++) big["k" + i] = NOW - i * 1000;
const b = pickFreshStrikeSrAlerts([], big, NOW);
print(JSON.stringify({ keys: Object.keys(a.seen), n: Object.keys(b.seen).length,
                       kept_newest: b.seen.k0 != null, dropped_oldest: b.seen.k399 == null }));
""")
    assert res["keys"] == ["recent"]
    assert res["n"] == 300 and res["kept_newest"] and res["dropped_oldest"]


@needs_jsc
def test_recommendation_alert_gate_includes_idea_and_tiers(tmp_path):
    res = _run_js(tmp_path, """
print(JSON.stringify({
  idea: isStrikeSrRecommendationAlert({ event_id: "idea_abc", tier: "PROMOTE" }),
  promote: isStrikeSrRecommendationAlert({ event_id: "sr_x", tier: "PROMOTE" }),
  gold: isStrikeSrRecommendationAlert({ event_id: "sr_y", tier: "GOLD" }),
  other: isStrikeSrRecommendationAlert({ event_id: "noise", tier: "INFO" }),
}));
""")
    assert res == {"idea": True, "promote": True, "gold": True, "other": False}


@needs_jsc
def test_card_shows_status_trigger_time_and_outcome(tmp_path):
    res = _run_js(tmp_path, """
const base = { idea_id: "i1", sr_strike: 25750, sr_side: "R", tier: "PROMOTE", opt_type: "PE",
  opt_strike: 25750, lot_size: 65, option_entry: 100, option_target: 150, option_sl: 70,
  spot_entry: 25745, spot_target: 25650, spot_invalidation: 25800, max_loss_inr: 1950,
  created_ts: "2026-12-07T10:15:00.302925+05:30", updated_ts: "2026-12-07T11:55:00+05:30" };
const open_paper = strikeSrIdeaHtml({ ...base, status: "ACTIVE", paper_trade_id: "pt_1", current_ltp: 112 });
const open_nopaper = strikeSrIdeaHtml({ ...base, status: "ACTIVE" });
const won = strikeSrIdeaHtml({ ...base, status: "TARGET_HIT", paper_trade_id: "pt_1",
  exit_price: 120, outcome_ts: "2026-12-07T15:00:00.35+05:30" });
const lost = strikeSrIdeaHtml({ ...base, status: "INVALIDATED", paper_trade_id: "pt_1",
  exit_price: 80, outcome_ts: "2026-12-07T13:20:00+05:30" });
const noexit = strikeSrIdeaHtml({ ...base, status: "INVALIDATED", outcome_ts: "2026-12-07T13:20:00+05:30" });
print(JSON.stringify({ open_paper, open_nopaper, won, lost, noexit }));
""")
    op, onp, won, lost, noexit = (res[k] for k in ("open_paper", "open_nopaper", "won", "lost", "noexit"))

    assert "ACTIVE · PAPER OPEN" in op and "Triggered 10:15" in op and "spot 25,745" in op
    assert "Mark ₹112.0 (+12.0pts)" in op and "11:55" in op
    assert "is-open" in op and "strike-sr-confirm-paper" not in op

    assert "ACTIVE · NO PAPER" in onp and "strike-sr-confirm-paper" in onp

    assert "TARGET HIT" in won and "is-closed" in won and "Triggered 10:15" in won
    assert "Closed 15:00" in won and "Exit ₹120.0 (+20.0pts · +₹1,300/lot)" in won
    assert 'class="is-win"' in won and "strike-sr-confirm-paper" not in won

    assert "INVALIDATED" in lost and "Closed 13:20" in lost
    assert "Exit ₹80.0 (−20.0pts · −₹1,300/lot)" in lost and 'class="is-loss"' in lost

    # a closed idea without a paper trade never offers a Paper button and says so
    assert "no paper trade" in noexit and "strike-sr-confirm-paper" not in noexit
    assert "Exit price not recorded" in noexit


@needs_jsc
def test_card_labels_assumed_exits_and_session_end(tmp_path):
    res = _run_js(tmp_path, """
const base = { idea_id: "i1", sr_strike: 25750, sr_side: "R", tier: "PROMOTE", opt_type: "PE",
  opt_strike: 25750, lot_size: 65, option_entry: 100, option_target: 150, option_sl: 70,
  spot_entry: 25745, spot_target: 25650, spot_invalidation: 25800, max_loss_inr: 1950,
  created_ts: "2026-12-07T10:15:00+05:30", outcome_ts: "2026-12-07T15:00:00+05:30" };
const assumed = strikeSrIdeaHtml({ ...base, status: "TARGET_HIT", paper_trade_id: "pt_1",
  exit_price: 150, meta: { exit_basis: "assumed_option_target" } });
const assumedSl = strikeSrIdeaHtml({ ...base, status: "INVALIDATED", paper_trade_id: "pt_1",
  exit_price: 70, meta: { exit_basis: "assumed_option_sl" } });
const observed = strikeSrIdeaHtml({ ...base, status: "TARGET_HIT", paper_trade_id: "pt_1",
  exit_price: 167.1, meta: { exit_basis: "observed" } });
const ended = strikeSrIdeaHtml({ ...base, status: "SESSION_END", exit_price: 90,
  meta: { exit_basis: "last_mark" } });
const lastMark = strikeSrIdeaHtml({ ...base, status: "INVALIDATED", paper_trade_id: "pt_1",
  exit_price: 88, meta: { exit_basis: "last_mark" } });
print(JSON.stringify({ assumed, assumedSl, observed, ended, lastMark }));
""")
    # an assumed exit shows no P&L figure and says the fill was not observed
    assert "Booked at target ₹150.0 · assumed, fill not observed" in res["assumed"]
    assert "/lot)" not in res["assumed"].split("sr-rec-times")[1].split("</div>")[0]
    assert "Booked at stop ₹70.0 · assumed" in res["assumedSl"]
    # an observed fill keeps its P&L
    assert "Exit ₹167.1 (+67.1pts · +₹4,362/lot)" in res["observed"]
    # session end / last_mark are never labelled Exit (stale mark ≠ observed fill)
    assert "SESSION END" in res["ended"] and "Last mark ₹90.0 (−10.0pts" in res["ended"]
    assert "Exit ₹" not in res["ended"]
    assert "Last mark ₹88.0 (−12.0pts" in res["lastMark"] and "Exit ₹" not in res["lastMark"]


# ── session-end settlement of ideas with no paper trade ─────────────────────

def test_settle_unfilled_ideas_closes_only_what_is_over(store, monkeypatch):
    import analytics.strike_sr_ideas as ideas

    monkeypatch.setattr(store, "_now_ist", lambda: datetime(2026, 12, 7, 15, 31, tzinfo=IST))
    store.upsert_idea(_idea("sri_nopaper", current_ltp=88.0))
    store.upsert_idea(_idea("sri_paper", paper_trade_id="pt_1", sr_strike=25800.0, opt_strike=25800.0))
    store.upsert_idea(_idea("sri_nomark", sr_strike=25850.0, opt_strike=25850.0, current_ltp=0.0))
    store.upsert_idea(_idea("sri_prior", session_date="2026-12-04", sr_strike=25900.0,
                            opt_strike=25900.0, current_ltp=95.0))

    mid = datetime(2026, 12, 7, 15, 29, tzinfo=IST)
    # before the cash close only the prior session's idea is settled
    assert [e["idea_id"] for e in ideas.settle_unfilled_ideas(now=mid)] == ["sri_prior"]
    assert store.get_idea("sri_nopaper")["status"] == "ACTIVE"

    done = ideas.settle_unfilled_ideas(now=datetime(2026, 12, 7, 15, 31, tzinfo=IST))
    assert {e["idea_id"] for e in done} == {"sri_nopaper", "sri_nomark"}
    a = store.get_idea("sri_nopaper")
    assert a["status"] == "SESSION_END" and a["exit_price"] == 88.0 and a["outcome_ts"]
    assert a["meta"]["exit_basis"] == "last_mark"
    # no real mark -> no exit price / basis is invented
    assert store.get_idea("sri_nomark")["exit_price"] is None
    assert "exit_basis" not in (store.get_idea("sri_nomark")["meta"] or {})
    # an idea with a paper trade is left to paper settlement
    assert store.get_idea("sri_paper")["status"] == "ACTIVE"
    assert ideas.settle_unfilled_ideas(now=datetime(2026, 12, 7, 15, 45, tzinfo=IST)) == []  # idempotent


def test_close_idea_records_how_the_exit_was_priced(store, monkeypatch):
    import analytics.strike_sr_ideas as ideas

    monkeypatch.setattr(store, "_now_ist", lambda: datetime(2026, 12, 7, 12, 0, tzinfo=IST))
    store.upsert_idea(_idea("sri_a"))
    ideas._close_idea("sri_a", None, 150.0, "TARGET", target_leg="spot", exit_basis="last_mark")
    got = store.get_idea("sri_a")
    assert got["status"] == "TARGET_HIT"
    assert got["meta"]["exit_basis"] == "last_mark" and got["meta"]["target_leg"] == "spot"
    assert got["meta"]["reject_count"] == 2  # existing meta survives


# ── repair script ───────────────────────────────────────────────────────────

def _mk_root(tmp_path, store):
    """A fake worktree: strike_sr.db (via the store), paper_trades.db, sentinel.db."""
    journal = tmp_path / "data" / "journal"
    journal.mkdir(parents=True)
    # the store fixture already created tmp_path/strike_sr.db; move it into place
    store._DB_PATH.replace(journal / "strike_sr.db")
    store._DB_PATH = journal / "strike_sr.db"
    pc = sqlite3.connect(str(journal / "paper_trades.db"))
    pc.execute("CREATE TABLE paper_trades (trade_id TEXT PRIMARY KEY, entry_regime_json TEXT)")
    pc.commit()
    pc.close()
    sc = sqlite3.connect(str(tmp_path / "data" / "sentinel.db"))
    sc.execute(
        "CREATE TABLE sentinel_bars (instrument_id TEXT, timeframe TEXT, start_ts TEXT, "
        "open REAL, high REAL, low REAL, close REAL)"
    )
    sc.commit()
    sc.close()
    return tmp_path


def _paper(root, trade_id, regime):
    pc = sqlite3.connect(str(root / "data" / "journal" / "paper_trades.db"))
    pc.execute("INSERT INTO paper_trades VALUES (?, ?)", (trade_id, json.dumps(regime)))
    pc.commit()
    pc.close()


def test_repair_restores_entry_tier_and_reject_count_from_paper(tmp_path, store, monkeypatch):
    import scripts.repair_strike_sr as repair

    monkeypatch.setattr(store, "_now_ist", lambda: datetime(2026, 12, 7, 15, 10, tzinfo=IST))
    root = _mk_root(tmp_path, store)
    # relabelled: entered PROMOTE x2, row now says GOLD x3
    store.upsert_idea(_idea("sri_relabelled", tier="GOLD", paper_trade_id="pt_a",
                            meta={"reject_count": 3, "thesis": "fade_wick_reject"}))
    # right tier, wrong count
    store.upsert_idea(_idea("sri_count", tier="GOLD+", paper_trade_id="pt_b", meta={"reject_count": 3}))
    # already consistent
    store.upsert_idea(_idea("sri_ok", tier="PROMOTE", paper_trade_id="pt_c", meta={"reject_count": 2}))
    # no paper trade: cannot be verified, must be left alone
    store.upsert_idea(_idea("sri_nopaper", tier="GOLD", meta={"reject_count": 3}))
    _paper(root, "pt_a", {"strategy": "STRIKE_SR", "tier": "PROMOTE", "reject_count": 2})
    _paper(root, "pt_b", {"strategy": "STRIKE_SR", "tier": "GOLD+", "reject_count": 2})
    _paper(root, "pt_c", {"strategy": "STRIKE_SR", "tier": "PROMOTE", "reject_count": 2})

    sdb, pdb = root / "data/journal/strike_sr.db", root / "data/journal/paper_trades.db"
    plans = repair.plan_idea_repairs(sdb, pdb)
    assert {p["idea_id"] for p in plans} == {"sri_relabelled", "sri_count"}

    assert repair.apply_idea_repairs(sdb, plans) == 2
    a = store.get_idea("sri_relabelled")
    assert a["tier"] == "PROMOTE" and a["meta"]["reject_count"] == 2
    assert a["meta"]["tier_now"] == "GOLD" and a["meta"]["reject_count_now"] == 3
    assert a["meta"]["thesis"] == "fade_wick_reject"  # untouched keys survive
    b = store.get_idea("sri_count")
    assert b["tier"] == "GOLD+" and b["meta"]["reject_count"] == 2
    assert store.get_idea("sri_nopaper")["tier"] == "GOLD"
    assert repair.plan_idea_repairs(sdb, pdb) == []  # idempotent


def test_repair_main_dry_run_writes_nothing_and_apply_makes_backup(tmp_path, store, monkeypatch, capsys):
    import scripts.repair_strike_sr as repair

    monkeypatch.setattr(store, "_now_ist", lambda: datetime(2026, 12, 7, 15, 10, tzinfo=IST))
    root = _mk_root(tmp_path, store)
    store.upsert_idea(_idea("sri_x", tier="GOLD", paper_trade_id="pt_x", meta={"reject_count": 3}))
    _paper(root, "pt_x", {"strategy": "STRIKE_SR", "tier": "PROMOTE", "reject_count": 2})

    assert repair.main(["--root", str(root), "--skip-pocs"]) == 0
    assert store.get_idea("sri_x")["tier"] == "GOLD"
    assert not list((root / "data/journal").glob("strike_sr.db.bak-*"))

    assert repair.main(["--root", str(root), "--skip-pocs", "--apply"]) == 0
    assert store.get_idea("sri_x")["tier"] == "PROMOTE"
    assert len(list((root / "data/journal").glob("strike_sr.db.bak-*"))) == 1
    capsys.readouterr()


def test_repair_reopens_pre_open_poc_and_rescans_from_session_bars(tmp_path, store, monkeypatch):
    import scripts.repair_strike_sr as repair

    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    root = _mk_root(tmp_path, store)
    for lt, px in (("VPOC", 25850.0), ("TPO_POC", 25900.0)):
        store.seal_poc(symbol="NIFTY", level_type=lt, session_date="2026-12-04",
                       price=px, origin="BELOW", anchor_ts="2026-12-04T15:30:00+05:30")
    rows = {r["level_type"]: r for r in store.list_pocs("NIFTY")}
    store.mark_poc(int(rows["VPOC"]["id"]), "swept", "2026-12-07T09:00:00+05:30")      # pre-open
    store.mark_poc(int(rows["TPO_POC"]["id"]), "swept", "2026-12-07T09:30:00+05:30")   # real

    sc = sqlite3.connect(str(root / "data" / "sentinel.db"))
    for ts, o, h, l, c in (
        ("2026-12-07T09:00:00+05:30", 25820, 25870, 25815, 25830),   # pre-open wick through 25850
        ("2026-12-07T09:15:00+05:30", 25800, 25830, 25790, 25820),   # quiet session bar
    ):
        sc.execute("INSERT INTO sentinel_bars VALUES ('NIFTY','15m',?,?,?,?,?)", (ts, o, h, l, c))
    sc.commit()
    sc.close()

    sdb = root / "data/journal/strike_sr.db"
    plans = repair.plan_poc_heals(sdb)
    assert [(p["symbol"], p["level_type"]) for p in plans] == [("NIFTY", "VPOC")]

    repair.apply_poc_heals(sdb, root / "data" / "sentinel.db", plans)
    now = {r["level_type"]: r for r in store.list_pocs("NIFTY")}
    assert now["VPOC"]["status"] == "active" and now["VPOC"]["mitigated_ts"] is None
    assert now["TPO_POC"]["status"] == "swept"


def test_repair_reopens_pre_open_level_and_rescans_from_session_bars(tmp_path, store, monkeypatch):
    import scripts.repair_strike_sr as repair

    monkeypatch.setattr("config.strike_step_for", lambda s: 50)
    root = _mk_root(tmp_path, store)
    store.upsert_level({
        "symbol": "NIFTY", "strike": 25800.0, "kind": "upper", "side": "R", "tier": "PROMOTE",
        "reject_count": 2, "session_date": "2026-12-04", "status": "active",
        "meta": {"reject_ts_iso": ["2026-12-04T10:00:00+05:30", "2026-12-04T10:15:00+05:30"]},
    })
    store.mark_status("NIFTY", 25800.0, "upper", "2026-12-04", "swept",
                      invalidate_ts="2026-12-07T09:00:00+05:30")
    sc = sqlite3.connect(str(root / "data" / "sentinel.db"))
    for ts, o, h, l, c in (
        ("2026-12-07T09:00:00+05:30", 25790, 25815, 25785, 25795),
        ("2026-12-07T09:15:00+05:30", 25780, 25795, 25770, 25785),
    ):
        sc.execute("INSERT INTO sentinel_bars VALUES ('NIFTY','15m',?,?,?,?,?)", (ts, o, h, l, c))
    sc.commit()
    sc.close()

    sdb = root / "data/journal/strike_sr.db"
    plans = repair.plan_level_heals(sdb)
    assert [(p["symbol"], p["strike"]) for p in plans] == [("NIFTY", 25800.0)]
    repair.apply_level_heals(sdb, root / "data" / "sentinel.db", plans)
    active = store.list_active_levels("NIFTY", include_broken_today=False, session_date=None)
    assert len(active) == 1 and active[0]["status"] == "active" and active[0]["invalidate_ts"] is None
    assert repair.plan_level_heals(sdb) == []


def test_repair_marks_legacy_target_exits_as_assumed(tmp_path, store, monkeypatch):
    import scripts.repair_strike_sr as repair

    monkeypatch.setattr(store, "_now_ist", lambda: datetime(2026, 12, 7, 15, 10, tzinfo=IST))
    root = _mk_root(tmp_path, store)
    for iid, exit_px, meta in (
        ("sri_level", 150.0, {"reject_count": 2}),                         # booked at the level
        ("sri_seen", 167.1, {"reject_count": 2}),                          # fill above the level
        ("sri_new", 150.0, {"reject_count": 2, "target_leg": "spot", "exit_basis": "last_mark"}),
    ):
        store.upsert_idea(_idea(iid, sr_strike=25000.0 + len(iid), opt_strike=25000.0 + len(iid), meta=meta))
        store.update_idea_outcome(iid, status="TARGET_HIT", exit_price=exit_px, exit_reason="TARGET")
    store.upsert_idea(_idea("sri_inval", sr_strike=25999.0, opt_strike=25999.0))
    store.update_idea_outcome("sri_inval", status="INVALIDATED", exit_price=70.0, exit_reason="SPOT_INVAL")

    sdb = root / "data/journal/strike_sr.db"
    plans = repair.plan_assumed_exits(sdb)
    assert [p["idea_id"] for p in plans] == ["sri_level"]   # only the exit equal to the target premium
    assert repair.apply_assumed_exits(sdb, plans) == 1
    assert store.get_idea("sri_level")["meta"]["exit_basis"] == "assumed_option_target"
    assert store.get_idea("sri_level")["meta"]["reject_count"] == 2
    assert "exit_basis" not in store.get_idea("sri_seen")["meta"]
    assert repair.plan_assumed_exits(sdb) == []              # idempotent
