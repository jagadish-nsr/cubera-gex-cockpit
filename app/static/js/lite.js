/**
 * Cubera GEX Lite — Home + per-index cockpits.
 * Always pass ?symbol= on index polls. No auto-execution.
 * Field names match Pro /api payloads (future_price, pcr_oi, gamma_blast.ladder_rows, …).
 */
(function () {
  "use strict";

  const SYMBOLS = ["NIFTY", "BANKNIFTY", "SENSEX"];
  const WINDOW = "current_week";
  const HOME_POLL_MS = 20000;
  const INDEX_POLL_MS = 10000;

  const state = {
    tab: "home",
    window: WINDOW,
    lastGo: {},
    timers: {},
    theme: (function () {
      const raw = document.documentElement.getAttribute("data-theme") || "";
      const t = String(raw).toLowerCase();
      if (t === "light" || t === "paper") return "light";
      return "dark";
    })(),
    /** Same mute key as Pro so Lite/Pro share the Audio ON/MUTE preference. */
    soundEnabled: (function () { try { return localStorage.getItem("cubera_audio_muted") !== "true"; } catch (e) { return true; } })(),
    audioCtx: null,
    pendingAlertBell: false,
    pendingAlertBellTime: 0,
    pendingTwinTempleBell: false,
    pendingTwinTempleBellTime: 0,
    lastAlertSoundTime: 0,
    lastAlertStanceSound: {},
    wallChaseNotifySeen: {},
    wallChaseNotifyBellAt: {},
    wallChaseNotifyOffSince: {},
    seenSentinelSignals: {},
    sentinelInitialized: {},
    lastSentinelSoundTime: 0,
    lastSentinelSoundEventId: null,
    /** elementId -> Date.now() deadline for lite-alert-flash blink */
    flashUntil: {},
    /** Rolling Home alert log — live APIs are snapshots; this keeps a session history. */
    homeAlertHistory: [],
    /** Next live session open (epoch ms) last reported by /api/status, and whether its log clear ran. */
    alertBoundaryMs: null,
    alertBoundaryFired: false,
    /** Rows older than this (session cutoff) are stale and never re-enter the log. */
    alertFloorMs: null,
    /** Per-tab in-flight guard so polls never overlap. */
    inflight: {},
    lastGoodAt: {},
    smFilter: {},
    lastStructuralMap: {},
    sessionQaFaqs: null,
    sessionQaThread: [],
    sessionQaBusy: false,
    sessionQaSymbol: "NIFTY",
  };

  const ALERT_BELL_COOLDOWN_MS = 180000; // 3 min shared — same as Pro
  const WALL_CHASE_BELL_COOLDOWN_MS = 600000; // 10 min per index
  const WALL_CHASE_OFF_CLEAR_MS = 180000;
  const SENTINEL_SOUND_MAX_AGE_MS = 90 * 1000;
  const ALERT_FLASH_MS = 10000;

  const HOME_ALERT_MAX = 80;
  const HOME_ALERT_VISIBLE = 10;
  const ALERT_CLEAR_LEAD_MS = 60 * 1000; // clear at 09:14:00 IST for a 09:15 open

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function plainChrome(value) {
    return String(value == null ? "" : value)
      .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{2300}-\u{23FF}\u{2B00}-\u{2BFF}\uFE0F\u200D]/gu, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  function fmtPx(v, digits) {
    const n = Number(v);
    if (!Number.isFinite(n) || n <= 0) return "—";
    const d = digits == null ? 1 : digits;
    return n.toLocaleString("en-IN", { maximumFractionDigits: d, minimumFractionDigits: d > 0 ? 0 : 0 });
  }

  function fmtStrike(v) {
    const n = Number(v);
    if (!Number.isFinite(n) || n <= 0) return "—";
    return "₹" + Math.round(n).toLocaleString("en-IN");
  }

  function fmtPct(v) {
    if (v == null || v === "") return "—";
    const n = Number(v);
    if (!Number.isFinite(n)) return "—";
    return (n > 0 ? "+" : "") + n.toFixed(2) + "%";
  }

  function kpiText(node) {
    if (node == null) return "—";
    if (typeof node === "object") {
      if (node.val != null && node.val !== "" && node.val !== "None") return plainChrome(node.val) || String(node.val);
      if (node.raw != null && Number(node.raw) > 0) return fmtStrike(node.raw);
      return "—";
    }
    return String(node);
  }

  function kpiSub(node, fallback) {
    if (node && typeof node === "object" && node.sub) return String(node.sub);
    return fallback || "";
  }

  function paintStrikeNode(bEl, subEl, node, fallbackSub) {
    if (!bEl) return;
    if (!node) {
      bEl.textContent = "—";
      if (subEl) subEl.textContent = fallbackSub || "";
      return;
    }
    const raw = node.raw !== undefined ? Number(node.raw) : Number(node.val);
    if (Number.isFinite(raw) && raw > 0) {
      bEl.textContent = fmtStrike(raw);
    } else if (typeof node.val === "string" && node.val.indexOf("₹") === 0) {
      bEl.textContent = node.val;
    } else if (node.val != null && node.val !== "" && node.val !== "None" && node.val !== 0) {
      bEl.textContent = String(node.val);
    } else if (node.sub && String(node.sub).indexOf("expired") >= 0) {
      bEl.textContent = "Expired";
    } else {
      bEl.textContent = "—";
    }
    if (subEl) {
      subEl.textContent = node.sub || fallbackSub || "";
      subEl.title = subEl.textContent;
    }
  }

  function toast(msg) {
    const box = document.getElementById("lite-toast");
    if (!box) return;
    box.textContent = msg;
    box.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { box.hidden = true; }, 3200);
  }

  async function fetchJson(url) {
    const res = await fetch(url);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const err = (data && (data.detail || data.error)) || res.statusText || "request failed";
      throw new Error(String(err));
    }
    return data;
  }

  function indexPaneHtml(sym) {
    const id = (suffix) => `${sym}-${suffix}`;
    return `
      <div class="lite-stack" data-lite-symbol="${esc(sym)}">
        <div class="lite-stale-banner" id="${id("stale")}" role="alert" hidden></div>
        <div class="lite-idx-col">
        <div class="lite-index-top">
          <article class="ladder-card lite-card">
            <div class="session-desk-head">
              <span class="session-desk-title" id="${id("quote-label")}">Spot close</span>
              <span class="session-desk-meta" id="${id("feed-badge")}">—</span>
            </div>
            <div class="lite-kpi-solo">
              <b id="${id("spot")}">—</b>
              <span class="session-desk-sub" id="${id("quote-meta")}">Fut — · Basis — · VIX —</span>
            </div>
          </article>
          <article class="ladder-card lite-card">
            <div class="session-desk-head">
              <span class="session-desk-title">Active expiry target</span>
              <span class="session-desk-meta" id="${id("dte-badge")}">—</span>
            </div>
            <div class="lite-kpi-solo">
              <b id="${id("expiry-target")}">—</b>
              <span class="session-desk-sub" id="${id("mode-desc")}">—</span>
            </div>
          </article>
        </div>

        <article class="ladder-card lite-card pre-bell-card" id="${id("premarket")}" hidden>
          <div class="session-desk-head">
            <span class="session-desk-title">Pre-market analysis</span>
            <span class="session-desk-meta" id="${id("pm-stamp")}">—</span>
          </div>
          <div class="pre-bell-grid">
            <div class="pre-bell-item"><small>Open / prior close</small><b id="${id("pm-open")}">—</b></div>
            <div class="pre-bell-item"><small>Opening gap</small><b id="${id("pm-gap")}">—</b></div>
            <div class="pre-bell-item"><small>Call / put wall</small><b id="${id("pm-walls")}">—</b></div>
            <div class="pre-bell-item"><small>Favored play</small><b id="${id("pm-play")}">—</b></div>
          </div>
          <div id="${id("pm-badge")}" class="session-desk-sub" style="margin:8px 0"></div>
          <p id="${id("pm-brief")}" class="lite-narrative">—</p>
          <div id="${id("pm-watch")}" class="session-desk-sub" style="margin-top:8px"></div>
          <div id="${id("pm-shocks")}" class="lite-pm-shocks" style="margin-top:8px"></div>
        </article>

        <article class="ladder-card lite-card" id="${id("session-desk")}">
          <div class="session-desk-head">
            <span class="session-desk-title">Session map</span>
            <span class="session-desk-meta" id="${id("session-meta")}"></span>
          </div>
          <div id="${id("session-body")}" class="session-desk-sub">Waiting for session strip…</div>
        </article>

        <article class="ladder-card lite-card structural-map-card" id="${id("structural-map-card")}" aria-label="Structural reaction map">
          <div class="structural-map-head">
            <div class="structural-map-title-group">
              <h3>Structural map</h3>
              <span class="structural-map-mode-pill">Chase ladder</span>
            </div>
            <div class="structural-map-pills">
              <span id="${id("sm-va-pill")}" class="structural-map-meta-pill" hidden>—</span>
              <span id="${id("sm-basis-pill")}" class="structural-map-meta-pill" hidden>Basis —</span>
              <span id="${id("sm-spot")}" class="structural-map-spot-pill">Spot —</span>
            </div>
          </div>
          <div class="structural-map-toolbar">
            <div id="${id("sm-filters")}" class="structural-map-filters" role="tablist" aria-label="Structural map filter">
              <button type="button" class="sm-filter-btn active" data-sm-filter="focus" aria-selected="true">Nearest</button>
              <button type="button" class="sm-filter-btn" data-sm-filter="all" aria-selected="false">All</button>
              <button type="button" class="sm-filter-btn" data-sm-filter="tpovp" aria-selected="false">TPO + VP</button>
              <button type="button" class="sm-filter-btn" data-sm-filter="conf" aria-selected="false">Confluence</button>
            </div>
            <p id="${id("sm-summary")}" class="structural-map-summary">TPO + VP + GEX + Session · Confluence first.</p>
          </div>
          <div id="${id("sm-focus")}" class="structural-map-focus" aria-label="Structural chase ladder"></div>
          <div id="${id("sm-chase")}" class="structural-map-chase"></div>
        </article>

        <section class="go-firing-lane lite-card" id="${id("go-card")}" aria-label="Decisive GO">
          <div class="go-lane-toolbar">
            <span class="go-lane-label">Decisive GO</span>
            <button type="button" class="btn btn-secondary" data-lite-go-refresh="${esc(sym)}" style="margin-left:auto;font-size:0.72rem">Refresh GO</button>
          </div>
          <div id="${id("go-posture")}" class="go-posture-strip go-state-hold" aria-live="polite">
            <span id="${id("go-pill")}" class="go-state-pill">HOLD</span>
            <span id="${id("go-thesis")}" class="go-posture-thesis">Waiting for Decisive GO…</span>
            <span id="${id("go-levels")}" class="go-posture-levels"></span>
          </div>
          <div id="${id("go-body")}" class="go-primary-card"></div>
          <div class="go-actions" id="${id("go-actions")}"></div>
        </section>
        </div>

        <div class="lite-idx-col">
        <section class="direction-confluence lite-card" id="${id("confluence")}" aria-label="Direction confluence heatmap">
          <div class="direction-confluence-head">
            <div>
              <small>Direction confluence</small>
              <b id="${id("cf-verdict")}">NO READ</b>
              <p id="${id("cf-headline")}">Lean board, not a predictor.</p>
            </div>
            <div class="direction-confluence-tally" id="${id("cf-tally")}"></div>
          </div>
          <div class="direction-confluence-grid" id="${id("cf-grid")}"></div>
        </section>

        <div class="cockpit-tape-row lite-tape-row">
          <div class="alert-tape alert-tape-warn" id="${id("alert-tape")}">
            <div class="alert-tape-anchor-left">
              <span class="alert-live-pulse-dot"></span>
              <span class="alert-tape-timestamp" id="${id("alert-time")}">--:--:-- IST</span>
              <span class="alert-tape-badge" id="${id("alert-badge")}">STARTING</span>
            </div>
            <div class="alert-tape-message">
              <div class="alert-tape-track" id="${id("alert-body")}">
                <div class="alert-tape-line">
                  <p class="tape-regime-line">Book unclear · STAY OUT · LOW</p>
                  <p class="tape-playbook-line">Waiting for a live price against the walls.</p>
                </div>
              </div>
            </div>
          </div>
          <div class="cockpit-orderflow-tape" id="${id("sentinel-card")}">
            <div class="cockpit-orderflow-head">
              <span>OrderFlow sentinel tape</span>
              <span class="badge-active">Microstructure</span>
            </div>
            <div class="signal-stream-container" id="${id("sentinel")}"></div>
          </div>
        </div>

        <div class="lite-pair lite-pair-tight">
          <article class="ladder-card lite-card" id="${id("commentary-card")}">
            <div class="session-desk-head">
              <span class="session-desk-title">Session commentary</span>
              <span class="session-desk-meta" id="${id("comm-phase")}">—</span>
            </div>
            <div class="lite-comm-list" id="${id("comm-top3")}"><div class="lite-empty">Loading commentary…</div></div>
            <div class="lite-comm-list lite-comm-scroll" id="${id("comm-scroll")}" aria-label="Commentary stream"></div>
          </article>
          <article class="ladder-card lite-card" id="${id("recs-card")}">
            <div class="session-desk-head">
              <span class="session-desk-title">Active recommendations</span>
              <span class="session-desk-meta" id="${id("recs-meta")}">0</span>
            </div>
            <div id="${id("recs-body")}" class="pinned-setups-container"><div class="lite-empty">No pinned or fresh setups.</div></div>
          </article>
        </div>

        <div id="${id("expiry-quiet")}" class="repricer-card lite-expiry-quiet-card" hidden>
          <div class="exp-quiet-box">
            <div>
              <h3 style="font-size:0.95rem;font-weight:800;margin:0 0 4px">Expiry desk</h3>
              <p id="${id("expiry-quiet-line")}" class="session-desk-sub" style="margin:0">Not an expiry session. Expiry desk cards stay hidden until 0DTE.</p>
            </div>
          </div>
        </div>

        <section class="lite-expiry-section" id="${id("expiry-section")}" hidden>
          <div id="${id("expiry-meta")}" class="exp-meta-bar"></div>
          <div id="${id("expiry-news")}" class="session-desk-sub" style="display:none;color:var(--warn);margin:0 0 8px;font-weight:700"></div>
          <div class="exp-grid">
            <div class="exp-col-left">
              <div class="repricer-card" id="${id("expiry-ladder-card")}">
                <div class="session-desk-panel-label">
                  <span id="${id("expiry-ladder-title")}">Three anchors, three prices</span>
                  <span id="${id("expiry-pin")}" class="exp-pill"></span>
                </div>
                <div id="${id("expiry-ladder-sub")}" class="session-desk-sub" style="margin-bottom:6px"></div>
                <div id="${id("expiry-ladder")}" class="exp-ladder"></div>
                <div style="margin-top:8px">
                  <button type="button" class="btn btn-primary" data-lite-freeze="${esc(sym)}" id="${id("expiry-freeze")}">Freeze now</button>
                </div>
              </div>
              <div id="${id("gamma-blast-card")}" class="gamma-blast-row">
                <small>Blast verdict · 0–100
                  <a class="gamma-blast-guide-link" href="/guide/gamma_blast_scoring_guide" target="_blank" rel="noopener">Scoring ↗</a>
                </small>
                <div id="${id("blast-badge")}" class="gamma-blast-badge">GAMMA BLAST: INACTIVE</div>
                <div id="${id("blast-desc")}" class="gamma-blast-desc">No gamma-blast trigger. Concentration is a map, not a pin.</div>
                <span id="${id("blast-score")}" class="gamma-blast-score">—</span>
                <div id="${id("blast-desk")}" class="gamma-blast-desk-strip"></div>
                <div id="${id("blast-clocks")}" class="gamma-blast-clocks"></div>
              </div>
            </div>
            <div class="exp-col-right">
              <div id="${id("expiry-hero")}" class="exp-stats"></div>
              <div id="${id("expiry-weights-card")}" class="repricer-card" style="display:none">
                <div class="session-desk-panel-label">
                  <span>Points inside each weight</span>
                  <span>Ignition 50 · Thrust 20 · Path 30</span>
                </div>
                <div id="${id("expiry-weights-sub")}" class="session-desk-sub" style="margin-bottom:6px"></div>
                <div id="${id("expiry-weights")}" class="exp-weights"></div>
              </div>
              <div class="repricer-card" id="${id("crossover-watch")}">
                <div class="session-desk-panel-label">
                  <span>Call and put at the anchor strike</span>
                  <span>Premium (pts)</span>
                </div>
                <div class="session-desk-sub" style="margin-bottom:6px">By parity, call − put locates spot against the strike.</div>
                <div id="${id("expiry-prem")}" class="session-desk-sub">Waiting for paired premiums.</div>
                <div id="${id("expiry-anchors")}" class="session-desk-sub" style="margin-top:6px"></div>
                <div id="${id("expiry-final-window")}" class="session-desk-sub" style="margin-top:6px"></div>
              </div>
            </div>
          </div>
          <div class="repricer-card" style="margin-top:8px">
            <div class="session-desk-panel-label">
              <span>Study model · experimental</span>
              <span>Nifty 10-pt / 45s / 15:00 gate</span>
            </div>
            <div id="${id("expiry-study")}" class="session-desk-sub">Waiting for the parity strike.</div>
          </div>
        </section>
        </div>
      </div>`;
  }

  function mountIndexPanes() {
    SYMBOLS.forEach((sym) => {
      const pane = document.getElementById(`tab-${sym}`);
      if (!pane) return;
      // Always rebuild so layout template updates land without a hard cache miss.
      pane.innerHTML = indexPaneHtml(sym);
      pane.dataset.mounted = "2";
    });
  }

  function switchTab(tab) {
    state.tab = tab;
    document.querySelectorAll(".lite-tab").forEach((btn) => {
      const on = btn.dataset.tab === tab;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll(".lite-pane").forEach((pane) => {
      const on = pane.dataset.pane === tab;
      pane.classList.toggle("active", on);
      pane.hidden = !on;
    });
    refreshActive();
  }

  function el(sym, suffix) {
    return document.getElementById(`${sym}-${suffix}`);
  }

  function paintTokenStatus(tok) {
    const pill = document.getElementById("lite-token-status");
    if (!pill || !tok) return;
    if (tok.expired) {
      pill.textContent = "Expired";
      pill.className = "sentinel-chip stop";
    } else if (tok.present) {
      pill.textContent = `Active · ${Number(tok.hours_left || 0).toFixed(0)}h`;
      pill.className = "sentinel-chip go";
    } else {
      pill.textContent = "Missing";
      pill.className = "sentinel-chip warn";
    }
    const autoRenew = document.getElementById("lite-dhan-auto-renew-toggle");
    if (autoRenew && !autoRenew.disabled) paintAutoRenew(tok);
  }

  function paintAutoRenew(tok) {
    const box = document.getElementById("lite-dhan-auto-renew-toggle");
    if (!box || !tok || typeof tok.auto_renew !== "boolean") return;
    box.checked = tok.auto_renew;
    const note = document.getElementById("lite-dhan-auto-renew-note");
    if (note) {
      note.textContent = tok.auto_renew_note || "";
      note.hidden = !tok.auto_renew_note;
      note.style.color = tok.auto_renew_error ? "var(--stop)" : "";
    }
  }

  async function setAutoRenew(ev) {
    const box = ev.target;
    const want = box.checked;
    box.disabled = true;
    try {
      const res = await fetch("/api/dhan-token/auto-renew", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: want }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || "Update failed");
      box.checked = !!data.enabled;
      paintAutoRenew(data);
      toast(data.message || "Auto-renew updated.");
    } catch (err) {
      box.checked = !want;
      toast("Auto-renew update failed: " + err.message);
    } finally {
      box.disabled = false;
    }
  }

  function paintStatus(sym, st) {
    if (!st) return;
    const spot = el(sym, "spot");
    if (spot) spot.textContent = fmtPx(st.spot);
    const meta = el(sym, "quote-meta");
    if (meta) {
      const fut = st.future_price != null ? st.future_price : st.futures;
      const basis = st.basis != null ? ((st.basis >= 0 ? "+" : "") + Number(st.basis).toFixed(1)) : "—";
      let vix = "—";
      if (st.india_vix && st.india_vix.last != null) vix = Number(st.india_vix.last).toFixed(1);
      else if (typeof st.india_vix === "number") vix = Number(st.india_vix).toFixed(1);
      meta.textContent = `Fut ${fmtPx(fut)} · Basis ${basis} · VIX ${vix}`;
    }
    const label = el(sym, "quote-label");
    if (label) {
      if (st.spot_stale) label.textContent = "Stale spot";
      else if (st.is_spot_ingest_open && !st.is_market_open) label.textContent = "Pre-open spot";
      else if (st.is_market_open) label.textContent = "Live spot";
      else label.textContent = "Spot close";
      label.style.color = st.spot_stale ? "var(--warn)" : "";
    }
    const feed = el(sym, "feed-badge");
    if (feed) feed.textContent = plainChrome(st.feed_badge || st.session_label) || "—";
    const exp = el(sym, "expiry-target");
    if (exp) exp.textContent = st.expiry_target || "—";
    const dte = el(sym, "dte-badge");
    if (dte) dte.textContent = plainChrome(st.dte_badge) || "—";
    const mode = el(sym, "mode-desc");
    if (mode) mode.textContent = plainChrome(st.mode_desc) || `${sym} · ${state.window}`;
    const clock = document.getElementById("lite-clock");
    if (clock && st.ist_time) clock.textContent = st.ist_time;
    paintTokenStatus(st.dhan_token);
  }

  function paintPreMarket(sym, data, status) {
    const card = el(sym, "premarket");
    if (!card) return;
    const pm = (data && data.pre_market) || (status && status.pre_market) || null;
    const has =
      pm &&
      (pm.is_discovered ||
        pm.is_morning_briefing ||
        pm.call_wall ||
        pm.put_wall ||
        pm.regime_briefing ||
        pm.briefing ||
        (pm.projected_strikes && pm.projected_strikes.length) ||
        pm.favored_play);
    card.hidden = !has;
    if (!has) return;

    const morning = Boolean(pm.is_morning_briefing) && !pm.is_discovered;
    const openPx = morning ? Number(pm.prev_close || 0) : Number(pm.discovered_spot || 0);
    if (el(sym, "pm-open")) el(sym, "pm-open").textContent = openPx > 0 ? fmtStrike(openPx) : "—";

    const gapEl = el(sym, "pm-gap");
    if (gapEl) {
      if (morning || pm.gap_pts == null || !(Number(pm.discovered_spot) > 0)) {
        gapEl.textContent = "No auction print yet";
        gapEl.style.color = "var(--ink-mute)";
      } else {
        const gp = Number(pm.gap_pts || 0);
        const gpc = Number(pm.gap_pct || 0);
        gapEl.textContent = `${gp >= 0 ? "+" : ""}${gp.toFixed(1)} pts (${gpc >= 0 ? "+" : ""}${gpc.toFixed(2)}%)`;
        gapEl.style.color = gp >= 0 ? "var(--go)" : "var(--stop)";
      }
    }

    const wallsEl = el(sym, "pm-walls");
    if (wallsEl) {
      if (pm.walls) wallsEl.textContent = String(pm.walls);
      else {
        const cw = Number(pm.call_wall || 0);
        const pw = Number(pm.put_wall || 0);
        wallsEl.textContent = (cw > 0 || pw > 0)
          ? `CW ${cw > 0 ? Math.round(cw) : "—"} / PW ${pw > 0 ? Math.round(pw) : "—"}`
          : "unavailable";
      }
    }
    if (el(sym, "pm-play")) el(sym, "pm-play").textContent = plainChrome(pm.favored_play) || "Map only";
    if (el(sym, "pm-badge")) el(sym, "pm-badge").textContent = plainChrome(pm.regime_badge) || (morning ? "Morning briefing" : "Pre-bell");
    if (el(sym, "pm-brief")) {
      el(sym, "pm-brief").textContent =
        plainChrome(pm.regime_briefing || pm.briefing || pm.status_text) ||
        "Prior-session walls. The open is a print on the book, not a fade.";
    }
    const oiShown = pm.oi_as_of_display || pm.oi_as_of || "";
    if (el(sym, "pm-stamp")) {
      el(sym, "pm-stamp").textContent = morning
        ? (oiShown ? `OI ${oiShown}` : "Prior-session book")
        : (pm.discovered_at ? `${pm.discovered_at} discovery` : "Pre-market");
    }

    const watch = pm.opening_watch;
    const watchEl = el(sym, "pm-watch");
    if (watchEl) {
      if (watch && watch.status && String(watch.status).toUpperCase() !== "UNAVAILABLE") {
        watchEl.innerHTML = `<b>${esc(plainChrome(watch.title) || "Opening watch")}</b> · ${esc(plainChrome(watch.side_hint || watch.status) || watch.status || "")}
          <div class="session-desk-sub">${esc(plainChrome(watch.trigger) || "")}${watch.invalidation ? " · inval " + esc(plainChrome(watch.invalidation) || watch.invalidation) : ""}</div>`;
      } else {
        watchEl.textContent = "";
      }
    }

    const shocksEl = el(sym, "pm-shocks");
    if (shocksEl) {
      const strikes = pm.projected_strikes || (pm.shocks && pm.shocks.projected_strikes) || [];
      if (!strikes.length) {
        shocksEl.innerHTML = "";
      } else {
        const rows = strikes.slice(0, 6).map((s) => {
          if (s.side) {
            // cockpit-data shape: side CE|PE rows
            return null;
          }
          return `<tr>
            <td>${esc(s.strike)}</td>
            <td>${s.ce_price != null ? fmtPx(s.ce_price) : (s.prev_ltp != null && s.side === "CE" ? fmtPx(s.prev_ltp) : "—")}</td>
            <td>${s.pe_price != null ? fmtPx(s.pe_price) : "—"}</td>
            <td>${s.straddle_price != null ? fmtPx(s.straddle_price) : "—"}</td>
          </tr>`;
        }).filter(Boolean);
        // Also support CE/PE paired by strike from projected_strikes with side
        const byStrike = {};
        strikes.forEach((s) => {
          const k = String(s.strike);
          if (!byStrike[k]) byStrike[k] = { strike: s.strike };
          if (String(s.side).toUpperCase() === "CE") {
            byStrike[k].ce_prev = s.prev_ltp;
            byStrike[k].ce_proj = s.projected_open_ltp;
            byStrike[k].ce_shock = s.shock_pct;
          } else if (String(s.side).toUpperCase() === "PE") {
            byStrike[k].pe_prev = s.prev_ltp;
            byStrike[k].pe_proj = s.projected_open_ltp;
            byStrike[k].pe_shock = s.shock_pct;
          } else {
            byStrike[k].ce = s.ce_price;
            byStrike[k].pe = s.pe_price;
            byStrike[k].straddle = s.straddle_price;
          }
        });
        const paired = Object.values(byStrike);
        shocksEl.innerHTML = `
          <div class="session-desk-sub" style="margin-bottom:4px">Projected option openings</div>
          <div class="lite-table-wrap"><table class="shock-table">
            <thead><tr><th>Strike</th><th>CE prev</th><th>CE proj</th><th>PE prev</th><th>PE proj</th></tr></thead>
            <tbody>
              ${paired.map((r) => `<tr>
                <td>${esc(r.strike)}</td>
                <td>${r.ce_prev != null ? fmtPx(r.ce_prev) : (r.ce != null ? fmtPx(r.ce) : "—")}</td>
                <td>${r.ce_proj != null ? fmtPx(r.ce_proj) : "—"}</td>
                <td>${r.pe_prev != null ? fmtPx(r.pe_prev) : (r.pe != null ? fmtPx(r.pe) : "—")}</td>
                <td>${r.pe_proj != null ? fmtPx(r.pe_proj) : "—"}</td>
              </tr>`).join("")}
            </tbody>
          </table></div>`;
      }
    }
  }

  function sessionLevelTableHtml(desk, fmt, esc) {
    const va = (desk && desk.value) || {};
    const bl = va.book_levels || {};
    const fut = (desk && desk.futures) || {};
    const bm = (desk && desk.big_money) || {};
    const px = (v) => (v == null || !Number.isFinite(Number(v)) || Number(v) <= 0 ? "—" : fmt(v));
    const futPx = (fut && (fut.near_px || fut.ltp)) || (bm.heaviest && (bm.heaviest.spot_equiv || bm.heaviest.price));
    return `
      <table class="session-level-table">
        <thead><tr><th>Level</th><th>Strike</th><th>Read</th></tr></thead>
        <tbody>
          <tr><td class="role">Call wall</td><td class="call">${px(bl.call_wall)}</td><td class="role">concentration</td></tr>
          <tr><td class="role">Put wall</td><td class="put">${px(bl.put_wall)}</td><td class="role">max pain ${px(bl.max_pain)}</td></tr>
          <tr><td class="role">Spot / DEX flip</td><td>${px(va.live_spot || va.close)}</td><td class="role">${px(bl.dex_flip)} inventory map</td></tr>
          <tr><td class="role">Gamma flip</td><td>${px(bl.flip)}</td><td class="role">call−put balance</td></tr>
          <tr><td class="role">TPO POC / VAH / VAL</td><td>${px(va.poc)}</td><td class="role">${px(va.vah)} / ${px(va.val)}</td></tr>
          <tr><td class="role">Futures</td><td>${px(futPx)}</td><td class="role">${esc((fut && fut.quadrant) || "—")}</td></tr>
        </tbody>
      </table>
      <p class="session-desk-sub">Concentration under ${esc((desk && desk.sign) || "short_call_short_put")}. NSE hedging unmeasured. OI lags. Not a pin.</p>`;
  }

  function sessionDeskHtml(desk) {
    if (!desk) return `<div class="session-desk-sub">Session strip unavailable.</div>`;
    const esc = (s) => String(s == null ? "—" : s).replace(/</g, "&lt;");
    const fmt = (v) => (v == null || !Number.isFinite(Number(v)) ? "—" : Number(v).toLocaleString("en-IN", { maximumFractionDigits: 1 }));
    if (desk.error) return `<div class="session-desk-sub" style="color:var(--warn)">Session map unavailable: ${esc(desk.error)}. Not a fresh read.</div>`;
    const lv = desk.levels || {};
    const va = desk.value || {};
    const vol = desk.volume || {};
    const bm = desk.big_money || {};
    const fl = desk.flow || {};
    const fut = desk.futures || {};
    const levelTable = sessionLevelTableHtml(desk, fmt, esc);
    const fmtVol = (v) => {
      const n = Number(v);
      if (!Number.isFinite(n) || n <= 0) return "—";
      if (n >= 1e7) return `${(n / 1e7).toFixed(1)} Cr`;
      if (n >= 1e5) return `${(n / 1e5).toFixed(1)} L`;
      if (n >= 1e3) return `${(n / 1e3).toFixed(1)} K`;
      return String(Math.round(n));
    };

    // 1. Big-money profile card (dominant futures contract, single prints >= ₹1 cr, bursts stay out)
    let bmHtml = "";
    if (!bm.waiting && bm.heaviest) {
      const hv = bm.heaviest;
      const tot = Number(hv.total || 0) || 1;
      const bPct = (Number(hv.buy || 0) / tot) * 100;
      const sPct = (Number(hv.sell || 0) / tot) * 100;
      const mPct = Math.max(0, 100 - bPct - sPct);
      const spEq = hv.spot_equiv != null ? ` · spot-equivalent ${fmt(hv.spot_equiv)}` : "";
      const binsRow = (bm.top_bins || []).map((b) =>
        `<span class="sd-bm-bin">${fmt(b.price)} · ₹${fmt(b.total)} cr</span>`
      ).join("");
      bmHtml = `
        <div class="session-desk-panel sd-bm-card">
          <div class="session-desk-panel-label">
            <span>Big-money profile</span>
            <span>${esc(bm.expiry || "Dominant future")} · ${esc(bm.step || 25)}-pt bins · ${esc(bm.n_print || 0)} prints (₹${fmt(bm.sum_cr)} cr)</span>
          </div>
          <div class="sd-bm-head">
            <span>Heaviest bin <b>${fmt(hv.price)}</b> futures${spEq}</span>
            <span>Buy ${fmt(hv.buy)} · Sell ${fmt(hv.sell)} · Mid ${fmt(hv.mid)} cr</span>
          </div>
          <div class="sd-bm-bar" title="Buy / Sell / Mid notional share in heaviest bin">
            <div class="sd-bm-buy" style="width:${bPct.toFixed(1)}%"></div>
            <div class="sd-bm-sell" style="width:${sPct.toFixed(1)}%"></div>
            <div class="sd-bm-mid" style="width:${mPct.toFixed(1)}%"></div>
          </div>
          <div class="sd-bm-bins">${binsRow}</div>
          <div class="session-desk-sub">Single prints, ₹1 crore floor, dominant contract only.${bm.basis != null ? ` Futures basis ${bm.basis >= 0 ? "+" : ""}${bm.basis} pts.` : ""} Bursts stay out.</div>
        </div>`;
    } else {
      bmHtml = `
        <div class="session-desk-panel sd-bm-card">
          <div class="session-desk-panel-label"><span>Big-money profile</span><span>${esc(bm.step || 25)}-pt bins</span></div>
          <div class="session-desk-sub">No dominant-contract prints ≥ ₹1 crore recorded yet for this session. Bursts stay out.</div>
        </div>`;
    }

    // 2. Value map: one shared TPO+VP histogram (matching bins) + Book levels rail
    // Today's candle sits in the flow row (between rupees added and aggregate OI).
    let vmapHtml = "";
    let candleHtml = "";
    if (va.waiting) {
      vmapHtml = `
        <div class="sd-vmap-grid">
          <div class="session-desk-panel">
            <div class="session-desk-panel-label"><span>Minutes + volume at each price</span><span>${va.n_bars || 0}/30 bars</span></div>
            <div class="session-desk-sub">Under 30 one-minute bars this map waits (${va.n_bars || 0}/30).</div>
          </div>
          <div class="session-desk-panel">
            <div class="session-desk-panel-label"><span>Levels on the same prices</span><span>Lot ${esc(desk.lot)}</span></div>
            <div class="session-desk-sub">Waiting for the cash TPO path before the book rail paints.</div>
          </div>
        </div>`;
      candleHtml = `
        <div class="session-desk-panel sd-candle-panel">
          <div class="session-desk-panel-label"><span>Today's candle</span><span>Close = spot</span></div>
          <div class="session-desk-sub">Waiting for the cash session path (${va.n_bars || 0}/30).</div>
        </div>`;
    } else {
      const bins = va.bins || [];
      const maxMin = Math.max(1, ...bins.map((b) => Number(b.minutes || 0)));
      const maxVol = Math.max(1, ...bins.map((b) => Number(b.volume || 0)));
      const priorPoc = va.prior && va.prior.poc != null ? Number(va.prior.poc) : null;
      const spotPx = Number(va.live_spot || va.close || 0);
      const pocPx = Number(va.poc || 0);
      const valPx = Number(va.val || 0);
      const vahPx = Number(va.vah || 0);
      const vpocPx = Number(vol.vpoc || 0);
      const vpVal = Number(vol.val || 0);
      const vpVah = Number(vol.vah || 0);
      const hasVp = !vol.waiting && bins.some((b) => Number(b.volume || 0) > 0);
      const dualRows = bins.map((b) => {
        const inTpoVa = b.hi >= valPx && b.lo <= vahPx;
        const inVpVa = hasVp && b.hi >= vpVal && b.lo <= vpVah;
        const isSpot = spotPx >= b.lo && spotPx <= b.hi;
        const isPoc = pocPx >= b.lo && pocPx <= b.hi;
        const isVpoc = hasVp && vpocPx >= b.lo && vpocPx <= b.hi;
        const isPrior = priorPoc != null && priorPoc >= b.lo && priorPoc <= b.hi;
        const tpoRole = isSpot ? "spot" : isPoc ? "poc" : isPrior ? "prior" : inTpoVa ? "value" : "outside";
        const vpRole = isSpot ? "spot" : isVpoc ? "vpoc" : inVpVa ? "value" : "outside";
        const tags = [];
        if (isSpot) tags.push("Spot");
        if (isPoc) tags.push("POC");
        if (isVpoc) tags.push("VPOC");
        if (isPrior) tags.push("Prior POC");
        const tw = Number(b.minutes || 0) > 0 ? Math.max(3, (Number(b.minutes || 0) / maxMin) * 100) : 0;
        const vw = hasVp && Number(b.volume || 0) > 0 ? Math.max(3, (Number(b.volume || 0) / maxVol) * 100) : 0;
        const minLbl = `${b.minutes || 0}m`;
        const volLbl = hasVp ? fmtVol(b.volume) : "—";
        const tip = `${fmt(b.price)} · ${minLbl} TPO · ${volLbl} VP${tags.length ? ` · ${tags.join(" · ")}` : ""}`;
        return `
          <div class="sd-mirror-row" title="${tip}">
            <span class="sd-mirror-lbl is-tpo">${minLbl}</span>
            <div class="sd-mirror-track is-tpo"><div class="sd-tpo-fill is-${tpoRole}" style="width:${tw.toFixed(1)}%"></div></div>
            <span class="sd-mirror-px">${fmt(b.price)}</span>
            <div class="sd-mirror-track is-vp"><div class="sd-vp-fill is-${vpRole}" style="width:${vw.toFixed(1)}%"></div></div>
            <span class="sd-mirror-lbl is-vp">${volLbl}</span>
          </div>`;
      }).join("");

      // Today's vertical candle on the floored axis (0.4% half-range) so off-scale pins match.
      const sessHi = Number(va.high || 0), sessLo = Number(va.low || 0);
      const hi = Number(va.axis_high != null ? va.axis_high : sessHi);
      const lo = Number(va.axis_low != null ? va.axis_low : sessLo);
      const op = Number(va.open || sessLo), cl = Number(va.close || spotPx || op);
      const span = hi - lo || 1;
      const cH = 164;
      const cy = (px) => Math.max(0, Math.min(cH, ((hi - Number(px)) / span) * cH));
      const bTop = Math.min(cy(op), cy(cl));
      const bH = Math.max(6, Math.abs(cy(op) - cy(cl)));
      const up = cl >= op;
      const midPx = (sessHi + sessLo) / 2.0;
      const offItems = (va.off_scale || []).map((o) => {
        const above = Number(o.price) >= midPx;
        return `<div class="sd-off-scale is-${above ? "top" : "bot"}"><b>${fmt(o.price)}</b> ${esc(o.label)} · ${above ? "↑" : "↓"} off scale</div>`;
      }).join("");
      candleHtml = `
        <div class="session-desk-panel sd-candle-panel">
          <div class="session-desk-panel-label"><span>Today's candle</span><span>Close = spot</span></div>
          <div class="session-desk-sub">Open ${fmt(op)} · Close ${fmt(cl)}</div>
          <div class="sd-candle-stage" style="height:${cH}px">
            <div class="sd-candle-wick" style="top:${cy(hi).toFixed(1)}px;height:${Math.max(2, cy(lo) - cy(hi)).toFixed(1)}px"></div>
            <div class="sd-candle-body ${up ? "is-up" : "is-down"}" style="top:${bTop.toFixed(1)}px;height:${bH.toFixed(1)}px"></div>
          </div>
          <div class="session-desk-sub" style="font-family:var(--mono)">H ${fmt(hi)} · L ${fmt(lo)}</div>
          ${offItems}
        </div>`;

      const bl = va.book_levels || {};
      const railList = [
        { name: "Call wall", px: bl.call_wall },
        { name: "Call δ-wall", px: bl.call_delta_wall },
        { name: "Resistance, OI-weighted", px: bl.resistance_w != null ? bl.resistance_w : lv.resistance_w },
        { name: "Magnet", px: bl.magnet },
        { name: "Gamma flip", px: bl.flip },
        { name: "DEX flip", px: bl.dex_flip },
        { name: "Max pain", px: bl.max_pain },
        { name: "Support, OI-weighted", px: bl.support_w != null ? bl.support_w : lv.support_w },
        { name: "Put δ-wall", px: bl.put_delta_wall },
        { name: "Put wall", px: bl.put_wall },
      ].map((r) => `
        <div class="sd-rail-row">
          <span>${r.name}</span>
          <b>${r.px != null && Number(r.px) > 0 ? fmt(r.px) : "—"}</b>
        </div>`).join("");

      const priorTxt = va.prior ? `Prior value (${esc(va.prior.day)}): ${fmt(va.prior.val)}–${fmt(va.prior.vah)} (POC ${fmt(va.prior.poc)}).` : "";
      const weekTxt = false && va.weekly
        ? ` 5-day composite: ${fmt(va.weekly.val)}–${fmt(va.weekly.vah)} (POC ${fmt(va.weekly.poc)}).`
        : "";
      const basisTxt = vol.basis != null
        ? ` · VP basis ${vol.basis >= 0 ? "+" : ""}${fmt(vol.basis)} → cash`
        : "";
      const vpMeta = hasVp
        ? ` · VP ${vol.n_bars || 0} bars · VPOC ${fmt(vol.vpoc)} · total ${fmtVol(vol.total_volume)}${basisTxt}`
        : " · VP waiting";

      vmapHtml = `
        <div class="sd-vmap-grid">
          <div class="session-desk-panel">
            <div class="session-desk-panel-label">
              <span>Minutes + volume at each price</span>
              <span>${va.n_bars || 0} bars · ${esc(va.bin_pts || 5)}-pt bins</span>
            </div>
            <div class="session-desk-kpis">
              <span>TPO VAL <b>${fmt(va.val)}</b></span>
              <span>POC <b>${fmt(va.poc)}</b></span>
              <span>VAH <b>${fmt(va.vah)}</b></span>
              ${hasVp ? `<span>VPOC <b>${fmt(vol.vpoc)}</b></span>` : ""}
            </div>
            <div class="sd-dual-legend"><span class="is-tpo">← TPO minutes</span><span class="is-vp">VP volume →</span></div>
            <div class="sd-tpo-list">${dualRows || `<div class="session-desk-sub">No histogram bins.</div>`}</div>
            <div class="session-desk-sub" style="margin-top:6px;display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
              <span>${esc(va.shape)} · time-at-POC ${esc(va.concentration)}${vpMeta}</span>
            </div>
          </div>
          <div class="session-desk-panel">
            <div class="session-desk-panel-label"><span>Levels on the same prices</span><span>Lot ${esc(desk.lot)}</span></div>
            <div class="sd-rail-list">${railList}</div>
            <div class="session-desk-sub" style="margin-top:6px">
              Top put OI ${fmt(lv.support_top)} · Top call OI ${fmt(lv.resistance_top)}. ${priorTxt}${weekTxt}${bl.expired_note ? " Near-expiry walls that print as zero are shown as —." : ""}
            </div>
            <div class="session-desk-sub" style="margin-top:4px">Legend: blue spot · orange POC/VPOC · purple prior · blue TPO VA · green VP.</div>
          </div>
        </div>`;
    }

    if (!candleHtml) {
      candleHtml = `
        <div class="session-desk-panel sd-candle-panel">
          <div class="session-desk-panel-label"><span>Today's candle</span><span>Close = spot</span></div>
          <div class="session-desk-sub">Candle unavailable.</div>
        </div>`;
    }

    // 3. Flow bars (Rupees added, nearest expiry) + Futures 2x2 board & 5 window tiles
    let flowHtml = "";
    if (fl.waiting || !(fl.windows || []).length) {
      flowHtml = `<div class="session-desk-sub">Waiting for two intraday per-strike OI snapshots.</div>`;
    } else {
      const maxCr = Math.max(0.1, ...(fl.windows || []).map((w) => Number(w.cr || 0)));
      const bars = (fl.windows || []).map((w) => {
        const pct = Math.max(2, (Number(w.cr || 0) / maxCr) * 100);
        const unit = w.unit === "inr" ? " cr" : " lots";
        return `
          <div class="sd-flow-row${w.dim ? " is-dimmed" : ""}">
            <span class="sd-flow-win">${esc(w.name)}</span>
            <div class="sd-flow-track"><div class="sd-flow-fill" style="width:${pct.toFixed(1)}%"></div></div>
            <span class="sd-flow-val">${fmt(w.cr)}${unit} · ${esc(w.label)}${w.dim ? " · dim" : ""}</span>
          </div>`;
      }).join("");
      const dl = fl.day_leader;
      const kindWord = dl && dl.kind === "write" ? "writing" : dl && dl.kind === "long" ? "buying" : (dl && dl.kind);
      const leaderTxt = dl
        ? `Day leader: ${fmt(dl.strike)} ${esc(dl.side)}-${esc(kindWord)} (${dl.unit === "inr" ? `₹${fmt(dl.cr)} cr` : `${fmt(dl.cr)} lots`} since open).`
        : "No single dominant strike since open.";
      flowHtml = `<div class="sd-flow-list">${bars}</div><div class="session-desk-sub" style="margin-top:6px">${leaderTxt}</div>`;
    }

    let futHtml = "";
    if (fut.waiting || !(fut.windows || []).length) {
      futHtml = `<div class="session-desk-sub">Waiting for a second intraday futures snapshot.</div>`;
    } else {
      const qNorm = String(fut.quadrant || "").toLowerCase();
      const quads = [
        { key: "long build-up", title: "Long Build-Up", sub: "Price up, OI up" },
        { key: "short covering", title: "Short Covering", sub: "Price up, OI down" },
        { key: "short build-up", title: "Short Build-Up", sub: "Price down, OI up" },
        { key: "long unwinding", title: "Long Unwinding", sub: "Price down, OI down" },
      ];
      const qGrid = `<div class="sd-quad-grid">${quads.map((q) =>
        `<div class="sd-quad-cell${qNorm === q.key ? " is-active" : ""}"><b>${q.title}</b><small>${q.sub}</small></div>`
      ).join("")}</div>`;
      const tiles = `<div class="sd-ftiles-grid">${(fut.windows || []).map((w) => {
        const dp = w.dprice == null ? "—" : `${w.dprice >= 0 ? "+" : ""}${w.dprice}`;
        const doi = w.doi_pct != null
          ? `${w.doi_pct >= 0 ? "+" : ""}${w.doi_pct}%`
          : (w.doi == null ? "—" : `${w.doi >= 0 ? "+" : ""}${fmt(w.doi)}`);
        const turn = w.turnover_pct != null ? `Turn ${w.turnover_pct}%` : "";
        return `
          <div class="sd-ftile${w.dim ? " is-dimmed" : ""}">
            <b>${esc(w.name)}</b>
            <span>${esc(w.label)}</span>
            <small>${esc(dp)} · OI ${esc(doi)}</small>
            <small>${esc(turn)}${w.dim ? " · dim" : ""}</small>
          </div>`;
      }).join("")}</div>`;
      futHtml = qGrid + tiles;
    }

    return `
      ${levelTable}
      <div class="sd-stack">
        ${bmHtml}
        ${vmapHtml}
        <div class="sd-ff-grid">
          <div class="session-desk-panel">
            <div class="session-desk-panel-label"><span>Rupees added, nearest expiry</span><span>Additions only · ≥20% share</span></div>
            ${flowHtml}
          </div>
          ${candleHtml}
          <div class="session-desk-panel">
            <div class="session-desk-panel-label"><span>Futures, aggregate OI</span><span>Near px · All serial OI</span></div>
            ${futHtml}
          </div>
        </div>
      </div>
      <div class="session-desk-foot">Map of big-money prints, time, volume, standing OI, flow, and futures inventory · Sign model: ${esc(desk.sign || "short_call_short_put")} · Not a forecast.</div>`;
  }

  function paintSessionMap(sym, desk) {
    const body = el(sym, "session-body");
    const meta = el(sym, "session-meta");
    if (!body) return;
    if (meta) {
      meta.textContent = desk && !desk.error
        ? `Lot ${desk.lot} · Step ${desk.step} · ${desk.sign || "short_call_short_put"}${desk.is_expiry ? " · Expiry day" : ""}`
        : "";
    }
    body.innerHTML = sessionDeskHtml(desk);
  }

  function paintConfluence(sym, pack) {
    const conf = pack || {};
    const verdict = el(sym, "cf-verdict");
    const headline = el(sym, "cf-headline");
    const tally = el(sym, "cf-tally");
    const grid = el(sym, "cf-grid");
    if (verdict) {
      verdict.textContent = conf.verdict || "NO READ";
      verdict.style.color = conf.color || "var(--spark)";
    }
    if (headline) {
      headline.textContent = plainChrome(conf.headline)
        || "Bias, regime, PCR, flip, walls, skew, VIX, breadth, max pain, and futures positioning — all vote.";
    }
    if (tally) {
      const up = Number(conf.up_count || 0);
      const down = Number(conf.down_count || 0);
      const flat = Number(conf.flat_count || 0);
      const agree = conf.agreement_pct != null ? ` · ${Number(conf.agreement_pct).toFixed(0)}% agree` : "";
      tally.innerHTML = `<span class="cf-up">${up} UP</span> <span class="cf-down">${down} DOWN</span> <span class="cf-flat">${flat} flat${agree}</span>`;
    }
    if (!grid) return;
    const cells = Array.isArray(conf.cells) ? conf.cells : [];
    if (!cells.length) {
      grid.innerHTML = `<div class="cf-cell lean-na"><span class="cf-label">Waiting</span><span class="cf-lean">—</span><span class="cf-detail">Confluence inputs still loading.</span></div>`;
      return;
    }
    grid.innerHTML = cells.map((cell) => {
      const lean = String(cell.lean || "NA").toUpperCase();
      const cls = lean === "UP" ? "lean-up" : lean === "DOWN" ? "lean-down" : lean === "FLAT" ? "lean-flat" : "lean-na";
      const strength = Math.max(0, Math.min(1, Number(cell.strength) || 0));
      const alpha = lean === "UP" || lean === "DOWN" ? (0.10 + strength * 0.22).toFixed(3) : "";
      const style = alpha ? `style="--cf-alpha:${alpha}"` : "";
      return `<div class="cf-cell ${cls}" ${style} title="${esc(cell.detail || "")}">
        <span class="cf-label">${esc(cell.label || cell.key || "")}</span>
        <span class="cf-lean">${lean === "NA" ? "—" : lean}</span>
        <span class="cf-detail">${esc(cell.detail || "")}</span>
      </div>`;
    }).join("");
  }

  // targets.t1/t2/sl are option premiums (₹); spot_t1/spot_t2/spot_sl are index levels
  // (unit "spot", Sentinel-led GO). Zero means "not set", never a level.
  function goTargetsLine(tgt, inval) {
    const pos = (v) => Number.isFinite(Number(v)) && Number(v) > 0;
    const bits = [];
    const prem = [["T1", tgt.t1], ["T2", tgt.t2], ["SL", tgt.sl]].filter(([, v]) => pos(v));
    if (prem.length) bits.push(`Premium ${prem.map(([k, v]) => `${k} ₹${Number(v).toFixed(1)}`).join(" · ")}`);
    const spotT = [["T1", tgt.spot_t1], ["T2", tgt.spot_t2], ["SL", tgt.spot_sl]].filter(([, v]) => pos(v));
    if (spotT.length) bits.push(`Spot ${spotT.map(([k, v]) => `${k} ${Math.round(Number(v)).toLocaleString("en-IN")}`).join(" · ")}`);
    if (pos(inval.spot_level)) bits.push(`Invalidate spot ${Math.round(Number(inval.spot_level)).toLocaleString("en-IN")}${inval.rule ? ` (${inval.rule})` : ""}`);
    return bits.length ? bits.join(" | ") : "Targets not set on this read.";
  }

  function paintGo(sym, decision) {
    state.lastGo[sym] = decision || null;
    const strip = el(sym, "go-posture");
    const pill = el(sym, "go-pill");
    const thesis = el(sym, "go-thesis");
    const levelsEl = el(sym, "go-levels");
    const body = el(sym, "go-body");
    const actions = el(sym, "go-actions");
    if (!body) return;
    if (!decision) {
      if (strip) strip.className = "go-posture-strip go-state-hold";
      if (pill) pill.textContent = "HOLD";
      if (thesis) thesis.textContent = "Waiting for Decisive GO…";
      if (levelsEl) levelsEl.textContent = "";
      body.innerHTML = "";
      if (actions) actions.innerHTML = "";
      return;
    }
    const st = String(decision.state || "HOLD").toUpperCase();
    if (strip) strip.className = "go-posture-strip go-state-" + st.toLowerCase();
    if (pill) pill.textContent = `${st}${decision.score != null ? " " + Number(decision.score).toFixed(0) : ""}`;
    if (thesis) thesis.textContent = `${plainChrome(decision.strategy_key) || "—"} · ${plainChrome(decision.thesis) || decision.thesis || ""}`;
    const ctx = decision.context || {};
    if (levelsEl) {
      levelsEl.textContent = [
        ctx.spot != null ? `Spot ${Number(ctx.spot).toFixed(0)}` : null,
        ctx.put_wall != null ? `PW ${Number(ctx.put_wall).toFixed(0)}` : null,
        ctx.flip != null ? `Flip ${Number(ctx.flip).toFixed(0)}` : null,
        ctx.call_wall != null ? `CW ${Number(ctx.call_wall).toFixed(0)}` : null,
        ctx.abs_gex_bucket ? `|GEX| ${ctx.abs_gex_bucket}` : null,
        ctx.lot_size ? `lot ${ctx.lot_size}` : null,
      ].filter(Boolean).join(" · ");
    }
    const legs = decision.contracts || [];
    const strikeLine = legs.length
      ? legs.map((L) => `${esc(L.action || "")} ${esc(L.opt_type || L.type || "")} ${esc(L.strike)}`).join(" · ")
      : "—";
    const risk = decision.risk || {};
    const tgt = decision.targets || {};
    const inval = decision.invalidation || {};
    const targets = goTargetsLine(tgt, inval);
    const blocks = (decision.hard_blocks || []).map((b) => `<span class="go-flag is-hard">${esc(b)}</span>`).join("");
    const soft = (decision.soft_flags || []).map((b) => `<span class="go-flag">${esc(b)}</span>`).join("");
    body.innerHTML = `
      <div class="go-blotter">
        <div class="go-blotter-top">
          <span class="go-card-title">${esc(decision.mode || "—")}</span>
          <span class="go-enter-badge">${esc(decision.strategy_key || "GO")}</span>
          <div class="go-kv-row">
            <span class="go-kv"><i>Strike</i><b>${strikeLine}</b></span>
            <span class="go-kv"><i>Targets</i><b>${esc(targets)}</b></span>
            ${risk.max_loss_inr != null ? `<span class="go-kv"><i>MaxL</i><b>₹${Number(risk.max_loss_inr).toLocaleString("en-IN")}</b></span>` : ""}
          </div>
        </div>
        ${(blocks || soft) ? `<div class="go-flags">${blocks}${soft}</div>` : ""}
        <div class="go-muted" style="margin-top:6px">Staging is user-confirm only. No auto-execution.</div>
      </div>`;
    if (actions) {
      if (st === "FIRE" && legs.length) {
        actions.innerHTML = `<button type="button" class="btn btn-primary" data-lite-go-stage="${esc(sym)}">Stage GO</button>
          <button type="button" class="btn btn-secondary" data-lite-go-skip="${esc(sym)}">Skip FIRE</button>`;
      } else actions.innerHTML = "";
    }
  }


  // -------------------------------------------------------------------------
  // Alert audio (Pro-parity): temple bell, twin wall-chase bell, sentinel chimes
  // -------------------------------------------------------------------------
  function initAudioContext() {
    if (!state.audioCtx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx) state.audioCtx = new AudioCtx();
    }
    if (state.audioCtx && state.audioCtx.state === "suspended") {
      state.audioCtx.resume().catch(() => {});
    }
    return state.audioCtx;
  }

  function flushPendingAlertBells() {
    if (state.pendingAlertBell && (Date.now() - state.pendingAlertBellTime < 30000)) {
      state.pendingAlertBell = false;
      playTraderBellRing();
    }
    if (state.pendingTwinTempleBell && (Date.now() - state.pendingTwinTempleBellTime < 30000)) {
      state.pendingTwinTempleBell = false;
      playTwinTempleBell();
    }
  }

  function handleFirstInteractionUnlock() {
    const ctx = initAudioContext();
    if (!ctx) return;
    ctx.resume().then(() => flushPendingAlertBells()).catch(() => {});
    if (ctx.state === "running") {
      ["click", "keydown", "touchstart", "pointerdown"].forEach((evt) => {
        window.removeEventListener(evt, handleFirstInteractionUnlock, { capture: true });
      });
    }
  }

  function installAudioUnlock() {
    ["click", "keydown", "touchstart", "pointerdown"].forEach((evt) => {
      window.addEventListener(evt, handleFirstInteractionUnlock, { capture: true, passive: true });
    });
  }

  function isAudioEnabled() {
    return Boolean(state.soundEnabled);
  }

  function updateAudioUI() {
    const btn = document.getElementById("lite-audio-toggle");
    if (!btn) return;
    const on = isAudioEnabled();
    btn.textContent = on ? "Audio: ON" : "Audio: MUTE";
    btn.setAttribute("aria-pressed", on ? "true" : "false");
    btn.classList.toggle("is-muted", !on);
  }

  function setAudioEnabled(enabled) {
    state.soundEnabled = Boolean(enabled);
    try { localStorage.setItem("cubera_audio_muted", (!enabled).toString()); } catch (e) { /* ignore */ }
    updateAudioUI();
  }

  function toggleAudio() {
    const next = !isAudioEnabled();
    setAudioEnabled(next);
    initAudioContext();
    if (next) playIndiaTempleBell(1, true);
    toast(next ? "Audio ON" : "Audio MUTE");
  }

  /** Indian puja ghanti — same synthesis as Pro (strikes=1 tape, strikes=2 wall-chase). */
  function playIndiaTempleBell(strikes, force) {
    if (!force && !state.soundEnabled) return;
    try {
      const ctx = initAudioContext();
      if (!ctx) return;
      if (ctx.state === "suspended") {
        if (force) {
          ctx.resume().then(() => playIndiaTempleBell(strikes, true)).catch(() => {});
        } else {
          state.pendingAlertBell = true;
          state.pendingAlertBellTime = Date.now();
          if (strikes >= 2) {
            state.pendingTwinTempleBell = true;
            state.pendingTwinTempleBellTime = Date.now();
          }
          ctx.resume().catch(() => {});
        }
        return;
      }
      const f0 = 784.0;
      const partials = [
        { ratio: 1.00, gain: 0.48, decay: 2.8, type: "sine" },
        { ratio: 2.01, gain: 0.28, decay: 2.2, type: "sine" },
        { ratio: 2.76, gain: 0.18, decay: 1.7, type: "sine" },
        { ratio: 3.42, gain: 0.12, decay: 1.3, type: "triangle" },
        { ratio: 4.15, gain: 0.08, decay: 1.0, type: "sine" },
        { ratio: 5.40, gain: 0.05, decay: 0.7, type: "sine" },
        { ratio: 6.80, gain: 0.03, decay: 0.45, type: "sine" },
      ];
      const nStrikes = Math.max(1, Math.min(2, Number(strikes) || 1));
      const strikeAt = nStrikes >= 2 ? [0.0, 0.28] : [0.0];
      strikeAt.forEach((at) => {
        const t0 = ctx.currentTime + at;
        try {
          const dur = 0.035;
          const buf = ctx.createBuffer(1, Math.max(1, Math.floor(ctx.sampleRate * dur)), ctx.sampleRate);
          const data = buf.getChannelData(0);
          for (let i = 0; i < data.length; i += 1) data[i] = (Math.random() * 2 - 1) * (1 - i / data.length);
          const noise = ctx.createBufferSource();
          noise.buffer = buf;
          const bp = ctx.createBiquadFilter();
          bp.type = "bandpass";
          bp.frequency.setValueAtTime(2400, t0);
          bp.Q.setValueAtTime(4.5, t0);
          const ng = ctx.createGain();
          ng.gain.setValueAtTime(0.0001, t0);
          ng.gain.linearRampToValueAtTime(0.35, t0 + 0.002);
          ng.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.04);
          noise.connect(bp); bp.connect(ng); ng.connect(ctx.destination);
          noise.start(t0); noise.stop(t0 + dur + 0.02);
        } catch (e) { /* noise optional */ }
        partials.forEach((p) => {
          const osc = ctx.createOscillator();
          const g = ctx.createGain();
          osc.type = p.type || "sine";
          osc.frequency.setValueAtTime(f0 * p.ratio, t0);
          osc.frequency.exponentialRampToValueAtTime(f0 * p.ratio * 0.997, t0 + 0.04);
          g.gain.setValueAtTime(0.0001, t0);
          g.gain.linearRampToValueAtTime(p.gain, t0 + 0.004);
          g.gain.exponentialRampToValueAtTime(0.0001, t0 + p.decay);
          osc.connect(g); g.connect(ctx.destination);
          osc.start(t0); osc.stop(t0 + p.decay + 0.05);
        });
      });
    } catch (e) { /* ignore synth errors */ }
  }

  function playTraderBellRing() { playIndiaTempleBell(1, false); }
  function playTwinTempleBell(force) { playIndiaTempleBell(2, !!force); }

  function playSentinelBullishSound(force) {
    if (!force && !state.soundEnabled) return;
    try {
      const ctx = initAudioContext();
      if (!ctx) return;
      if (ctx.state === "suspended") {
        if (force) ctx.resume().then(() => playSentinelBullishSound(true)).catch(() => {});
        return;
      }
      const now = ctx.currentTime;
      const masterGain = ctx.createGain();
      masterGain.gain.setValueAtTime(0.85, now);
      masterGain.connect(ctx.destination);
      const notes = [
        { timeOffset: 0.00, freq: 698.46, gain: 0.22, decay: 0.18, type: "sine" },
        { timeOffset: 0.00, freq: 1396.91, gain: 0.08, decay: 0.12, type: "sine" },
        { timeOffset: 0.07, freq: 880.00, gain: 0.25, decay: 0.20, type: "sine" },
        { timeOffset: 0.14, freq: 1046.50, gain: 0.28, decay: 0.25, type: "sine" },
        { timeOffset: 0.21, freq: 1396.91, gain: 0.35, decay: 0.65, type: "triangle" },
        { timeOffset: 0.21, freq: 2093.00, gain: 0.15, decay: 0.50, type: "sine" },
        { timeOffset: 0.23, freq: 2793.83, gain: 0.08, decay: 0.40, type: "sine" },
      ];
      notes.forEach((n) => {
        const osc = ctx.createOscillator();
        const g = ctx.createGain();
        osc.type = n.type || "sine";
        const t = now + n.timeOffset;
        osc.frequency.setValueAtTime(n.freq, t);
        g.gain.setValueAtTime(0.0001, t);
        g.gain.linearRampToValueAtTime(n.gain, t + 0.004);
        g.gain.exponentialRampToValueAtTime(0.0001, t + n.decay);
        osc.connect(g); g.connect(masterGain);
        osc.start(t); osc.stop(t + n.decay + 0.05);
      });
    } catch (e) { /* ignore */ }
  }

  function playSentinelBearishSound(force) {
    if (!force && !state.soundEnabled) return;
    try {
      const ctx = initAudioContext();
      if (!ctx) return;
      if (ctx.state === "suspended") {
        if (force) ctx.resume().then(() => playSentinelBearishSound(true)).catch(() => {});
        return;
      }
      const now = ctx.currentTime;
      const masterGain = ctx.createGain();
      masterGain.gain.setValueAtTime(0.90, now);
      masterGain.connect(ctx.destination);
      const osc1 = ctx.createOscillator(); const g1 = ctx.createGain();
      osc1.type = "sawtooth";
      osc1.frequency.setValueAtTime(659.25, now);
      osc1.frequency.exponentialRampToValueAtTime(587.33, now + 0.12);
      g1.gain.setValueAtTime(0.0001, now);
      g1.gain.linearRampToValueAtTime(0.20, now + 0.003);
      g1.gain.exponentialRampToValueAtTime(0.0001, now + 0.14);
      osc1.connect(g1); g1.connect(masterGain); osc1.start(now); osc1.stop(now + 0.15);
      const osc1b = ctx.createOscillator(); const g1b = ctx.createGain();
      osc1b.type = "sine"; osc1b.frequency.setValueAtTime(329.63, now);
      g1b.gain.setValueAtTime(0.0001, now);
      g1b.gain.linearRampToValueAtTime(0.18, now + 0.003);
      g1b.gain.exponentialRampToValueAtTime(0.0001, now + 0.16);
      osc1b.connect(g1b); g1b.connect(masterGain); osc1b.start(now); osc1b.stop(now + 0.17);
      const t2 = now + 0.11;
      const osc2 = ctx.createOscillator(); const g2 = ctx.createGain();
      osc2.type = "triangle";
      osc2.frequency.setValueAtTime(523.25, t2);
      osc2.frequency.exponentialRampToValueAtTime(440.00, t2 + 0.13);
      g2.gain.setValueAtTime(0.0001, t2);
      g2.gain.linearRampToValueAtTime(0.24, t2 + 0.003);
      g2.gain.exponentialRampToValueAtTime(0.0001, t2 + 0.18);
      osc2.connect(g2); g2.connect(masterGain); osc2.start(t2); osc2.stop(t2 + 0.20);
      const t3 = now + 0.20;
      const osc3 = ctx.createOscillator(); const g3 = ctx.createGain();
      osc3.type = "triangle";
      osc3.frequency.setValueAtTime(130.81, t3);
      osc3.frequency.exponentialRampToValueAtTime(110.00, t3 + 0.40);
      g3.gain.setValueAtTime(0.0001, t3);
      g3.gain.linearRampToValueAtTime(0.38, t3 + 0.005);
      g3.gain.exponentialRampToValueAtTime(0.0001, t3 + 0.60);
      osc3.connect(g3); g3.connect(masterGain); osc3.start(t3); osc3.stop(t3 + 0.65);
      const osc3Sub = ctx.createOscillator(); const g3Sub = ctx.createGain();
      osc3Sub.type = "sine"; osc3Sub.frequency.setValueAtTime(65.41, t3);
      g3Sub.gain.setValueAtTime(0.0001, t3);
      g3Sub.gain.linearRampToValueAtTime(0.32, t3 + 0.006);
      g3Sub.gain.exponentialRampToValueAtTime(0.0001, t3 + 0.50);
      osc3Sub.connect(g3Sub); g3Sub.connect(masterGain); osc3Sub.start(t3); osc3Sub.stop(t3 + 0.55);
    } catch (e) { /* ignore */ }
  }


  function flashCard(nodeOrId, kind) {
    const node = typeof nodeOrId === "string" ? document.getElementById(nodeOrId) : nodeOrId;
    if (!node) return;
    const id = node.id || "";
    const until = Date.now() + ALERT_FLASH_MS;
    if (id) state.flashUntil[id] = until;
    node.classList.add("lite-alert-flash");
    if (kind) node.setAttribute("data-flash-kind", kind);
    if (node._liteFlashTimer && typeof clearTimeout === "function") clearTimeout(node._liteFlashTimer);
    if (typeof setTimeout === "function") {
      node._liteFlashTimer = setTimeout(() => {
        const still = id && (state.flashUntil[id] || 0) > Date.now();
        if (still) return;
        node.classList.remove("lite-alert-flash");
        node.removeAttribute("data-flash-kind");
        if (id) delete state.flashUntil[id];
      }, ALERT_FLASH_MS + 40);
    }
  }

  function restoreFlashIfActive(node) {
    if (!node || !node.id) return;
    if ((state.flashUntil[node.id] || 0) > Date.now()) {
      node.classList.add("lite-alert-flash");
    }
  }

  function flashWatchAlertCard(sym) {
    flashCard(`${String(sym).toUpperCase()}-alert-tape`, "watch");
    flashCard("home-alert-log-card", "watch");
  }

  function flashWallChaseCard(sym) {
    flashCard("home-alert-log-card", "wall-chase");
    if (sym) flashCard(`${String(sym).toUpperCase()}-alert-tape`, "wall-chase");
  }

  function flashSentinelCard(sym) {
    flashCard(`${String(sym).toUpperCase()}-sentinel-card`, "sentinel");
    flashCard("home-alert-log-card", "sentinel");
  }

  /**
   * Ring temple bell only when stance newly enters CALL/PUT WATCH (Pro tape rule).
   * Returns true if a ring was requested (cooldown permitting).
   */
  function maybeWatchAlertSound(sym, alert) {
    if (!alert) return false;
    const key = String(sym || "").toUpperCase();
    const stance = String(alert.stance || "STAY OUT");
    const lastStance = state.lastAlertStanceSound[key];
    const stanceChanged = lastStance != null && lastStance !== stance;
    const enteringWatch = stanceChanged
      && (stance === "CALL WATCH" || stance === "PUT WATCH")
      && lastStance !== "CALL WATCH"
      && lastStance !== "PUT WATCH";
    state.lastAlertStanceSound[key] = stance;
    if (!enteringWatch) return false;
    const now = Date.now();
    if (now - (state.lastAlertSoundTime || 0) <= ALERT_BELL_COOLDOWN_MS) return false;
    if (!state.audioCtx || state.audioCtx.state === "suspended") {
      state.pendingAlertBell = true;
      state.pendingAlertBellTime = now;
    }
    playTraderBellRing();
    state.lastAlertSoundTime = now;
    flashWatchAlertCard(key);
    return true;
  }

  function wallChaseNotifyFingerprint(w) {
    return [String(w.side || ""), String(w.stance || "")].join("|");
  }

  function processWallChaseSounds(watches) {
    const list = Array.isArray(watches) ? watches : [];
    let firedBell = false;
    const now = Date.now();
    for (const w of list) {
      const sym = String((w && w.symbol) || "").toUpperCase();
      if (!sym) continue;
      if (!w.notify) {
        if (!state.wallChaseNotifyOffSince[sym]) state.wallChaseNotifyOffSince[sym] = now;
        if (now - state.wallChaseNotifyOffSince[sym] >= WALL_CHASE_OFF_CLEAR_MS) {
          delete state.wallChaseNotifySeen[sym];
        }
        continue;
      }
      delete state.wallChaseNotifyOffSince[sym];
      const fp = wallChaseNotifyFingerprint(w);
      if (state.wallChaseNotifySeen[sym] === fp) continue;
      state.wallChaseNotifySeen[sym] = fp;
      const lastBell = state.wallChaseNotifyBellAt[sym] || 0;
      const allowBell = (now - lastBell) >= WALL_CHASE_BELL_COOLDOWN_MS
        && (now - (state.lastAlertSoundTime || 0)) >= ALERT_BELL_COOLDOWN_MS;
      if (!allowBell || firedBell) continue;
      firedBell = true;
      if (!state.audioCtx || state.audioCtx.state === "suspended") {
        state.pendingTwinTempleBell = true;
        state.pendingTwinTempleBellTime = now;
      }
      playTwinTempleBell();
      state.wallChaseNotifyBellAt[sym] = now;
      state.lastAlertSoundTime = now;
      flashWallChaseCard(sym);
    }
    return firedBell;
  }

  function sentinelSignalAgeMs(s) {
    const now = Date.now();
    if (typeof s.ts === "number" && Number.isFinite(s.ts)) {
      const ms = s.ts > 1e12 ? s.ts : s.ts * 1000;
      return now - ms;
    }
    const raw = s.bar_start_ts || s.time;
    if (!raw) return null;
    if (typeof raw === "number" && Number.isFinite(raw)) {
      const ms = raw > 1e12 ? raw : raw * 1000;
      return now - ms;
    }
    const parsed = Date.parse(String(raw));
    if (!Number.isNaN(parsed)) return now - parsed;
    return null;
  }

  function isLiveAttentionSignal(s) {
    const age = sentinelSignalAgeMs(s);
    if (age == null) return false;
    return age >= 0 && age <= SENTINEL_SOUND_MAX_AGE_MS;
  }

  function processSentinelSounds(sym, alerts, signals) {
    const key = String(sym || "").toUpperCase();
    const rows = [];
    (alerts || []).concat(signals || []).forEach((a) => {
      if (!a) return;
      rows.push(a);
    });
    if (!state.seenSentinelSignals[key]) state.seenSentinelSignals[key] = {};
    const seen = state.seenSentinelSignals[key];
    const newSignals = [];
    rows.forEach((s) => {
      const id = s.event_id || `${s.type || ""}_${s.time || s.bar_start_ts || ""}`;
      if (!id || seen[id]) return;
      seen[id] = true;
      newSignals.push(s);
    });
    // First paint seeds the seen set silently (session catch-up).
    if (!state.sentinelInitialized[key]) {
      state.sentinelInitialized[key] = true;
      return false;
    }
    if (!newSignals.length) return false;
    const priorSeenCount = Object.keys(seen).length - newSignals.length;
    if (priorSeenCount <= 0 && newSignals.length > 1) return false;
    const only = newSignals[0];
    if (!isLiveAttentionSignal(only)) return false;
    const cat = String(only.category || "").toUpperCase();
    const bias = String(only.bias || "").toUpperCase();
    const isBull = cat.includes("BULL") || bias === "LONG";
    const isBear = !isBull && (cat.includes("BEAR") || bias === "SHORT");
    if (!isBull && !isBear) return false;
    const onlyId = only.event_id || `${only.type}_${only.time || only.bar_start_ts}`;
    if (onlyId && onlyId === state.lastSentinelSoundEventId) return false;
    const now = Date.now();
    if ((now - (state.lastSentinelSoundTime || 0)) < 2000) return false;
    state.lastSentinelSoundTime = now;
    state.lastSentinelSoundEventId = onlyId;
    if (isBull) playSentinelBullishSound();
    else playSentinelBearishSound();
    flashSentinelCard(key);
    return true;
  }


  function paintAlertTape(sym, dash) {
    const alert = dash && dash.market_alert;
    const body = el(sym, "alert-body");
    const badge = el(sym, "alert-badge");
    const timeEl = el(sym, "alert-time");
    const tape = el(sym, "alert-tape");
    if (!body) return;
    if (!alert) {
      body.innerHTML = `<div class="alert-tape-line"><p class="tape-regime-line">Book unclear · STAY OUT · LOW</p><p class="tape-playbook-line">Waiting for a live price against the walls.</p></div>`;
      if (badge) badge.textContent = "STARTING";
      return;
    }
    if (badge) badge.textContent = plainChrome(alert.badge || alert.zone || alert.stance) || "—";
    if (timeEl) timeEl.textContent = alert.timestamp || "--:--:-- IST";
    maybeWatchAlertSound(sym, alert);
    if (tape) {
      const theme = String(alert.theme || "").toLowerCase();
      tape.className = "alert-tape " + (
        theme.includes("go") || theme.includes("call") ? "alert-tape-go"
        : theme.includes("stop") || theme.includes("put") ? "alert-tape-stop"
        : theme.includes("spark") ? "alert-tape-spark"
        : "alert-tape-warn"
      );
      restoreFlashIfActive(tape);
    }
    const message = String(alert.message || alert.outcome || alert.body || "").trim();
    const parts = message.split("\n").map((p) => p.trim()).filter(Boolean);
    const regime = plainChrome(parts[0] || `${alert.regime_type || "Book unclear"} · ${alert.stance || "STAY OUT"}`);
    const play = plainChrome(parts.slice(1).join(" ") || alert.playbook || alert.drivers || "");
    body.innerHTML = `<div class="alert-tape-line"><p class="tape-regime-line">${esc(regime)}</p><p class="tape-playbook-line">${esc(play)}</p></div>`;
  }

  function paintSentinel(sym, alerts, signals) {
    const box = el(sym, "sentinel");
    if (!box) return;
    const rows = [];
    const seen = new Set();
    (alerts || []).concat(signals || []).forEach((a) => {
      const id = a.event_id || `${a.type || ""}|${a.time || a.ts || ""}`;
      if (seen.has(id)) return;
      seen.add(id);
      rows.push({
        t: a.time || "",
        order: Number(a.ts) || 0,
        text: plainChrome(a.insight_text || a.message || a.label || a.signal || a.type || "signal") || "signal",
        status: String(a.status || "ACTIVE").toUpperCase(),
        type: a.type || a.category || "SIGNAL",
        bias: a.bias || a.category || "",
        score: a.score,
      });
    });
    rows.sort((x, y) => y.order - x.order);
    if (!rows.length) {
      box.innerHTML = `<div class="structural-map-empty">No sentinel signals yet.</div>`;
      return;
    }
    box.innerHTML = rows.slice(0, 10).map((r) => {
      const st = r.status === "TARGET_HIT" ? "signal-target-hit"
        : r.status === "INVALIDATED" ? "signal-invalidated" : "signal-active";
      return `<div class="signal-card ${st}">
        <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap">
          <b>${esc(r.type)}</b>
          <span class="session-desk-sub">${esc(r.t)}${r.status && r.status !== "ACTIVE" ? " · " + esc(r.status) : ""}</span>
        </div>
        <div style="font-size:0.8rem;color:var(--ink)">${esc(plainChrome(r.text) || r.text)}</div>
        <div class="session-desk-sub">${esc(r.bias)}${r.score != null ? " · score " + esc(r.score) : ""}</div>
      </div>`;
    }).join("");
  }

  function paintCommentary(sym, data) {
    const phase = el(sym, "comm-phase");
    const top3 = el(sym, "comm-top3");
    const scroll = el(sym, "comm-scroll");
    if (!top3 || !scroll) return;
    if (!data) {
      top3.innerHTML = `<div class="lite-empty">Commentary unavailable.</div>`;
      scroll.innerHTML = "";
      return;
    }
    if (phase) {
      const tag = plainChrome(data.date_badge_text || data.session_date) || "";
      phase.textContent = `${plainChrome(data.phase) || "Session"}${tag ? " · " + tag : ""}`;
    }
    const cards = (data.cards || data.entries || []).filter((c) => !c.is_placeholder);
    if (!cards.length) {
      top3.innerHTML = `<div class="lite-empty">No commentary entries for this session.</div>`;
      scroll.innerHTML = "";
      return;
    }
    const lineHtml = (c) => {
      const t = c.time_str || c.time || "";
      const topic = c.topic ? ` · ${plainChrome(c.topic) || c.topic}` : "";
      const head = plainChrome(c.headline) || "—";
      const body = c.body ? ` — ${plainChrome(c.body) || c.body}` : "";
      return `<div class="lite-comm-line"><span class="lite-comm-time">${esc(t)}</span><span class="lite-comm-text"><b>${esc(head)}</b>${esc(topic)}${esc(body)}</span></div>`;
    };
    top3.innerHTML = cards.slice(0, 3).map(lineHtml).join("");
    scroll.innerHTML = cards.length > 3 ? cards.slice(3).map(lineHtml).join("") : "";
  }

  function paintRecommendations(sym, data) {
    const body = el(sym, "recs-body");
    const meta = el(sym, "recs-meta");
    if (!body) return;
    const recs = data.cockpit_recommendations || (data.pinned_setups || []).map((p) => ({ ...p, is_pinned: true }));
    const total = data.total_cockpit_cards != null ? data.total_cockpit_cards : recs.length;
    const pinned = data.pinned_count != null ? data.pinned_count : recs.filter((r) => r.is_pinned).length;
    const fresh = data.fresh_count != null ? data.fresh_count : recs.filter((r) => r.is_fresh).length;
    if (meta) {
      meta.textContent = total > 0
        ? `${total} · ${pinned} pinned · ${fresh} fresh`
        : "0";
    }
    if (!recs.length) {
      body.innerHTML = `<div class="lite-empty">No pinned or fresh setups. Pin Grade A+ cards from Pro Trade Recommendations, or wait for a fresh flash (&lt; 10m).</div>`;
      return;
    }
    body.innerHTML = recs.slice(0, 12).map((c) => {
      const side = String(c.side || "").toUpperCase();
      const sideCls = side === "CE" ? "call" : side === "PE" ? "put" : "";
      const ltp = Number(c.current_ltp || c.entry_ltp || c.initial_ltp || 0);
      const t1 = Number(c.target_1 || 0);
      const sl = Number(c.stop_loss || 0);
      const score = c.quality_score || c.current_score || c.initial_score || "—";
      const badge = c.is_fresh ? "NEW" : (c.is_pinned ? "PINNED" : (c.latch_state || "ACTIVE"));
      const inval = Number(c.spot_invalidation || 0);
      return `<div class="cockpit-rec-card">
        <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;align-items:center">
          <div>
            <span class="lite-sym-chip ${sideCls}">${esc(side)} ${esc(c.strike)}</span>
            <span class="badge-active">${esc(badge)}</span>
            <span class="session-desk-sub">score ${esc(score)}</span>
          </div>
          <span class="session-desk-sub">LTP ₹${ltp.toFixed(1)} · T1 ₹${t1.toFixed(1)} · SL ₹${sl.toFixed(1)}${inval > 0 ? ` · inval ${Math.round(inval)}` : ""}</span>
        </div>
        <div style="font-size:0.8rem;color:var(--ink-mute);margin-top:6px;line-height:1.4">${esc(plainChrome(c.rationale || c.play_badge || c.active_label) || "")}</div>
      </div>`;
    }).join("");
  }

  async function freezeLiteExpiry(sym) {
    try {
      const res = await fetch(`/api/expiry/freeze?symbol=${encodeURIComponent(sym)}`, { method: "POST" });
      const body = await res.json().catch(() => ({}));
      if (!res.ok || body.ok === false) throw new Error(body.error || body.detail || res.statusText || "freeze failed");
      toast(`Anchors frozen for ${sym}`);
      await loadIndex(sym);
    } catch (err) {
      toast(`Freeze failed: ${err.message || err}`);
    }
  }

  function paintExpiry(sym, data, status) {
    const section = el(sym, "expiry-section");
    const quiet = el(sym, "expiry-quiet");
    const quietLine = el(sym, "expiry-quiet-line");
    const gb = (data && data.gamma_blast) || {};
    const isExpiry = !!(gb.is_expiry || (status && Number(status.dte) === 0));
    if (section) section.hidden = !isExpiry;
    if (quiet) {
      quiet.hidden = isExpiry;
      if (!isExpiry && quietLine) {
        const nxt = (gb.next_expiry && gb.next_expiry.label) || (status && status.expiry_target) || "next expiry";
        quietLine.textContent = `Not an expiry session for ${sym}. Next: ${nxt}. Expiry desk cards stay hidden until 0DTE.`;
      }
    }
    if (!isExpiry || !section) return;

    const morning = !!gb.watching;
    const fmtNum = (v) => (v == null || v === "" || !Number.isFinite(Number(v)) ? "—" : Number(v).toLocaleString("en-IN", { maximumFractionDigits: 1 }));
    const lotTxt = gb.lot ? ` · lot ${gb.lot}` : "";
    const closedTxt = gb.session_closed ? " · session closed" : "";
    if (el(sym, "expiry-meta")) {
      el(sym, "expiry-meta").innerHTML = `<span><b>${esc(sym)}</b> · expiry session${lotTxt}${closedTxt} · ${morning ? "before 13:45 freeze" : "afternoon desk"}</span>`;
    }

    const news = el(sym, "expiry-news");
    if (news) {
      const ov = (data && data.structures && data.structures.news_override) || null;
      if (ov && ov.banner) {
        news.style.display = "block";
        news.textContent = ov.banner;
      } else {
        news.style.display = "none";
        news.textContent = "";
      }
    }

    if (el(sym, "expiry-ladder-title")) {
      el(sym, "expiry-ladder-title").textContent = morning ? "Watching" : "Three anchors, three prices";
    }
    if (el(sym, "expiry-ladder-sub")) {
      el(sym, "expiry-ladder-sub").textContent = morning
        ? "Before 13:45 nothing is frozen. Freeze now locks the current nearest strike and the magnet."
        : `ATM, the parity strike, and the magnet are separate rows.${gb.pin_flag ? ` Max pain vs value area: ${gb.pin_flag}.` : ""}`;
    }
    const pin = el(sym, "expiry-pin");
    if (pin) {
      pin.textContent = gb.pin_flag || (morning ? "Unfrozen" : "");
      pin.style.display = pin.textContent ? "inline-block" : "none";
    }
    const ladder = el(sym, "expiry-ladder");
    if (ladder) {
      const lrows = gb.ladder_rows || [];
      if (lrows.length) {
        ladder.innerHTML = lrows.map((r) => `
          <div class="exp-ladder-row${r.mark ? " is-mark" : ""}">
            <b>${fmtNum(r.price)}</b>
            <span>${esc(r.label)}</span>
          </div>`).join("");
      } else {
        const a = gb.anchors || {};
        const bits = [["ATM", a.atm], ["Parity", a.parity], ["Magnet", a.magnet]].filter((x) => x[1] != null);
        ladder.innerHTML = bits.length
          ? bits.map(([lab, px]) => `<div class="exp-ladder-row"><b>${fmtNum(px)}</b><span>${lab}</span></div>`).join("")
          : `<div class="session-desk-sub">Waiting for live anchor strikes.</div>`;
      }
    }
    const freezeBtn = el(sym, "expiry-freeze");
    if (freezeBtn) {
      if (gb.session_closed) {
        freezeBtn.textContent = "Freeze now · session closed";
        freezeBtn.disabled = true;
        freezeBtn.className = "btn btn-secondary";
      } else if (gb.frozen) {
        const hhmm = (gb.anchors && gb.anchors.hhmm) || "13:45";
        freezeBtn.textContent = `Freeze now · already ${hhmm}`;
        freezeBtn.disabled = true;
        freezeBtn.className = "btn btn-secondary";
      } else {
        freezeBtn.textContent = "Freeze now";
        freezeBtn.disabled = false;
        freezeBtn.className = "btn btn-primary";
      }
    }

    const blastCard = el(sym, "gamma-blast-card");
    if (blastCard) blastCard.style.display = morning ? "none" : "flex";
    if (el(sym, "blast-badge")) el(sym, "blast-badge").textContent = plainChrome(gb.badge) || (gb.active ? "GAMMA BLAST: ACTIVE" : "GAMMA BLAST: INACTIVE");
    if (el(sym, "blast-desc")) el(sym, "blast-desc").textContent = plainChrome(gb.description) || "No gamma-blast trigger. Concentration is a map, not a pin.";
    if (el(sym, "blast-score")) {
      const loc = gb.location_score != null ? gb.location_score : gb.score;
      el(sym, "blast-score").textContent = loc != null ? `${Number(loc).toFixed(0)}/100` : "—";
    }
    if (el(sym, "blast-desk")) {
      const bits = [];
      if (gb.cover_frac != null) bits.push(`Cover ${(Number(gb.cover_frac) * 100).toFixed(0)}%`);
      if (gb.abs_gex_bucket) bits.push(`|GEX| ${gb.abs_gex_bucket}`);
      if (gb.parity_rate != null) bits.push(`Parity ${Number(gb.parity_rate).toFixed(2)}`);
      el(sym, "blast-desk").textContent = bits.join(" · ");
    }
    const clocks = el(sym, "blast-clocks");
    if (clocks) {
      if (gb.expiry_desk_error || gb.blast_error) {
        clocks.textContent = `Expiry desk error: ${gb.expiry_desk_error || gb.blast_error}. Not a fresh read.`;
      } else if (morning) {
        clocks.textContent = "Watching. Anchors freeze at 13:45, or when you press Freeze now.";
      } else if (gb.cross_state === "no_cross") {
        const loc = gb.location_score != null ? gb.location_score : gb.score;
        clocks.textContent = `No cross yet. Location score ${loc != null ? loc : "—"} is a separate map.`;
      } else if (gb.cross_state === "unconfirmed") {
        clocks.textContent = "Crossed, not yet confirmed (10 pts for 45 s). No crossover grade until it is.";
      } else {
        const bits = [];
        if (gb.cross_score != null) {
          const g = String(gb.cross_grade || "").toUpperCase();
          const word = g.includes("TRUE") ? "TRUE" : g.includes("WEAK") ? "WEAK" : g.includes("FAKE") ? "FAKE" : "graded";
          bits.push(`Crossover grade ${gb.cross_score}/100 · ${word}`);
        }
        const loc = gb.location_score != null ? gb.location_score : gb.score;
        if (loc != null) bits.push(`Location ${loc}`);
        if (gb.ignition_clock) bits.push(`Ignition ${gb.ignition_clock}`);
        if (gb.pin_flag) bits.push(gb.pin_flag);
        if (gb.session_closed) bits.push("Session closed");
        clocks.textContent = bits.join(" · ");
      }
    }

    const hero = el(sym, "expiry-hero");
    if (hero) {
      if (morning) {
        const crossLbl = gb.cross_state === "confirmed" ? "Confirmed"
          : gb.cross_state === "unconfirmed" ? "Unconfirmed" : "No cross";
        hero.innerHTML = `
          <div class="exp-stat"><small>Before the 13:45 freeze</small><b>Watching</b></div>
          <div class="exp-stat"><small>Call vs put at the parity strike</small><b>${esc(crossLbl)}</b></div>`;
      } else {
        const gradeVal = gb.cross_score != null ? `${gb.cross_score}` : "—";
        let gradeLbl = "No confirmed cross";
        if (gb.cross_grade) {
          const g = String(gb.cross_grade).toUpperCase();
          if (g.includes("TRUE")) gradeLbl = "TRUE, 0–100";
          else if (g.includes("WEAK")) gradeLbl = "WEAK / unconfirmed, 0–100";
          else if (g.includes("FAKE")) gradeLbl = "FAKE, 0–100";
          else gradeLbl = "Grade, 0–100";
        } else if (gb.cross_state === "unconfirmed") {
          gradeLbl = "Unconfirmed (<10pt / 45s)";
        }
        const tone = gb.cross_score >= 60 ? " is-go" : gb.cross_score != null && gb.cross_score < 35 ? " is-stop" : "";
        const clockVal = gb.cross_elapsed_min != null ? `${gb.cross_elapsed_min} min` : (gb.ignition_clock ? esc(gb.ignition_clock) : "—");
        const clockLbl = gb.ignition_clock === "fast" ? "Fast TRUE" : gb.ignition_clock === "slow" ? "Slow TRUE" : "Ignition clock";
        const ageVal = gb.session_closed ? "EOD" : (gb.age_s != null ? `${gb.age_s}s` : "Live");
        hero.innerHTML = `
          <div class="exp-stat${tone}"><small>${gradeLbl}</small><b>${gradeVal}</b></div>
          <div class="exp-stat"><small>${clockLbl}</small><b>${clockVal}</b></div>
          <div class="exp-stat"><small>Age of last read</small><b>${esc(ageVal)}</b></div>`;
      }
    }

    const wCard = el(sym, "expiry-weights-card");
    const weights = el(sym, "expiry-weights");
    const wSub = el(sym, "expiry-weights-sub");
    const w = gb.cross_weights || gb.weights || null;
    if (wCard && weights) {
      if (!morning && w && (w.ignition != null || w.thrust != null || w.path != null)) {
        wCard.style.display = "block";
        if (wSub) {
          wSub.textContent = gb.cross_hhmm
            ? `From the ${gb.cross_hhmm} ${gb.cross_direction || ""}-cross.`
            : "Ignition max 50, thrust max 20, path max 30.";
        }
        const items = [
          { name: "Ignition 50", val: Number(w.ignition || 0), max: 50 },
          { name: "Thrust 20", val: Number(w.thrust || 0), max: 20 },
          { name: "Path 30", val: Number(w.path || 0), max: 30 },
        ];
        weights.innerHTML = items.map((it) => {
          const pct = Math.max(0, Math.min(100, (it.val / it.max) * 100));
          return `<div class="exp-w-row"><span>${it.name}</span><div class="exp-w-track"><div class="exp-w-fill" style="width:${pct.toFixed(1)}%"></div></div><b>${it.val}</b></div>`;
        }).join("");
      } else {
        wCard.style.display = "none";
        weights.innerHTML = ""; // Weights unavailable on this read
      }
    }

    const prem = el(sym, "expiry-prem");
    if (prem) {
      const series = Array.isArray(gb.premium_series) ? gb.premium_series : [];
      const last = series.length ? series[series.length - 1] : null;
      if (last && last.call_ltp != null && last.put_ltp != null) {
        const k = gb.premium_series_strike != null ? `${fmtPx(gb.premium_series_strike, 0)} · ` : "";
        const first = series[0];
        const lead = Number(last.call_ltp) > Number(last.put_ltp) ? "call over put"
          : Number(last.call_ltp) < Number(last.put_ltp) ? "put over call" : "level";
        const crossed = first && Math.sign(first.call_ltp - first.put_ltp) !== Math.sign(last.call_ltp - last.put_ltp)
          && Math.sign(first.call_ltp - first.put_ltp) !== 0;
        prem.textContent = `${k}${last.t} Call ₹${Number(last.call_ltp).toFixed(1)} · Put ₹${Number(last.put_ltp).toFixed(1)} (${lead})`
          + `${crossed ? ` · crossed since ${first.t}` : ""} · ${series.length} prints`;
      } else {
        prem.textContent = "Waiting for paired premiums.";
      }
    }
    if (el(sym, "expiry-anchors")) {
      const a = gb.anchors || {};
      el(sym, "expiry-anchors").textContent = a.hhmm ? `Freeze stamp ${a.hhmm}` : (gb.anchor_line || "");
    }
    if (el(sym, "expiry-final-window")) {
      const syn = gb.synthetic != null ? Number(gb.synthetic).toFixed(1) : "—";
      const gap = gb.spot_synth_gap != null ? Number(gb.spot_synth_gap).toFixed(1) : "—";
      const box = gb.box_pts != null ? `${Number(gb.box_pts).toFixed(0)} pts` : (gb.box_note || "box blank");
      const fut = gb.fut_close_5m != null ? Number(gb.fut_close_5m).toFixed(1) : "—";
      el(sym, "expiry-final-window").textContent =
        `Synthetic ${syn} · spot−synth ${gap} · ATM ${gb.synth_atm ?? "—"} · straddle ${gb.synth_straddle ?? "—"} · ${box} · fut ${fut} ${gb.fut_vs_box || ""} · cease ${gb.blast_close || "15:30"}. Location map, no combined verdict.`;
    }
    if (el(sym, "expiry-study")) {
      const action = typeof gb.study_action === "string" ? gb.study_action.trim() : "";
      const studyState = gb.study_state ? `${gb.study_state}${gb.study_dir ? " " + gb.study_dir : ""}: ` : "";
      el(sym, "expiry-study").textContent = action
        ? `${studyState}${action}`
        : "Study model waiting for the parity strike.";
    }
  }

  const SR_LEVELS_PER_SIDE = 5;

  // Prefer the cockpit-data strike_sr (always carries the book spot, like Pro);
  // fall back to /api/strike-sr only when that read has no spot.
  function pickStrikeSr(fromCockpit, fromEndpoint) {
    if (fromCockpit && Number(fromCockpit.spot) > 0) return fromCockpit;
    return fromEndpoint || fromCockpit || null;
  }

  function srTierClass(tier) {
    const u = String(tier || "PROMOTE").toUpperCase();
    if (u === "GOLD+") return "tier-goldplus";
    if (u === "GOLD") return "tier-gold";
    return "tier-promote";
  }

  function srRejectTime(t) {
    const s = String(t || "");
    const m = s.match(/(\d{2}:\d{2})/);
    return m ? m[1] : s.slice(0, 5);
  }

  function srLevelHtml(lv, sideLabel) {
    const times = (lv.reject_times || []).slice(0, 4).map(srRejectTime).join(" · ");
    const n = lv.reject_count || (lv.reject_times || []).length || 0;
    const dist = lv.distance_to_spot;
    const distTxt = dist === 0 || dist ? `${dist > 0 ? "+" : ""}${Math.round(dist)}pts` : "";
    const pb = Number(lv.max_pullback_steps || 0);
    const pbTxt = pb >= 2 ? ` · pb ${pb.toFixed(1)}` : "";
    const carried = lv.carried ? ` · from ${String(lv.session_date || "").slice(5)}` : "";
    return `<div class="strike-sr-row">
      <span class="sr-strike">${esc(sideLabel)} ${Math.round(Number(lv.strike) || 0).toLocaleString("en-IN")}</span>
      <span class="sr-tier ${srTierClass(lv.tier)}">${esc(lv.tier || "PROMOTE")}</span>
      <span class="sr-meta">${esc(lv.side || sideLabel)}×${n} ${esc(times)}${esc(pbTxt)}${esc(carried)}</span>
      <span class="sr-dist">${esc(distTxt)}</span>
    </div>`;
  }

  function srIdeaHtml(idea) {
    const inr = (n) => `₹${Math.round(Number(n) || 0).toLocaleString("en-IN")}`;
    const px = (n) => `₹${(Number(n) || 0).toFixed(1)}`;
    const lvl = (n) => Math.round(Number(n) || 0).toLocaleString("en-IN");
    const optType = String(idea.opt_type || "").toUpperCase();
    const lot = Number(idea.lot_size) || 0;
    const entry = Number(idea.option_entry) || 0;
    const tgt = Number(idea.option_target) || 0;
    const sl = Number(idea.option_sl) || 0;
    const isPut = optType === "PE";
    const gain = lot && tgt > entry ? ` (+${inr((tgt - entry) * lot)}/lot)` : "";
    const loss = lot && sl < entry ? ` (−${inr((entry - sl) * lot)}/lot)` : "";
    const fadeSide = idea.sr_side === "R" ? "resistance" : "support";
    const paper = idea.paper_trade_id
      ? `<span class="sr-idea-paper">Paper ${esc(idea.paper_trade_id)}</span>`
      : `<span class="session-desk-sub">Read-only on Lite</span>`;
    return `<div class="strike-sr-rec">
      <div class="sr-rec-head">
        <span class="sr-rec-title">Buy ${lvl(idea.opt_strike)} ${esc(optType)}</span>
        <span class="sr-rec-sub">fade ${fadeSide} ${lvl(idea.sr_strike)} · ${esc(idea.tier || "")}${lot ? ` · lot ${lot}` : ""}</span>
        ${paper}
      </div>
      <dl class="sr-rec-grid">
        <div><dt>Entry</dt><dd>${px(entry)}</dd></div>
        <div><dt>Target</dt><dd>${px(tgt)}${gain}<span class="sr-rec-aux">spot ${lvl(idea.spot_target)} (2 strikes)</span></dd></div>
        <div><dt>Stop loss</dt><dd>${px(sl)}${loss}</dd></div>
        <div><dt>Invalidate</dt><dd>${isPut ? "5m close above" : "5m close below"} ${lvl(idea.spot_invalidation)} (spot, 1 strike against)</dd></div>
      </dl>
      <div class="sr-rec-risk">Premium at risk: ${inr(idea.max_loss_inr)}${lot ? ` for ${lot} qty` : ""}</div>
    </div>`;
  }

  function paintStrikeSrCol(symbol, payload) {
    const col = document.querySelector(`.lite-sr-col[data-symbol="${symbol}"]`);
    if (!col) return;
    const body = col.querySelector(".lite-sr-body");
    if (!body) return;
    if (!payload) {
      body.innerHTML = `<div class="lite-empty">Strike S/R unavailable on this read.</div>`;
      return;
    }
    const sr = payload;
    const spot = Number(sr.spot);
    const hasSpot = spot > 0;
    const resAll = Array.isArray(sr.resistances) ? sr.resistances : [];
    const supAll = Array.isArray(sr.supports) ? sr.supports : [];
    // Resistances arrive far→near, supports near→far. Keep the nearest few on each side.
    const res = resAll.slice(-SR_LEVELS_PER_SIDE);
    const sup = supAll.slice(0, SR_LEVELS_PER_SIDE);
    const ladder = sr.ladder || {};
    const ideas = Array.isArray(sr.ideas) ? sr.ideas : [];
    const broken = Array.isArray(sr.broken) ? sr.broken : [];
    const eff = sr.efficiency || {};

    let html = `<div class="lite-sr-spotline">Spot <b>${hasSpot ? fmtPx(spot) : "—"}</b></div>`;

    if (!hasSpot && (resAll.length || supAll.length)) {
      // Without a spot the backend cannot classify R vs S: say so, do not guess.
      html += `<div class="lite-empty">Spot unavailable — levels shown unclassified.</div>`;
      html += resAll.concat(supAll)
        .sort((x, y) => Number(y.strike) - Number(x.strike))
        .slice(0, SR_LEVELS_PER_SIDE * 2)
        .map((lv) => srLevelHtml(lv, "L")).join("");
    } else if (!resAll.length && !supAll.length) {
      html += `<div class="lite-empty">No active S/R rejects.</div>`;
    } else {
      html += res.length
        ? `<div class="strike-sr-label">Resistances (above)</div>` + res.map((lv) => srLevelHtml(lv, "R")).join("")
        : `<div class="structural-map-empty">No active resistance rejects.</div>`;
      html += `<div class="sr-ladder-spot"><span>▶ spot ${hasSpot ? fmtPx(spot, 0) : "—"}</span></div>`;
      html += sup.length
        ? `<div class="strike-sr-label">Supports (below)</div>` + sup.map((lv) => srLevelHtml(lv, "S")).join("")
        : `<div class="structural-map-empty">No active support rejects.</div>`;
      const hidden = (resAll.length - res.length) + (supAll.length - sup.length);
      if (hidden > 0) html += `<div class="session-desk-sub">+${hidden} more farther level${hidden === 1 ? "" : "s"}</div>`;
    }

    // Next unmitigated level / chase line from the ladder (same wording basis as Pro).
    const nxtUp = ladder.next_above;
    const nxtDn = ladder.next_below;
    const chase = ladder.chase;
    if (chase && chase.target) {
      html += `<div class="sr-ladder-chase">After ${esc(chase.because || "a sweep")}: next unmitigated ${esc(String(chase.direction || "").toLowerCase())} → ${fmtPx(chase.target.price, 0)} (${esc(chase.target.label || "")}, ${Math.abs(Number(chase.target.distance_steps) || 0).toFixed(1)} strikes)</div>`;
    } else if (nxtUp || nxtDn) {
      html += `<div class="sr-ladder-chase">Next unmitigated: ${nxtUp ? `above ${fmtPx(nxtUp.price, 0)} (${esc(nxtUp.label || "")})` : "above —"} · ${nxtDn ? `below ${fmtPx(nxtDn.price, 0)} (${esc(nxtDn.label || "")})` : "below —"}</div>`;
    }

    html += `<div class="strike-sr-label">Recommendation (paper)</div>`;
    html += ideas.length
      ? `<div class="strike-sr-ideas">` + ideas.map(srIdeaHtml).join("") + `</div>`
      : `<div class="structural-map-empty">No fade recommendation: spot is not within 1.5 strikes of a stored level.</div>`;

    if (broken.length) {
      html += `<div class="strike-sr-broken">Broken / invalidated: ${broken.map((b) => `${fmtPx(b.strike, 0)} (${esc(b.status)})`).join(" · ")}</div>`;
    }

    const closed = Number(eff.closed) || 0;
    if (closed || eff.open) {
      const wr = eff.win_rate != null ? `${Math.round(Number(eff.win_rate) * 100)}%` : "—";
      html += `<div class="strike-sr-efficiency">Paper today: ${eff.open || 0} open · ${closed} closed · WR ${wr} · net ₹${Number(eff.net_pnl || 0).toLocaleString("en-IN")}</div>`;
    } else {
      html += `<div class="strike-sr-efficiency">Paper today: no Strike S/R trades yet.</div>`;
    }
    body.innerHTML = html;
  }

  // Identity of an alert across polls. Sources whose text or stamp changes every poll
  // (market alert stamped at payload build, wall-chase "by N pts", GO "mark 45.2") set a
  // stable `key`, so a persisting alert updates its row instead of adding a new one.
  function alertFingerprint(row) {
    if (row.key) return String(row.key);
    return [row.sym, row.kind, row.text, row.t].map((x) => String(x || "")).join("|");
  }

  // Idle noise the Home log must not show: STAY OUT stance and session-closed states.
  const HOME_ALERT_NOISE = /\bSTAY OUT\b|\bSESSION CLOSED\b|\bMARKET CLOSED\b/i;

  function isHomeAlertNoise(row) {
    return HOME_ALERT_NOISE.test(`${row.kind || ""} ${row.text || ""} ${row.side || ""}`);
  }

  let alertSeq = 0;

  function istDateStr() {
    return new Date().toLocaleDateString("en-CA", { timeZone: "Asia/Kolkata" });
  }

  // Epoch ms for an alert's time text, or null when it cannot be read.
  // Accepts ISO (with/without zone), "HH:MM[:SS]", and "h:MM[:SS] AM/PM"; clock-only
  // and zone-less values are IST (the NSE session clock the backend reports in).
  function parseAlertTime(t, nowMs) {
    const s = String(t || "").trim();
    if (!s) return null;
    let ms = null;
    // Backend stamps: "DD-MM-YYYY HH:MM:SS IST" (bars, alerts, commentary).
    let m = s.match(/^(\d{2})-(\d{2})-(\d{4})[T ]+(\d{2}:\d{2}(?::\d{2})?)/);
    if (m) {
      const clock = m[4].length === 5 ? m[4] + ":00" : m[4];
      const v = Date.parse(`${m[3]}-${m[2]}-${m[1]}T${clock}+05:30`);
      return Number.isFinite(v) ? v : null;
    }
    m = s.match(/^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?\s*(Z|[+-]\d{2}:?\d{2})?/);
    if (m) {
      const clock = m[2].length === 5 ? m[2] + ":00" : m[2];
      let zone = m[3] || "+05:30";
      if (zone !== "Z" && zone.indexOf(":") < 0) zone = zone.slice(0, 3) + ":" + zone.slice(3);
      ms = Date.parse(`${m[1]}T${clock}${zone}`);
    } else {
      m = s.match(/(\d{1,2}):(\d{2})(?::(\d{2}))?\s*(AM|PM)?/i);
      if (!m) return null;
      let hh = Number(m[1]);
      const mm = Number(m[2]);
      const ss = Number(m[3] || 0);
      const ap = m[4] && m[4].toUpperCase();
      if (ap === "PM" && hh < 12) hh += 12;
      if (ap === "AM" && hh === 12) hh = 0;
      if (hh > 23 || mm > 59 || ss > 59) return null;
      const pad = (n) => String(n).padStart(2, "0");
      ms = Date.parse(`${istDateStr()}T${pad(hh)}:${pad(mm)}:${pad(ss)}+05:30`);
      // A clock time still ahead of now is last session's, not the future.
      if (Number.isFinite(ms) && ms > nowMs + 5 * 60 * 1000) ms -= 24 * 60 * 60 * 1000;
    }
    return Number.isFinite(ms) ? ms : null;
  }

  function sortHomeAlerts(rows) {
    rows.sort((a, b) => (b.ts - a.ts) || (b.seq - a.seq));
    return rows;
  }

  function clearHomeAlertLog(floorMs) {
    state.homeAlertHistory = [];
    state.alertFloorMs = floorMs;
  }

  // Clears the Home log at 09:14 IST, one minute before each live session opens.
  // The boundary comes from the backend schedule (weekends, holidays, Muhurat aware).
  // If the page slept through the window, the clear still runs when the next boundary
  // is reported, so the previous session never survives into the new one.
  function applySessionBoundary(schedule, nowMs) {
    // First read: rows older than the current session's cutoff belong to an earlier
    // session (yesterday's signals, unacked pins) and never enter this log.
    if (state.alertFloorMs == null && schedule && schedule.session_open_iso) {
      const sessMs = Date.parse(schedule.session_open_iso);
      if (Number.isFinite(sessMs)) {
        state.alertFloorMs = sessMs - ALERT_CLEAR_LEAD_MS;
        state.homeAlertHistory = state.homeAlertHistory.filter((r) => r.ts >= state.alertFloorMs);
      }
    }
    const openMs = schedule && schedule.next_open_iso ? Date.parse(schedule.next_open_iso) : NaN;
    if (!Number.isFinite(openMs)) return;
    const cutoffMs = openMs - ALERT_CLEAR_LEAD_MS;
    if (state.alertBoundaryMs === openMs) {
      if (!state.alertBoundaryFired && nowMs >= cutoffMs && nowMs < openMs) {
        clearHomeAlertLog(cutoffMs);
        state.alertBoundaryFired = true;
      }
      return;
    }
    // A new boundary was reported. If the old one passed unfired, clear now.
    if (state.alertBoundaryMs != null && !state.alertBoundaryFired && nowMs >= state.alertBoundaryMs - ALERT_CLEAR_LEAD_MS) {
      clearHomeAlertLog(state.alertBoundaryMs - ALERT_CLEAR_LEAD_MS);
    }
    state.alertBoundaryMs = openMs;
    state.alertBoundaryFired = false;
    if (nowMs >= cutoffMs && nowMs < openMs) {
      clearHomeAlertLog(cutoffMs);
      state.alertBoundaryFired = true;
    }
  }

  function mergeHomeAlertRows(incoming) {
    const byKey = new Map(state.homeAlertHistory.map((r) => [alertFingerprint(r), r]));
    const nowMs = Date.now();
    (incoming || []).forEach((row) => {
      if (!row || !row.text) return;
      if (isHomeAlertNoise(row)) return;
      const fp = alertFingerprint(row);
      const existing = byKey.get(fp);
      if (existing) {
        // Same alert still live: refresh its wording, keep when it was first seen.
        existing.text = row.text;
        existing.kind = row.kind;
        existing.side = row.side;
        return;
      }
      const parsed = parseAlertTime(row.t, nowMs);
      // No readable stamp: the row is in the current snapshot, so it is "seen now".
      const ts = parsed == null ? nowMs : parsed;
      if (state.alertFloorMs != null && ts < state.alertFloorMs) return;
      row.ts = ts;
      if (!row.t) row.t = new Date(nowMs).toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour12: false }) + " IST";
      row.seq = ++alertSeq;
      byKey.set(fp, row);
      state.homeAlertHistory.push(row);
    });
    sortHomeAlerts(state.homeAlertHistory);
    if (state.homeAlertHistory.length > HOME_ALERT_MAX) {
      state.homeAlertHistory.length = HOME_ALERT_MAX;
    }
  }

  function collectHomeAlertSnapshot(wallChase, cockpitBySym, extras) {
    const rows = [];
    const push = (row) => {
      if (!row || !row.text) return;
      rows.push({
        key: row.key || "",
        sym: row.sym || "—",
        kind: plainChrome(row.kind) || "ALERT",
        text: plainChrome(row.text) || String(row.text).trim(),
        t: row.t || "",
        side: String(row.side || "").toUpperCase(),
        rank: row.rank || 0,
      });
    };

    const watches = (wallChase && wallChase.watches) || [];
    watches.forEach((w) => {
      if (!w) return;
      const stance = String(w.stance || "");
      const quiet = !w.notify && !w.active && !/WATCH/i.test(stance);
      if (quiet) return; // skip idle STAY OUT snapshots — they crowded the log
      if (String(w.badge || "").toUpperCase().includes("SESSION CLOSED")) return;
      const bits = [
        w.outcome,
        w.drivers,
        w.trigger,
        w.zone ? `zone ${w.zone}` : "",
        w.n_events ? `×${w.n_events} wall events` : "",
        w.signal_type ? `tape ${w.signal_type}${w.signal_score ? " " + w.signal_score : ""}` : "",
      ].filter(Boolean);
      push({
        key: `WC|${w.symbol}|${w.notify ? "N" : "W"}|${stance}|${w.side || w.episode_side || ""}|${w.zone || ""}`,
        sym: w.symbol,
        kind: w.notify ? "NOTIFY" : (w.badge || stance || "WALL CHASE"),
        text: bits.join(" · ") || stance || "Wall-chase watch",
        // Rows carry no per-watch stamp; the snapshot's top-level as_of is when it was read.
        t: (wallChase && wallChase.as_of) || "",
        side: String(w.side || w.episode_side || stance).toUpperCase(),
        rank: w.notify ? 3 : 2,
      });
    });

    SYMBOLS.forEach((sym) => {
      const dash = cockpitBySym[sym];
      if (!dash) return;
      const ma = dash.market_alert;
      if (ma) {
        const msg = String(ma.message || ma.outcome || ma.body || "").trim();
        const line = (msg.split("\n").map((p) => p.trim()).filter(Boolean)[0])
          || ma.playbook || ma.drivers || ma.stance || "";
        if (line) {
          push({
            // timestamp is the payload build time, not the alert start: key on the state.
            key: `MA|${sym}|${ma.stance || ""}|${ma.badge || ""}|${ma.zone || ""}`,
            sym,
            kind: ma.badge || ma.stance || "MARKET",
            text: line,
            t: ma.timestamp || "",
            side: String(ma.stance || ma.badge || "").toUpperCase(),
            rank: /WATCH|BREAK|THROUGH/i.test(String(ma.badge || ma.stance || "")) ? 2 : 1,
          });
        }
      }
      (dash.orderflow_alerts || []).slice(0, 8).forEach((a) => {
        push({
          key: `SIG|${sym}|${a.event_id || `${a.type || ""}|${a.time || ""}`}`,
          sym,
          kind: a.type || a.category || "SENTINEL",
          text: a.insight_text || a.message || a.label || a.signal || a.type || "Orderflow",
          t: a.time || "",
          side: String(a.bias || a.category || "").toUpperCase(),
          rank: 1,
        });
      });
    });

    (extras.sentinelBySym || []).forEach(({ sym, signals }) => {
      (signals || []).slice(0, 15).forEach((a) => {
        push({
          key: `SIG|${sym}|${a.event_id || `${a.type || ""}|${a.time || ""}`}`,
          sym,
          kind: a.type || "SENTINEL",
          text: a.insight_text || a.message || a.label || a.type || "Signal",
          t: a.time || "",
          side: String(a.bias || a.category || "").toUpperCase(),
          rank: 1,
        });
      });
    });

    (extras.commentaryBySym || []).forEach(({ sym, cards }) => {
      (cards || []).slice(0, 12).forEach((c) => {
        if (c.is_placeholder) return;
        const topic = String(c.topic || "");
        const interesting = /ALERT|WATCH|WALL|SENTINEL|BREAK|GO|PIN|SHOCK|BLAST/i.test(topic + " " + (c.headline || ""));
        if (!interesting && !(c.bites && c.bites.length)) return;
        push({
          key: `COMM|${sym}|${c.time_str || ""}|${topic}`,
          sym,
          kind: topic || "COMMENTARY",
          text: c.headline || (c.body || "").slice(0, 140) || "Commentary",
          t: c.time_str || "",
          side: String(c.card_class || c.theme || "").toUpperCase(),
          rank: interesting ? 2 : 0,
        });
      });
    });

    (extras.goAlerts || []).forEach(({ sym, alerts }) => {
      (alerts || []).forEach((a) => {
        push({
          // Position alerts have no stamp and their message carries live marks.
          key: `GO|${sym}|${a.kind || ""}|${a.decision_id || ""}`,
          sym,
          kind: a.kind ? `GO ${String(a.kind).replace(/_/g, " ").toUpperCase()}` : "GO",
          text: a.message || a.text || a.detail || "GO alert",
          t: a.time || "",
          side: "",
          rank: 2,
        });
      });
    });

    (extras.recAlerts || []).forEach((a) => {
      push({
        key: a.event_id != null ? `PIN|${a.event_id}` : "",
        sym: a.symbol || "PIN",
        kind: a.event_type || "PIN ALERT",
        text: a.message || "Recommendation lifecycle",
        t: a.event_ts || "",
        side: "",
        rank: 2,
      });
    });

    return rows;
  }

  function paintHomeAlerts(wallChase, cockpitBySym, extras) {
    const box = document.getElementById("home-alert-log");
    const meta = document.getElementById("home-alert-meta");
    if (!box) return;

    const snapshot = collectHomeAlertSnapshot(wallChase, cockpitBySym, extras || {});
    mergeHomeAlertRows(snapshot);

    const rows = sortHomeAlerts(state.homeAlertHistory.filter((r) => !isHomeAlertNoise(r)));
    if (rows.length !== state.homeAlertHistory.length) {
      state.homeAlertHistory = rows;
    }
    if (meta) {
      meta.textContent = rows.length
        ? `${rows.length} in session log · live merge across indexes`
        : "All indexes";
    }
    if (!rows.length) {
      box.innerHTML = `<div class="lite-empty">No cross-index alerts yet. Wall-chase NOTIFY, market WATCH, sentinel, GO, and pin lifecycle events accumulate here during the session.</div>`;
      return;
    }
    // Newest first. Render the whole session log; the card shows the latest
    // HOME_ALERT_VISIBLE rows and scrolls for the rest.
    box.innerHTML = rows.map((r) => {
      const side = r.side.includes("CALL") || r.side.includes("BULL") || r.side.includes("LONG")
        ? "call"
        : (r.side.includes("PUT") || r.side.includes("BEAR") || r.side.includes("SHORT") ? "put" : "");
      return `<div class="lite-alert-row">
        <span><span class="lite-sym-chip ${side}">${esc(r.sym)}</span><b>${esc(r.kind)}</b> · ${esc(r.text)}</span>
        <span class="session-desk-sub">${esc(r.t)}</span>
      </div>`;
    }).join("");
    const nodes = box.querySelectorAll(".lite-alert-row");
    if (nodes.length > HOME_ALERT_VISIBLE) {
      const tenth = nodes[HOME_ALERT_VISIBLE - 1];
      // Hidden pane reports 0 height; fall back to ~44px per row.
      const h = tenth.offsetHeight > 0 ? tenth.offsetTop + tenth.offsetHeight : HOME_ALERT_VISIBLE * 44;
      box.style.maxHeight = `${h}px`;
      box.classList.add("is-scrollable");
    } else {
      box.style.maxHeight = "";
      box.classList.remove("is-scrollable");
    }
  }

  function strikeKpiText(node) {
    if (!node) return "—";
    const raw = node.raw !== undefined ? Number(node.raw) : Number(node.val);
    if (Number.isFinite(raw) && raw > 0) return fmtStrike(raw);
    if (typeof node.val === "string" && node.val.indexOf("₹") === 0) return node.val;
    if (node.val != null && node.val !== "" && node.val !== "None" && node.val !== 0) return String(node.val);
    if (node.sub && String(node.sub).indexOf("expired") >= 0) return "Expired";
    return "—";
  }

  function homeKpiPairs(data) {
    const k = (data && data.kpis) || {};
    const mb = (data && data.market_breadth) || {};
    // Walls / flip / max-pain stay on structural map + API kpis; omitted from Home KPI card.
    const pcrNode = k.pcr_oi || k.pcr;
    const breadth = mb.advances == null || mb.declines == null
      ? "—"
      : `${mb.advances} Adv / ${mb.declines} Dec (${mb.ratio == null ? "—" : mb.ratio + "x"})`;
    return [
      ["Directional bias (skew + VIX only)", kpiText(k.directional_bias)],
      ["Regime", kpiText(k.regime)],
      ["Writer imbalance", kpiText(k.net_gex)],
      ["PCR (OI)", kpiText(pcrNode)],
      ["Market breadth", breadth],
    ];
  }

  function paintHomeKpis(cockpitBySym) {
    const box = document.getElementById("home-kpi-groups");
    if (!box) return;
    box.innerHTML = SYMBOLS.map((sym) => {
      const data = cockpitBySym[sym];
      if (!data) {
        return `<div class="lite-hk-card"><div class="lite-hk-sym">${esc(sym)}</div><div class="session-desk-sub">KPIs unavailable on this read.</div></div>`;
      }
      const rows = homeKpiPairs(data).map(([name, val]) =>
        `<div class="lite-hk-line"><span class="lite-hk-name">${esc(name)}</span><span class="lite-hk-val">${esc(val)}</span></div>`
      ).join("");
      return `<div class="lite-hk-card"><div class="lite-hk-sym">${esc(sym)}</div><div class="lite-hk-lines">${rows}</div></div>`;
    }).join("");
  }

  function paintHomeIntel(data) {
    // is_fallback: market-intel failed and returned a static template; its numbers are not live.
    if (!data || data.is_fallback) {
      const why = data && data.is_fallback ? "market-intel read failed" : "market-intel unavailable";
      const narr = document.getElementById("home-preopen-narrative");
      if (narr) narr.textContent = "Pre-open digest unavailable.";
      const risk = document.getElementById("home-preopen-risk");
      if (risk) { risk.className = "sentinel-chip"; risk.textContent = "—"; }
      const status = document.getElementById("home-preopen-status");
      if (status) status.textContent = why;
      ["home-sector-table", "home-heavyweight-table", "home-news-feed"].forEach((id) => {
        const node = document.getElementById(id);
        if (node) node.innerHTML = `<div class="lite-empty">Unavailable (${esc(why)}).</div>`;
      });
      return;
    }

    const digest = data.pre_open_digest || data.preopen_digest || {};
    const riskEl = document.getElementById("home-preopen-risk");
    const statusEl = document.getElementById("home-preopen-status");
    const narrEl = document.getElementById("home-preopen-narrative");
    if (riskEl) {
      const risk = String(digest.catalyst_risk || "LOW");
      riskEl.className = "sentinel-chip " + (risk === "HIGH_SHOCK" ? "stop" : risk === "MODERATE" ? "warn" : "go");
      riskEl.textContent = risk.replace(/_/g, " ");
    }
    if (statusEl) {
      statusEl.textContent = digest.window_label
        ? `${digest.window_label}${digest.as_of_ist ? " · " + digest.as_of_ist : ""}`
        : "Overnight read";
    }
    if (narrEl) narrEl.textContent = plainChrome(digest.narrative || digest.one_liner) || "Overnight tape unavailable.";

    const sec = document.getElementById("home-sector-table");
    if (sec && Array.isArray(data.sectors)) {
      sec.innerHTML = data.sectors.slice(0, 12).map((s) => {
        const pct = s.pct;
        const cls = pct > 0 ? "lite-pct-pos" : pct < 0 ? "lite-pct-neg" : "";
        return `<div class="lite-board-row"><span><b>${esc(s.label)}</b></span><span class="${cls}">${fmtPct(pct)}</span></div>`;
      }).join("") || `<div class="lite-empty">Sector tape unavailable.</div>`;
    }
    const src = document.getElementById("home-sector-source");
    if (src && data.sector_source) src.textContent = `Source: ${data.sector_source}`;

    const hw = document.getElementById("home-heavyweight-table");
    if (hw) {
      const rows = Array.isArray(data.heavyweights) ? data.heavyweights : [];
      hw.innerHTML = rows.length
        ? rows.slice(0, 12).map((s) => {
          const pct = s.pct;
          const cls = pct > 0 ? "lite-pct-pos" : pct < 0 ? "lite-pct-neg" : "";
          const name = s.label || s.symbol || s.name || "—";
          return `<div class="lite-board-row"><span><b>${esc(name)}</b></span><span class="${cls}">${fmtPct(pct)}</span></div>`;
        }).join("")
        : `<div class="lite-empty">Heavyweight tape unavailable.</div>`;
    }

    const news = document.getElementById("home-news-feed");
    if (news) {
      const headlines = Array.isArray(data.news_headlines) ? data.news_headlines : [];
      news.innerHTML = headlines.length
        ? headlines.slice(0, 12).map((h) => {
          const title = plainChrome(h.title || h.headline) || "Headline";
          const cat = [plainChrome(h.category) || h.category, plainChrome(h.sentiment) || h.sentiment, h.impact != null ? `impact ${h.impact}` : ""].filter(Boolean).join(" · ");
          const t = h.pub_time_ist || (h.age_min != null ? `${h.age_min}m ago` : "");
          const link = /^https?:\/\//i.test(String(h.url || ""))
            ? `<a href="${esc(h.url)}" target="_blank" rel="noopener noreferrer">${esc(title)}</a>`
            : esc(title);
          return `<div class="lite-news-row"><span>${link}</span><span class="session-desk-sub">${esc(cat)}${t ? " · " + esc(t) : ""}</span></div>`;
        }).join("")
        : `<div class="lite-empty">No headlines in the current window.</div>`;
    }
  }

  function renderSessionQaThread() {
    const thread = document.getElementById("home-session-qa-thread");
    const meta = document.getElementById("home-session-qa-meta");
    if (!thread) return;
    const rows = state.sessionQaThread || [];
    if (!rows.length) {
      thread.innerHTML = '<div class="session-desk-sub">Pick an FAQ chip or type a question about this session.</div>';
      if (meta) meta.textContent = "";
      return;
    }
    thread.innerHTML = rows.map((r) => {
      if (r.role === "user") {
        return `<div style="align-self:flex-end;max-width:92%;background:var(--surface-2);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:0.82rem">${esc(r.text)}</div>`;
      }
      const badge = r.source === "genai" ? "GenAI" : (r.source === "refuse" ? "Refuse" : "Heuristic");
      const badgeColor = r.source === "genai" ? "var(--spark)" : (r.source === "refuse" ? "var(--stop)" : "var(--ink-mute)");
      return `<div style="align-self:flex-start;max-width:96%;background:rgba(0,0,0,0.18);border:1px solid var(--line);border-radius:8px;padding:8px 10px">
        <div style="display:flex;gap:8px;align-items:center;margin-bottom:4px;font-size:0.68rem;color:var(--ink-mute)">
          <span style="font-weight:800;color:${badgeColor}">${badge}</span>
          ${r.faq_id ? `<span>FAQ · ${esc(r.faq_id)}</span>` : ""}
          ${r.model ? `<span>${esc(r.model)}</span>` : ""}
          ${r.context_as_of ? `<span>as-of ${esc(r.context_as_of)}</span>` : ""}
        </div>
        <div style="font-size:0.82rem;line-height:1.5;color:var(--ink);white-space:pre-wrap">${esc(r.text)}</div>
      </div>`;
    }).join("");
    thread.scrollTop = thread.scrollHeight;
    const last = [...rows].reverse().find((r) => r.role === "assistant");
    if (meta && last) {
      meta.textContent = `${last.source || ""}${last.context_as_of ? " · " + last.context_as_of : ""}`;
    }
  }

  async function ensureSessionQaFaqs(force) {
    const host = document.getElementById("home-session-qa-faqs");
    if (!host) return;
    if (force) state.sessionQaFaqs = null;
    if (!state.sessionQaFaqs) {
      try {
        const res = await fetch(`/api/session-qa/faqs?_=${Date.now()}`);
        const data = await res.json().catch(() => ({}));
        state.sessionQaFaqs = Array.isArray(data.faqs) ? data.faqs : [];
      } catch (e) {
        console.warn("lite session-qa faqs:", e);
        state.sessionQaFaqs = [];
      }
    }
    host.innerHTML = (state.sessionQaFaqs || []).map((f) => {
      const genai = f.genai
        ? ' <span class="session-qa-chip-genai" title="LLM rephrases this answer">GenAI</span>'
        : "";
      return `<button type="button" class="btn btn-secondary session-qa-chip" data-faq-id="${esc(f.id)}"
        style="font-size:0.7rem;padding:4px 9px;display:inline-flex;align-items:center;gap:6px">${esc(f.label)}${genai}</button>`;
    }).join("");
    host.querySelectorAll(".session-qa-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.getAttribute("data-faq-id");
        const faq = (state.sessionQaFaqs || []).find((x) => x.id === id);
        askSessionQa({ faq_id: id, question: faq ? faq.question : "" });
      });
    });
  }

  function clearSessionQa() {
    state.sessionQaThread = [];
    const input = document.getElementById("home-session-qa-input");
    if (input) input.value = "";
    renderSessionQaThread();
  }

  function openSessionQaMore() {
    const more = document.getElementById("home-session-qa-more");
    if (more) more.open = true;
  }

  async function askSessionQa({ question, faq_id } = {}) {
    if (state.sessionQaBusy) return;
    const input = document.getElementById("home-session-qa-input");
    const symSel = document.getElementById("home-session-qa-symbol");
    const sym = ((symSel && symSel.value) || state.sessionQaSymbol || "NIFTY").toUpperCase();
    state.sessionQaSymbol = SYMBOLS.includes(sym) ? sym : "NIFTY";
    const q = (question != null ? String(question) : (input ? input.value : "")).trim();
    if (!q && !faq_id) return;
    state.sessionQaBusy = true;
    const askBtn = document.getElementById("home-session-qa-ask-btn");
    if (askBtn) askBtn.disabled = true;
    const displayQ = q || (faq_id ? `FAQ: ${faq_id}` : "…");
    state.sessionQaThread.push({ role: "user", text: displayQ });
    openSessionQaMore();
    renderSessionQaThread();
    if (input && question == null) input.value = "";
    try {
      const history = (state.sessionQaThread || [])
        .filter((r) => r.role === "user" || r.role === "assistant")
        .slice(-6)
        .map((r) => ({ role: r.role, content: r.text }));
      if (history.length && history[history.length - 1].role === "user") history.pop();
      const res = await fetch("/api/session-qa", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          symbol: state.sessionQaSymbol,
          question: q || undefined,
          faq_id: faq_id || undefined,
          history,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        state.sessionQaThread.push({
          role: "assistant",
          text: data.detail || data.error || `Ask failed (${res.status})`,
          source: "refuse",
        });
      } else {
        state.sessionQaThread.push({
          role: "assistant",
          text: data.answer || "(empty)",
          source: data.source || "heuristic",
          faq_id: data.faq_id || null,
          model: data.model || null,
          context_as_of: data.context_as_of || null,
        });
      }
      if (state.sessionQaThread.length > 24) {
        state.sessionQaThread = state.sessionQaThread.slice(-24);
      }
    } catch (e) {
      state.sessionQaThread.push({
        role: "assistant",
        text: e.message || "network error",
        source: "refuse",
      });
    } finally {
      state.sessionQaBusy = false;
      if (askBtn) askBtn.disabled = false;
      openSessionQaMore();
      renderSessionQaThread();
    }
  }

  async function loadHome() {
    // One Home poll at a time: a slow cockpit-data must not let an older response
    // repaint over a newer one.
    if (state.inflight.home) return;
    state.inflight.home = true;
    const cockpitBySym = {};
    const winQ = encodeURIComponent(state.window);
    try {
      const [
        intel, wallChase, dashResults, st,
        sentinelBySym, commentaryBySym, goAlerts, recAlertPack,
      ] = await Promise.all([
        fetchJson(`/api/market-intel?symbol=NIFTY&window=${winQ}`).catch(() => null),
        fetchJson(`/api/wall-chase-watch?window=${winQ}`).catch(() => ({})),
        Promise.all(SYMBOLS.map((sym) =>
          fetchJson(`/api/cockpit-data?symbol=${encodeURIComponent(sym)}&window=${winQ}`)
            .then((d) => ({ sym, d }))
            .catch(() => ({ sym, d: null }))
        )),
        fetchJson(`/api/status?symbol=NIFTY&window=${winQ}`).catch(() => null),
        Promise.all(SYMBOLS.map((sym) =>
          fetchJson(`/api/sentinel/signals?symbol=${encodeURIComponent(sym)}&limit=25`)
            .then((d) => ({ sym, signals: d.signals || [] }))
            .catch(() => ({ sym, signals: [] }))
        )),
        Promise.all(SYMBOLS.map((sym) =>
          fetchJson(`/api/session-commentary?symbol=${encodeURIComponent(sym)}&window=${winQ}`)
            .then((d) => ({ sym, cards: d.cards || d.entries || [] }))
            .catch(() => ({ sym, cards: [] }))
        )),
        Promise.all(SYMBOLS.map((sym) =>
          fetchJson(`/api/go/alerts?symbol=${encodeURIComponent(sym)}&window=${winQ}&refresh=false`)
            .then((d) => ({ sym, alerts: d.alerts || [] }))
            .catch(() => ({ sym, alerts: [] }))
        )),
        fetchJson(`/api/recommendations/alerts`).catch(() => ({ alerts: [] })),
      ]);
      dashResults.forEach(({ sym, d }) => { cockpitBySym[sym] = d; });
      // /api/strike-sr only for indexes whose cockpit read has no spot.
      const srFallback = await Promise.all(SYMBOLS
        .filter((sym) => !(cockpitBySym[sym] && cockpitBySym[sym].strike_sr && Number(cockpitBySym[sym].strike_sr.spot) > 0))
        .map((sym) => fetchJson(`/api/strike-sr?symbol=${encodeURIComponent(sym)}`)
          .then((sr) => ({ sym, sr }))
          .catch(() => ({ sym, sr: null }))));
      const srBySym = {};
      srFallback.forEach(({ sym, sr }) => { srBySym[sym] = sr; });
      SYMBOLS.forEach((sym) => {
        paintStrikeSrCol(sym, pickStrikeSr(cockpitBySym[sym] && cockpitBySym[sym].strike_sr, srBySym[sym]));
      });
      paintHomeIntel(intel);
      applySessionBoundary(st && st.session_schedule, Date.now());
      paintHomeKpis(cockpitBySym);
      paintHomeAlerts(wallChase, cockpitBySym, {
        sentinelBySym,
        commentaryBySym,
        goAlerts,
        recAlerts: (recAlertPack && recAlertPack.alerts) || [],
      });
      processWallChaseSounds((wallChase && wallChase.watches) || []);
      // Home also seeds index market-alert WATCH bells (cross-index).
      SYMBOLS.forEach((sym) => {
        const dash = cockpitBySym[sym];
        if (dash && dash.market_alert) maybeWatchAlertSound(sym, dash.market_alert);
      });
      (sentinelBySym || []).forEach(({ sym, signals }) => {
        processSentinelSounds(sym, null, signals || []);
      });
      if (st) {
        paintTokenStatus(st.dhan_token);
        const clock = document.getElementById("lite-clock");
        if (clock && st.ist_time) clock.textContent = st.ist_time;
      }
    } catch (err) {
      toast("Home refresh failed: " + err.message);
    } finally {
      state.inflight.home = false;
    }
  }

  function setIndexStale(sym, message) {
    const banner = el(sym, "stale");
    const pane = document.getElementById(`tab-${sym}`);
    if (banner) {
      banner.hidden = !message;
      banner.textContent = message || "";
    }
    if (pane) pane.classList.toggle("is-stale", Boolean(message));
  }

  function paintStructuralMap(sym, smap) {
    const spotEl = el(sym, "sm-spot");
    const vaPill = el(sym, "sm-va-pill");
    const basisPill = el(sym, "sm-basis-pill");
    const filtersEl = el(sym, "sm-filters");
    const summaryEl = el(sym, "sm-summary");
    const focusEl = el(sym, "sm-focus");
    const chaseEl = el(sym, "sm-chase");
    if (!focusEl) return;

    const map = smap || {};
    state.lastStructuralMap[sym] = map;
    const cl = map.chase_ladder && typeof map.chase_ladder === "object" ? map.chase_ladder : null;
    const spot = (cl && cl.spot != null) ? Number(cl.spot) : (map.spot != null ? Number(map.spot) : null);
    const fmtInr = (n) => Math.round(Number(n) || 0).toLocaleString("en-IN");

    if (spotEl) spotEl.textContent = spot != null ? `Spot ₹${spot.toLocaleString("en-IN")}` : "Spot —";
    if (vaPill) {
      if (cl && cl.inside_tpo_va === true) {
        vaPill.textContent = "Inside Prior VA";
        vaPill.className = "structural-map-meta-pill is-inside";
        vaPill.hidden = false;
      } else if (cl && cl.inside_tpo_va === false) {
        vaPill.textContent = "Outside Prior VA";
        vaPill.className = "structural-map-meta-pill is-outside";
        vaPill.hidden = false;
      } else {
        vaPill.hidden = true;
      }
    }
    if (basisPill) {
      const st = (cl && cl.basis_status) || map.basis_status || null;
      const note = (cl && cl.basis_note) || map.basis_note || "";
      if (cl && cl.basis != null) {
        const b = Number(cl.basis);
        basisPill.textContent = `Basis ${b >= 0 ? "+" : ""}${Math.round(b)}`;
        basisPill.title = note || "Futures minus cash basis applied to VP levels";
        basisPill.className = "structural-map-meta-pill is-inside";
        basisPill.hidden = false;
      } else if (st === "rejected" || st === "unavailable") {
        basisPill.textContent = st === "rejected" ? "Basis rejected" : "Basis unavailable";
        basisPill.title = note || "VP/S/D not painted as cash — basis fail-loud";
        basisPill.className = "structural-map-meta-pill is-outside";
        basisPill.hidden = false;
      } else {
        basisPill.hidden = true;
      }
    }
    if (filtersEl && !filtersEl.dataset.bound) {
      filtersEl.dataset.bound = "1";
      filtersEl.addEventListener("click", (ev) => {
        const btn = ev.target.closest("[data-sm-filter]");
        if (!btn) return;
        state.smFilter[sym] = btn.getAttribute("data-sm-filter") || "focus";
        if (state.lastStructuralMap[sym]) paintStructuralMap(sym, state.lastStructuralMap[sym]);
      });
    }

    const zonesAll = cl && Array.isArray(cl.zones) ? cl.zones : [];
    if (!zonesAll.length) {
      if (summaryEl) summaryEl.textContent = "No structural levels on this read.";
      focusEl.innerHTML = '<div class="structural-map-empty">No structural levels on this read.</div>';
      if (chaseEl) chaseEl.innerHTML = "";
      return;
    }

    const counts = {
      focus: zonesAll.filter((z) => z.focus).length,
      all: zonesAll.length,
      tpovp: zonesAll.filter((z) => z.is_tpovp).length,
      conf: zonesAll.filter((z) => z.confluence).length,
    };
    const activeFilter = state.smFilter[sym] || "focus";
    if (filtersEl) {
      filtersEl.querySelectorAll("[data-sm-filter]").forEach((btn) => {
        const key = btn.getAttribute("data-sm-filter");
        const on = key === activeFilter;
        btn.classList.toggle("active", on);
        btn.setAttribute("aria-selected", on ? "true" : "false");
        const base = key === "focus" ? "Nearest" : key === "all" ? "All" : key === "tpovp" ? "TPO + VP" : "Confluence";
        btn.textContent = `${base} (${counts[key] ?? 0})`;
      });
    }

    const filtered = zonesAll.filter((z) => {
      if (activeFilter === "focus") return Boolean(z.focus);
      if (activeFilter === "tpovp") return Boolean(z.is_tpovp);
      if (activeFilter === "conf") return Boolean(z.confluence);
      return true;
    });
    if (summaryEl) {
      summaryEl.textContent = `${filtered.length} of ${cl.n_zones} zones · ${cl.n_confluence} confluence${cl.tpo_shape ? ` · ${cl.tpo_shape}` : ""}`;
    }

    if (!filtered.length) {
      focusEl.innerHTML = '<div class="structural-map-empty">No zones match this filter.</div>';
    } else {
      const vaBits = [];
      if (cl.tpo_va && cl.tpo_va.val && cl.tpo_va.vah) {
        vaBits.push(`TPO VA ${fmtInr(cl.tpo_va.val)}–${fmtInr(cl.tpo_va.vah)}`);
      }
      if (cl.vp_va && cl.vp_va.val && cl.vp_va.vah) {
        vaBits.push(`VP VA ${fmtInr(cl.vp_va.val)}–${fmtInr(cl.vp_va.vah)}`);
      }
      const spotBanner = spot != null
        ? `<div class="structural-map-spot-row"><strong>▶ spot ${fmtInr(spot)}</strong><span>${esc(vaBits.join(" · "))}</span></div>`
        : "";
      const rowsHtml = [];
      let spotPlaced = spot == null;
      filtered.forEach((z) => {
        if (!spotPlaced && Number(z.price) < spot) {
          rowsHtml.push(spotBanner);
          spotPlaced = true;
        }
        const cls = ["structural-map-row"];
        if (z.role === "chase") cls.push("is-chase");
        else if (z.role === "next") cls.push("is-next");
        else if (z.confluence) cls.push("is-overlap");
        if (z.status === "developing") cls.push("is-developing");
        if (z.status === "swept" || z.status === "run") cls.push("is-mitigated");

        const tagsHtml = (z.tags || [])
          .map((t) => `<span class="sm-tag tone-${esc(t.tone || "mute")}">${esc(plainChrome(t.text) || t.text)}</span>`)
          .join("");
        const subHtml = z.sub ? `<span class="sm-sub" title="${esc(z.sub)}">${esc(z.sub)}</span>` : "";
        const badges = [];
        if (z.badge) badges.push(`<span class="sm-badge tone-${esc(z.badge_tone || "mute")}">${esc(plainChrome(z.badge) || z.badge)}</span>`);
        if (z.unverified) badges.push('<span class="sm-badge tone-warn">UNCHECKED</span>');
        const sign = Number(z.dist_pts) >= 0 ? "+" : "−";
        const absPts = Math.abs(Math.round(Number(z.dist_pts) || 0)).toLocaleString("en-IN");
        const absSt = Math.abs(Number(z.dist_steps) || 0).toFixed(1);
        const distTxt = spot != null ? `${sign}${absPts} (${sign}${absSt} st)` : "";

        rowsHtml.push(`<div class="${cls.join(" ")}">
          <span class="sm-price">${esc(z.price_text)}</span>
          <span class="sm-tags">${tagsHtml}${subHtml}</span>
          <span class="sm-badges">${badges.join("")}</span>
          <span class="sm-dist">${esc(distTxt)}</span>
        </div>`);
      });
      if (!spotPlaced) rowsHtml.push(spotBanner);
      focusEl.innerHTML = rowsHtml.join("");
    }

    if (chaseEl) {
      const ch = cl.chase;
      let chaseLine = "";
      if (ch) {
        const tgt = ch.target
          ? `${fmtInr(ch.target.price)} (${esc(ch.target.label)}, ${Math.abs(Number(ch.target.distance_steps || 0)).toFixed(1)} st)`
          : "none stored";
        chaseLine = `<div class="sm-chase-line"><b>MAP STATE ${esc(ch.direction)} (CHASE)</b> · After ${esc(ch.because)}: next unmitigated → <b>${tgt}</b> · <i>not a trade cue</i></div>`;
      } else {
        const up = cl.next_above ? `above ${fmtInr(cl.next_above.price)} (${esc(cl.next_above.tag || cl.next_above.label)})` : "above —";
        const dn = cl.next_below ? `below ${fmtInr(cl.next_below.price)} (${esc(cl.next_below.tag || cl.next_below.label)})` : "below —";
        chaseLine = `<div class="sm-chase-line">Next unmitigated TPO/VP: ${up} · ${dn}</div>`;
      }
      chaseEl.innerHTML = `${chaseLine}<div>${esc(cl.rule || "")}</div>`;
    }
  }

  async function loadIndex(sym) {
    if (state.inflight[sym]) return;
    state.inflight[sym] = true;
    try {
      const q = `symbol=${encodeURIComponent(sym)}&window=${encodeURIComponent(state.window)}`;
      // GO follows the mode chosen in Pro (server _GO_PREFS); Lite does not force one.
      const [status, cockpit, go, sentinel, commentary] = await Promise.all([
        fetchJson(`/api/status?${q}`),
        fetchJson(`/api/cockpit-data?${q}`),
        fetchJson(`/api/go/decision?${q}`).catch(() => null),
        fetchJson(`/api/sentinel/signals?${q}`).catch(() => ({})),
        fetchJson(`/api/session-commentary?${q}`).catch(() => null),
      ]);
      paintStatus(sym, status);
      paintPreMarket(sym, cockpit, status);
      paintSessionMap(sym, cockpit.session_desk);
      paintStructuralMap(sym, cockpit.structural_map);
      paintConfluence(sym, cockpit.direction_confluence);
      paintAlertTape(sym, cockpit);
      const sigs = sentinel.signals || sentinel.alerts || sentinel.items || [];
      const sigList = Array.isArray(sigs) ? sigs : [];
      paintSentinel(sym, cockpit.orderflow_alerts, sigList);
      processSentinelSounds(sym, cockpit.orderflow_alerts, sigList);
      paintGo(sym, go && (go.decision || go.primary || go));
      paintCommentary(sym, commentary);
      paintRecommendations(sym, cockpit);
      paintExpiry(sym, cockpit, status);
      state.lastGoodAt[sym] = new Date().toLocaleTimeString("en-GB", { timeZone: "Asia/Kolkata", hour12: false });
      setIndexStale(sym, "");
    } catch (err) {
      // Keep the last paint but say plainly it is not current.
      const since = state.lastGoodAt[sym] ? `last good read ${state.lastGoodAt[sym]} IST` : "no good read yet";
      setIndexStale(sym, `STALE — ${sym} refresh failed (${err.message}); ${since}. Cards below are not live.`);
      // A stale GO card must not stay actionable.
      state.lastGo[sym] = null;
      const actions = el(sym, "go-actions");
      if (actions) actions.innerHTML = "";
    } finally {
      state.inflight[sym] = false;
    }
  }

  function clearTimers() {
    Object.keys(state.timers).forEach((k) => {
      clearInterval(state.timers[k]);
      delete state.timers[k];
    });
  }

  function refreshActive() {
    clearTimers();
    if (state.tab === "home") {
      ensureSessionQaFaqs();
      renderSessionQaThread();
      loadHome();
      state.timers.home = setInterval(loadHome, HOME_POLL_MS);
    } else if (SYMBOLS.includes(state.tab)) {
      const sym = state.tab;
      loadIndex(sym);
      state.timers.index = setInterval(() => loadIndex(sym), INDEX_POLL_MS);
    }
  }

  async function saveToken() {
    const input = document.getElementById("lite-dhan-token-input");
    const token = (input && input.value || "").trim();
    if (!token) {
      toast("Paste a Dhan access token first.");
      return;
    }
    try {
      const res = await fetch("/api/save-dhan-token", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || data.error || "Save failed");
      if (input) input.value = "";
      toast("Token saved.");
      const st = await fetchJson(`/api/status?symbol=NIFTY&window=${encodeURIComponent(state.window)}`).catch(() => null);
      if (st) paintTokenStatus(st.dhan_token);
    } catch (err) {
      toast("Token save failed: " + err.message);
    }
  }

  async function stageGo(sym) {
    const decision = state.lastGo[sym];
    if (!decision || !decision.contracts) {
      toast("No FIRE decision to stage.");
      return;
    }
    if (!window.confirm(`Stage ${sym} GO (${decision.strategy_key || "GO"}) to paper journal? No broker send.`)) return;
    try {
      const res = await fetch("/api/go/stage", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || data.error || "Stage failed");
      toast("GO staged (paper).");
      loadIndex(sym);
    } catch (err) {
      toast("Stage failed: " + err.message);
    }
  }

  async function skipGo(sym) {
    const decision = state.lastGo[sym];
    if (!decision) return;
    if (!window.confirm(`Skip this FIRE decision for ${sym}?`)) return;
    try {
      const res = await fetch("/api/go/skip", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ decision }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data.detail || data.error || "Skip failed");
      toast("FIRE skipped.");
      loadIndex(sym);
    } catch (err) {
      toast("Skip failed: " + err.message);
    }
  }

  function resolveThemeAlias(raw) {
    const t = String(raw || "").trim().toLowerCase();
    if (t === "light" || t === "paper") return "light";
    if (t === "dark" || t === "ink") return "dark";
    return "";
  }

  function toggleTheme() {
    const current = resolveThemeAlias(state.theme) || "dark";
    const next = current === "light" ? "dark" : "light";
    state.theme = next;
    document.documentElement.setAttribute("data-theme", next);
    document.documentElement.classList.toggle("theme-light", next === "light");
    document.documentElement.classList.toggle("theme-dark", next === "dark");
    try { localStorage.setItem("cubera_theme", next); } catch (e) { /* ignore */ }
  }

  function bind() {
    document.getElementById("lite-tabs")?.addEventListener("click", (ev) => {
      const btn = ev.target.closest(".lite-tab");
      if (!btn) return;
      switchTab(btn.dataset.tab);
    });
    document.getElementById("lite-btn-save-token")?.addEventListener("click", saveToken);
    document.getElementById("lite-dhan-auto-renew-toggle")?.addEventListener("change", setAutoRenew);
    document.getElementById("lite-theme-toggle")?.addEventListener("click", toggleTheme);
    document.getElementById("lite-audio-toggle")?.addEventListener("click", toggleAudio);
    updateAudioUI();
    installAudioUnlock();
    document.getElementById("lite-main")?.addEventListener("click", (ev) => {
      const stage = ev.target.closest("[data-lite-go-stage]");
      if (stage) { stageGo(stage.getAttribute("data-lite-go-stage")); return; }
      const skip = ev.target.closest("[data-lite-go-skip]");
      if (skip) { skipGo(skip.getAttribute("data-lite-go-skip")); return; }
      const refresh = ev.target.closest("[data-lite-go-refresh]");
      if (refresh) { loadIndex(refresh.getAttribute("data-lite-go-refresh")); return; }
      const freeze = ev.target.closest("[data-lite-freeze]");
      if (freeze) { freezeLiteExpiry(freeze.getAttribute("data-lite-freeze")); return; }
    });

    const qaAsk = document.getElementById("home-session-qa-ask-btn");
    if (qaAsk) qaAsk.addEventListener("click", () => askSessionQa());
    const qaInput = document.getElementById("home-session-qa-input");
    if (qaInput) {
      qaInput.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          askSessionQa();
        }
      });
    }
    const qaClear = document.getElementById("home-session-qa-clear-btn");
    if (qaClear) {
      qaClear.addEventListener("click", () => clearSessionQa());
    }
    const qaSym = document.getElementById("home-session-qa-symbol");
    if (qaSym) {
      qaSym.addEventListener("change", () => {
        const next = (qaSym.value || "NIFTY").toUpperCase();
        state.sessionQaSymbol = SYMBOLS.includes(next) ? next : "NIFTY";
      });
    }
    ensureSessionQaFaqs(true);
    renderSessionQaThread();

    const hash = (location.hash || "").replace(/^#/, "").toUpperCase();
    if (SYMBOLS.includes(hash)) switchTab(hash);
    else switchTab("home");
  }

  mountIndexPanes();
  bind();
})();
