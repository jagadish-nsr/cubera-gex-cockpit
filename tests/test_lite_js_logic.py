"""Execute app/static/js/lite.js under JavaScriptCore (macOS `jsc`) and check card logic.

The IIFE's tail (mountIndexPanes + bind) is swapped for an export of the internal
functions, with a minimal fake DOM and a fixed clock. Skipped when `jsc` is absent.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LITE_JS = ROOT / "app" / "static" / "js" / "lite.js"
JSC_CANDIDATES = (
    "/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc",
    shutil.which("jsc") or "",
)
JSC = next((p for p in JSC_CANDIDATES if p and Path(p).exists()), None)

pytestmark = pytest.mark.skipif(JSC is None, reason="JavaScriptCore jsc not available")

# Monday 2026-12-07 11:00 IST, mid-session.
NOW_ISO = "2026-12-07T11:00:00+05:30"

PRELUDE = r"""
const __NOW = Date.parse("%(now)s");
Date.now = () => __NOW;
function __mkEl(id) {
  const el = {
    id, textContent: "", innerHTML: "", hidden: false, className: "", dataset: {},
    style: {},
    querySelector() { return null; }, querySelectorAll() { return []; },
    addEventListener() {},
    setAttribute(k, v) { el._attrs = el._attrs || {}; el._attrs[k] = String(v); },
    getAttribute(k) { return (el._attrs || {})[k] || null; },
    removeAttribute(k) { if (el._attrs) delete el._attrs[k]; },
  };
  el.classList = {
    add(c) {
      const parts = String(el.className || "").split(/\s+/).filter(Boolean);
      if (!parts.includes(c)) parts.push(c);
      el.className = parts.join(" ");
    },
    remove(c) {
      el.className = String(el.className || "").split(/\s+/).filter((x) => x && x !== c).join(" ");
    },
    toggle(c, force) {
      const has = String(el.className || "").split(/\s+/).includes(c);
      if (force === true || (!has && force !== false)) el.classList.add(c);
      else el.classList.remove(c);
    },
    contains(c) { return String(el.className || "").split(/\s+/).includes(c); },
  };
  return el;
}
const __els = {};
var document = {
  documentElement: { getAttribute() { return "dark"; }, setAttribute() {} },
  getElementById(id) { if (!__els[id]) __els[id] = __mkEl(id); return __els[id]; },
  querySelector() { return null; },
  querySelectorAll() { return []; },
};
var window = { confirm() { return false; } };
var location = { hash: "" };
var localStorage = { getItem() { return null; }, setItem() {} };
var setTimeout = function () { return 0; };
var clearTimeout = function () {};
""" % {"now": NOW_ISO}

EXPORT = """
  globalThis.__lite = {
    state, parseAlertTime, mergeHomeAlertRows, collectHomeAlertSnapshot,
    applySessionBoundary, goTargetsLine, fmtPct, pickStrikeSr,
    paintSessionMap, paintSentinel, paintExpiry, paintHomeIntel, paintCommentary,
    maybeWatchAlertSound, processWallChaseSounds, processSentinelSounds,
    setAudioEnabled, ALERT_BELL_COOLDOWN_MS, ALERT_FLASH_MS, flashCard,
  };
})();
"""


def run_js(body: str) -> dict:
    src = LITE_JS.read_text(encoding="utf-8")
    tail = "  mountIndexPanes();\n  bind();\n})();"
    assert src.rstrip().endswith(tail.strip()), "lite.js tail changed; update the harness"
    src = src.rstrip()[: -len(tail.strip())].rstrip() + "\n" + EXPORT
    script = PRELUDE + src + "\nconst L = globalThis.__lite;\nconst out = {};\n" + body + "\nprint(JSON.stringify(out));\n"
    proc = subprocess.run([JSC, "-e", script], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr or proc.stdout
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    assert lines, proc.stderr
    return json.loads(lines[-1])


def test_lite_js_parses_and_reads_backend_stamps():
    out = run_js("""
      out.ddmm = L.parseAlertTime("07-12-2026 10:15:00 IST", Date.now());
      out.iso = L.parseAlertTime("2026-12-07 10:15:00 IST", Date.now());
      out.expect = Date.parse("2026-12-07T10:15:00+05:30");
      out.blank = L.parseAlertTime("", Date.now());
    """)
    assert out["ddmm"] == out["expect"] == out["iso"]
    assert out["blank"] is None


def test_persistent_market_alert_is_one_row_not_one_per_poll():
    out = run_js("""
      L.state.alertFloorMs = Date.parse("2026-12-07T09:14:00+05:30");
      const dash = (stamp, msg) => ({ NIFTY: { market_alert: {
        stance: "CALL WATCH", badge: "WATCH", zone: "near CW", timestamp: stamp, message: msg } } });
      ["07-12-2026 10:59:20 IST", "07-12-2026 10:59:40 IST", "07-12-2026 11:00:00 IST"].forEach((t, i) => {
        L.mergeHomeAlertRows(L.collectHomeAlertSnapshot({}, dash(t, "Spot near call wall, poll " + i), {}));
      });
      out.n = L.state.homeAlertHistory.length;
      out.text = L.state.homeAlertHistory[0].text;
      out.ts = L.state.homeAlertHistory[0].ts;
      out.first = Date.parse("2026-12-07T10:59:20+05:30");
    """)
    assert out["n"] == 1
    assert out["text"].endswith("poll 2")  # wording refreshed in place
    assert out["ts"] == out["first"]  # first-seen time kept


def test_untimed_rows_survive_the_floor_and_do_not_repeat():
    out = run_js("""
      L.state.alertFloorMs = Date.parse("2026-12-07T09:14:00+05:30");
      const wc = (pts) => ({ as_of: "2026-12-07 10:58:00 IST", watches: [{
        symbol: "BANKNIFTY", notify: true, active: true, stance: "PUT WATCH", side: "PUT",
        zone: "below PW", outcome: "through put wall by " + pts + " pts" }] });
      const go = (mark) => ({ goAlerts: [{ sym: "NIFTY", alerts: [{
        severity: "high", kind: "trail_stop", decision_id: "d1",
        message: "Trail stop hit · mark " + mark + " ≤ stop 40.0" }] }] });
      L.mergeHomeAlertRows(L.collectHomeAlertSnapshot(wc(37), {}, go("39.5")));
      L.mergeHomeAlertRows(L.collectHomeAlertSnapshot(wc(41), {}, go("38.1")));
      const rows = L.state.homeAlertHistory;
      out.n = rows.length;
      out.kinds = rows.map((r) => r.kind).sort();
      out.goText = rows.find((r) => r.sym === "NIFTY").text;
    """)
    assert out["n"] == 2
    assert out["kinds"] == ["GO TRAIL STOP", "NOTIFY"]
    assert "38.1" in out["goText"]


def test_first_load_floor_drops_prior_session_rows():
    out = run_js("""
      L.applySessionBoundary({
        session_open_iso: "2026-12-07T09:15:00+05:30",
        next_open_iso: "2026-12-08T09:15:00+05:30",
      }, Date.now());
      L.mergeHomeAlertRows(L.collectHomeAlertSnapshot({}, {}, { sentinelBySym: [{ sym: "NIFTY", signals: [
        { event_id: "old", type: "ABSORPTION", insight_text: "Friday print", time: "04-12-2026 15:10:00 IST" },
        { event_id: "new", type: "ABSORPTION", insight_text: "Today print", time: "07-12-2026 10:40:00 IST" },
      ] }] }));
      out.floor = L.state.alertFloorMs;
      out.expectFloor = Date.parse("2026-12-07T09:14:00+05:30");
      out.texts = L.state.homeAlertHistory.map((r) => r.text);
    """)
    assert out["floor"] == out["expectFloor"]
    assert out["texts"] == ["Today print"]


def test_session_clear_fires_in_the_pre_open_minute():
    out = run_js("""
      L.state.homeAlertHistory = [{ key: "x", text: "yesterday", ts: 1, seq: 1 }];
      L.state.alertFloorMs = 0;
      const sched = { next_open_iso: "2026-12-07T11:00:30+05:30", session_open_iso: "2026-12-04T09:15:00+05:30" };
      L.applySessionBoundary(sched, Date.now());
      out.n = L.state.homeAlertHistory.length;
      out.fired = L.state.alertBoundaryFired;
    """)
    assert out["n"] == 0
    assert out["fired"] is True


def test_noise_and_placeholder_commentary_never_enter_the_log():
    out = run_js("""
      L.state.alertFloorMs = Date.parse("2026-12-07T09:14:00+05:30");
      L.mergeHomeAlertRows(L.collectHomeAlertSnapshot({}, { NIFTY: { market_alert: {
        stance: "STAY OUT", badge: "🌙 SESSION CLOSED", timestamp: "07-12-2026 10:00:00 IST", message: "Session closed" } } },
        { commentaryBySym: [{ sym: "NIFTY", cards: [{ is_placeholder: true, topic: "POWER HOUR WALL", time_str: "07-12-2026 10:00:00 IST",
          headline: "template", bites: [{ type: "ACT-IF", text: "x" }] }] }] }));
      out.n = L.state.homeAlertHistory.length;
    """)
    assert out["n"] == 0


def test_go_targets_carry_units_and_skip_zero():
    out = run_js("""
      out.prem = L.goTargetsLine({ t1: 142, t2: 0, sl: 88 }, { spot_level: 24490, rule: "5m close below" });
      out.spot = L.goTargetsLine({ t1: 0, sl: 0, spot_t1: 24580, spot_sl: 24490, unit: "spot" }, {});
      out.none = L.goTargetsLine({ t1: 0, sl: 0 }, { spot_level: 0 });
    """)
    assert out["prem"].startswith("Premium T1 ₹142.0 · SL ₹88.0")
    assert "T2" not in out["prem"]
    assert "Invalidate spot 24,490" in out["prem"]
    assert out["spot"] == "Spot T1 24,580 · SL 24,490"
    assert out["none"] == "Targets not set on this read."


def test_fmt_pct_null_is_a_dash_not_flat():
    out = run_js("out.a = L.fmtPct(null); out.b = L.fmtPct(0); out.c = L.fmtPct(1.234);")
    assert out == {"a": "—", "b": "0.00%", "c": "+1.23%"}


def test_session_map_binds_book_levels():
    out = run_js("""
      L.paintSessionMap("NIFTY", {
        lot: 65, step: 50, sign: "short_call_short_put",
        levels: { support_w: 24400, resistance_w: 24700, support_top: 24400, resistance_top: 24700 },
        value: { waiting: false, n_bars: 40, bin_pts: 5, poc: 24550, val: 24500, vah: 24600,
          open: 24500, high: 24650, low: 24480, close: 24550, live_spot: 24550, shape: "balanced",
          concentration: "mid", bins: [{ price: 24550, lo: 24545, hi: 24555, minutes: 12 }],
          book_levels: { call_wall: 24700, put_wall: 24400, flip: 24520, dex_flip: 24510, magnet: 24600, max_pain: 24550,
            call_delta_wall: 24650, put_delta_wall: 24450,
            support_w: 24400, resistance_w: 24700 } },
        big_money: { waiting: false, heaviest: { price: 24610, spot_equiv: 24560, total: 312.4, buy: 100, sell: 100, mid: 112.4 },
          step: 25, n_print: 12, sum_cr: 312.4 },
        flow: { waiting: false, windows: [{ name: "Since open", cr: 41.2, label: "put-write", unit: "inr" }],
          day_leader: { strike: 24500, side: "PUT", kind: "write", cr: 41.2, unit: "inr" } },
        futures: { waiting: false, quadrant: "Long build-up",
          windows: [{ name: "Open", label: "Long build-up", dprice: 12, doi_pct: 1.2 }] },
      });
      out.html = document.getElementById("NIFTY-session-body").innerHTML;
    """)
    html = out["html"]
    # Pro sessionDeskHtml panels: walls on the levels rail, flow leader, futures quadrant.
    for needle in ("Call wall", "24,700", "Put wall", "24,400", "Gamma flip", "24,520",
                   "DEX flip", "24,510", "Call δ-wall", "24,650", "Put δ-wall", "24,450",
                   "POC", "24,550", "spot-equivalent", "24,560",
                   "Day leader", "24,500", "Long Build-Up", "sd-stack", "session-desk-panel"):
        assert needle in html, needle


def test_sentinel_tape_dedupes_and_shows_clock_not_epoch():
    out = run_js("""
      const sig = { event_id: "e1", type: "ABSORPTION", insight_text: "Bid absorption", time: "07-12-2026 10:40:00 IST", ts: 1796792400 };
      L.paintSentinel("NIFTY", [sig], [sig]);
      out.html = document.getElementById("NIFTY-sentinel").innerHTML;
    """)
    assert out["html"].count("signal-card") == 1
    assert "07-12-2026 10:40:00 IST" in out["html"]
    assert "1796792400" not in out["html"]


def test_expiry_study_and_premium_crossover_render():
    out = run_js("""
      L.paintExpiry("NIFTY", { gamma_blast: {
        is_expiry: true, study_state: "ARMED", study_dir: "UP", study_action: "Buy the call on a hold above parity.",
        premium_series_strike: 24550,
        premium_series: [ { t: "13:45", call_ltp: 40, put_ltp: 52 }, { t: "14:10", call_ltp: 61, put_ltp: 33 } ],
      } }, { dte: 0 });
      out.study = document.getElementById("NIFTY-expiry-study").textContent;
      out.prem = document.getElementById("NIFTY-expiry-prem").textContent;
    """)
    assert out["study"] == "ARMED UP: Buy the call on a hold above parity."
    assert "Call ₹61.0 · Put ₹33.0 (call over put)" in out["prem"]
    assert "crossed since 13:45" in out["prem"]


def test_market_intel_fallback_is_not_shown_as_live():
    out = run_js("""
      L.paintHomeIntel({ is_fallback: true, kpis: { sector_breadth: { ratio_str: "9/11 Green", sub: "82% Green" } } });
      out.narr = document.getElementById("home-preopen-narrative").textContent;
      out.status = document.getElementById("home-preopen-status").textContent;
      L.paintHomeIntel({ kpis: {}, news_headlines: [{ title: "RBI holds", category: "Macro", pub_time_ist: "10:05", url: "https://x.test/a" }] });
      out.news = document.getElementById("home-news-feed").innerHTML;
    """)
    assert "unavailable" in out["narr"].lower() or "unavailable" in out["status"].lower()
    assert "RBI holds" in out["news"] and "https://x.test/a" in out["news"]


def test_commentary_placeholders_are_hidden():
    out = run_js("""
      L.paintCommentary("NIFTY", { phase: "Live", cards: [ { is_placeholder: true, headline: "template", time_str: "x" } ] });
      out.top = document.getElementById("NIFTY-comm-top3").innerHTML;
      L.paintCommentary("NIFTY", { phase: "Live", cards: [
        { time_str: "09:20", topic: "Open", headline: "Flat open", body: "Wait for range." },
        { time_str: "09:35", topic: "Wall", headline: "Near put wall", body: "Stay small." },
      ] });
      out.live = document.getElementById("NIFTY-comm-top3").innerHTML;
    """)
    assert "template" not in out["top"]
    assert "No commentary entries" in out["top"]
    assert "lite-comm-line" in out["live"]
    assert "Flat open" in out["live"] and "comm-card" not in out["live"]


def test_expiry_desk_uses_pro_card_shells():
    out = run_js("""
      L.paintExpiry("NIFTY", { gamma_blast: {
        is_expiry: true, watching: false, cross_score: 72, cross_grade: "TRUE_LEAN",
        location_score: 68, ignition_clock: "fast", age_s: 12,
        ladder_rows: [ { label: "ATM", price: 25900, mark: true }, { label: "Parity", price: 25900 }, { label: "Magnet", price: 26000 } ],
        cross_weights: { ignition: 40, thrust: 12, path: 18 },
        badge: "GAMMA BLAST: ACTIVE", description: "Concentration high.",
        study_action: "Hold.", study_state: "ARMED", study_dir: "UP",
        premium_series_strike: 25900,
        premium_series: [ { t: "13:50", call_ltp: 40, put_ltp: 52 }, { t: "14:05", call_ltp: 55, put_ltp: 30 } ],
      } }, { dte: 0 });
      out.ladder = document.getElementById("NIFTY-expiry-ladder").innerHTML;
      out.hero = document.getElementById("NIFTY-expiry-hero").innerHTML;
      out.weights = document.getElementById("NIFTY-expiry-weights").innerHTML;
      out.wDisp = document.getElementById("NIFTY-expiry-weights-card").style.display;
      out.blast = document.getElementById("NIFTY-gamma-blast-card").style.display;
      out.study = document.getElementById("NIFTY-expiry-study").textContent;
      out.prem = document.getElementById("NIFTY-expiry-prem").textContent;
      out.sectionHidden = document.getElementById("NIFTY-expiry-section").hidden;
    """)
    assert out["sectionHidden"] is False
    assert "exp-ladder-row" in out["ladder"] and "ATM" in out["ladder"]
    assert "exp-stat" in out["hero"]
    assert out["wDisp"] == "block" and "exp-w-row" in out["weights"]
    assert out["blast"] == "flex"
    assert "ARMED UP" in out["study"]
    assert "Call ₹55.0" in out["prem"]


def test_watch_alert_sound_only_on_watch_entry():
    out = run_js("""
      L.setAudioEnabled(true);
      L.state.lastAlertSoundTime = 0;
      // Seed stance so the next CALL WATCH is a true rising edge.
      out.first = L.maybeWatchAlertSound("NIFTY", { stance: "STAY OUT" });
      out.enter = L.maybeWatchAlertSound("NIFTY", { stance: "CALL WATCH" });
      out.again = L.maybeWatchAlertSound("NIFTY", { stance: "CALL WATCH" });
      out.exit = L.maybeWatchAlertSound("NIFTY", { stance: "STAY OUT" });
    """)
    assert out["first"] is False
    assert out["enter"] is True
    assert out["again"] is False  # same WATCH, no re-ring
    assert out["exit"] is False   # leaving WATCH is silent


def test_wall_chase_sound_rising_edge():
    out = run_js("""
      L.setAudioEnabled(true);
      L.state.lastAlertSoundTime = 0;
      out.a = L.processWallChaseSounds([
        { symbol: "NIFTY", notify: true, side: "CALL", stance: "CALL WATCH", n_events: 3 }
      ]);
      out.b = L.processWallChaseSounds([
        { symbol: "NIFTY", notify: true, side: "CALL", stance: "CALL WATCH", n_events: 4 }
      ]);
      out.c = L.processWallChaseSounds([
        { symbol: "NIFTY", notify: false, side: "CALL", stance: "STAY OUT" }
      ]);
    """)
    assert out["a"] is True
    assert out["b"] is False  # same fingerprint


def test_alert_flash_marks_card_for_10s():
    out = run_js("""
      L.setAudioEnabled(true);
      L.state.lastAlertSoundTime = 0;
      L.maybeWatchAlertSound("NIFTY", { stance: "STAY OUT" });
      L.maybeWatchAlertSound("NIFTY", { stance: "CALL WATCH" });
      const tape = document.getElementById("NIFTY-alert-tape");
      const home = document.getElementById("home-alert-log-card");
      out.tapeFlash = !!(tape && tape.className.indexOf("lite-alert-flash") >= 0);
      out.homeFlash = !!(home && home.className.indexOf("lite-alert-flash") >= 0);
      out.until = Number(L.state.flashUntil["NIFTY-alert-tape"] || 0);
      out.ms = L.ALERT_FLASH_MS;
    """)
    assert out["tapeFlash"] is True
    assert out["homeFlash"] is True
    assert out["ms"] == 10000
    assert out["until"] > 0
