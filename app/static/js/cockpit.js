/**
 * Cubera GEX Cockpit — Institutional Frontend Application Engine.
 * Provides real-time WebSocket telemetry, sub-millisecond client state machine tickers,
 * interactive Black-76 repricing sliders, position sizing HUD, and Lightweight Charts.
 */

(function () {
"use strict";

  function plainChrome(value) {
    const text = String(value == null ? "" : value)
      .replace(/[\u{1F300}-\u{1FAFF}\u{2600}-\u{27BF}\u{2300}-\u{23FF}\u{2B00}-\u{2BFF}\uFE0F\u200D]/gu, "")
      .replace(/\s+/g, " ")
      .trim();
    return text;
  }

  function resolveThemeAlias(raw) {
    const t = String(raw || "").trim().toLowerCase();
    if (t === "light" || t === "paper") return"light";
    if (t === "dark" || t === "ink") return"dark";
    return"";
  }
  function storedTheme() {
    try {
      const saved = localStorage.getItem( "cubera_theme");
      const resolved = resolveThemeAlias(saved);
      if (resolved) return resolved;
      if (saved) {
        console.warn( "[theme] unknown cubera_theme value; Ink stays until Paper or Ink is chosen");
      }
    } catch (e) { }
    return"dark";
  }
  function cssToken(name, fallback) {
    try {
      const v = (getComputedStyle(document.documentElement).getPropertyValue(name) || "").trim();
      return v || fallback;
    } catch (e) {
      return fallback;
    }
  }
  function wallCallColor() { return cssToken( "--call", "#E05A4F"); }
  function wallPutColor() { return cssToken( "--put", "#2A9D8F"); }
  function chartWell() { return cssToken( "--well", "#0E0D0C"); }
  function chartInk() { return cssToken( "--ink-mute", "#B0AAA0"); }
  function chartWarn() { return cssToken( "--warn", "#D4A054"); }
  function chartPurple() { return cssToken( "--purple", "#c4b5fd"); }
  function chartSpark() { return cssToken( "--spark", "#6B8CFF"); }
  function chartGo() { return cssToken( "--go", "#2A9D8F"); }
  function chartGrid() {
    return document.documentElement.getAttribute( "data-theme") === "light"
      ? "rgba(20,20,19,0.06)"
      : "rgba(244,241,234,0.06)";
  }
  window.resolveThemeAlias = resolveThemeAlias;

  // Application Global State
  const state = {
    symbol: "NIFTY",
    window: "current_week",
    capital: 500000,
    riskPct: 1.5,
    activeTab: "tab-cockpit",
    soundEnabled: localStorage.getItem( "cubera_audio_muted") !== "true",
    sentinelSoundEnabled: localStorage.getItem( "cubera_audio_muted") !== "true",
    theme: storedTheme(),
    alertBellEnabled: localStorage.getItem( "cubera_audio_muted") !== "true",
    lastAlertScenarios: {},
    lastAlertScenario: null,
    lastAlertSoundTime: 0,
    lastAlertStanceSound: {},
    wallChaseNotifyBellAt: {},
    wallChaseNotifyOffSince: {},
    lastCockpitDash: null,
    strikeLeadersMetric: "gamma",
    lastStrikeLeaders: null,
    goMode: localStorage.getItem( "cubera_go_mode") || "directional",
    goDelta: parseFloat(localStorage.getItem( "cubera_go_delta") || "0.50"),
    lastGoDecision: null,
    goWhyOpen: false,
    goMoreOpen: false,
    goDigestSummary: "15m…",
    goDigestBitesHtml: "",
    goDeskWhyOpen: {},
    goDeskMoreOpen: {},
    goDeskItems: [],
    headerExecRich: false,
    tapeLatch: null,
    lastTapePaintSig: null,
    audioCtx: null,
    pendingAlertBell: false,
    pendingAlertBellTime: 0,
    pendingTwinTempleBell: false,
    pendingTwinTempleBellTime: 0,
    pendingStrikeSrWhistle: false,
    pendingStrikeSrWhistleTime: 0,
    wallChaseNotifySeen: {},
    wallChaseNotifyLastPoll: 0,
    seenSentinelSignals: {},
    sentinelInitialized: {},
    lastSentinelSoundTime: 0,
    lastSentinelSoundEventId: null,
    goRefresh: {
      timer: null,
      inflight: false,
      pending: false,
      pendingReason: null,
      lastStartedAt: 0,
      lastSignalEventId: null,
    },
    pendingSentinelSoundTimers: [],
    // Gamma-blast audio: live mode + preview loops
    blastHeartbeatTimer: null,
    blastHeartbeatStopAt: 0,
    blastSirenNodes: null,
    blastSirenIntensityTimer: null,
    blastAudioMode: null, // null |'coiling'|'active'
    blastPreviewActive: false,
    blastLastSpot: null,
    blastSpotSpikeEma: 0,
    blastLastScore: null,
    blastUiArmMode: null, // null |'coiling'|'active'|'ignition'— chip/toast edge
    blastIgnitionUntil: 0, // Date.now() deadline for IGNITION chip (6s beat)
    ignitionHeard: null,
    spot: 0,
    chainSpot: 0,
    spotSource: null,
    ws: null,
    wsReconnectTimer: null,
    wsReconnectAttempt: 0,
    lastTelemetryAt: null,
    smFilter: "focus",
    lastStructuralMap: null,
    obInstrument: "FUT",
    obPaused: false,
    obExpand20: false,
    obPayload: null,
    obHoverCol: -1,
    fpMode: "bidask",
    fpInstrument: "FUT",
    fpBinMult: 1,
    fpPayload: null,
    fpHover: null,
    lastLiquidation: null,
    shmMode: "expiry",
    shmMetric: "net_gex",
    shmPayload: null,
    shmHover: null,
    shmRenderMeta: null,
    sentinelChart: null,
    candlestickSeries: null,
    cvdSeries: null,
    speechSynth: window.speechSynthesis || null,
  };

  const _inflightPolls = Object.create(null);
  const _lastPollAt = Object.create(null);
  const _pendingReload = Object.create(null);

  async function runSingleFlight(key, fn) {
    if (_inflightPolls[key]) {
      // Overlap during index/window switch — reload with fresh context when free.
      markStaleReload(key);
      return;
    }
    _inflightPolls[key] = true;
    _lastPollAt[key] = Date.now();
    try {
      return await fn();
    } finally {
      _inflightPolls[key] = false;
      if (_pendingReload[key]) {
        _pendingReload[key] = false;
        queueMicrotask(() => { runSingleFlight(key, fn); });
      }
    }
  }

  /** Capture symbol+window at fetch start for stale-response discard. */
  function requestContext() {
    return {
      symbol: String(state.symbol || "").toUpperCase(),
      window: String(state.window || "current_week"),
    };
  }

  /**
   * True when the user switched index/window while the fetch was in flight,
   * or the payload symbol/window no longer matches the active header.
   */
  function isStaleRequest(ctx, data) {
    if (!ctx) return true;
    const curSym = String(state.symbol || "").toUpperCase();
    const curWin = String(state.window || "current_week");
    if (ctx.symbol && ctx.symbol !== curSym) return true;
    if (ctx.window && ctx.window !== curWin) return true;
    if (data && data.symbol != null && String(data.symbol).toUpperCase() !== curSym) return true;
    if (data && data.window != null && String(data.window) !== curWin) return true;
    return false;
  }

  function markStaleReload(key) {
    if (key) _pendingReload[key] = true;
  }

  function isLiveOrPreBellSession() {
    if (state.isMarketOpen === undefined) return true;
    return Boolean(state.isMarketOpen) || isClientPreBellWindow();
  }

  /** Remember spot SoT fields from any tab payload without inventing a print. */
  function rememberSpotSot(data) {
    if (!data || typeof data !== "object") return;
    // Only accept SoT from the active index — never let a late tab overwrite.
    if (data.symbol != null) {
      const sym = String(data.symbol).toUpperCase();
      const cur = String(state.symbol || "").toUpperCase();
      if (sym && cur && sym !== cur) return;
    }
    if (Number(data.chain_spot) >0) state.chainSpot = Number(data.chain_spot);
    if (data.spot_source) state.spotSource = data.spot_source;
    if (data.spot_stale != null) state.spotStale = Boolean(data.spot_stale);
    if (data.spot_held_s != null) state.spotHeldS = Number(data.spot_held_s) || 0;
  }

  /** Tab/book display spot from its own payload — never borrow header WS state. */
  function bookSpotFrom(data, fallback) {
    const px = Number(data && data.spot);
    if (Number.isFinite(px) && px >0) return px;
    const chain = Number(data && data.chain_spot);
    if (Number.isFinite(chain) && chain >0) return chain;
    const fb = Number(fallback);
    return Number.isFinite(fb) && fb >0 ? fb : 0;
  }

  function shouldSkipVisualPoll(key, offSessionMinGapMs) {
    if (document.hidden) return true;
    if (isLiveOrPreBellSession()) return false;
    const last = _lastPollAt[key] || 0;
    return Date.now() - last < (offSessionMinGapMs || 60000);
  }

  function shouldSkipAlertPoll(key, offSessionMinGapMs) {
    if (isLiveOrPreBellSession()) return false;
    if (document.hidden) return true;
    const last = _lastPollAt[key] || 0;
    return Date.now() - last < (offSessionMinGapMs || 120000);
  }

  function shouldSkipStatusPoll() {
    const last = _lastPollAt.status || 0;
    const live = isLiveOrPreBellSession();
    const minGap = live ? (document.hidden ? 15000 : 4500) : (document.hidden ? 60000 : 30000);
    return Date.now() - last < minGap;
  }

  const _goOpenCache = { key: "", ts: 0, promise: null, data: null, abort: null };

  function invalidateGoOpenCache() {
    if (_goOpenCache.abort) {
      try { _goOpenCache.abort.abort(); } catch (e) { /* ignore */ }
    }
    _goOpenCache.key ="";
    _goOpenCache.ts = 0;
    _goOpenCache.promise = null;
    _goOpenCache.data = null;
    _goOpenCache.abort = null;
  }

  async function fetchGoOpenCached(sym, win) {
    const s = String(sym || state.symbol || "NIFTY").toUpperCase();
    const w = String(win || state.window || "current_week");
    const key =`${s}|${w}`;
    const now = Date.now();
    if (_goOpenCache.key === key && _goOpenCache.data && now - _goOpenCache.ts < 2500) {
      return { ok: true, data: _goOpenCache.data, key };
    }
    if (_goOpenCache.key === key && _goOpenCache.promise) {
      return _goOpenCache.promise;
    }
    // Abort any prior in-flight open fetch for a different key.
    if (_goOpenCache.abort) {
      try { _goOpenCache.abort.abort(); } catch (e) { /* ignore */ }
    }
    const ac = (typeof AbortController !== "undefined") ? new AbortController() : null;
    _goOpenCache.abort = ac;
    _goOpenCache.key = key;
    const fetchKey = key;
    _goOpenCache.promise = (async () => {
      try {
        const res = await fetch(
`/api/go/open?symbol=${encodeURIComponent(s)}&window=${encodeURIComponent(w)}`,
          ac ? { signal: ac.signal } : undefined,
        );
        const data = await res.json().catch(() =>({ open: [] }));
        // Only publish into cache when this fetch still owns the key.
        if (res.ok && _goOpenCache.key === fetchKey) {
          _goOpenCache.ts = Date.now();
          _goOpenCache.data = data;
        }
        return { ok: res.ok, data, key: fetchKey };
      } catch (err) {
        if (err && err.name === "AbortError") {
          return { ok: false, data: { open: [] }, key: fetchKey, aborted: true };
        }
        throw err;
      } finally {
        if (_goOpenCache.key === fetchKey) {
          _goOpenCache.promise = null;
          if (_goOpenCache.abort === ac) _goOpenCache.abort = null;
        }
      }
    })();
    return _goOpenCache.promise;
  }

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function istChartStamp(ts) {
    if (typeof ts !== "number" || !Number.isFinite(ts)) return"";
    const d = new Date(ts * 1000);
    return`${pad2(d.getUTCDate())}-${pad2(d.getUTCMonth() + 1)}-${d.getUTCFullYear()} ${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())} IST`;
  }

  function formatValidStamp(raw) {
    const s = String(raw || "").trim();
    if (!s) return"";
    if (/^\d{2}-\d{2}-\d{4}\s+\d{2}:\d{2}/.test(s)) {
      return /\bIST\b/i.test(s) ? s : `${s} IST`;
    }
    if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
      const parts = s.split( "-");
      return`${parts[2]}-${parts[1]}-${parts[0]}`;
    }
    if (s.includes("T") || /[zZ]|[+-]\d{2}:?\d{2}$/.test(s)) {
      const parsed = Date.parse(s);
      if (!Number.isNaN(parsed)) {
        const bits = new Intl.DateTimeFormat( "en-GB", {
          timeZone: "Asia/Kolkata",
          day: "2-digit",
          month: "2-digit",
          year: "numeric",
          hour: "2-digit",
          minute: "2-digit",
          second: "2-digit",
          hour12: false,
        }).formatToParts(new Date(parsed));
        const get = (type) =>(bits.find((p) =>p.type === type) || {}).value || "";
        if (get( "year")) {
          return`${get( "day")}-${get( "month")}-${get( "year")} ${get( "hour")}:${get( "minute")}:${get( "second")} IST`;
        }
      }
    }
    return s;
  }

  function datedClock(raw, isoDate) {
    const shown = formatValidStamp(raw);
    if (/^\d{2}-\d{2}-\d{4}\b/.test(shown)) return shown;
    const hm = String(raw || "").trim().match(/^(\d{2}:\d{2}(?::\d{2})?)(?:\s*IST)?$/i);
    if (hm && /^\d{4}-\d{2}-\d{2}$/.test(String(isoDate || ""))) {
      const parts = String(isoDate).split( "-");
      const hms = hm[1].length === 5 ? `${hm[1]}:00`: hm[1];
      return`${parts[2]}-${parts[1]}-${parts[0]} ${hms} IST`;
    }
    return shown;
  }

  /** Generic playbook thesis keyed to classify_opening_gap (matches favored_play in code). */
  const PREMARKET_PLAYBOOKS = {
    CALL_WALL_BREACH_SQUEEZE: {
      title: "Open above the call-gamma strike",
      play: "WATCH HOLD ABOVE CALL STRIKE",
      reading: "The indicative open is through the call-gamma strike. That is a location on the book, not proof that dealers must buy futures.",
      steps: [
"After 09:15, watch the first 3-minute candle relative to the call-gamma strike.",
"A hold above the strike with supportive tape can justify a defined-risk call structure — you confirm.",
"Invalidation: a close back below the call-gamma strike. Do not fade just because the label says squeeze.",
      ],
      caution: "No auto-execution. Do not sell naked calls because price is through the strike.",
    },
    SHORT_GAMMA_WALL_TEST: {
      title: "Open at the call-gamma strike",
      play: "WATCH THE CALL STRIKE",
      reading: "The open is touching the call-gamma concentration. A touch is not a squeeze and not a ceiling.",
      steps: [
"Watch whether the first continuous prints hold or reject at the call-gamma strike.",
"Do not invent a fade or a breakout until the hold/fail is clear.",
"Invalidation: a clean reclaim or a clean reject — size only after that print.",
      ],
      caution: "Map the strike first. No forced structure from the open alone.",
    },
    PUT_WALL_BREAKDOWN_CASCADE: {
      title: "Open below the put-gamma strike",
      play: "WATCH HOLD BELOW PUT STRIKE",
      reading: "The indicative open is through the put-gamma strike. That is a location, not a cascade that must continue.",
      steps: [
"After 09:15, watch the first 3-minute candle relative to the put-gamma strike.",
"A hold below the strike with supportive tape can justify a defined-risk put structure — you confirm.",
"Invalidation: a close back above the put-gamma strike.",
      ],
      caution: "Never sell naked puts. Do not buy the dip blindly under the strike.",
    },
    PUT_WALL_BREAKDOWN_TEST: {
      title: "Open at the put-gamma strike",
      play: "WATCH THE PUT STRIKE",
      reading: "The open is touching the put-gamma concentration. A touch is not a floor that dealers will defend.",
      steps: [
"Watch hold versus reclaim at the put-gamma strike in the first minutes after 09:15.",
"Do not invent a bounce or a breakdown until that print is clear.",
"Invalidation: a clean reclaim above the strike, or a clean extension below it.",
      ],
      caution: "Map the strike first. No forced structure from the open alone.",
    },
    GAP_UP_INTO_POS_GAMMA: {
      title: "Gap up above the call−put balance",
      play: "MAP ONLY — NO FADE",
      reading: "A large gap with spot above the flip on a call-heavy book is a location. It is not a reason to fade back to the prior close.",
      steps: [
"Do not sell the gap or buy puts for a fill just because the open is large.",
"Map distance to the call-gamma and put-gamma strikes; wait for a later hold/fail trigger.",
"If the gap stays unfilled, fighting it with put momentum is what the score path penalizes.",
      ],
      caution: "No fade from this regime alone. You confirm any later structure.",
    },
    GAP_UP_RUNAWAY: {
      title: "Large gap up inside the walls",
      play: "WATCH THE GAP",
      reading: "Gap ≥ 0.40% with the open still under the call-gamma strike. The gap is a print, not a dealer chase.",
      steps: [
"Watch whether the first continuous prints hold the open or fill toward prior close.",
"Defined-risk call structures only if the open holds; you confirm.",
"Invalidation: a reclaim of the prior close that fills the gap with expanding tape against the open.",
      ],
      caution: "Do not invent a 200-point expansion from the open label alone.",
    },
    GAP_DOWN_INTO_POS_GAMMA: {
      title: "Gap down while still above the balance",
      play: "MAP ONLY — NO BOUNCE",
      reading: "A large gap down with spot still above the flip is a location. It is not an automatic bounce to the prior close.",
      steps: [
"Do not buy the gap for a fill just because the book is call-heavy.",
"Map the put-gamma strike and wait for a later hold/fail trigger.",
"If the gap stays unfilled, fighting it with call momentum is what the score path penalizes.",
      ],
      caution: "No bounce from this regime alone. You confirm any later structure.",
    },
    GAP_DOWN_TRAP: {
      title: "Large gap down inside the walls",
      play: "WATCH THE GAP",
      reading: "Gap ≤ −0.40% with the open still above the put-gamma strike. The gap is a print, not a forced liquidation thesis.",
      steps: [
"Watch whether the first continuous prints hold the open or fill toward prior close.",
"Defined-risk put structures only if the open holds; you confirm.",
"Invalidation: a reclaim of the prior close that fills the gap with expanding tape against the open.",
      ],
      caution: "Do not invent a cascade from the open label alone.",
    },
    AUCTION_BALANCED: {
      title: "Flat open",
      play: "NO BOOK TRADE",
      reading: "Gap at or under ~0.15%. A flat open between the gamma strikes is a location, not a pin.",
      steps: [
"Let the first 15-minute range form before inventing direction.",
"No book-balance trade from the open alone.",
"Invalidation: a sustained break of the opening range with expanding volume.",
      ],
      caution: "Momentum follow-through is not assumed on a flat open.",
    },
    MODERATE_DRIFT: {
      title: "Moderate opening gap",
      play: "MAP ONLY",
      reading: "Gap between ~0.15% and 0.40% inside the walls. Mild drift, not institutional urgency.",
      steps: [
"Map the open versus flip and walls; wait for VWAP/tape alignment after 09:20.",
"Do not force a structure from the open label alone.",
"Invalidation: a later breach of the nearer gamma strike against your working thesis.",
      ],
      caution: "Map only until a clearer trigger prints.",
    },
  };

  const PREMARKET_PLAYBOOK_MORNING = {
    title: "Prior-session book (no open yet)",
    play: "MAP ONLY",
    reading: "Before the 09:08 print, the card shows yesterday’s sealed walls and flip. There is no indicative open to trade.",
    steps: [
"Read call-gamma, put-gamma, and flip distances from the prior close.",
"Do not invent a gap trade before discovery.",
"At ~09:08 the regime playbook replaces this card once the open locks.",
    ],
    caution: "Dhan stays dark for the open until the auction window. No auto-execution.",
  };

  const PREMARKET_PLAYBOOK_AWAITING = {
    title: "Awaiting indicative open",
    play: "SETUP ONLY",
    reading: "The cash auction has started or is matching, but the indicative open is not locked yet.",
    steps: [
"Watch for discovery at ~09:08 (Dhan day-open, or LTP after 09:08 if open is still 0).",
"Keep the prior-session walls as context only until is_discovered is true.",
"Do not stage a structure on a guessed open.",
    ],
    caution: "No trade from an undiscovered open.",
  };

  /** Live-bound specifics: same regimes, filled from pm open/walls/flip/gap. */
  const PREMARKET_PLAYBOOK_SPECIFICS = {
    CALL_WALL_BREACH_SQUEEZE: {
      reading: (c) =>
`Open ${c.openTxt} is through CW ${c.cwTxt} (${c.distCw}). Flip ${c.flipTxt} (${c.distFlip}). Location on the book — not a dealer squeeze.`,
      steps: (c) =>[
`After 09:15, watch the first 3-minute candle vs CW ${c.cwTxt}.`,
`A hold above ${c.cwTxt} with supportive tape can justify a defined-risk call structure — you confirm.`,
`Invalidation: a close back below ${c.cwTxt}. Do not fade because the label says squeeze.`,
      ],
      structure: (c) =>
`Candidate only after hold above ${c.cwTxt}: defined-risk call structure. Short strike (if any) beyond the call concentration, never on the magnet. Lot and max loss before stage.`,
      invalidation: (c) =>`Close back below CW ${c.cwTxt}.`,
    },
    SHORT_GAMMA_WALL_TEST: {
      reading: (c) =>
`Open ${c.openTxt} is at CW ${c.cwTxt} (${c.distCw}). Flip ${c.flipTxt}. A touch is not a squeeze and not a ceiling.`,
      steps: (c) =>[
`Watch whether the first continuous prints hold or reject at ${c.cwTxt}.`,
`Do not invent a fade or a breakout until that hold/fail is clear.`,
`Size only after a clean reclaim above or reject below ${c.cwTxt}.`,
      ],
      structure: (c) =>`No structure from the touch alone. Map ${c.cwTxt} first; stage only after hold/fail.`,
      invalidation: (c) =>`Clean reclaim above or reject below CW ${c.cwTxt}.`,
    },
    PUT_WALL_BREAKDOWN_CASCADE: {
      reading: (c) =>
`Open ${c.openTxt} is through PW ${c.pwTxt} (${c.distPw}). Flip ${c.flipTxt} (${c.distFlip}). Location — not a cascade that must continue.`,
      steps: (c) =>[
`After 09:15, watch the first 3-minute candle vs PW ${c.pwTxt}.`,
`A hold below ${c.pwTxt} with supportive tape can justify a defined-risk put structure — you confirm.`,
`Invalidation: a close back above ${c.pwTxt}.`,
      ],
      structure: (c) =>
`Candidate only after hold below ${c.pwTxt}: defined-risk put structure. Never sell naked puts. Lot and max loss before stage.`,
      invalidation: (c) =>`Close back above PW ${c.pwTxt}.`,
    },
    PUT_WALL_BREAKDOWN_TEST: {
      reading: (c) =>
`Open ${c.openTxt} is at PW ${c.pwTxt} (${c.distPw}). Flip ${c.flipTxt}. A touch is not a floor dealers will defend.`,
      steps: (c) =>[
`Watch hold versus reclaim at ${c.pwTxt} in the first minutes after 09:15.`,
`Do not invent a bounce or a breakdown until that print is clear.`,
`Invalidation: clean reclaim above ${c.pwTxt}, or clean extension below it.`,
      ],
      structure: (c) =>`No structure from the touch alone. Map ${c.pwTxt} first; stage only after hold/fail.`,
      invalidation: (c) =>`Clean reclaim above or extension below PW ${c.pwTxt}.`,
    },
    GAP_UP_INTO_POS_GAMMA: {
      reading: (c) =>
`Open ${c.openTxt} is ${c.gapTxt} from prior ${c.prevTxt}, above flip ${c.flipTxt} (${c.distFlip}). CW ${c.cwTxt}, PW ${c.pwTxt}. Location only — not a fade.`,
      steps: (c) =>[
`Do not sell the gap or buy puts for a fill back to ${c.prevTxt}.`,
`Map CW ${c.cwTxt} (${c.distCw}) and PW ${c.pwTxt} (${c.distPw}); wait for a later hold/fail.`,
`If the gap stays unfilled, fighting it with put momentum is what the score path penalizes.`,
      ],
      structure: (c) =>
`No structure from this regime. Any later defined-risk idea uses CW ${c.cwTxt} / PW ${c.pwTxt} as map, not as a fade target to ${c.prevTxt}.`,
      invalidation: (c) =>
`A later clean hold/fail at CW ${c.cwTxt} or PW ${c.pwTxt} — not a reclaim of ${c.prevTxt} alone.`,
    },
    GAP_UP_RUNAWAY: {
      reading: (c) =>
`Open ${c.openTxt} is ${c.gapTxt} from prior ${c.prevTxt}, still under CW ${c.cwTxt} (${c.distCw}). Gap is a print, not a dealer chase.`,
      steps: (c) =>[
`Watch whether the first continuous prints hold ${c.openTxt} or fill toward ${c.prevTxt}.`,
`Defined-risk call structures only if the open holds — you confirm.`,
`Invalidation: a reclaim of ${c.prevTxt} that fills the gap with expanding tape against the open.`,
      ],
      structure: (c) =>
`Candidate only if ${c.openTxt} holds: defined-risk call structure. Cap expectations vs CW ${c.cwTxt}; do not invent a runaway from the label.`,
      invalidation: (c) =>`Reclaim of prior close ${c.prevTxt} that fills the gap against the open.`,
    },
    GAP_DOWN_INTO_POS_GAMMA: {
      reading: (c) =>
`Open ${c.openTxt} is ${c.gapTxt} from prior ${c.prevTxt}, still above flip ${c.flipTxt} (${c.distFlip}). CW ${c.cwTxt}, PW ${c.pwTxt}. Not an automatic bounce.`,
      steps: (c) =>[
`Do not buy the gap for a fill back to ${c.prevTxt} just because the book is call-heavy.`,
`Map PW ${c.pwTxt} (${c.distPw}); wait for a later hold/fail.`,
`If the gap stays unfilled, fighting it with call momentum is what the score path penalizes.`,
      ],
      structure: (c) =>
`No structure from this regime. Any later idea uses PW ${c.pwTxt} / flip ${c.flipTxt} as map, not as a bounce target to ${c.prevTxt}.`,
      invalidation: (c) =>
`A later clean hold/fail at PW ${c.pwTxt} or CW ${c.cwTxt} — not a reclaim of ${c.prevTxt} alone.`,
    },
    GAP_DOWN_TRAP: {
      reading: (c) =>
`Open ${c.openTxt} is ${c.gapTxt} from prior ${c.prevTxt}, still above PW ${c.pwTxt} (${c.distPw}). Gap is a print, not a forced liquidation.`,
      steps: (c) =>[
`Watch whether the first continuous prints hold ${c.openTxt} or fill toward ${c.prevTxt}.`,
`Defined-risk put structures only if the open holds — you confirm.`,
`Invalidation: a reclaim of ${c.prevTxt} that fills the gap with expanding tape against the open.`,
      ],
      structure: (c) =>
`Candidate only if ${c.openTxt} holds: defined-risk put structure. Floor map is PW ${c.pwTxt}; do not invent a cascade from the label.`,
      invalidation: (c) =>`Reclaim of prior close ${c.prevTxt} that fills the gap against the open.`,
    },
    AUCTION_BALANCED: {
      reading: (c) =>
`Open ${c.openTxt} is flat (${c.gapTxt}) vs prior ${c.prevTxt}. CW ${c.cwTxt}, PW ${c.pwTxt}, flip ${c.flipTxt}. Location, not a pin.`,
      steps: (c) =>[
`Let the first 15-minute range form around ${c.openTxt} before inventing direction.`,
`No book-balance trade from the open alone.`,
`Invalidation: a sustained break of the opening range with expanding volume toward CW ${c.cwTxt} or PW ${c.pwTxt}.`,
      ],
      structure: (c) =>`No structure from the flat open. Wait for an opening-range break relative to ${c.openTxt}.`,
      invalidation: (c) =>`Sustained opening-range break with expanding volume away from ${c.openTxt}.`,
    },
    MODERATE_DRIFT: {
      reading: (c) =>
`Open ${c.openTxt} is a moderate gap (${c.gapTxt}) from ${c.prevTxt}. CW ${c.cwTxt}, PW ${c.pwTxt}, flip ${c.flipTxt}. Mild drift, not urgency.`,
      steps: (c) =>[
`Map ${c.openTxt} vs flip ${c.flipTxt} (${c.distFlip}); wait for VWAP/tape alignment after 09:20.`,
`Do not force a structure from the open label alone.`,
`Invalidation: a later breach of the nearer gamma strike (${c.cwTxt} / ${c.pwTxt}) against your working thesis.`,
      ],
      structure: (c) =>`Map only until a clearer trigger. Nearest walls: CW ${c.cwTxt}, PW ${c.pwTxt}.`,
      invalidation: (c) =>`Breach of nearer gamma strike (CW ${c.cwTxt} or PW ${c.pwTxt}) against the thesis.`,
    },
    MORNING: {
      reading: (c) =>
`Prior close ${c.prevTxt}. Sealed book: CW ${c.cwTxt}, PW ${c.pwTxt}, flip ${c.flipTxt}. No indicative open yet.`,
      steps: (c) =>[
`Read distances from prior close ${c.prevTxt} to CW ${c.cwTxt} and PW ${c.pwTxt}.`,
`Do not invent a gap trade before discovery.`,
`At ~09:08 the regime-specific map replaces this once the open locks.`,
      ],
      structure: () =>"No structure before discovery.",
      invalidation: () =>"N/A until the indicative open locks.",
    },
    AWAITING: {
      reading: (c) =>
`Auction in progress. Prior close ${c.prevTxt}; sealed CW ${c.cwTxt}, PW ${c.pwTxt}, flip ${c.flipTxt}. Open not locked.`,
      steps: (c) =>[
`Watch for discovery at ~09:08 (Dhan day-open, or LTP after 09:08 if open is still 0).`,
`Keep CW ${c.cwTxt} / PW ${c.pwTxt} as context only until is_discovered is true.`,
`Do not stage a structure on a guessed open.`,
      ],
      structure: () =>"No structure on an undiscovered open.",
      invalidation: () =>"N/A until discovery.",
    },
  };

  function _pmInr(v) {
    const n = Number(v || 0);
    return n >0
      ? `₹${n.toLocaleString( "en-IN", { maximumFractionDigits: 0 })}`
      : "unavailable";
  }

  function _pmDist(from, to, label) {
    const a = Number(from || 0);
    const b = Number(to || 0);
    if (!(a >0 && b >0)) return`n/a vs ${label}`;
    const d = a - b;
    return`${d >= 0 ? "+": ""}${d.toFixed(0)} pts vs ${label}`;
  }

  function playbookCtx(pm, discovered) {
    const open = discovered ? Number(pm && pm.discovered_spot || 0) : 0;
    const prev = Number(pm && pm.prev_close || 0);
    const cw = Number(pm && pm.call_wall || 0);
    const pw = Number(pm && pm.put_wall || 0);
    const flip = Number(pm && pm.gamma_flip || 0);
    const gapPts = discovered ? Number(pm && pm.gap_pts || 0) : 0;
    const gapPct = discovered ? Number(pm && pm.gap_pct || 0) : 0;
    const sign = gapPts >= 0 ? "+": "";
    return {
      discovered: Boolean(discovered),
      open,
      prev,
      cw,
      pw,
      flip,
      openTxt: open >0 ? _pmInr(open) : "—",
      prevTxt: prev >0 ? _pmInr(prev) : "—",
      cwTxt: _pmInr(cw),
      pwTxt: _pmInr(pw),
      flipTxt: _pmInr(flip),
      gapTxt: discovered
        ? `${sign}${gapPts.toFixed(1)} pts (${sign}${gapPct.toFixed(2)}%)`
        : "awaiting discovery",
      distCw: _pmDist(open || prev, cw, "CW"),
      distPw: _pmDist(open || prev, pw, "PW"),
      distFlip: _pmDist(open || prev, flip, "flip"),
    };
  }

  function _pmCall(x, ctx, fallback) {
    if (typeof x === "function") return x(ctx);
    if (x != null) return x;
    return fallback;
  }

  function preMarketPlaybookFor(pm, discovered) {
    if (!discovered) {
      if (pm && pm.is_morning_briefing) return PREMARKET_PLAYBOOK_MORNING;
      return PREMARKET_PLAYBOOK_AWAITING;
    }
    const key = String((pm && pm.gap_regime) || "").toUpperCase();
    return PREMARKET_PLAYBOOKS[key] || {
      title: key || "Opening map",
      play: (pm && pm.favored_play) || "MAP ONLY",
      reading: (pm && (pm.regime_briefing || pm.briefing)) || "Locate the open on the book. Confirm before any structure.",
      steps: [
"Read the favored play on the card.",
"Confirm any structure yourself — the app does not auto-execute.",
      ],
      caution: "Decision support only.",
    };
  }

  function preMarketSpecificsFor(pm, discovered, ctx) {
    let key;
    if (!discovered) {
      key = pm && pm.is_morning_briefing ? "MORNING": "AWAITING";
    } else {
      key = String((pm && pm.gap_regime) || "").toUpperCase();
    }
    const spec = PREMARKET_PLAYBOOK_SPECIFICS[key];
    if (!spec) {
      return {
        reading: discovered
          ? `Open ${ctx.openTxt}, gap ${ctx.gapTxt}, CW ${ctx.cwTxt}, PW ${ctx.pwTxt}, flip ${ctx.flipTxt}.`
          : `Prior ${ctx.prevTxt}; CW ${ctx.cwTxt}, PW ${ctx.pwTxt}, flip ${ctx.flipTxt}.`,
        steps: [ "Use the generic thesis above with these live levels.", "You confirm any structure."],
        structure: "Map only until a clearer trigger.",
        invalidation: "Confirm against the live walls before sizing.",
      };
    }
    return {
      reading: _pmCall(spec.reading, ctx, ""),
      steps: _pmCall(spec.steps, ctx, []) || [],
      structure: _pmCall(spec.structure, ctx, ""),
      invalidation: _pmCall(spec.invalidation, ctx, ""),
    };
  }

  function renderOpeningWatchHtml(watch, { marginTop ="10px"} = {}) {
    if (!watch || typeof watch !== "object") return"";
    const status = String(watch.status || "UNAVAILABLE").toUpperCase();
    if (status === "UNAVAILABLE") return"";
    const side = String(watch.side_hint || "NONE").toUpperCase();
    const statusClr = status === "STAGED"? "var(--warn)": "var(--ink-mute)";
    const sideBadge = side === "NONE"
      ? `<span style="font-size:0.65rem;color:var(--ink-faint);background:var(--surface-3);padding:1px 6px;border-radius:4px;border:1px solid var(--line);font-family:var(--mono)">MAP</span>`
      : `<span style="font-size:0.65rem;color:var(--spark);background:var(--surface-3);padding:1px 6px;border-radius:4px;border:1px solid var(--line);font-family:var(--mono)">${side}</span>`;
    const struct = watch.structure;
    const sharedGamma = !!(watch.map_strip && watch.map_strip.shared_gamma);
    let structHtml;
    if (struct && struct.buy_strike != null) {
      const ready = struct.structure_ready === true || struct.premium_note === "priced";
      const debit = ready && struct.net_debit_pts != null
        ? ` · debit ~${Number(struct.net_debit_pts).toFixed(1)} pts`
        : " · premiums unpriced — not a ready debit card";
      const maxLoss = struct.max_loss_inr != null
        ? ` · max loss ~₹${Number(struct.max_loss_inr).toLocaleString( "en-IN")}`
        : "";
      const readyBadge = ready
        ? `<span style="font-size:0.65rem;color:var(--go);background:var(--surface-3);padding:1px 6px;border-radius:4px;border:1px solid var(--line);font-family:var(--mono);margin-left:6px">PRICED</span>`
        : `<span style="font-size:0.65rem;color:var(--warn);background:var(--surface-3);padding:1px 6px;border-radius:4px;border:1px solid var(--line);font-family:var(--mono);margin-left:6px">UNPRICED</span>`;
      let tgtLine ="";
      if (struct.target_spot != null) {
        const ts = Number(struct.target_spot).toLocaleString( "en-IN", { maximumFractionDigits: 1 });
        const buyT = struct.target_buy_pts != null
          ? ` · long ${Number(struct.buy_strike).toFixed(0)} target ~₹${Number(struct.target_buy_pts).toFixed(1)}`
          : " · long premium unpriced";
        const netT = struct.target_net_pts != null
          ? ` · vertical ~₹${Number(struct.target_net_pts).toFixed(1)}`
          : "";
        tgtLine =`<div style="margin-top:4px">Target spot ~₹${ts}${buyT}${netT}</div>
          <div style="font-size:0.72rem;color:var(--ink-faint);margin-top:2px">${struct.target_note || "Illustrative target — not a Trade Idea T1."}</div>`;
      }
      structHtml =`<div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Structure (illustrative)</b>${readyBadge}
        <div>${struct.name || "Debit vertical"} — long ${Number(struct.buy_strike).toFixed(0)} / short ${Number(struct.short_strike).toFixed(0)} ${struct.side || ""}${debit}${maxLoss}</div>
        <div style="font-size:0.74rem;color:var(--ink-mute);margin-top:4px">${plainChrome(struct.rationale) || struct.rationale || ""}</div>
        ${tgtLine}
        <div style="font-size:0.72rem;color:var(--ink-faint);margin-top:2px">${struct.expiry_note || ""}</div>
      </div>`;
    } else {
      const mapNote = sharedGamma
        ? "Shared gamma strike — map only; no squeeze/cascade structure from equal walls."
        : "Map only — no structure candidate from the auction print.";
      structHtml =`<div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Structure</b>
        <div>${mapNote}</div></div>`;
    }
    const f5 = watch.first_5m_estimate;
    let f5Html;
    if (f5 && f5.high != null && f5.low != null) {
      const hi = Number(f5.high).toLocaleString( "en-IN", { maximumFractionDigits: 1 });
      const lo = Number(f5.low).toLocaleString( "en-IN", { maximumFractionDigits: 1 });
      const sig = f5.sigma_pts != null ? Number(f5.sigma_pts).toFixed(1) : "—";
      f5Html =`<div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Est. first 5m range</b>
        <div style="font-family:var(--mono)">Est. 5m high ~ ₹${hi} · low ~ ₹${lo} <span style="color:var(--ink-faint)">(±1σ IV · σ=${sig})</span></div>
        <div style="font-size:0.72rem;color:var(--ink-faint);margin-top:2px">${f5.note || "Opening-noise estimate — not a target."}</div>
      </div>`;
    } else {
      f5Html =`<div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Est. first 5m range</b>
        <div style="color:var(--ink-mute)">5m range unavailable — no IV.</div></div>`;
    }
    const hist = watch.history;
    let histHtml ="";
    if (hist && Number(hist.n) >0) {
      const hr = hist.hold_rate != null ? `${(100 * Number(hist.hold_rate)).toFixed(0)}%`: "—";
      const eff = hist.mean_eff != null ? Number(hist.mean_eff).toFixed(0) : "—";
      const conf = String(hist.confidence || "LOW");
      histHtml =`<div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Same regime history</b>
        <div style="font-family:var(--mono);font-size:0.74rem">Last ${hist.n}: hold ${hr} · mean eff ${eff} · ${conf}</div>
        <div style="font-size:0.72rem;color:var(--ink-faint);margin-top:2px">${hist.note || ""}</div>
      </div>`;
    } else if (hist) {
      histHtml =`<div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Same regime history</b>
        <div style="color:var(--ink-mute);font-size:0.74rem">No scored paths yet for this regime.</div></div>`;
    }
    return`
      <div class="pm-opening-watch"data-status="${status}"style="margin:${marginTop} 0 10px 0;background:var(--surface-2);padding:10px 12px;border-radius:8px;border:1px solid var(--line)">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:8px">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span style="font-size:0.72rem;font-weight:750;color:var(--warn);text-transform:uppercase">Staged opening watch</span>
            <span style="font-size:0.65rem;font-weight:700;color:${statusClr};background:var(--surface-3);padding:1px 6px;border-radius:4px;border:1px solid var(--line);font-family:var(--mono)">${status}</span>
            ${sideBadge}
          </div>
          <span style="font-size:0.7rem;color:var(--ink-mute);font-family:var(--mono)">${watch.open_txt || ""}</span>
        </div>
        <div style="font-size:0.78rem;line-height:1.55;color:var(--ink)">
          <div style="margin-bottom:6px;font-weight:650">${plainChrome(watch.title) || watch.title || ""}</div>
          <div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Trigger</b><div>${plainChrome(watch.trigger) || watch.trigger || ""}</div></div>
          <div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Invalidation</b><div>${plainChrome(watch.invalidation) || watch.invalidation || ""}</div></div>
          ${f5Html}
          ${histHtml}
          ${structHtml}
          <div style="font-size:0.74rem;color:var(--warn);border-top:1px solid var(--line);padding-top:8px">${watch.confirm_after || ""}</div>
          <div style="font-size:0.72rem;color:var(--ink-mute);margin-top:4px">${watch.caution || ""}</div>
        </div>
      </div>`;
  }

  function renderPreMarketPlaybookHtml(pm, discovered, { openAttr ="", marginTop ="10px"} = {}) {
    const book = preMarketPlaybookFor(pm, discovered);
    const ctx = playbookCtx(pm, discovered);
    const spec = preMarketSpecificsFor(pm, discovered, ctx);
    const regimeKey = discovered ? String(pm.gap_regime || "MAP") : (pm.is_morning_briefing ? "MORNING": "AWAITING");
    const genericSteps = (book.steps || []).map((s) =>`<li style="margin:0 0 4px 0">${s}</li>`).join( "");
    const specificSteps = (spec.steps || []).map((s) =>`<li style="margin:0 0 4px 0">${s}</li>`).join( "");
    const mapStrip =`
      <div style="display:flex;flex-wrap:wrap;gap:6px 12px;margin:0 0 8px;font-size:0.7rem;font-family:var(--mono);color:var(--ink-mute)">
        ${discovered ? `<span>Open <b style="color:var(--ink)">${ctx.openTxt}</b></span>
        <span>Gap <b style="color:var(--ink)">${ctx.gapTxt}</b></span>`: `<span>Prior <b style="color:var(--ink)">${ctx.prevTxt}</b></span>`}
        <span>CW <b style="color:var(--ink)">${ctx.cwTxt}</b></span>
        <span>PW <b style="color:var(--ink)">${ctx.pwTxt}</b></span>
        <span>Flip <b style="color:var(--ink)">${ctx.flipTxt}</b></span>
      </div>`;
    return`
      <details class="collapsible-matrix pm-playbook"data-regime="${regimeKey}"ontoggle="window._pmPlaybookOpen = this.open"style="margin:${marginTop} 0 10px 0;background:var(--surface-2);padding:10px 12px;border-radius:8px;border:1px solid var(--line)"${openAttr}>
        <summary style="display:flex;justify-content:space-between;align-items:center;cursor:pointer;list-style:none;user-select:none;outline:none">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
            <span class="matrix-chevron"style="color:var(--spark);font-size:0.72rem;display:inline-block;transition:transform 0.2s">▼</span>
            <span style="font-size:0.72rem;font-weight:750;color:var(--spark);text-transform:uppercase">Playbook</span>
            <span style="font-size:0.72rem;font-weight:700;color:var(--ink)">${book.title}</span>
            <span style="font-size:0.65rem;color:var(--ink-faint);background:var(--surface-3);padding:1px 6px;border-radius:4px;border:1px solid var(--line);font-family:var(--mono)">${regimeKey}</span>
          </div>
          <span style="font-size:0.7rem;color:var(--spark);font-weight:700">${book.play}</span>
        </summary>
        <div style="margin-top:10px;font-size:0.78rem;line-height:1.55;color:var(--ink)">
          <div style="margin-bottom:12px;padding-bottom:10px;border-bottom:1px solid var(--line)">
            <b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem;letter-spacing:0.04em">Generic thesis</b>
            <div style="margin-top:6px;margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Reading</b><div>${book.reading}</div></div>
            <div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Steps</b><ol style="margin:4px 0 0 18px;padding:0">${genericSteps}</ol></div>
            <div style="font-size:0.74rem;color:var(--warn)">${book.caution}</div>
          </div>
          <div>
            <b style="color:var(--spark);text-transform:uppercase;font-size:0.64rem;letter-spacing:0.04em">Today’s map</b>
            ${mapStrip}
            <div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Reading</b><div>${spec.reading}</div></div>
            <div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Steps</b><ol style="margin:4px 0 0 18px;padding:0">${specificSteps}</ol></div>
            <div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Structure</b><div>${spec.structure}</div></div>
            <div style="margin-bottom:8px"><b style="color:var(--ink-mute);text-transform:uppercase;font-size:0.64rem">Invalidation</b><div>${spec.invalidation}</div></div>
            <div style="font-size:0.74rem;color:var(--warn);border-top:1px solid var(--line);padding-top:8px">${book.caution}</div>
          </div>
        </div>
      </details>`;
  }

  // -------------------------------------------------------------------------
  // Web Audio Synthesizer & Auto-Unlock on First User Interaction
  // -------------------------------------------------------------------------
  function initAudioContext() {
    if (!state.audioCtx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      if (AudioCtx) {
        state.audioCtx = new AudioCtx();
      }
    }
    if (state.audioCtx && state.audioCtx.state === "suspended") {
      state.audioCtx.resume().catch(() => { });
    }
    return state.audioCtx;
  }

  // Auto-unlock Web Audio on first user interaction anywhere on the page
  const audioUnlockEvents = [ "click", "keydown", "touchstart", "pointerdown"];
  function flushPendingAlertBells() {
    if (state.pendingAlertBell && (Date.now() - state.pendingAlertBellTime < 30000)) {
      state.pendingAlertBell = false;
      playTraderBellRing();
    }
    if (state.pendingTwinTempleBell && (Date.now() - state.pendingTwinTempleBellTime < 30000)) {
      state.pendingTwinTempleBell = false;
      playTwinTempleBell();
    }
    if (state.pendingStrikeSrWhistle && (Date.now() - state.pendingStrikeSrWhistleTime < 30000)) {
      state.pendingStrikeSrWhistle = false;
      // Stamp cooldown only when audio actually starts (Bugbot: suspended miss
      // was burning the shared 3-min alert window with no sound).
      if (playStrikeSrWhistle()) {
        state.lastAlertSoundTime = Date.now();
      }
    }
  }

  function handleFirstInteractionUnlock() {
    const ctx = initAudioContext();
    if (ctx) {
      ctx.resume().then(() =>flushPendingAlertBells()).catch(() => { });

      if (ctx.state === "running") {
        audioUnlockEvents.forEach((evt) => {
          window.removeEventListener(evt, handleFirstInteractionUnlock, { capture: true });
        });
      }
    }
    // Browser Notification permission (wall-chase cross-index) — after audio unlock.
    ensureNotificationPermission();
  }
  audioUnlockEvents.forEach((evt) => {
    window.addEventListener(evt, handleFirstInteractionUnlock, { capture: true, passive: true });
  });

  function playAudioTone(freq, type ="sine", duration = 0.25) {
    if (!state.soundEnabled) return;
    try {
      const audioCtx = initAudioContext();
      if (!audioCtx) return;
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.type = type;
      osc.frequency.setValueAtTime(freq, audioCtx.currentTime);
      gain.gain.setValueAtTime(0.12, audioCtx.currentTime);
      gain.gain.exponentialRampToValueAtTime(0.001, audioCtx.currentTime + duration);
      osc.connect(gain);
      gain.connect(audioCtx.destination);
      osc.start();
      osc.stop(audioCtx.currentTime + duration);
    } catch (e) { }
  }

  function playSuccessChime() {
    playAudioTone(523.25, "sine", 0.15); // C5
    setTimeout(() =>playAudioTone(659.25, "sine", 0.25), 120); // E5
  }

  function playCautionChime() {
    playAudioTone(370.0, "triangle", 0.2); // F#4
    setTimeout(() =>playAudioTone(311.13, "triangle", 0.3), 150); // Eb4
  }

  /**
   * Indian puja ghanti (hand bell) — bright brass ting with clapper attack.
   * strikes=1 → tape alert; strikes=2 → wall-chase twin ting (aarti style).
   */
  function playIndiaTempleBell(strikes = 1, force = false) {
    if (!force && !state.alertBellEnabled) return;
    try {
      const ctx = initAudioContext();
      if (!ctx) return;
      if (ctx.state === "suspended") {
        if (force) {
          ctx.resume().then(() =>playIndiaTempleBell(strikes, true)).catch(() => { });
        } else {
          state.pendingAlertBell = true;
          state.pendingAlertBellTime = Date.now();
          if (strikes >= 2) {
            state.pendingTwinTempleBell = true;
            state.pendingTwinTempleBellTime = Date.now();
          }
          ctx.resume().catch(() => { });
        }
        return;
      }

      // Small brass puja ghanti — bright fundamental ~G5/A5, inharmonic shimmer
      const f0 = 784.0; // G5
      const partials = [
        { ratio: 1.00, gain: 0.48, decay: 2.8, type: "sine"},
        { ratio: 2.01, gain: 0.28, decay: 2.2, type: "sine"},
        { ratio: 2.76, gain: 0.18, decay: 1.7, type: "sine"}, // inharmonic
        { ratio: 3.42, gain: 0.12, decay: 1.3, type: "triangle"},
        { ratio: 4.15, gain: 0.08, decay: 1.0, type: "sine"},
        { ratio: 5.40, gain: 0.05, decay: 0.7, type: "sine"},
        { ratio: 6.80, gain: 0.03, decay: 0.45, type: "sine"},
      ];
      const nStrikes = Math.max(1, Math.min(2, Number(strikes) || 1));
      // Puja aarti spacing — quick double ting
      const strikeAt = nStrikes >= 2 ? [0.0, 0.28] : [0.0];

      strikeAt.forEach((at) => {
        const t0 = ctx.currentTime + at;

        // Clapper / tongue strike (short noise burst)
        try {
          const dur = 0.035;
          const buf = ctx.createBuffer(1, Math.max(1, Math.floor(ctx.sampleRate * dur)), ctx.sampleRate);
          const data = buf.getChannelData(0);
          for (let i = 0; i < data.length; i += 1) {
            data[i] = (Math.random() * 2 - 1) * (1 - i / data.length);
          }
          const noise = ctx.createBufferSource();
          noise.buffer = buf;
          const bp = ctx.createBiquadFilter();
          bp.type ="bandpass";
          bp.frequency.setValueAtTime(2400, t0);
          bp.Q.setValueAtTime(4.5, t0);
          const ng = ctx.createGain();
          ng.gain.setValueAtTime(0.0001, t0);
          ng.gain.linearRampToValueAtTime(0.35, t0 + 0.002);
          ng.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.04);
          noise.connect(bp);
          bp.connect(ng);
          ng.connect(ctx.destination);
          noise.start(t0);
          noise.stop(t0 + dur + 0.02);
        } catch (e) { /* noise optional */ }

        partials.forEach((p) => {
          const osc = ctx.createOscillator();
          const g = ctx.createGain();
          osc.type = p.type || "sine";
          osc.frequency.setValueAtTime(f0 * p.ratio, t0);
          // Tiny pitch dip on strike (metal give)
          osc.frequency.exponentialRampToValueAtTime(f0 * p.ratio * 0.997, t0 + 0.04);
          g.gain.setValueAtTime(0.0001, t0);
          g.gain.linearRampToValueAtTime(p.gain, t0 + 0.004);
          g.gain.exponentialRampToValueAtTime(0.0001, t0 + p.decay);
          osc.connect(g);
          g.connect(ctx.destination);
          osc.start(t0);
          osc.stop(t0 + p.decay + 0.05);
        });
      });
    } catch (e) {
      console.warn( "Error synthesizing India puja bell: ", e);
    }
  }

  // Tape / general alert bell — Indian puja ghanti (single ting)
  function playTraderBellRing() {
    playIndiaTempleBell(1);
  }

  function isAudioEnabled() {
    return Boolean(state.soundEnabled && state.sentinelSoundEnabled && state.alertBellEnabled);
  }

  function updateAudioUI() {
    const btn = document.getElementById( "sidebar-audio-toggle");
    if (!btn) return;
    const enabled = isAudioEnabled();
    btn.textContent = enabled ? "Audio: ON": "Audio: MUTE";
    btn.classList.toggle( "active", enabled);
    btn.classList.toggle( "muted", !enabled);
  }

  function setAllAudioEnabled(enabled) {
    state.soundEnabled = enabled;
    state.sentinelSoundEnabled = enabled;
    state.alertBellEnabled = enabled;
    localStorage.setItem( "cubera_audio_muted", (!enabled).toString());
    if (!enabled) stopGammaBlastAudio();
    updateAudioUI();
  }

  window.toggleAudio = function () {
    const next = !isAudioEnabled();
    setAllAudioEnabled(next);
    showToast( `Audio ${next ? "ENABLED": "MUTED"}`, next ? "": "");
  };

  // Keep old names pointing at the single master toggle.
  window.toggleAlertBell = window.toggleAudio;
  window.toggleSentinelSound = window.toggleAudio;
  window.toggleAudioChimes = window.toggleAudio;

  window.testAlertBell = function () {
    initAudioContext();
    playIndiaTempleBell(1, true);
    showToast( "Auditioning Indian puja ghanti (alert)", "");
  };

  /** Twin puja-ghanti tings — cross-index wall-chase CALL/PUT WATCH. */
  function playTwinTempleBell(force = false) {
    playIndiaTempleBell(2, force);
  }

  window.testTwinTempleBell = function () {
    initAudioContext();
    playTwinTempleBell(true);
    showToast( "Auditioning twin Indian puja ghanti (wall-chase)", "");
  };

  /**
   * Strike S/R recommendation whistle — short rising peep then held chirp.
   * Distinct from temple bells (tape / wall-chase) and blast siren.
   * Returns true only when oscillators are started (not when queued pending).
   */
  function playStrikeSrWhistle(force = false) {
    if (!force && !(state.soundEnabled && state.alertBellEnabled)) return false;
    try {
      const ctx = initAudioContext();
      if (!ctx) return false;
      if (ctx.state === "suspended") {
        if (force) {
          ctx.resume().then(() =>playStrikeSrWhistle(true)).catch(() => { });
        } else {
          // Mirror temple-bell: queue until first gesture unlocks AudioContext.
          state.pendingStrikeSrWhistle = true;
          state.pendingStrikeSrWhistleTime = Date.now();
          ctx.resume().catch(() => { });
        }
        return false;
      }
      const t0 = ctx.currentTime;
      const master = ctx.createGain();
      master.gain.setValueAtTime(0.0001, t0);
      master.gain.exponentialRampToValueAtTime(0.18, t0 + 0.04);
      master.gain.setValueAtTime(0.16, t0 + 0.55);
      master.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.95);
      master.connect(ctx.destination);

      // Rising sweep (whistle attack)
      const osc = ctx.createOscillator();
      osc.type ="sine";
      osc.frequency.setValueAtTime(1400, t0);
      osc.frequency.exponentialRampToValueAtTime(2400, t0 + 0.18);
      osc.frequency.setValueAtTime(2400, t0 + 0.18);
      // Light vibrato on the hold
      const lfo = ctx.createOscillator();
      lfo.type ="sine";
      lfo.frequency.setValueAtTime(6.5, t0);
      const lfoGain = ctx.createGain();
      lfoGain.gain.setValueAtTime(18, t0);
      lfo.connect(lfoGain);
      lfoGain.connect(osc.frequency);

      // Soft air / edge so it reads as a whistle, not a pure tone
      const air = ctx.createOscillator();
      air.type ="triangle";
      air.frequency.setValueAtTime(4800, t0);
      const airGain = ctx.createGain();
      airGain.gain.setValueAtTime(0.0001, t0);
      airGain.gain.exponentialRampToValueAtTime(0.035, t0 + 0.05);
      airGain.gain.exponentialRampToValueAtTime(0.0001, t0 + 0.9);

      osc.connect(master);
      air.connect(airGain);
      airGain.connect(master);
      osc.start(t0);
      lfo.start(t0);
      air.start(t0);
      osc.stop(t0 + 1.0);
      lfo.stop(t0 + 1.0);
      air.stop(t0 + 1.0);
      return true;
    } catch (e) {
      console.warn( "Error synthesizing Strike S/R whistle: ", e);
      return false;
    }
  }

  window.testStrikeSrWhistle = function () {
    initAudioContext();
    playStrikeSrWhistle(true);
    showToast( "Auditioning Strike S/R recommendation whistle", "");
  };

  const ALERT_BELL_COOLDOWN_MS = 180000; // 3 min shared — stops all-day scenario flaps
  const WALL_CHASE_BELL_COOLDOWN_MS = 600000; // 10 min per index
  const WALL_CHASE_OFF_CLEAR_MS = 180000; // must stay off 3m before re-arm

  function ensureNotificationPermission() {
    if (typeof Notification === "undefined") return Promise.resolve( "unsupported");
    if (Notification.permission === "granted") return Promise.resolve( "granted");
    if (Notification.permission === "denied") return Promise.resolve( "denied");
    try {
      return Notification.requestPermission();
    } catch (e) {
      return Promise.resolve( "denied");
    }
  }

  function wallChaseNotifyFingerprint(w) {
    // Side+stance only — stretch/n_events/zone flap every poll and re-armed the bell all day.
    return [String(w.side || ""), String(w.stance || "")].join( "|");
  }

  function wallChaseStretchSummary(w) {
    const st = (w && w.stretch) || {};
    const run = st.run_pts != null ? `${st.run_pts} pts run`: "";
    const pot = st.potential_stretch_pts != null
      ? `potential ${st.potential_stretch_pts} pts (+1 step)`
      : "";
    const next = st.next_map_strike
      ? `next map ${Number(st.next_map_strike).toLocaleString( "en-IN")}`
      : "";
    return [run, next, pot].filter(Boolean).join(" · ");
  }

  function showWallChaseBrowserNotification(w) {
    if (typeof Notification === "undefined" || Notification.permission !== "granted") return;
    const sym = String(w.symbol || "").toUpperCase();
    const stance = String(w.stance || "WATCH");
    const side = String(w.side || "");
    const n = Number(w.n_events || 0);
    const score = Number(w.signal_score || 0);
    const zone = String(w.zone || "").replace(/_/g, " ");
    const title =`${sym} · ${stance}`;
    const body = [
      side ? `Wall chase ${side} ×${n}`: "Wall chase",
      zone ? zone : "",
      score ? `tape ${score}`: "",
      wallChaseStretchSummary(w),
      w.badge || "",
    ].filter(Boolean).join(" · ");
    try {
      const ntf = new Notification(title, {
        body: body || "Cross-index wall-chase watch",
        tag: `cubera-wall-chase-${sym}`,
        renotify: true,
        requireInteraction: false,
        silent: false,
      });
      ntf.onclick = () => {
        try { window.focus(); } catch (e) { /* ignore */ }
        ntf.close();
      };
      setTimeout(() => { try { ntf.close(); } catch (e) { /* ignore */ } }, 12000);
    } catch (e) {
      console.warn( "Wall-chase Notification failed: ", e);
    }
  }

  function processWallChaseWatches(watches) {
    const list = Array.isArray(watches) ? watches : [];
    let firedBell = false;
    const now = Date.now();
    for (const w of list) {
      const sym = String((w && w.symbol) || "").toUpperCase();
      if (!sym) continue;
      if (!w.notify) {
        if (!state.wallChaseNotifyOffSince[sym]) {
          state.wallChaseNotifyOffSince[sym] = now;
        }
        // Only clear rising-edge latch after a sustained off period (avoid blip re-arms).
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

      const icon = String(w.side || "").toUpperCase() === "PUT"? "": "";
      const scoreTxt = w.signal_score ? ` · tape ${w.signal_score}`: "";
      const stretchTxt = wallChaseStretchSummary(w);
      // Toast only on true rising edge; bell heavily rate-limited.
      if (allowBell) {
        showToast(
`${sym} ${w.stance || "WATCH"}: wall chase ${w.side || ""} ×${w.n_events || 0}${scoreTxt}`
            + (stretchTxt ? ` · ${stretchTxt}`: "")
            + ((w.commentary && w.commentary.status === "ok") ? " · logged to commentary": ""),
          icon,
        );
        showWallChaseBrowserNotification(w);
        if (!firedBell) {
          firedBell = true;
          playTwinTempleBell();
          state.wallChaseNotifyBellAt[sym] = now;
          state.lastAlertSoundTime = now;
        }
      }
    }
  }

  async function pollWallChaseWatch() {
    return runSingleFlight( "wallChaseWatch", async () => {
      try {
        const win = state.window || "current_week";
        const res = await fetch( `/api/wall-chase-watch?window=${encodeURIComponent(win)}`);
        if (!res.ok) return;
        const data = await res.json();
        state.wallChaseNotifyLastPoll = Date.now();
        processWallChaseWatches(data && data.watches);
      } catch (e) { /* quiet — background poll */ }
    });
  }

  // -------------------------------------------------------------------------
  // OrderFlow Sentinel Signals Web Audio Synthesizers (Bullish & Bearish)
  // -------------------------------------------------------------------------

  /**
   * Unique Bullish Sentinel Signal Audio Synthesizer (Ascending Crystal Chime)
   * A vibrant, ascending major-chord arpeggio culminating in a shimmering crystalline peak.
   * Conveys positive buyer-initiated momentum, absorption, and continuation.
   */
  function playSentinelBullishSound(force = false) {
    if (!force && !state.sentinelSoundEnabled) return;
    try {
      const ctx = initAudioContext();
      if (!ctx) return;
      if (ctx.state === "suspended") {
        if (force) {
          ctx.resume().then(() =>playSentinelBullishSound(true)).catch(() => { });
        }
        return; // Drop silent backlog while context is uninitialized/suspended; never queue stale sounds
      }

      const now = ctx.currentTime;

      // Master output gain
      const masterGain = ctx.createGain();
      masterGain.gain.setValueAtTime(0.85, now);
      masterGain.connect(ctx.destination);

      // 4 Ascending crystal arpeggio notes (F5 ->A5 ->C6 ->F6 + C7/F7 shimmer)
      const notes = [
        { timeOffset: 0.00, freq: 698.46, gain: 0.22, decay: 0.18, type: "sine"}, // F5 base tone
        { timeOffset: 0.00, freq: 1396.91, gain: 0.08, decay: 0.12, type: "sine"}, // F6 harmonic sparkle
        { timeOffset: 0.07, freq: 880.00, gain: 0.25, decay: 0.20, type: "sine"}, // A5 major 3rd
        { timeOffset: 0.14, freq: 1046.50, gain: 0.28, decay: 0.25, type: "sine"}, // C6 perfect 5th
        { timeOffset: 0.21, freq: 1396.91, gain: 0.35, decay: 0.65, type: "triangle"},// F6 peak octave crown
        { timeOffset: 0.21, freq: 2093.00, gain: 0.15, decay: 0.50, type: "sine"}, // C7 upper harmonic sparkle
        { timeOffset: 0.23, freq: 2793.83, gain: 0.08, decay: 0.40, type: "sine"}, // F7 crystalline shimmer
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

        osc.connect(g);
        g.connect(masterGain);
        osc.start(t);
        osc.stop(t + n.decay + 0.05);
      });
    } catch (e) {
      console.warn( "Error synthesizing Bullish Sentinel sound: ", e);
    }
  }

  /**
   * Unique Bearish Sentinel Signal Audio Synthesizer (Descending Sub-Impact Pulse)
   * An authoritative descending warning strike with pitch-bend cascade and deep sub-harmonic grounding impact.
   * Conveys seller-initiated liquidation, resistance absorption failure, and downward breakdown.
   */
  function playSentinelBearishSound(force = false) {
    if (!force && !state.sentinelSoundEnabled) return;
    try {
      const ctx = initAudioContext();
      if (!ctx) return;
      if (ctx.state === "suspended") {
        if (force) {
          ctx.resume().then(() =>playSentinelBearishSound(true)).catch(() => { });
        }
        return; // Drop silent backlog while context is uninitialized/suspended; never queue stale sounds
      }

      const now = ctx.currentTime;

      // Master output gain
      const masterGain = ctx.createGain();
      masterGain.gain.setValueAtTime(0.90, now);
      masterGain.connect(ctx.destination);

      // Stage 1: Sharp high warning strike at t = 0 (E5 bending down to D5)
      const osc1 = ctx.createOscillator();
      const g1 = ctx.createGain();
      osc1.type ="sawtooth";
      osc1.frequency.setValueAtTime(659.25, now);
      osc1.frequency.exponentialRampToValueAtTime(587.33, now + 0.12);
      g1.gain.setValueAtTime(0.0001, now);
      g1.gain.linearRampToValueAtTime(0.20, now + 0.003);
      g1.gain.exponentialRampToValueAtTime(0.0001, now + 0.14);
      osc1.connect(g1);
      g1.connect(masterGain);
      osc1.start(now);
      osc1.stop(now + 0.15);

      // Stage 1 body (mid-tone body at E4)
      const osc1b = ctx.createOscillator();
      const g1b = ctx.createGain();
      osc1b.type ="sine";
      osc1b.frequency.setValueAtTime(329.63, now);
      g1b.gain.setValueAtTime(0.0001, now);
      g1b.gain.linearRampToValueAtTime(0.18, now + 0.003);
      g1b.gain.exponentialRampToValueAtTime(0.0001, now + 0.16);
      osc1b.connect(g1b);
      g1b.connect(masterGain);
      osc1b.start(now);
      osc1b.stop(now + 0.17);

      // Stage 2: Descending cascade tone at t = 0.11s (C5 dropping down to A4)
      const t2 = now + 0.11;
      const osc2 = ctx.createOscillator();
      const g2 = ctx.createGain();
      osc2.type ="triangle";
      osc2.frequency.setValueAtTime(523.25, t2);
      osc2.frequency.exponentialRampToValueAtTime(440.00, t2 + 0.13);
      g2.gain.setValueAtTime(0.0001, t2);
      g2.gain.linearRampToValueAtTime(0.24, t2 + 0.003);
      g2.gain.exponentialRampToValueAtTime(0.0001, t2 + 0.18);
      osc2.connect(g2);
      g2.connect(masterGain);
      osc2.start(t2);
      osc2.stop(t2 + 0.20);

      // Stage 3: Low-Frequency Resonance Impact (Sub-Pulse Gong) at t = 0.20s
      // A deep, authoritative grounding thud (130.81 Hz C3 dropping to 110.00 Hz A2)
      const t3 = now + 0.20;
      const osc3 = ctx.createOscillator();
      const g3 = ctx.createGain();
      osc3.type ="triangle";
      osc3.frequency.setValueAtTime(130.81, t3);
      osc3.frequency.exponentialRampToValueAtTime(110.00, t3 + 0.40);
      g3.gain.setValueAtTime(0.0001, t3);
      g3.gain.linearRampToValueAtTime(0.38, t3 + 0.005);
      g3.gain.exponentialRampToValueAtTime(0.0001, t3 + 0.60);
      osc3.connect(g3);
      g3.connect(masterGain);
      osc3.start(t3);
      osc3.stop(t3 + 0.65);

      // Stage 3 sub-bass fundamental weight (warm sine 65.41 Hz C2 underbelly)
      const osc3Sub = ctx.createOscillator();
      const g3Sub = ctx.createGain();
      osc3Sub.type ="sine";
      osc3Sub.frequency.setValueAtTime(65.41, t3);
      g3Sub.gain.setValueAtTime(0.0001, t3);
      g3Sub.gain.linearRampToValueAtTime(0.32, t3 + 0.006);
      g3Sub.gain.exponentialRampToValueAtTime(0.0001, t3 + 0.50);
      osc3Sub.connect(g3Sub);
      g3Sub.connect(masterGain);
      osc3Sub.start(t3);
      osc3Sub.stop(t3 + 0.55);

    } catch (e) {
      console.warn( "Error synthesizing Bearish Sentinel sound: ", e);
    }
  }

  function updateSentinelSoundUI() {
    updateAudioUI();
  }

  window.testSentinelBullishSound = function () {
    const ctx = initAudioContext();
    if (ctx && ctx.state === "suspended") {
      ctx.resume().then(() =>playSentinelBullishSound(true)).catch(() => { });
    } else {
      playSentinelBullishSound(true);
    }
    showToast( "Auditioning Bullish Sentinel Alert (Ascending Crystal Chime)", "");
  };

  window.testSentinelBearishSound = function () {
    const ctx = initAudioContext();
    if (ctx && ctx.state === "suspended") {
      ctx.resume().then(() =>playSentinelBearishSound(true)).catch(() => { });
    } else {
      playSentinelBearishSound(true);
    }
    showToast( "Auditioning Bearish Sentinel Alert (Descending Sub-Pulse)", "");
  };

  window.playSentinelBullishSound = playSentinelBullishSound;
  window.playSentinelBearishSound = playSentinelBearishSound;

  // -------------------------------------------------------------------------
  // Expiry Gamma Blast — heartbeat (coiling) + siren (active) Web Audio
  // Live: IMMINENT coil → heartbeat; expansion ACTIVE → siren; plain COILING/PIN quiet.
  // -------------------------------------------------------------------------

  const BLAST_SIREN_MAX_GAIN = 0.22; // desk-safe ceiling — audible, not harsh

  function _clearBlastSirenPreviewTimers() {
    const timers = state._blastSirenPreviewTimers;
    if (!timers || !timers.length) return;
    timers.forEach((id) => {
      clearTimeout(id);
      try { clearInterval(id); } catch (_) { }
    });
    state._blastSirenPreviewTimers = null;
  }

  function _endBlastPreview() {
    state.blastPreviewActive = false;
  }

  /** Soft dual thump (lub–dub). One beat cycle; scheduled by the loop timer. */
  function _fireBlastHeartbeatThump(ctx, when) {
    const lub = [
      { freq: 55, gain: 0.38, attack: 0.012, decay: 0.16, type: "sine"},
      { freq: 95, gain: 0.14, attack: 0.010, decay: 0.12, type: "triangle"},
    ];
    const dub = [
      { freq: 70, gain: 0.30, attack: 0.010, decay: 0.14, type: "sine"},
      { freq: 120, gain: 0.11, attack: 0.008, decay: 0.10, type: "triangle"},
    ];

    function strike(partials, t0) {
      partials.forEach((p) => {
        const osc = ctx.createOscillator();
        const g = ctx.createGain();
        osc.type = p.type;
        osc.frequency.setValueAtTime(p.freq, t0);
        osc.frequency.exponentialRampToValueAtTime(Math.max(30, p.freq * 0.65), t0 + p.decay);
        g.gain.setValueAtTime(0.0001, t0);
        g.gain.linearRampToValueAtTime(p.gain, t0 + p.attack);
        g.gain.exponentialRampToValueAtTime(0.0001, t0 + p.decay);
        osc.connect(g);
        g.connect(ctx.destination);
        osc.start(t0);
        osc.stop(t0 + p.decay + 0.04);
      });
    }

    strike(lub, when);
    strike(dub, when + 0.18);
  }

  function stopGammaBlastHeartbeat() {
    if (state.blastHeartbeatTimer) {
      clearInterval(state.blastHeartbeatTimer);
      state.blastHeartbeatTimer = null;
    }
    state.blastHeartbeatStopAt = 0;
    if (state.blastAudioMode === "coiling") state.blastAudioMode = null;
  }

  function stopGammaBlastSiren() {
    _clearBlastSirenPreviewTimers();
    state.blastSirenSetIntensity = null;
    const nodes = state.blastSirenNodes;
    state.blastSirenNodes = null;
    if (state.blastAudioMode === "active") state.blastAudioMode = null;
    if (!nodes) return;
    try {
      const now = nodes.ctx.currentTime;
      nodes.master.gain.cancelScheduledValues(now);
      nodes.master.gain.setValueAtTime(Math.max(0.0001, nodes.master.gain.value), now);
      nodes.master.gain.exponentialRampToValueAtTime(0.0001, now + 0.45);
      setTimeout(() => {
        try {
          (nodes.oscs || []).forEach((o) => { try { o.stop(); } catch (_) { } });
          if (nodes.lfo) nodes.lfo.stop();
          if (nodes.noise) nodes.noise.stop();
        } catch (_) { }
      }, 480);
    } catch (e) {
      console.warn( "Error stopping gamma-blast engine rev: ", e);
    }
  }

  function stopGammaBlastAudio() {
    stopGammaBlastHeartbeat();
    stopGammaBlastSiren();
    state.blastAudioMode = null;
    state.blastSpotSpikeEma = 0;
  }

  /**
   * Drive engine rev intensity 0..1 → volume, RPM pitch, filter open, exhaust grit.
   * Spikes raise the rev; fade drops back toward idle.
   */
  function setGammaBlastSirenIntensity(level, rampSec) {
    const nodes = state.blastSirenNodes;
    if (!nodes) return;
    const t = nodes.ctx.currentTime;
    const r = Math.max(0.05, rampSec || 0.25);
    const clamped = Math.max(0, Math.min(1, Number(level) || 0));

    const target = Math.max(0.0001, clamped * nodes.maxGain);
    nodes.master.gain.cancelScheduledValues(t);
    nodes.master.gain.setValueAtTime(Math.max(0.0001, nodes.master.gain.value), t);
    nodes.master.gain.linearRampToValueAtTime(target, t + r);

    // Idle ~58 Hz → redline ~210 Hz (fundamental)
    const rpmHz = 58 + clamped * 152;
    (nodes.oscs || []).forEach((osc, i) => {
      const ratio = (nodes.ratios && nodes.ratios[i]) || 1;
      const f = rpmHz * ratio;
      try {
        osc.frequency.cancelScheduledValues(t);
        osc.frequency.setValueAtTime(Math.max(20, osc.frequency.value || f), t);
        osc.frequency.linearRampToValueAtTime(f, t + r);
      } catch (_) { }
    });

    if (nodes.filter) {
      const cut = 320 + clamped * 2400;
      nodes.filter.frequency.cancelScheduledValues(t);
      nodes.filter.frequency.setValueAtTime(Math.max(80, nodes.filter.frequency.value || cut), t);
      nodes.filter.frequency.linearRampToValueAtTime(cut, t + r);
      if (nodes.filter.Q) {
        const q = 1.2 + clamped * 2.4;
        nodes.filter.Q.cancelScheduledValues(t);
        nodes.filter.Q.setValueAtTime(nodes.filter.Q.value || q, t);
        nodes.filter.Q.linearRampToValueAtTime(q, t + r);
      }
    }

    // Combustion pulse speeds up with RPM
    if (nodes.lfo) {
      const lfoRate = 6 + clamped * 32;
      nodes.lfo.frequency.cancelScheduledValues(t);
      nodes.lfo.frequency.setValueAtTime(Math.max(0.5, nodes.lfo.frequency.value || lfoRate), t);
      nodes.lfo.frequency.linearRampToValueAtTime(lfoRate, t + r);
    }
    if (nodes.lfoGain) {
      // Stronger chug at low RPM; smoother at high
      const depth = 18 + (1 - clamped) * 22;
      nodes.lfoGain.gain.cancelScheduledValues(t);
      nodes.lfoGain.gain.setValueAtTime(nodes.lfoGain.gain.value || depth, t);
      nodes.lfoGain.gain.linearRampToValueAtTime(depth, t + r);
    }

    if (nodes.noiseGain) {
      const ng = 0.015 + clamped * 0.11;
      nodes.noiseGain.gain.cancelScheduledValues(t);
      nodes.noiseGain.gain.setValueAtTime(Math.max(0.0001, nodes.noiseGain.gain.value), t);
      nodes.noiseGain.gain.linearRampToValueAtTime(ng, t + r);
    }
  }

  /** Pts-per-tick scale for movement spikes (index-aware). */
  function blastSpikeRefPts(symbol) {
    const sym = String(symbol || state.symbol || "NIFTY").toUpperCase();
    if (sym === "BANKNIFTY") return 40;
    if (sym === "SENSEX") return 50;
    return 20; // NIFTY
  }

  /**
   * Score (60–96) → base intensity; EMA of |Δspot| → spike boost that fades.
   * Returns 0..1 for the siren master gain fraction.
   */
  function computeBlastSirenIntensity(score, spot) {
    const sc = Number(score);
    const base = Number.isFinite(sc)
      ? 0.30 + Math.max(0, Math.min(1, (sc - 60) / 36)) * 0.45
      : 0.40;

    const px = Number(spot);
    let spike = state.blastSpotSpikeEma || 0;
    if (Number.isFinite(px) && px >0) {
      const prev = state.blastLastSpot;
      if (Number.isFinite(prev) && prev >0) {
        const absDelta = Math.abs(px - prev);
        const instant = Math.max(0, Math.min(1, absDelta / blastSpikeRefPts()));
        // Fast attack on spikes, slower decay when movement fades
        const alpha = instant >spike ? 0.55 : 0.18;
        spike = spike + alpha * (instant - spike);
      }
      state.blastLastSpot = px;
    }
    state.blastSpotSpikeEma = spike;
    state.blastLastScore = Number.isFinite(sc) ? sc : state.blastLastScore;

    // Base carries the blast; spikes lift toward the desk-safe ceiling; quiet when calm
    return Math.max(0.12, Math.min(1, base * 0.65 + spike * 0.55 + base * spike * 0.25));
  }

  /**
   * Looping imminent-coil heartbeat. Soft; only while blastImminentCoil stays true.
   * Preview defaults to ~6 seconds then auto-stops. Pass durationMs: 0 for open-ended.
   */
  function startGammaBlastHeartbeat(opts) {
    const force = Boolean(opts && opts.force);
    const durationMs = (opts && opts.durationMs != null) ? Number(opts.durationMs) : 6000;
    if (!force && !state.soundEnabled) return;

    stopGammaBlastHeartbeat();
    stopGammaBlastSiren();

    const ctx = initAudioContext();
    if (!ctx) return;
    if (ctx.state === "suspended") {
      ctx.resume().then(() =>startGammaBlastHeartbeat(opts)).catch(() => { });
      return;
    }

    const beatEveryMs = 900; // ~67 bpm — calm coil, not panic
    const fire = () => {
      try {
        if (state.blastHeartbeatStopAt && Date.now() >= state.blastHeartbeatStopAt) {
          stopGammaBlastHeartbeat();
          if (state.blastPreviewActive) _endBlastPreview();
          return;
        }
        _fireBlastHeartbeatThump(ctx, ctx.currentTime);
      } catch (e) {
        console.warn( "Error synthesizing gamma-blast heartbeat: ", e);
        stopGammaBlastHeartbeat();
      }
    };

    state.blastHeartbeatStopAt = durationMs >0 ? Date.now() + durationMs : 0;
    if (!force) state.blastAudioMode ="coiling";
    fire();
    state.blastHeartbeatTimer = setInterval(fire, beatEveryMs);
  }

  /**
   * Car-revving engine for ACTIVE blast. Intensity 0..1 raises volume + RPM
   * (movement spikes → louder/higher rev; fade → idle). Desk-safe gain cap.
   */
  function startGammaBlastSiren(opts) {
    const force = Boolean(opts && opts.force);
    const preview = Boolean(opts && opts.preview);
    if (!force && !state.soundEnabled) return;

    stopGammaBlastHeartbeat();
    stopGammaBlastSiren();

    const ctx = initAudioContext();
    if (!ctx) return;
    if (ctx.state === "suspended") {
      ctx.resume().then(() =>startGammaBlastSiren(opts)).catch(() => { });
      return;
    }

    try {
      const now = ctx.currentTime;
      const master = ctx.createGain();
      master.gain.setValueAtTime(0.0001, now);
      master.connect(ctx.destination);

      // Shared resonant low-pass = exhaust / intake body
      const filter = ctx.createBiquadFilter();
      filter.type ="lowpass";
      filter.frequency.setValueAtTime(400, now);
      filter.Q.setValueAtTime(1.4, now);
      filter.connect(master);

      // Combustion pulse LFO → slight pitch rocker on the fundamental
      const lfo = ctx.createOscillator();
      const lfoGain = ctx.createGain();
      lfo.type ="sine";
      lfo.frequency.setValueAtTime(8, now);
      lfoGain.gain.setValueAtTime(28, now);
      lfo.connect(lfoGain);

      // Engine partials: sub + grit fundamental + rough octave
      const partials = [
        { ratio: 0.5, type: "sine", gain: 0.42 },
        { ratio: 1.0, type: "sawtooth", gain: 0.55 },
        { ratio: 2.02, type: "sawtooth", gain: 0.22 },
        { ratio: 3.01, type: "triangle", gain: 0.10 },
      ];
      const idleHz = 58;
      const oscs = partials.map((p) => {
        const osc = ctx.createOscillator();
        const g = ctx.createGain();
        osc.type = p.type;
        osc.frequency.setValueAtTime(idleHz * p.ratio, now);
        if (p.ratio === 1.0) lfoGain.connect(osc.frequency);
        g.gain.setValueAtTime(p.gain, now);
        osc.connect(g);
        g.connect(filter);
        osc.start(now);
        return osc;
      });
      lfo.start(now);

      // Exhaust hiss / tire grit — looped noise through a bandpass
      const noiseDur = 2;
      const noiseBuf = ctx.createBuffer(1, Math.floor(ctx.sampleRate * noiseDur), ctx.sampleRate);
      const noiseData = noiseBuf.getChannelData(0);
      for (let i = 0; i < noiseData.length; i++) noiseData[i] = Math.random() * 2 - 1;
      const noise = ctx.createBufferSource();
      noise.buffer = noiseBuf;
      noise.loop = true;
      const noiseFilter = ctx.createBiquadFilter();
      noiseFilter.type ="bandpass";
      noiseFilter.frequency.setValueAtTime(900, now);
      noiseFilter.Q.setValueAtTime(0.6, now);
      const noiseGain = ctx.createGain();
      noiseGain.gain.setValueAtTime(0.02, now);
      noise.connect(noiseFilter);
      noiseFilter.connect(noiseGain);
      noiseGain.connect(filter);
      noise.start(now);

      state.blastSirenNodes = {
        ctx,
        master,
        oscs,
        ratios: partials.map((p) =>p.ratio),
        filter,
        lfo,
        lfoGain,
        noise,
        noiseGain,
        maxGain: BLAST_SIREN_MAX_GAIN,
      };
      state.blastSirenSetIntensity = setGammaBlastSirenIntensity;
      if (!force) state.blastAudioMode ="active";

      if (preview) {
        // Demo curve: idle → rev spike → hold → back off (~10s)
        setGammaBlastSirenIntensity(0.12, 0.4);
        const steps = [
          { at: 800, level: 0.30 },
          { at: 1600, level: 0.52 },
          { at: 2600, level: 0.82 },
          { at: 3400, level: 0.62 },
          { at: 4300, level: 1.00 },
          { at: 5800, level: 0.95 },
          { at: 7000, level: 0.40 },
          { at: 8400, level: 0.15 },
          { at: 9500, level: 0.0 },
        ];
        const timers = steps.map((s) =>
          setTimeout(() =>setGammaBlastSirenIntensity(s.level, 0.35), s.at)
        );
        timers.push(setTimeout(() => {
          stopGammaBlastSiren();
          _endBlastPreview();
        }, 10000));
        state._blastSirenPreviewTimers = timers;
      } else {
        const initial = (opts && opts.intensity != null) ? Number(opts.intensity) : 0.35;
        setGammaBlastSirenIntensity(initial, 0.5);
      }
    } catch (e) {
      console.warn( "Error synthesizing gamma-blast engine rev: ", e);
      stopGammaBlastSiren();
    }
  }

  /**
   * Drive live gamma-blast audio from dashboard/tick state.
   * IMMINENT (upper coil + covering) → heartbeat; expansion ACTIVE → siren; else silence.
   */
  function blastIsPin(blast) {
    const gb = blast || {};
    if (gb.pin_geometry === true || gb.pin_geometry === 1 || gb.pin_geometry === "1") return true;
    const badge = String(gb.badge || "").toUpperCase();
    return badge.includes("GAMMA PIN") || badge.includes("COMPRESS");
  }

  function blastPrimaryScore(blast) {
    // Mirrors blast_primary_score: crossover grade after confirm, else location score.
    const gb = blast || {};
    const verdict = String(gb.verdict_primary || "").toLowerCase();
    const cross = Number(gb.cross_score);
    if ((verdict === "cross" || (gb.is_expiry && Number.isFinite(cross))) && Number.isFinite(cross)) {
      return cross;
    }
    const loc = Number(gb.score);
    return Number.isFinite(loc) ? loc : 0;
  }

  function blastSignalTrusted(blast) {
    // Expansion ACTIVE only — mirrors blast_expansion_trusted (not PIN/COMPRESS).
    const gb = blast || {};
    if (!gb.is_expiry) return false;
    if (gb.spot_stalled) return false;
    if (blastIsPin(gb)) return false;
    if (!(blastPrimaryScore(gb) >= 60)) return false;
    const rawState = String(gb.state || "").toUpperCase();
    const badge = String(gb.badge || "").toUpperCase();
    if (rawState !== "TRIGGERED" && !badge.includes(": ACTIVE")) return false;
    const grade = String(gb.sustain_grade || gb.cross_grade || "").toUpperCase();
    if (grade.includes("FAKE")) return false;
    if (!studyAllowsSiren(gb)) return false;
    if (gb.cover_known !== true && gb.cover_known !== 1 && gb.cover_known !== "1") return false;
    if (gb.primary_strike == null || gb.primary_strike === "") return false;
    if (gb.ignition_pts == null || gb.proximity_pts == null || gb.regime_pts == null) return false;
    return true;
  }

  function blastImminentCoil(blast) {
    // Heartbeat only for upper-coil + covering + non-pin (Sensex 19 Nov noise cut).
    // Coil is a nearness map — always location score, never crossover grade.
    const gb = blast || {};
    if (!gb.is_expiry || gb.spot_stalled) return false;
    if (blastIsPin(gb)) return false;
    const rawState = String(gb.state || "").toUpperCase();
    const badge = String(gb.badge || "").toUpperCase();
    if (rawState !== "COILING" && !badge.includes("COILING") && !badge.includes("IMMINENT")) return false;
    if (gb.cover_known !== true && gb.cover_known !== 1 && gb.cover_known !== "1") return false;
    const score = Number(gb.score || 0);
    if (!(score >= 50 && score < 60)) return false;
    const frac = Number(gb.cover_frac);
    if (!Number.isFinite(frac) || frac >= -0.05) return false;
    const cross = Number(gb.cross_cover_frac);
    if (Number.isFinite(cross) && cross >0.05) return false;
    const crossGrade = String(gb.cross_grade || "").toUpperCase();
    if (crossGrade.includes("FAKE")) return false;
    return true;
  }

  function studyAllowsSiren(blast) {
    // Study gate when the expiry desk is on (on / legacy nifty). off leaves location-score rules.
    const gb = blast || {};
    const gate = String(gb.study_gate || "").toLowerCase();
    if (gate !== "on" && gate !== "nifty") return true;
    const state = gb.study_state;
    if (state == null || state === "") return true;
    const up = String(state).toUpperCase();
    return up === "LEAN" || up === "RUN";
  }

  function blastCoverKnown(blast) {
    const gb = blast || {};
    return gb.cover_known === true || gb.cover_known === 1 || gb.cover_known === "1";
  }

  function blastComponentsCompleteUi(blast) {
    const gb = blast || {};
    if (gb.ignition_pts == null || gb.proximity_pts == null || gb.regime_pts == null) return false;
    if (!blastCoverKnown(gb)) return false;
    if (gb.primary_strike == null || gb.primary_strike === "") return false;
    return true;
  }

  /**
   * Gate-faithful arm description for chip/toast. COIL/BLAST only from the same
   * predicates as syncGammaBlastAudio — never badge theme or desk cross alone.
   */
  function describeBlastAudioArm(blast) {
    const gb = blast || {};
    if (blastSignalTrusted(gb)) {
      const k = gb.primary_strike != null ? Number(gb.primary_strike) : null;
      const frac = Number(gb.cover_frac);
      const bits = [ "expansion ACTIVE"];
      if (Number.isFinite(k)) bits.push( `K ${k.toFixed(0)}`);
      if (Number.isFinite(frac)) bits.push( `cover ${frac >= 0 ? "+": ""}${(frac * 100).toFixed(0)}%`);
      return { mode: "active", label: "BLAST", reason: bits.join(" · ") };
    }
    if (blastImminentCoil(gb)) {
      const k = gb.primary_strike != null ? Number(gb.primary_strike) : null;
      const frac = Number(gb.cover_frac);
      const bits = [ "IMMINENT coil"];
      if (Number.isFinite(k)) bits.push( `K ${k.toFixed(0)}`);
      if (Number.isFinite(frac)) bits.push( `cover ${(frac * 100).toFixed(0)}%`);
      bits.push( `loc ${Number(gb.score) || 0}`);
      return { mode: "coiling", label: "COIL", reason: bits.join(" · ") };
    }
    return { mode: null, label: null, reason: blastQuietBlockReason(gb) };
  }

  /**
   * Quiet reason when the card looks loud but audio is off. Never"blocked: WATCH+"
   * while coil is legal (coil ignores study_state). Siren-path blockers only.
   */
  function blastQuietBlockReason(blast) {
    const gb = blast || {};
    if (!gb.is_expiry) return"";
    if (_expiryPreviewOn) return"preview · audio off";
    const badge = String(gb.badge || "").toUpperCase();
    const rawState = String(gb.state || "").toUpperCase();
    const looksLoud = (
      blastIsPin(gb)
      || rawState === "TRIGGERED"
      || badge.includes(": ACTIVE")
      || badge.includes("IMMINENT")
      || badge.includes("COMPRESS")
      || (Number(gb.score) >= 50)
      || (Number.isFinite(Number(gb.cross_score)) && Number(gb.cross_score) >= 60)
    );
    if (!looksLoud) return"";
    if (gb.spot_stalled) return"quiet · spot stalled";
    if (blastIsPin(gb)) return"quiet · PIN/COMPRESS (concentration, not expansion)";
    const primary = blastPrimaryScore(gb);
    const activeLike = rawState === "TRIGGERED" || badge.includes(": ACTIVE");
    if (activeLike) {
      if (!blastComponentsCompleteUi(gb)) return"quiet · incomplete cover components";
      if (!(primary >= 60)) return`quiet · primary ${primary} < 60 (not location alone)`;
      const grade = String(gb.sustain_grade || gb.cross_grade || "").toUpperCase();
      if (grade.includes("FAKE")) return"quiet · FAKE sustain";
      if (!studyAllowsSiren(gb)) {
        const st = String(gb.study_state || "").toUpperCase() || "study";
        return`quiet · siren blocked: ${st}`;
      }
      return"quiet · expansion gate not met";
    }
    if (badge.includes("IMMINENT") || (Number(gb.score) >= 50 && Number(gb.score) < 60)) {
      if (!blastCoverKnown(gb)) return"quiet · coil needs cover tape";
      const frac = Number(gb.cover_frac);
      if (!Number.isFinite(frac) || frac >= -0.05) return"quiet · coil needs writer cover";
      return"quiet · coil gate not met";
    }
    return"";
  }

  function syncGammaBlastAudioChip(blast, opts) {
    const chip = document.getElementById( "gamma-blast-audio-chip");
    const gb = blast || {};
    const now = Date.now();
    const ignitionLive = state.blastIgnitionUntil >now;
    const arm = describeBlastAudioArm(gb);
    let uiMode = arm.mode;
    let label = arm.label;
    let reason = arm.reason || "";
    if (!uiMode && ignitionLive) {
      uiMode = "ignition";
      label = "IGNITION";
      reason ="desk early ignition · 6s beat (not expansion ACTIVE)";
    }
    const muted = !state.soundEnabled;
    const preview = !!_expiryPreviewOn;
    if (chip) {
      if (uiMode === "active") {
        chip.hidden = false;
        chip.className ="gamma-blast-audio-chip is-blast";
        chip.textContent = muted || preview
          ? `BLAST · would-arm · ${muted ? "muted": "preview"}`
          : `BLAST · ${reason}`;
        chip.title = reason;
      } else if (uiMode === "coiling") {
        chip.hidden = false;
        chip.className ="gamma-blast-audio-chip is-coil";
        chip.textContent = muted || preview
          ? `COIL · would-arm · ${muted ? "muted": "preview"}`
          : `COIL · ${reason}`;
        chip.title = reason;
      } else if (uiMode === "ignition") {
        chip.hidden = false;
        chip.className ="gamma-blast-audio-chip is-ignition";
        chip.textContent = muted || preview
          ? `IGNITION · would-arm · ${muted ? "muted": "preview"}`
          : `IGNITION · ${reason}`;
        chip.title = reason;
      } else if (reason) {
        chip.hidden = false;
        chip.className ="gamma-blast-audio-chip is-quiet";
        chip.textContent = reason;
        chip.title = reason;
      } else {
        chip.hidden = true;
        chip.textContent ="";
        chip.title ="";
        chip.className ="gamma-blast-audio-chip";
      }
    }
    // Toast only on null↔coiling↔active↔ignition edges — not intensity ticks.
    const edgeMode = uiMode || null;
    if (edgeMode !== state.blastUiArmMode) {
      const prev = state.blastUiArmMode;
      state.blastUiArmMode = edgeMode;
      if (!preview && (edgeMode === "coiling" || edgeMode === "active" || edgeMode === "ignition"
          || prev === "coiling" || prev === "active" || prev === "ignition")) {
        if (edgeMode === "active") {
          showToast(muted ? `BLAST would-arm · muted · ${reason}`: `BLAST · ${reason}`, "");
        } else if (edgeMode === "coiling") {
          showToast(muted ? `COIL would-arm · muted · ${reason}`: `COIL · ${reason}`, "");
        } else if (edgeMode === "ignition") {
          showToast(muted ? `IGNITION would-arm · muted · ${reason}`: `IGNITION · ${reason}`, "");
        } else if (prev && reason) {
          showToast(reason, "·");
        } else if (prev) {
          showToast( "Blast audio quiet", "·");
        }
      }
    }
  }

  function _fmtMaybe(v, digits) {
    if (v == null || v === "" || !Number.isFinite(Number(v))) return"—";
    return Number(v).toFixed(digits == null ? 1 : digits);
  }

  function _expiryFinalWindowHtml(gb, stamp) {
    const g = gb || {};
    const bits = [];
    bits.push( `Synthetic ${_fmtMaybe(g.synthetic)} (K ${_fmtMaybe(g.synth_k, 0)} + C − P; ${g.df_note || "DF≈1 on expiry day"})`);
    bits.push( `Spot − synthetic ${_fmtMaybe(g.spot_synth_gap)}`);
    bits.push( `Synthetic ATM ${_fmtMaybe(g.synth_atm, 0)} · straddle ${_fmtMaybe(g.synth_straddle)} (${_fmtMaybe(g.synth_straddle_pct, 3)}% of synthetic)`);
    if (g.box_pts != null) {
      bits.push( `Afternoon box ${_fmtMaybe(g.box_pts)} pts (${_fmtMaybe(g.box_low)}–${_fmtMaybe(g.box_high)}, span ${_fmtMaybe(g.box_span_min, 0)} min)`);
    } else {
      bits.push(g.box_note || "Afternoon box blank");
    }
    bits.push( `Synthetic vs call-gamma wall ${_fmtMaybe(g.synth_minus_call_wall)} · put-gamma wall ${_fmtMaybe(g.synth_minus_put_wall)}`);
    bits.push( `Synthetic vs max call OI ${_fmtMaybe(g.synth_minus_max_call_oi)} · max put OI ${_fmtMaybe(g.synth_minus_max_put_oi)} (OI strikes are a second map)`);
    const decay = g.two_sided_decay === true || g.two_sided_decay === 1 || g.two_sided_decay === "1"
      ? "both sides'OI fell — settlement-decay context, not ignition"
      : (g.two_sided_decay === false || g.two_sided_decay === 0 || g.two_sided_decay === "0"
        ? "two-sided OI fall not on"
        : "two-sided OI tape unknown");
    bits.push( `Cover call ${_fmtMaybe(g.cover_call, 3)} · put ${_fmtMaybe(g.cover_put, 3)} · ${decay}`);
    bits.push( `Futures 5-min close ${_fmtMaybe(g.fut_close_5m)} · vs box ${g.fut_vs_box || "—"} · RVOL ${_fmtMaybe(g.fut_rvol, 2)}`);
    if (g.fut_note) bits.push(String(g.fut_note));
    if (g.oi_timestamp) bits.push( `OI stamp ${g.oi_timestamp}`);
    bits.push(g.final_window_note || "Location map. No combined verdict.");
    const body = bits.map((p) =>String(p).replace(/[&<>"']/g, (c) =>(
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]
    ))).join( "<br>");
    return`${body}${stamp || ""}`;
  }

  function renderGammaBlastDeskStrip(blast) {
    const el = document.getElementById( "gamma-blast-desk-strip");
    if (!el) return;
    const gb = blast || {};
    if (!gb.is_expiry) {
      el.innerHTML ="";
      return;
    }
    const parts = [];
    const anchors = gb.anchors || {};
    if (gb.frozen && anchors.atm != null) {
      const hhmm = anchors.hhmm || "13:45";
      parts.push( `Frozen ATM ${Number(anchors.atm).toFixed(0)} @ ${hhmm}`);
    } else if (gb.watching) {
      parts.push( "Anchors not frozen yet (13:45 or Freeze now)");
    }
    if (gb.pin_geometry === true || gb.pin_geometry === 1 || gb.pin_geometry === "1"
        || blastIsPin(gb)) {
      parts.push( "Pin geometry: concentration map — not expansion");
    }
    if (gb.synthetic != null && Number.isFinite(Number(gb.synthetic))) {
      parts.push( `Synthetic ${Number(gb.synthetic).toFixed(1)}`);
    }
    if (gb.blast_close) {
      parts.push( `Expiring ladder cease ${gb.blast_close}`);
    }
    let html = parts.length ? `<span>${parts.map((p) => {
      // esc via text — parts are numeric/fixed strings
      return String(p).replace(/[&<>"']/g, (c) =>(
        { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]
      ));
    }).join(" · ")}</span>`: "";
    if (gb.cross_hhmm || gb.cross_score != null || gb.cross_grade) {
      const g = String(gb.cross_grade || "").toUpperCase();
      const word = g.includes("TRUE") ? "TRUE": g.includes("WEAK") ? "WEAK": g.includes("FAKE") ? "FAKE": "graded";
      const crossBits = [];
      if (gb.cross_hhmm) crossBits.push(String(gb.cross_hhmm));
      if (gb.cross_score != null) crossBits.push( `${gb.cross_score}/100 ${word}`);
      else if (gb.cross_grade) crossBits.push(word);
      html +=`<span class="desk-cross-note">Desk cross ${crossBits.join(" · ")} — desk cross ≠ expansion ACTIVE</span>`;
    }
    el.innerHTML = html;
  }

  function syncGammaBlastAudio(blast, spot) {
    if (state.blastPreviewActive) {
      syncGammaBlastAudioChip(blast, {});
      return;
    }
    // Preview layout must never arm audio, even if a later poll carries a live blast.
    if (_expiryPreviewOn) {
      if (state.blastAudioMode) stopGammaBlastAudio();
      syncGammaBlastAudioChip(blast, {});
      return;
    }
    if (!state.soundEnabled) {
      if (state.blastAudioMode) stopGammaBlastAudio();
      syncGammaBlastAudioChip(blast, {});
      return;
    }

    const gb = blast || {};
    // Expansion ACTIVE siren only. PIN/COMPRESS and plain COILING stay quiet.
    const isActive = blastSignalTrusted(gb);
    const isImminent = blastImminentCoil(gb);

    if (isActive) {
      const intensity = computeBlastSirenIntensity(gb.score, spot);
      if (state.blastAudioMode === "active" && state.blastSirenNodes) {
        setGammaBlastSirenIntensity(intensity, 0.28);
      } else {
        startGammaBlastSiren({ intensity });
      }
      syncGammaBlastAudioChip(gb, {});
      return;
    }

    if (isImminent) {
      state.blastSpotSpikeEma = 0;
      if (Number.isFinite(Number(spot)) && Number(spot) >0) state.blastLastSpot = Number(spot);
      if (!(state.blastAudioMode === "coiling" && state.blastHeartbeatTimer)) {
        startGammaBlastHeartbeat({ durationMs: 0 });
      }
      syncGammaBlastAudioChip(gb, {});
      return;
    }

    // Inactive / non-expiry / session concluded — silence and decay tracking
    if (state.blastAudioMode) stopGammaBlastAudio();
    else {
      // Still track spot so the first ACTIVE tick has a delta baseline
      if (Number.isFinite(Number(spot)) && Number(spot) >0) state.blastLastSpot = Number(spot);
      state.blastSpotSpikeEma *= 0.85;
    }
    syncGammaBlastAudioChip(gb, {});
  }

  let _expiryPreviewOn = false;
  let _sessionDesk5dOn = false;
  let _lastCockpitData = null;

  function _expiryPreviewSample() {
    return {
      is_expiry: true,
      preview: true,
      expiry_stage: "afternoon",
      frozen: true,
      watching: false,
      lot: 65,
      step: 50,
      score: 58,
      state: "COILING",
      badge: "PREVIEW · LOCATION SCORE 58 · COILING",
      description: "13:00 clock. Side line under the verdict. Siren stays down while the study step is WATCH+. A FAKE grade from the cross keeps it silent.",
      pin_flag: "UN-PINNED",
      anchors: { atm: 24500, parity: 24550, magnet: 24450, hhmm: "13:45", manual: false },
      ladder_rows: [
        { price: 24600, label: "Call wall", mark: false, role: "wall"},
        { price: 24550, label: "Study K · minimum |call − put|", mark: true, role: "parity"},
        { price: 24524, label: "Spot now", mark: true, role: "spot"},
        { price: 24500, label: "ATM frozen 13:45 · nearest spot", mark: true, role: "atm"},
        { price: 24450, label: "Magnet", mark: false, role: "magnet"},
        { price: 24400, label: "Put wall", mark: false, role: "wall"},
      ],
      anchor_rows: [
        { label: "ATM", strike: 24500, call_ltp: 22, put_ltp: 44, gap: -22 },
        { label: "Parity", strike: 24550, call_ltp: 14, put_ltp: 58, gap: -44 },
        { label: "Magnet", strike: 24450, call_ltp: 72, put_ltp: 19, gap: 53 },
      ],
      cross_state: "confirmed",
      cross_basis: "spot",
      cross_grade: "TRUE-leaning (break sustaining)",
      cross_score: 72,
      cross_hhmm: "14:06",
      cross_direction: "up",
      cross_elapsed_min: 4,
      ignition_clock: "fast",
      cross_weights: { ignition: 41, thrust: 8, path: 23 },
      age_s: 9,
      premium_series_strike: 24500,
      premium_series: [
        { t: "13:45", call_ltp: 48, put_ltp: 18 },
        { t: "13:55", call_ltp: 40, put_ltp: 26 },
        { t: "14:05", call_ltp: 32, put_ltp: 31 },
        { t: "14:06", call_ltp: 28, put_ltp: 36 },
        { t: "14:11", call_ltp: 22, put_ltp: 44 },
      ],
      study_gate: "on",
      study_state: "WATCH+",
      study_rdelta: null,
      study_move3: null,
      study_action: "No entry yet. Trail 30. Flat 15:25. Nothing is staged.",
      // Hand check: K 24500 + C 22 − P 44 = 24478. Spot 24524 − 24478 = +46.
      blast_close: "15:30",
      synthetic: 24478,
      synth_k: 24500,
      spot_synth_gap: 46,
      synth_atm: 24500,
      synth_straddle: 66,
      synth_straddle_pct: 0.2696,
      df_note: "DF≈1 on expiry day (discount ignored)",
      box_pts: 80,
      box_low: 24420,
      box_high: 24500,
      box_span_min: 95,
      synth_minus_call_wall: -122,
      synth_minus_put_wall: 78,
      synth_minus_max_call_oi: -122,
      synth_minus_max_put_oi: 78,
      cover_call: 0.02,
      cover_put: 0.01,
      two_sided_decay: false,
      fut_close_5m: 24470,
      fut_vs_box: "inside",
      fut_rvol: 0.9,
      oi_timestamp: "PREVIEW sample",
      final_window_note: "Location map. Four measurements, no combined verdict. OI is not flow. Walls are concentration.",
    };
  }

  function _svgPremChart(series, preview) {
    if (!series || series.length < 2) {
      return`<div class="session-desk-sub">Waiting for at least two paired call/put prints.</div>`;
    }
    const w = 520, h = 156, padL = 36, padR = 14, padT = 14, padB = 24;
    const iw = w - padL - padR, ih = h - padT - padB;
    const vals = [];
    series.forEach((p) => {
      if (Number.isFinite(Number(p.call_ltp))) vals.push(Number(p.call_ltp));
      if (Number.isFinite(Number(p.put_ltp))) vals.push(Number(p.put_ltp));
    });
    if (!vals.length) return`<div class="session-desk-sub">No valid premiums to plot.</div>`;
    const lo = Math.min(...vals);
    const hi = Math.max(...vals);
    const span = hi - lo || 1;
    const x = (i) =>padL + (i / Math.max(1, series.length - 1)) * iw;
    const y = (v) =>padT + ((hi - Number(v)) / span) * ih;
    const cPts = series.map((p, i) =>`${x(i).toFixed(1)},${y(p.call_ltp).toFixed(1)}`).join(" ");
    const pPts = series.map((p, i) =>`${x(i).toFixed(1)},${y(p.put_ltp).toFixed(1)}`).join(" ");
    const step = Math.max(1, Math.floor((series.length - 1) / 4));
    const xTicks = [];
    for (let i = 0; i < series.length; i += step) xTicks.push(i);
    if (xTicks[xTicks.length - 1] !== series.length - 1) xTicks.push(series.length - 1);
    const tickLabels = xTicks.map((i) =>
`<text x="${x(i).toFixed(1)}"y="${h - 6}"text-anchor="middle"fill="var(--ink-mute)"font-size="10"font-family="var(--mono)">${String(series[i].t || "")}</text>`
    ).join( "");
    const yLabels = [hi, (hi + lo) / 2, lo].map((v, idx) => {
      const yy = padT + (idx / 2) * ih;
      return`<line x1="${padL}"y1="${yy.toFixed(1)}"x2="${w - padR}"y2="${yy.toFixed(1)}"stroke="var(--line)"stroke-dasharray="2 3"/>
              <text x="${padL - 5}"y="${(yy + 3).toFixed(1)}"text-anchor="end"fill="var(--ink-mute)"font-size="10"font-family="var(--mono)">${v.toFixed(0)}</text>`;
    }).join( "");
    const last = series[series.length - 1];
    const stamp = preview ? `<span class="exp-preview-tag">PREVIEW</span>`: "";
    const aria =`Call and put premium in points over time IST. Call ${Number(last.call_ltp).toFixed(1)}, put ${Number(last.put_ltp).toFixed(1)}.`;
    return`
      <div class="exp-chart-legend">
        <span><i class="exp-dot-call"></i> Call ₹${Number(last.call_ltp).toFixed(1)}</span>
        <span><i class="exp-dot-put"></i> Put ₹${Number(last.put_ltp).toFixed(1)}</span>
        ${stamp}
      </div>
      <svg viewBox="0 0 ${w} ${h}"class="exp-svg"role="img"aria-label="${aria}">
        ${yLabels}
        <polyline fill="none"stroke="var(--spark)"stroke-width="2"points="${cPts}"/>
        <polyline fill="none"stroke="var(--warn)"stroke-width="2"points="${pPts}"/>
        ${tickLabels}
      </svg>`;
  }

  window.toggleExpiryPreview = function (on) {
    _expiryPreviewOn = typeof on === "boolean"? on : !_expiryPreviewOn;
    if (_expiryPreviewOn) {
      try { stopGammaBlastAudio(); } catch (e) { /* ignore */ }
    }
    if (_lastCockpitData) renderExpiryDesk(_lastCockpitData);
  };

  window.toggleSessionDesk5d = function () {
    _sessionDesk5dOn = !_sessionDesk5dOn;
    if (_lastCockpitData) {
      const desk = document.getElementById( "session-desk-body");
      if (desk) desk.innerHTML = sessionDeskHtml(_lastCockpitData.session_desk);
    }
  };

  function renderExpiryDesk(data) {
    _lastCockpitData = data;
    const rawGb = (data && data.gamma_blast) || {};
    const realExpiry = !!rawGb.is_expiry;
    const preview = !realExpiry && _expiryPreviewOn;
    const gb = preview ? _expiryPreviewSample() : rawGb;
    const expiry = realExpiry || preview;
    const sym = String((data && data.symbol) || state.symbol || "NIFTY").toUpperCase();
    const esc = (s) =>String(s == null ? "—": s).replace(/</g, "&lt;");
    const fmtPx = (v) =>(v == null || v === "" || !Number.isFinite(Number(v)) ? "—": `₹${Number(v).toLocaleString( "en-IN", { maximumFractionDigits: 1 })}`);
    const fmtNum = (v) =>(v == null || v === "" || !Number.isFinite(Number(v)) ? "—": Number(v).toLocaleString( "en-IN", { maximumFractionDigits: 1 }));
    const stamp = preview ? `<span class="exp-preview-tag">PREVIEW</span>`: "";

    const metaBar = document.getElementById( "expiry-meta-bar");
    if (metaBar) {
      const nxt = rawGb.next_expiry && rawGb.next_expiry.label ? ` · next expiry ${rawGb.next_expiry.label}`: "";
      const lotTxt = gb.lot ? ` · lot ${gb.lot}`: "";
      const closedTxt = gb.session_closed ? " · session closed": "";
      metaBar.innerHTML = preview
        ? `<span><b>NIFTY</b> ·  sample expiry Tuesday · lot 65 · 14:11 IST</span><span class="exp-preview-tag">PREVIEW · AUDIO OFF</span>`
        : realExpiry
          ? `<span><b>${esc(sym)}</b> ·  expiry session${lotTxt}${closedTxt} · ${gb.watching ? "before 13:45 freeze": "afternoon desk"}</span>`
          : `<span><b>${esc(sym)}</b> ·  not expiry${lotTxt}${nxt} · preview off</span>`;
    }

    const previewBanner = document.getElementById( "expiry-preview-banner");
    if (previewBanner) previewBanner.style.display = preview ? "flex": "none";

    const quiet = document.getElementById( "expiry-quiet");
    const live = document.getElementById( "expiry-live");
    const quietLine = document.getElementById( "expiry-quiet-line");
    const nextDateEl = document.getElementById( "expiry-next-date");
    if (quiet) quiet.style.display = expiry ? "none": "block";
    if (live) live.style.display = expiry ? "block": "none";
    if (nextDateEl) {
      nextDateEl.textContent = (rawGb.next_expiry && rawGb.next_expiry.label) || "Next expiry";
    }
    if (quietLine && !expiry) {
      const nxt = rawGb.next_expiry && rawGb.next_expiry.label ? `until ${rawGb.next_expiry.label}`: "";
      quietLine.textContent =`This module stays quiet ${nxt}. Preview layout draws the afternoon screen with a PREVIEW stamp on every row and does not arm audio.`;
    }

    // On real expiry, Suggested Play yields to blast + study on this tab.
    const structCard = document.getElementById( "book-structure-card");
    if (structCard && realExpiry) structCard.style.display ="none";

    // News ≥5 override still must show on expiry (structure card is hidden).
    const expiryNews = document.getElementById( "expiry-news-banner");
    if (expiryNews) {
      const ov = (data && data.structures && data.structures.news_override) || null;
      if (realExpiry && ov && ov.banner) {
        expiryNews.style.display ="block";
        expiryNews.textContent = ov.banner;
      } else {
        expiryNews.style.display ="none";
        expiryNews.textContent ="";
      }
    }

    // Ladder card (Morning vs Afternoon)
    const ladderTitle = document.getElementById( "expiry-ladder-title");
    const ladderSub = document.getElementById( "expiry-ladder-sub");
    const ladderRowsEl = document.getElementById( "expiry-ladder-rows");
    const pinBadge = document.getElementById( "expiry-pin-badge");
    const freezeBtn = document.getElementById( "expiry-freeze-btn");
    const morning = expiry && !!gb.watching;

    if (ladderTitle) {
      ladderTitle.innerHTML = (morning ? "Watching": "Three anchors, three prices") + stamp;
    }
    if (pinBadge) {
      pinBadge.textContent = gb.pin_flag || (morning ? "Unfrozen": "");
      pinBadge.style.display = pinBadge.textContent ? "inline-block": "none";
    }
    if (ladderSub) {
      ladderSub.textContent = morning
        ? "Before 13:45 nothing is frozen. Freeze now locks the current nearest strike and the magnet."
        : `ATM, the parity strike, and the magnet are separate rows.${gb.pin_flag ? `Max pain vs value area: ${gb.pin_flag}.`: ""}`;
    }
    if (ladderRowsEl) {
      const lrows = gb.ladder_rows || [];
      ladderRowsEl.innerHTML = lrows.length
        ? lrows.map((r) =>`
            <div class="exp-ladder-row${r.mark ? "is-mark": ""}">
              <b>${fmtNum(r.price)}${stamp}</b>
              <span>${esc(r.label)}</span>
            </div>`).join( "")
        : `<div class="session-desk-sub">Waiting for live anchor strikes.</div>`;
    }
    if (freezeBtn) {
      if (preview || gb.session_closed) {
        freezeBtn.textContent = preview ? "Freeze now · preview": "Freeze now · session closed";
        freezeBtn.disabled = true;
        freezeBtn.className ="btn btn-secondary";
      } else if (gb.frozen) {
        const hhmm = (gb.anchors && gb.anchors.hhmm) || "13:45";
        freezeBtn.textContent =`Freeze now · already ${hhmm}`;
        freezeBtn.disabled = true;
        freezeBtn.className ="btn btn-secondary";
      } else {
        freezeBtn.textContent ="Freeze now";
        freezeBtn.disabled = false;
        freezeBtn.className ="btn btn-primary";
      }
    }

    // Location score side card (hidden in morning watching? Keep visible in afternoon, dimmed in morning)
    const card = document.getElementById( "gamma-blast-card");
    if (card) {
      card.style.display = morning ? "none": "flex";
      if (expiry && (gb.stale || gb.expiry_desk_error || gb.blast_error)) {
        card.style.borderLeftColor ="var(--warn)";
      }
      if (preview) {
        const b = document.getElementById( "gamma-blast-badge");
        const d = document.getElementById( "gamma-blast-desc");
        const s = document.getElementById( "gamma-blast-score");
        if (b) b.textContent = plainChrome(gb.badge) || gb.badge || "—";
        if (d) d.textContent = plainChrome(gb.description) || gb.description || "";
        if (s) s.textContent =`${gb.score}/100`;
      }
      [ "gb-preview-heartbeat", "gb-preview-siren", "gb-preview-stop"].forEach((id) => {
        const btn = document.getElementById(id);
        if (btn) btn.disabled = preview;
      });
      if (!morning) renderGammaBlastDeskStrip(gb);
    }

    const clocks = document.getElementById( "gamma-blast-clocks");
    if (clocks) {
      if (!expiry) {
        clocks.textContent ="";
      } else if (gb.expiry_desk_error || gb.blast_error) {
        clocks.textContent =`Expiry desk error: ${gb.expiry_desk_error || gb.blast_error}. Not a fresh read.`;
      } else if (gb.watching) {
        clocks.textContent ="Watching. Anchors freeze at 13:45, or when you press Freeze now.";
      } else if (gb.cross_state === "no_cross") {
        const loc = gb.location_score != null ? gb.location_score : gb.score;
        clocks.textContent =`No cross yet. Location score ${loc != null ? loc : "—"} is a separate map.`;
      } else if (gb.cross_state === "unconfirmed") {
        clocks.textContent ="Crossed, not yet confirmed (10 pts for 45 s). No crossover grade until it is.";
      } else {
        const bits = [];
        if (gb.cross_score != null) {
          const g = String(gb.cross_grade || "").toUpperCase();
          const word = g.includes("TRUE") ? "TRUE": g.includes("WEAK") ? "WEAK": g.includes("FAKE") ? "FAKE": "graded";
          bits.push( `Crossover grade ${gb.cross_score}/100 · ${word}`);
        }
        const loc = gb.location_score != null ? gb.location_score : gb.score;
        if (loc != null) bits.push( `Location ${loc}`);
        if (gb.ignition_clock) bits.push( `Ignition ${gb.ignition_clock}`);
        if (gb.pin_flag) bits.push(gb.pin_flag);
        if (gb.ignition_notice) bits.push( "Early ignition notice");
        if (gb.session_closed) bits.push( "Session closed");
        else if (gb.held) bits.push( `Last complete read, ${gb.age_s}s old`);
        else if (gb.stale) bits.push( `Stale, ${gb.age_s}s`);
        clocks.textContent = bits.join(" · ");
      }
    }

    // Hero stats (Morning: 2 stats; Afternoon: 3 stats)
    const heroStats = document.getElementById( "expiry-hero-stats");
    if (heroStats) {
      if (!expiry) {
        heroStats.innerHTML ="";
      } else if (morning) {
        const crossLbl = gb.cross_state === "confirmed"
          ? "Confirmed"
          : gb.cross_state === "unconfirmed"
            ? "Unconfirmed"
            : "No cross";
        heroStats.innerHTML =`
          <div class="exp-stat"><small>Before the 13:45 freeze</small><b>Watching</b></div>
          <div class="exp-stat"><small>Call vs put at the parity strike</small><b>${esc(crossLbl)}</b></div>`;
      } else {
        const gradeVal = gb.cross_score != null ? `${gb.cross_score}`: "—";
        // Neutral grade words for the UI. Internal LEAN/RUN/FADE stay for the siren gate only.
        let gradeLbl ="No confirmed cross";
        if (gb.cross_grade) {
          const g = String(gb.cross_grade).toUpperCase();
          if (g.includes("TRUE")) gradeLbl ="TRUE, 0–100";
          else if (g.includes("WEAK")) gradeLbl ="WEAK / unconfirmed, 0–100";
          else if (g.includes("FAKE")) gradeLbl ="FAKE, 0–100";
          else gradeLbl ="Grade, 0–100";
        } else if (gb.cross_state === "unconfirmed") {
          gradeLbl ="Unconfirmed (<10pt / 45s)";
        }
        const tone = gb.cross_score >= 60 ? "is-go": gb.cross_score != null && gb.cross_score < 35 ? "is-stop": "";
        const clockVal = gb.cross_elapsed_min != null ? `${gb.cross_elapsed_min} min`: (gb.ignition_clock ? esc(gb.ignition_clock) : "—");
        const clockLbl = gb.ignition_clock === "fast"? "Fast TRUE": gb.ignition_clock === "slow"? "Slow TRUE": "Ignition clock";
        const ageVal = gb.session_closed ? "EOD": (gb.age_s != null ? `${gb.age_s}s`: "Live");
        heroStats.innerHTML =`
          <div class="exp-stat${tone}"><small>${gradeLbl}${stamp}</small><b>${gradeVal}</b></div>
          <div class="exp-stat"><small>${clockLbl}${stamp}</small><b>${clockVal}</b></div>
          <div class="exp-stat"><small>Age of last read${stamp}</small><b>${esc(ageVal)}</b></div>`;
      }
    }

    // Weight breakdown 3-bar chart (Afternoon when confirmed cross exists, or preview)
    const wCard = document.getElementById( "expiry-weights-card");
    const wSub = document.getElementById( "expiry-weights-sub");
    const wBars = document.getElementById( "expiry-weights-bars");
    if (wCard && wBars) {
      const w = gb.cross_weights;
      if (!morning && w) {
        wCard.style.display ="block";
        if (wSub) {
          wSub.innerHTML =`Ignition max 50, thrust max 20, path max 30.${gb.cross_hhmm ? `From the ${esc(gb.cross_hhmm)} ${esc(gb.cross_direction || "")}-cross.`: ""}${stamp}`;
        }
        const items = [
          { name: "Ignition 50", val: Number(w.ignition || 0), max: 50 },
          { name: "Thrust 20", val: Number(w.thrust || 0), max: 20 },
          { name: "Path 30", val: Number(w.path || 0), max: 30 },
        ];
        wBars.innerHTML = items.map((it) => {
          const pct = Math.max(0, Math.min(100, (it.val / it.max) * 100));
          return`
            <div class="exp-w-row">
              <span>${it.name}${stamp}</span>
              <div class="exp-w-track"><div class="exp-w-fill"style="width:${pct.toFixed(1)}%"></div></div>
              <b>${it.val.toFixed(0)} pts</b>
            </div>`;
        }).join( "");
      } else {
        wCard.style.display ="none";
      }
    }

    // Call/Put premium line chart + 3-row anchor table
    const chartTitle = document.getElementById( "expiry-chart-title");
    const chartSub = document.getElementById( "expiry-chart-sub");
    const premChart = document.getElementById( "expiry-prem-chart");
    const crossBody = document.getElementById( "crossover-watch-body");
    if (chartTitle) {
      const kLbl = gb.premium_series_strike ? `${fmtNum(gb.premium_series_strike)}`: "";
      chartTitle.innerHTML = (morning
        ? `Call and put at the live nearest strike${kLbl}`
        : `Call and put at the frozen ATM${kLbl}`) + stamp;
    }
    if (chartSub) {
      chartSub.textContent = morning
        ? "Horizontal axis: time IST. Vertical axis: premium, points. With fewer than two spot prints, the cross is read from this pair."
        : "Horizontal axis: time IST. Vertical axis: premium, points. By parity, call − put locates spot against the strike.";
    }
    if (premChart) {
      premChart.innerHTML = _svgPremChart(gb.premium_series, preview);
    }

    const anchors = document.getElementById( "expiry-anchors");
    if (anchors) {
      const rows = gb.anchor_rows || [];
      if (!gb.frozen || !rows.length) {
        anchors.innerHTML =`<div class="session-desk-sub">Anchors are not frozen.${stamp}</div>`;
      } else {
        const body = rows.map((r) => {
          const gap = r.gap == null ? "—": `${r.gap >= 0 ? "+": ""}${r.gap}`;
          return`<tr><td>${esc(r.label)}${stamp}</td><td>${fmtPx(r.strike)}</td><td>${fmtPx(r.call_ltp)}</td><td>${fmtPx(r.put_ltp)}</td><td>${esc(gap)}</td></tr>`;
        }).join( "");
        const basis = gb.cross_basis === "premium"
          ? "Cross read from premiums (fewer than two spot prints)."
          : "Cross read from spot minus parity strike.";
        anchors.innerHTML =`<table class="expiry-anchor-table"><thead><tr><th>Anchor</th><th>Strike</th><th>Call</th><th>Put</th><th>Call−Put</th></tr></thead><tbody>${body}</tbody></table><div class="session-desk-sub">${basis}</div>`;
      }
    }
    const finalWin = document.getElementById( "expiry-final-window");
    if (finalWin) {
      if (!expiry) {
        finalWin.textContent ="";
      } else {
        finalWin.innerHTML = _expiryFinalWindowHtml(gb, stamp);
      }
    }
    // Own the crossover body so a later poll never reintroduces the legacy live-book block under a preview chart.
    if (crossBody) {
      if (!expiry) {
        crossBody.textContent ="";
      } else if (preview) {
        crossBody.innerHTML =`<div class="session-desk-sub">Sample premiums only.${stamp} Live book lines are not shown under Preview.</div>`;
      } else if ((gb.premium_series || []).length >= 2) {
        const last = gb.premium_series[gb.premium_series.length - 1];
        const gap = (last.call_ltp != null && last.put_ltp != null)
          ? (Number(last.call_ltp) - Number(last.put_ltp))
          : null;
        const gapTxt = gap == null ? "—": `${gap >= 0 ? "+": ""}${gap.toFixed(2)}`;
        crossBody.innerHTML =`<div class="session-desk-sub">Latest print at ${esc(gb.premium_series_strike)} · call ${esc(last.call_ltp)} / put ${esc(last.put_ltp)} · call−put ${esc(gapTxt)}. ${gap != null && gap < 0 ? "Put premium is above the call. By parity, spot is below this strike.": gap != null && gap >0 ? "Call premium is above the put. By parity, spot is above this strike.": ""}</div>`;
      } else {
        crossBody.textContent ="Waiting for paired premiums.";
      }
    }

    // Study model card with 5-step stepper (Afternoon only)
    const studyCard = document.getElementById( "expiry-study");
    const studyTitle = document.getElementById( "expiry-study-title");
    const study = document.getElementById( "expiry-study-body");
    if (studyCard) studyCard.style.display = morning ? "none": "block";
    if (studyTitle) {
      const parity = gb.anchors && gb.anchors.parity != null ? Number(gb.anchors.parity) : null;
      const atm = gb.anchors && gb.anchors.atm != null ? Number(gb.anchors.atm) : null;
      let kStr ="";
      if (parity != null && atm != null && parity === atm) {
        kStr =`on ${fmtNum(parity)} (parity equals ATM)`;
      } else if (parity != null) {
        kStr =`on ${fmtNum(parity)}, not on the ATM`;
      }
      studyTitle.innerHTML =`Study model${kStr} · experimental`+ stamp;
    }
    if (study) {
      if (!expiry) {
        study.innerHTML ="";
      } else if (gb.study_gate !== "on" && gb.study_gate !== "nifty") {
        study.innerHTML =`<div class="session-desk-sub">${esc(gb.study_action || "Study gate off. Siren uses the location score and cover grade only.")}</div>`;
      } else {
        const st = String(gb.study_state || "WATCH").toUpperCase();
        const trade = String(gb.study_trade || "").toUpperCase();
        // Neutral stepper labels. Internal LEAN/RUN/FADE stay for the siren gate; the UI does not say lean/fade/run.
        const steps = [
          { id: "WATCH", label: "WATCH", on: st === "WATCH"},
          { id: "WATCH+", label: "WATCH+", on: st === "WATCH+"},
          { id: "15:00", label: "15:00", on: false },
          { id: "HELD", label: "HELD", on: st === "LEAN" || st === "RUN" || trade.startsWith( "HOLD") || trade.startsWith( "ENTER") },
          { id: "FAILED", label: "FAILED", on: st === "FADE" || trade.startsWith( "EXIT") },
        ];
        let paperCell ="No entry";
        if (trade.startsWith( "ENTER")) paperCell =`Paper ${trade}`;
        else if (trade.startsWith( "HOLD")) paperCell ="Paper HOLD";
        else if (trade.startsWith( "EXIT")) paperCell =`Paper ${trade}`;
        else if (st === "LEAN" || st === "RUN") paperCell ="Paper ENTER";
        else if (st === "FADE") paperCell ="Paper flat";
        const stepper =`<div class="exp-stepper">${steps.map((s) =>
`<div class="exp-step${s.on ? "is-active": ""}">${s.label}${stamp}</div>`
        ).join( "")}</div>`;
        study.innerHTML =`
          ${stepper}
          <div class="expiry-study-grid">
            <div class="expiry-study-cell"><small>Realized delta, 10-min OLS</small><b>${gb.study_rdelta == null ? "—": esc(gb.study_rdelta)}</b></div>
            <div class="expiry-study-cell"><small>Points since 15:00</small><b>${gb.study_move3 == null ? "—": esc(gb.study_move3)}</b></div>
            <div class="expiry-study-cell"><small>Paper · trail · flat 15:25</small><b>${esc(paperCell)}</b></div>
          </div>
          <div class="session-desk-sub">${esc(gb.study_action || "Waiting for three minute prints at the parity strike.")}</div>`;
      }
    }

    const meta = document.getElementById( "session-desk-meta");
    const sd = data && data.session_desk;
    if (meta) {
      meta.textContent = sd && !sd.error
        ? `Lot ${sd.lot} · Step ${sd.step} · ${sd.sign || "short_call_short_put"}${sd.is_expiry ? " · Expiry day (15m/5m dimmed)": ""}`
        : "";
    }
    const desk = document.getElementById( "session-desk-body");
    if (desk) desk.innerHTML = sessionDeskHtml(sd);
    scrollExpiryModuleIfPending();
  }

  function scrollExpiryModuleIfPending() {
    if (!state.pendingExpiryScroll) return;
    const mod = document.getElementById( "tab-expiry");
    if (!mod || !mod.scrollIntoView) return;
    state.pendingExpiryScroll = false;
    requestAnimationFrame(() => {
      mod.scrollIntoView({ behavior: "smooth", block: "start"});
    });
  }

  function sessionLevelTableHtml(desk, fmt, esc) {
    const va = (desk && desk.value) || {};
    const bl = va.book_levels || {};
    const fut = (desk && desk.futures) || {};
    const bm = (desk && desk.big_money) || {};
    const px = (v) =>(v == null || !Number.isFinite(Number(v)) || Number(v) <= 0 ? "—": fmt(v));
    const futPx = (fut && (fut.near_px || fut.ltp)) || (bm.heaviest && (bm.heaviest.spot_equiv || bm.heaviest.price));
    return`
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
    if (!desk) return`<div class="session-desk-sub">Session strip unavailable.</div>`;
    const esc = (s) =>String(s == null ? "—": s).replace(/</g, "&lt;");
    const fmt = (v) =>(v == null || !Number.isFinite(Number(v)) ? "—": Number(v).toLocaleString( "en-IN", { maximumFractionDigits: 1 }));
    if (desk.error) return`<div class="session-desk-sub"style="color:var(--warn)">Session map unavailable: ${esc(desk.error)}. Not a fresh read.</div>`;
    const lv = desk.levels || {};
    const va = desk.value || {};
    const vol = desk.volume || {};
    const bm = desk.big_money || {};
    const fl = desk.flow || {};
    const fut = desk.futures || {};
    const levelTable = sessionLevelTableHtml(desk, fmt, esc);
    const fmtVol = (v) => {
      const n = Number(v);
      if (!Number.isFinite(n) || n <= 0) return"—";
      if (n >= 1e7) return`${(n / 1e7).toFixed(1)} Cr`;
      if (n >= 1e5) return`${(n / 1e5).toFixed(1)} L`;
      if (n >= 1e3) return`${(n / 1e3).toFixed(1)} K`;
      return String(Math.round(n));
    };

    // 1. Big-money profile card (dominant futures contract, single prints >= ₹1 cr, bursts stay out)
    let bmHtml ="";
    if (!bm.waiting && bm.heaviest) {
      const hv = bm.heaviest;
      const tot = Number(hv.total || 0) || 1;
      const bPct = (Number(hv.buy || 0) / tot) * 100;
      const sPct = (Number(hv.sell || 0) / tot) * 100;
      const mPct = Math.max(0, 100 - bPct - sPct);
      const spEq = hv.spot_equiv != null ? ` · spot-equivalent ${fmt(hv.spot_equiv)}`: "";
      const binsRow = (bm.top_bins || []).map((b) =>
`<span class="sd-bm-bin">${fmt(b.price)} · ₹${fmt(b.total)} cr</span>`
      ).join( "");
      bmHtml =`
        <div class="session-desk-panel sd-bm-card">
          <div class="session-desk-panel-label">
            <span>Big-money profile</span>
            <span>${esc(bm.expiry || "Dominant future")} · ${esc(bm.step || 25)}-pt bins · ${esc(bm.n_print || 0)} prints (₹${fmt(bm.sum_cr)} cr)</span>
          </div>
          <div class="sd-bm-head">
            <span>Heaviest bin <b>${fmt(hv.price)}</b> futures${spEq}</span>
            <span>Buy ${fmt(hv.buy)} · Sell ${fmt(hv.sell)} · Mid ${fmt(hv.mid)} cr</span>
          </div>
          <div class="sd-bm-bar"title="Buy / Sell / Mid notional share in heaviest bin">
            <div class="sd-bm-buy"style="width:${bPct.toFixed(1)}%"></div>
            <div class="sd-bm-sell"style="width:${sPct.toFixed(1)}%"></div>
            <div class="sd-bm-mid"style="width:${mPct.toFixed(1)}%"></div>
          </div>
          <div class="sd-bm-bins">${binsRow}</div>
          <div class="session-desk-sub">Single prints, ₹1 crore floor, dominant contract only.${bm.basis != null ? `Futures basis ${bm.basis >= 0 ? "+": ""}${bm.basis} pts.`: ""} Bursts stay out.</div>
        </div>`;
    } else {
      bmHtml =`
        <div class="session-desk-panel sd-bm-card">
          <div class="session-desk-panel-label"><span>Big-money profile</span><span>${esc(bm.step || 25)}-pt bins</span></div>
          <div class="session-desk-sub">No dominant-contract prints ≥ ₹1 crore recorded yet for this session. Bursts stay out.</div>
        </div>`;
    }

    // 2. Value map: one shared TPO+VP histogram (matching bins) + Book levels rail
    // Today's candle sits in the flow row (between rupees added and aggregate OI).
    let vmapHtml ="";
    let candleHtml ="";
    if (va.waiting) {
      vmapHtml =`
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
      candleHtml =`
        <div class="session-desk-panel sd-candle-panel">
          <div class="session-desk-panel-label"><span>Today's candle</span><span>Close = spot</span></div>
          <div class="session-desk-sub">Waiting for the cash session path (${va.n_bars || 0}/30).</div>
        </div>`;
    } else {
      const bins = va.bins || [];
      const maxMin = Math.max(1, ...bins.map((b) =>Number(b.minutes || 0)));
      const maxVol = Math.max(1, ...bins.map((b) =>Number(b.volume || 0)));
      const priorPoc = va.prior && va.prior.poc != null ? Number(va.prior.poc) : null;
      const spotPx = Number(va.live_spot || va.close || 0);
      const pocPx = Number(va.poc || 0);
      const valPx = Number(va.val || 0);
      const vahPx = Number(va.vah || 0);
      const vpocPx = Number(vol.vpoc || 0);
      const vpVal = Number(vol.val || 0);
      const vpVah = Number(vol.vah || 0);
      const hasVp = !vol.waiting && bins.some((b) =>Number(b.volume || 0) >0);
      const dualRows = bins.map((b) => {
        const inTpoVa = b.hi >= valPx && b.lo <= vahPx;
        const inVpVa = hasVp && b.hi >= vpVal && b.lo <= vpVah;
        const isSpot = spotPx >= b.lo && spotPx <= b.hi;
        const isPoc = pocPx >= b.lo && pocPx <= b.hi;
        const isVpoc = hasVp && vpocPx >= b.lo && vpocPx <= b.hi;
        const isPrior = priorPoc != null && priorPoc >= b.lo && priorPoc <= b.hi;
        const tpoRole = isSpot ? "spot": isPoc ? "poc": isPrior ? "prior": inTpoVa ? "value": "outside";
        const vpRole = isSpot ? "spot": isVpoc ? "vpoc": inVpVa ? "value": "outside";
        const tags = [];
        if (isSpot) tags.push( "Spot");
        if (isPoc) tags.push( "POC");
        if (isVpoc) tags.push( "VPOC");
        if (isPrior) tags.push( "Prior POC");
        const tw = Number(b.minutes || 0) >0 ? Math.max(3, (Number(b.minutes || 0) / maxMin) * 100) : 0;
        const vw = hasVp && Number(b.volume || 0) >0 ? Math.max(3, (Number(b.volume || 0) / maxVol) * 100) : 0;
        const minLbl =`${b.minutes || 0}m`;
        const volLbl = hasVp ? fmtVol(b.volume) : "—";
        const tip =`${fmt(b.price)} · ${minLbl} TPO · ${volLbl} VP${tags.length ? ` · ${tags.join(" · ")}`: ""}`;
        return`
          <div class="sd-mirror-row"title="${tip}">
            <span class="sd-mirror-lbl is-tpo">${minLbl}</span>
            <div class="sd-mirror-track is-tpo"><div class="sd-tpo-fill is-${tpoRole}"style="width:${tw.toFixed(1)}%"></div></div>
            <span class="sd-mirror-px">${fmt(b.price)}</span>
            <div class="sd-mirror-track is-vp"><div class="sd-vp-fill is-${vpRole}"style="width:${vw.toFixed(1)}%"></div></div>
            <span class="sd-mirror-lbl is-vp">${volLbl}</span>
          </div>`;
      }).join( "");

      // Today's vertical candle on the floored axis (0.4% half-range) so off-scale pins match.
      const sessHi = Number(va.high || 0), sessLo = Number(va.low || 0);
      const hi = Number(va.axis_high != null ? va.axis_high : sessHi);
      const lo = Number(va.axis_low != null ? va.axis_low : sessLo);
      const op = Number(va.open || sessLo), cl = Number(va.close || spotPx || op);
      const span = hi - lo || 1;
      const cH = 164;
      const cy = (px) =>Math.max(0, Math.min(cH, ((hi - Number(px)) / span) * cH));
      const bTop = Math.min(cy(op), cy(cl));
      const bH = Math.max(6, Math.abs(cy(op) - cy(cl)));
      const up = cl >= op;
      const midPx = (sessHi + sessLo) / 2.0;
      const offItems = (va.off_scale || []).map((o) => {
        const above = Number(o.price) >= midPx;
        return`<div class="sd-off-scale is-${above ? "top": "bot"}"><b>${fmt(o.price)}</b>${esc(o.label)} · ${above ? "↑": "↓"} off scale</div>`;
      }).join( "");
      candleHtml =`
        <div class="session-desk-panel sd-candle-panel">
          <div class="session-desk-panel-label"><span>Today's candle</span><span>Close = spot</span></div>
          <div class="session-desk-sub">Open ${fmt(op)} · Close ${fmt(cl)}</div>
          <div class="sd-candle-stage"style="height:${cH}px">
            <div class="sd-candle-wick"style="top:${cy(hi).toFixed(1)}px;height:${Math.max(2, cy(lo) - cy(hi)).toFixed(1)}px"></div>
            <div class="sd-candle-body ${up ? "is-up": "is-down"}"style="top:${bTop.toFixed(1)}px;height:${bH.toFixed(1)}px"></div>
          </div>
          <div class="session-desk-sub"style="font-family:var(--mono)">H ${fmt(hi)} · L ${fmt(lo)}</div>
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
      ].map((r) =>`
        <div class="sd-rail-row">
          <span>${r.name}</span>
          <b>${r.px != null && Number(r.px) >0 ? fmt(r.px) : "—"}</b>
        </div>`).join( "");

      const priorTxt = va.prior ? `Prior value (${esc(va.prior.day)}): ${fmt(va.prior.val)}–${fmt(va.prior.vah)} (POC ${fmt(va.prior.poc)}).`: "";
      const weekTxt = _sessionDesk5dOn && va.weekly
        ? `5-day composite: ${fmt(va.weekly.val)}–${fmt(va.weekly.vah)} (POC ${fmt(va.weekly.poc)}).`
        : "";
      const basisTxt = vol.basis != null
        ? ` · VP basis ${vol.basis >= 0 ? "+": ""}${fmt(vol.basis)} → cash`
        : "";
      const vpMeta = hasVp
        ? ` · VP ${vol.n_bars || 0} bars · VPOC ${fmt(vol.vpoc)} · total ${fmtVol(vol.total_volume)}${basisTxt}`
        : " · VP waiting";

      vmapHtml =`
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
              ${hasVp ? `<span>VPOC <b>${fmt(vol.vpoc)}</b></span>`: ""}
            </div>
            <div class="sd-dual-legend"><span class="is-tpo">← TPO minutes</span><span class="is-vp">VP volume →</span></div>
            <div class="sd-tpo-list">${dualRows || `<div class="session-desk-sub">No histogram bins.</div>`}</div>
            <div class="session-desk-sub"style="margin-top:6px;display:flex;justify-content:space-between;align-items:center;gap:6px;flex-wrap:wrap">
              <span>${esc(va.shape)} · time-at-POC ${esc(va.concentration)}${vpMeta}</span>
              ${va.weekly ? `<button type="button"class="btn btn-secondary sd-5d-btn"onclick="window.toggleSessionDesk5d()">5-day overlay: ${_sessionDesk5dOn ? "ON": "OFF"}</button>`: ""}
            </div>
          </div>
          <div class="session-desk-panel">
            <div class="session-desk-panel-label"><span>Levels on the same prices</span><span>Lot ${esc(desk.lot)}</span></div>
            <div class="sd-rail-list">${railList}</div>
            <div class="session-desk-sub"style="margin-top:6px">
              Top put OI ${fmt(lv.support_top)} · Top call OI ${fmt(lv.resistance_top)}. ${priorTxt}${weekTxt}${bl.expired_note ? "Near-expiry walls that print as zero are shown as —.": ""}
            </div>
            <div class="session-desk-sub"style="margin-top:4px">Legend: blue spot · orange POC/VPOC · purple prior · blue TPO VA · green VP.</div>
          </div>
        </div>`;
    }

    if (!candleHtml) {
      candleHtml =`
        <div class="session-desk-panel sd-candle-panel">
          <div class="session-desk-panel-label"><span>Today's candle</span><span>Close = spot</span></div>
          <div class="session-desk-sub">Candle unavailable.</div>
        </div>`;
    }

    // 3. Flow bars (Rupees added, nearest expiry) + Futures 2x2 board & 5 window tiles
    let flowHtml ="";
    if (fl.waiting || !(fl.windows || []).length) {
      flowHtml =`<div class="session-desk-sub">Waiting for two intraday per-strike OI snapshots.</div>`;
    } else {
      const maxCr = Math.max(0.1, ...(fl.windows || []).map((w) =>Number(w.cr || 0)));
      const bars = (fl.windows || []).map((w) => {
        const pct = Math.max(2, (Number(w.cr || 0) / maxCr) * 100);
        const unit = w.unit === "inr"? "cr": "lots";
        return`
          <div class="sd-flow-row${w.dim ? "is-dimmed": ""}">
            <span class="sd-flow-win">${esc(w.name)}</span>
            <div class="sd-flow-track"><div class="sd-flow-fill"style="width:${pct.toFixed(1)}%"></div></div>
            <span class="sd-flow-val">${fmt(w.cr)}${unit} · ${esc(w.label)}${w.dim ? " · dim": ""}</span>
          </div>`;
      }).join( "");
      const dl = fl.day_leader;
      const kindWord = dl && dl.kind === "write"? "writing": dl && dl.kind === "long"? "buying": (dl && dl.kind);
      const leaderTxt = dl
        ? `Day leader: ${fmt(dl.strike)} ${esc(dl.side)}-${esc(kindWord)} (${dl.unit === "inr"? `₹${fmt(dl.cr)} cr`: `${fmt(dl.cr)} lots`} since open).`
        : "No single dominant strike since open.";
      flowHtml =`<div class="sd-flow-list">${bars}</div><div class="session-desk-sub"style="margin-top:6px">${leaderTxt}</div>`;
    }

    let futHtml ="";
    if (fut.waiting || !(fut.windows || []).length) {
      futHtml =`<div class="session-desk-sub">Waiting for a second intraday futures snapshot.</div>`;
    } else {
      const qNorm = String(fut.quadrant || "").toLowerCase();
      const quads = [
        { key: "long build-up", title: "Long Build-Up", sub: "Price up, OI up"},
        { key: "short covering", title: "Short Covering", sub: "Price up, OI down"},
        { key: "short build-up", title: "Short Build-Up", sub: "Price down, OI up"},
        { key: "long unwinding", title: "Long Unwinding", sub: "Price down, OI down"},
      ];
      const qGrid =`<div class="sd-quad-grid">${quads.map((q) =>
`<div class="sd-quad-cell${qNorm === q.key ? "is-active": ""}"><b>${q.title}</b><small>${q.sub}</small></div>`
      ).join( "")}</div>`;
      const tiles =`<div class="sd-ftiles-grid">${(fut.windows || []).map((w) => {
        const dp = w.dprice == null ? "—": `${w.dprice >= 0 ? "+": ""}${w.dprice}`;
        const doi = w.doi_pct != null
          ? `${w.doi_pct >= 0 ? "+": ""}${w.doi_pct}%`
          : (w.doi == null ? "—": `${w.doi >= 0 ? "+": ""}${fmt(w.doi)}`);
        const turn = w.turnover_pct != null ? `Turn ${w.turnover_pct}%`: "";
        return`
          <div class="sd-ftile${w.dim ? "is-dimmed": ""}">
            <b>${esc(w.name)}</b>
            <span>${esc(w.label)}</span>
            <small>${esc(dp)} · OI ${esc(doi)}</small>
            <small>${esc(turn)}${w.dim ? " · dim": ""}</small>
          </div>`;
      }).join( "")}</div>`;
      futHtml = qGrid + tiles;
    }

    return`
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

  window.freezeExpiryAnchors = async function () {
    const sym = (state.symbol || "NIFTY").toUpperCase();
    try {
      const res = await fetch( `/api/expiry/freeze?symbol=${encodeURIComponent(sym)}`, { method: "POST"});
      const body = await res.json();
      if (!body.ok) {
        const msg = body.error === "not_expiry"
          ? "Freeze is for expiry sessions only. Nothing was written."
          : "Freeze did not lock. The chain is unavailable.";
        showToast(msg, "!");
        return;
      }
      showToast( "Anchors frozen. Nothing was sent.", "•");
      if (typeof loadCockpit === "function") loadCockpit();
    } catch (e) {
      showToast( "Freeze did not lock.", "!");
    }
  };

  window.stopGammaBlastPreview = function () {
    _endBlastPreview();
    stopGammaBlastAudio();
    showToast( "Gamma-blast preview stopped", "");
  };

  window.previewGammaBlastHeartbeat = function () {
    state.blastPreviewActive = true;
    state.blastAudioMode = null;
    startGammaBlastHeartbeat({ force: true, durationMs: 6000 });
    showToast( "Preview: coiling heartbeat (~6s loop)", "");
  };

  window.previewGammaBlastSiren = function () {
    state.blastPreviewActive = true;
    state.blastAudioMode = null;
    startGammaBlastSiren({ force: true, preview: true });
    showToast( "Preview: blast engine rev (idle→spike→fade)", "");
  };

  function formatInrLevel(n) {
    const v = Number(n);
    if (!Number.isFinite(v) || v <= 0) return"";
    return`₹${v.toLocaleString( "en-IN", { maximumFractionDigits: 1 })}`;
  }

  function sentinelTargetMarkup(s) {
    const entry = Number(s.entry_price || 0);
    const pts = Number(s.target_1_pts || 0);
    if (!(entry >0) || !(pts >0)) return"";
    const bias = String(s.bias || "").toUpperCase();
    const cat = String(s.category || "").toUpperCase();
    const isShort = bias === "SHORT" || (bias !== "LONG" && cat.includes("BEAR"));
    const spot = isShort ? entry - pts : entry + pts;
    const ptsTxt = pts.toLocaleString( "en-IN", { maximumFractionDigits: 1 });
    return`<span>5m Target: <b style="color:var(--go)">${formatInrLevel(spot)} (${ptsTxt} pts)</b></span>`;
  }

  function spotTargetBesideInval(card) {
    const spot = Number(card && (card.target_1_spot || card.target_spot) || 0);
    if (!(spot >0)) return"";
    const inval = Number(card.spot_invalidation || 0);
    const pts = inval >0 ? Math.abs(spot - inval) : 0;
    const ptsTxt = pts >0 ? ` · ${pts.toLocaleString( "en-IN", { maximumFractionDigits: 0 })} pts from inval`: "";
    return` · <span style="color:var(--go)"><b>Target spot:</b>${formatInrLevel(spot)}${ptsTxt}</span>`;
  }

  // -------------------------------------------------------------------------
  // Real-Time Sentinel Signals Tracker & Sound Alert Dispatcher
  // -------------------------------------------------------------------------
  // Attention rule: at most ONE sound — the single newest live print that needs
  // attention right now. Index switch, session catch-up, and older rows stay silent.
  const SENTINEL_SOUND_MAX_AGE_MS = 90 * 1000;

  function clearPendingSentinelSounds() {
    (state.pendingSentinelSoundTimers || []).forEach((id) =>clearTimeout(id));
    state.pendingSentinelSoundTimers = [];
  }

  function seedSentinelSignalIds(signals, currentSym) {
    const initialSet = new Set();
    if (Array.isArray(signals)) {
      signals.forEach((s) => {
        const id = s.event_id || `${s.type}_${s.time || s.bar_start_ts}`;
        if (id) initialSet.add(id);
      });
    }
    state.seenSentinelSignals[currentSym] = initialSet;
    state.sentinelInitialized[currentSym] = true;
  }

  function sentinelSignalAgeMs(s) {
    const now = Date.now();
    if (typeof s.ts === "number" && Number.isFinite(s.ts)) {
      const ms = s.ts >1e12 ? s.ts : s.ts * 1000;
      return now - ms;
    }
    const raw = s.bar_start_ts || s.time;
    if (!raw) return null;
    if (typeof raw === "number" && Number.isFinite(raw)) {
      const ms = raw >1e12 ? raw : raw * 1000;
      return now - ms;
    }
    const parsed = Date.parse(String(raw));
    if (!Number.isNaN(parsed)) return now - parsed;
    // Display stamps like"01-11-2026 09:15:00 IST"are not reliable across days; treat as stale.
    return null;
  }

  function isLiveAttentionSignal(s) {
    const age = sentinelSignalAgeMs(s);
    if (age == null) return false;
    return age >= 0 && age <= SENTINEL_SOUND_MAX_AGE_MS;
  }

  const GO_REFRESH_DEBOUNCE_MS = 1500;
  const GO_REFRESH_MIN_GAP_MS = 2500;

  function _goRefreshState() {
    if (!state.goRefresh) {
      state.goRefresh = {
        timer: null,
        inflight: false,
        pending: false,
        pendingReason: null,
        lastStartedAt: 0,
        lastSignalEventId: null,
      };
    }
    return state.goRefresh;
  }

  function clearGoDeskRefreshSchedule() {
    const gr = _goRefreshState();
    if (gr.timer) clearTimeout(gr.timer);
    gr.timer = null;
    gr.pending = false;
    gr.pendingReason = null;
  }

  /**
   * Absorb bursts of GO refresh triggers into one recompose.
   * - trailing debounce for soft triggers (signals)
   * - min gap between starts
   * - single in-flight; at most one pending follow-up
   */
  function requestGoDeskRefresh(reason, opts) {
    const o = opts || {};
    const gr = _goRefreshState();
    const signalId = o.signalId || null;

    if (signalId) {
      // Same signal already queued or just run — absorb duplicate polls.
      if (signalId === gr.lastSignalEventId && (gr.timer || gr.inflight || gr.pending)) {
        return;
      }
      gr.lastSignalEventId = signalId;
    }

    if (o.immediate) {
      if (gr.timer) {
        clearTimeout(gr.timer);
        gr.timer = null;
      }
      _runGoDeskRefresh(reason || "immediate");
      return;
    }

    // Trailing debounce: every new soft trigger resets the timer → one shot.
    if (gr.timer) clearTimeout(gr.timer);
    gr.timer = setTimeout(() => {
      gr.timer = null;
      _runGoDeskRefresh(reason || "debounced");
    }, GO_REFRESH_DEBOUNCE_MS);
  }

  async function _runGoDeskRefresh(reason) {
    const gr = _goRefreshState();
    if (gr.inflight) {
      gr.pending = true;
      gr.pendingReason = reason || "coalesced";
      return;
    }
    const now = Date.now();
    const elapsed = now - (gr.lastStartedAt || 0);
    if (gr.lastStartedAt && elapsed < GO_REFRESH_MIN_GAP_MS) {
      // Too soon after last start — fold into one delayed run (don't stack timers).
      if (!gr.timer) {
        const wait = GO_REFRESH_MIN_GAP_MS - elapsed;
        gr.timer = setTimeout(() => {
          gr.timer = null;
          _runGoDeskRefresh(reason || "min_gap");
        }, wait);
      } else {
        gr.pending = true;
        gr.pendingReason = reason || "min_gap";
      }
      return;
    }

    gr.inflight = true;
    gr.lastStartedAt = now;
    try {
      if (state.activeTab === "tab-recommendations") {
        if (typeof loadGoDeskFeed === "function") await loadGoDeskFeed();
      } else {
        if (typeof loadGoDesk === "function") await loadGoDesk();
      }
    } catch (e) {
      /* non-fatal */
    } finally {
      gr.inflight = false;
      if (gr.pending) {
        const nextReason = gr.pendingReason || "coalesced_pending";
        gr.pending = false;
        gr.pendingReason = null;
        requestGoDeskRefresh(nextReason, { immediate: true });
      }
    }
  }

  /** Debounced GO recompose on a new live Sentinel attention signal. */
  function scheduleGoDeskOnSignal(signal) {
    const id = signal && (signal.event_id || `${signal.type}_${signal.time || signal.bar_start_ts}`);
    requestGoDeskRefresh( "signal", { signalId: id || undefined });
  }

  function processSentinelSignals(signals, sym) {
    const currentSym = (sym || state.symbol || "NIFTY").toUpperCase();

    if (!state.seenSentinelSignals) {
      state.seenSentinelSignals = {};
    }
    if (!state.sentinelInitialized) {
      state.sentinelInitialized = {};
    }

    // Seed whatever signals (if any) existed on initial load/switch — never sound history.
    if (!state.sentinelInitialized[currentSym]) {
      clearPendingSentinelSounds();
      seedSentinelSignalIds(signals, currentSym);
      return;
    }

    if (!signals || !Array.isArray(signals) || signals.length === 0) return;

    let seenSet = state.seenSentinelSignals[currentSym] || new Set();
    state.seenSentinelSignals[currentSym] = seenSet;

    // Payload is newest-first. Mark every unseen id immediately so catch-up cannot replay.
    const newSignals = [];
    signals.forEach((s) => {
      const id = s.event_id || `${s.type}_${s.time || s.bar_start_ts}`;
      if (id && !seenSet.has(id)) {
        seenSet.add(id);
        newSignals.push(s);
      }
    });

    if (newSignals.length === 0) return;

    clearPendingSentinelSounds();

    // Empty book → many rows is session catch-up. Absorb silently.
    const priorSeenCount = seenSet.size - newSignals.length;
    if (priorSeenCount <= 0 && newSignals.length > 1) {
      return;
    }

    // Exactly one attention sound: the newest unseen row only. Older rows in the
    // same batch are marked seen above and never get a chime or toast.
    const only = newSignals[0];
    const onlyId = only.event_id || `${only.type}_${only.time || only.bar_start_ts}`;
    if (!isLiveAttentionSignal(only)) return;

    const cat = (only.category || "").toUpperCase();
    const bias = (only.bias || "").toUpperCase();
    const isBull = cat.includes("BULL") || bias === "LONG";
    const isBear = !isBull && (cat.includes("BEAR") || bias === "SHORT");
    if (!isBull && !isBear) return;

    // Event-based GO: recompose ~1.5s after a live bull/bear signal (server
    // auto-stage still dedupes FIRE fingerprints while OPEN).
    scheduleGoDeskOnSignal(only);

    if (onlyId && onlyId === state.lastSentinelSoundEventId) return;

    const now = Date.now();
    if ((now - (state.lastSentinelSoundTime || 0)) < 2000) return;

    state.lastSentinelSoundTime = now;
    state.lastSentinelSoundEventId = onlyId;
    if (isBull) playSentinelBullishSound();
    else playSentinelBearishSound();

    const icon = isBull ? "": "";
    const tag = isBull ? "BULLISH SENTINEL": "BEARISH SENTINEL";
    const scoreTxt = only.score != null ? ` · Score ${only.score}`: "";
    showToast( `${tag}: ${only.type || "Signal"}${scoreTxt}`, icon);
  }

  async function pollSentinelSignals() {
    return runSingleFlight( "sentinelSignals", async () => {
      try {
        const sym = (state.symbol || "NIFTY").toUpperCase();
        const res = await fetch( `/api/sentinel-signals?symbol=${encodeURIComponent(sym)}&limit=15`);
        if (!res.ok) return;
        const data = await res.json();
        // Ensure response matches currently active symbol before processing
        if (data && data.signals && (data.symbol || "").toUpperCase() === (state.symbol || "").toUpperCase()) {
          processSentinelSignals(data.signals, sym);
        }
      } catch (e) { }
    });
  }

  // -------------------------------------------------------------------------
  // Toast Notifications
  // -------------------------------------------------------------------------
  function showToast(message, icon ="") {
    const container = document.getElementById( "toast-container");
    if (!container) return;
    const toast = document.createElement( "div");
    toast.className ="toast";
    toast.textContent = plainChrome(message) || String(message || "");
    container.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity ="0";
      toast.style.transform ="translateX(100%)";
      toast.style.transition ="all 0.3s ease";
      setTimeout(() =>toast.remove(), 300);
    }, 4000);
  }

  // -------------------------------------------------------------------------
  // ReliabilityController — one banner source of truth (Pillar F)
  // Modes: OK | DEGRADED | NOT_READY | OFF_SESSION
  // -------------------------------------------------------------------------
  const ReliabilityController = (function () {
    const MODES = {
      OK: "OK",
      DEGRADED: "DEGRADED",
      NOT_READY: "NOT_READY",
      OFF_SESSION: "OFF_SESSION",
    };
    const TELEMETRY_WARN_S = 5;
    const TELEMETRY_CRIT_S = 30;
    let mode = MODES.OK;
    let serverMode ="OK";
    let reasons = [];
    const sources = Object.create(null);
    let marketOpen = false;
    let lastGoodBook = null;
    let tickAgeS = null;

    function mapServer(brief) {
      const dm = String((brief && brief.degrade_mode) || "OK");
      if (dm === "OFF_SESSION" || (brief && brief.market_open === false)) return MODES.OFF_SESSION;
      if (dm === "OK" && brief && brief.ready !== false) return MODES.OK;
      if (dm === "TOKEN_DEAD" || dm === "NOT_READY") return MODES.NOT_READY;
      // Scrape / LKGS: ready may stay true (fresh alternate book), but the banner
      // must not read OK — 8-Dec spent 72 minutes BOOK_NSE_SCRAPE painted green.
      if (dm === "BOOK_NSE_SCRAPE" || dm === "FEED_DOWN" || dm === "CHAIN_DEGRADED") {
        return MODES.DEGRADED;
      }
      if (brief && brief.ready === false) return MODES.NOT_READY;
      return MODES.DEGRADED;
    }

    function resolve() {
      if (serverMode === MODES.OFF_SESSION || !marketOpen) {
        // Off-session: still surface fetch failures as DEGRADED, else OFF_SESSION.
        if (Object.keys(sources).length) return MODES.DEGRADED;
        return MODES.OFF_SESSION;
      }
      if (serverMode === MODES.NOT_READY) return MODES.NOT_READY;
      if (Object.keys(sources).length) return MODES.DEGRADED;
      if (serverMode === MODES.DEGRADED) return MODES.DEGRADED;
      if (tickAgeS != null && tickAgeS >= TELEMETRY_CRIT_S) return MODES.DEGRADED;
      return MODES.OK;
    }

    function paintBanner() {
      const el = document.getElementById( "reliability-banner");
      if (!el) return;
      mode = resolve();
      const keys = Object.keys(sources);
      const modeLoud = mode !== MODES.OK && mode !== MODES.OFF_SESSION;
      if (!keys.length && !modeLoud) {
        el.style.display ="none";
        el.textContent ="";
        el.dataset.mode = mode;
        return;
      }
      el.style.display ="block";
      el.dataset.mode = mode;
      const parts = [];
      if (modeLoud || keys.length) parts.push(mode);
      if (Array.isArray(reasons) && reasons.length && modeLoud) {
        parts.push(reasons.slice(0, 4).join( ", "));
      }
      if (keys.length) {
        parts.push(keys.map((k) =>`${k}: ${sources[k]}`).join(" · "));
      }
      el.textContent = parts.join(" · ");
    }

    function paintTelemetryChip() {
      const chip = document.getElementById( "telemetry-stale-chip");
      if (!chip) return;
      if (!marketOpen) {
        chip.style.display ="none";
        chip.textContent ="";
        chip.dataset.level ="";
        return;
      }
      if (tickAgeS == null) {
        chip.style.display ="inline-block";
        chip.dataset.level ="crit";
        chip.textContent ="telemetry: no tick";
        chip.style.color ="var(--stop)";
        chip.style.background ="var(--stop-bg, rgba(239,68,68,0.12))";
        return;
      }
      if (tickAgeS >= TELEMETRY_CRIT_S) {
        chip.style.display ="inline-block";
        chip.dataset.level ="crit";
        chip.textContent =`telemetry stale ${Math.round(tickAgeS)}s`;
        chip.style.color ="var(--stop)";
        chip.style.background ="var(--stop-bg, rgba(239,68,68,0.12))";
        return;
      }
      if (tickAgeS >= TELEMETRY_WARN_S) {
        chip.style.display ="inline-block";
        chip.dataset.level ="warn";
        chip.textContent =`telemetry ${Math.round(tickAgeS)}s`;
        chip.style.color ="var(--warn)";
        chip.style.background ="rgba(250,204,21,0.12)";
        return;
      }
      chip.style.display ="none";
      chip.textContent ="";
      chip.dataset.level ="ok";
    }

    function applyServer(brief) {
      if (!brief || typeof brief !== "object") return;
      serverMode = mapServer(brief);
      reasons = Array.isArray(brief.reasons) ? brief.reasons.slice() : [];
      if (typeof brief.market_open === "boolean") marketOpen = brief.market_open;
      paintBanner();
      paintTelemetryChip();
    }

    function setMarketOpen(open) {
      marketOpen = Boolean(open);
      paintTelemetryChip();
      paintBanner();
    }

    function setSource(source, message, { toast = true } = {}) {
      const msg = String(message || "unavailable");
      const prev = sources[source];
      sources[source] = msg;
      paintBanner();
      if (toast && prev !== msg && typeof showToast === "function") {
        showToast( `${source}: ${msg}`, "");
      }
    }

    function clearSource(source) {
      if (!sources[source]) return;
      delete sources[source];
      paintBanner();
    }

    function noteTick(atMs) {
      state.lastTelemetryAt = typeof atMs === "number"? atMs : Date.now();
      tickAgeS = 0;
      paintTelemetryChip();
      paintBanner();
    }

    function pulseTickAge() {
      if (state.lastTelemetryAt == null) {
        tickAgeS = marketOpen ? null : null;
      } else {
        tickAgeS = (Date.now() - state.lastTelemetryAt) / 1000;
      }
      paintTelemetryChip();
      paintBanner();
    }

    function rememberBook(book) {
      if (!book || !book.kpis) return;
      lastGoodBook = book;
      state.lastCockpitDash = book;
    }

    function lastBook() {
      return lastGoodBook || state.lastCockpitDash || null;
    }

    return {
      MODES,
      TELEMETRY_WARN_S,
      TELEMETRY_CRIT_S,
      applyServer,
      setMarketOpen,
      setSource,
      clearSource,
      noteTick,
      pulseTickAge,
      rememberBook,
      lastBook,
      paintBanner,
      getMode: function () { return mode; },
      getSources: function () { return Object.assign({}, sources); },
    };
  })();

  function paintReliabilityBanner() {
    ReliabilityController.paintBanner();
  }
  function applyDegradeMode(brief) {
    ReliabilityController.applyServer(brief);
  }
  function setFetchDegraded(source, message, opts) {
    ReliabilityController.setSource(source, message, opts || {});
  }
  function clearFetchDegraded(source) {
    ReliabilityController.clearSource(source);
  }
  function notePrefCatch(source, err) {
    // Money-adjacent prefs: never silent. Audio-only catches stay allowlisted separately.
    const detail = (err && (err.message || String(err))) || "prefs_sync_failed";
    try { console.warn( `[reliability] ${source}: `, err); } catch (e) { /* ignore */ }
    ReliabilityController.setSource(source, detail, { toast: false });
  }
  async function noteFetchResult(source, res, data) {
    if (res && res.ok) {
      clearFetchDegraded(source);
      return true;
    }
    const detail = (data && (data.detail || data.message || data.error))
      || (res ? `HTTP ${res.status}`: "network error");
    setFetchDegraded(source, detail);
    return false;
  }
  // Expose for Admin / tests
  window.ReliabilityController = ReliabilityController;

  // -------------------------------------------------------------------------
  // Dark / Light Theme Mode Management Engine
  // -------------------------------------------------------------------------
  function applyTheme(theme, showNotification = false) {
    const nextTheme = resolveThemeAlias(theme);
    if (!nextTheme) {
      console.warn( "[theme] unknown theme value; leaving the current Paper/Ink setting", theme);
      return;
    }
    state.theme = nextTheme;
    try {
      localStorage.setItem( "cubera_theme", nextTheme);
    } catch (e) { }

    document.documentElement.setAttribute( "data-theme", nextTheme);
    document.documentElement.classList.toggle( "theme-light", nextTheme === "light");
    document.documentElement.classList.toggle( "theme-dark", nextTheme === "dark");
    if (document.body) {
      document.body.classList.toggle( "theme-light", nextTheme === "light");
      document.body.classList.toggle( "theme-dark", nextTheme === "dark");
    }

    // Top header toggle button
    const btnToggle = document.getElementById( "btn-theme-toggle");
    const iconSpan = document.getElementById( "theme-toggle-icon");
    const labelSpan = document.getElementById( "theme-toggle-label");
    if (btnToggle) {
      if (iconSpan && labelSpan) {
        iconSpan.textContent = nextTheme === "light"? "": "";
        labelSpan.textContent = nextTheme === "light"? "Light": "Dark";
      } else {
        btnToggle.textContent = nextTheme === "light"? "Theme: Light": "Theme: Dark";
      }
      btnToggle.setAttribute( "title", `Theme: ${nextTheme.toUpperCase()} (Click or Ctrl+Shift+D to toggle)`);
    }

    // Sidebar toggle button
    const sideBtn = document.getElementById( "btn-sidebar-theme-toggle");
    const sideIcon = document.getElementById( "sidebar-theme-toggle-icon");
    const sideLabel = document.getElementById( "sidebar-theme-toggle-label");
    if (sideBtn) {
      if (sideIcon && sideLabel) {
        sideIcon.textContent = nextTheme === "light"? "": "";
        sideLabel.textContent = nextTheme === "light"? "Theme Mode: Light": "Theme Mode: Dark";
      } else {
        sideBtn.textContent = nextTheme === "light"? "Theme: Light": "Theme: Dark";
      }
    }

    // Update LightweightCharts dynamic theme if active
    const isLight = nextTheme === "light";
    const chartLayoutOptions = {
      layout: {
        background: { color: chartWell() },
        textColor: chartInk()
      },
      grid: {
        vertLines: { color: chartGrid() },
        horzLines: { color: chartGrid() }
      },
      rightPriceScale: {
        borderColor: cssToken( "--line", isLight ? "#DFDAD0": "#2A2824")
      }
    };

    if (cockpitGexChart) {
      try {
        cockpitGexChart.applyOptions(chartLayoutOptions);
        if (cockpitCandleSeries) {
          cockpitCandleSeries.applyOptions({
            upColor: chartGo(),
            downColor: wallCallColor(),
            borderUpColor: chartGo(),
            borderDownColor: wallCallColor(),
            wickUpColor: chartGo(),
            wickDownColor: wallCallColor(),
          });
        }
        if (cockpitCwLine) cockpitCwLine.applyOptions({ color: wallCallColor() });
        if (cockpitPwLine) cockpitPwLine.applyOptions({ color: wallPutColor() });
        if (cockpitSupplyLine) cockpitSupplyLine.applyOptions({ color: wallCallColor() });
        if (cockpitDemandLine) cockpitDemandLine.applyOptions({ color: wallPutColor() });
        if (cockpitFlipLine) cockpitFlipLine.applyOptions({ color: chartWarn() });
        if (cockpitDexFlipLine) cockpitDexFlipLine.applyOptions({ color: chartGo() });
        if (cockpitVpocLine) cockpitVpocLine.applyOptions({ color: chartSpark() });
        if (cockpitVwapSeries) cockpitVwapSeries.applyOptions({ color: chartPurple() });
        if (cockpitUp1Series) cockpitUp1Series.applyOptions({ color: chartPurple() });
        if (cockpitDn1Series) cockpitDn1Series.applyOptions({ color: chartPurple() });
        if (cockpitEma9Series) cockpitEma9Series.applyOptions({ color: chartWarn() });
        if (cockpitEma21Series) cockpitEma21Series.applyOptions({ color: chartSpark() });
      } catch (e) { }
    }
    if (state.sentinelChart) {
      try {
        state.sentinelChart.applyOptions(chartLayoutOptions);
        if (state.candlestickSeries) {
          state.candlestickSeries.applyOptions({
            upColor: chartGo(),
            downColor: wallCallColor(),
            borderUpColor: chartGo(),
            borderDownColor: wallCallColor(),
            wickUpColor: chartGo(),
            wickDownColor: wallCallColor(),
          });
        }
        if (state.vwapSeries) state.vwapSeries.applyOptions({ color: chartPurple() });
        if (state.up1Series) state.up1Series.applyOptions({ color: chartPurple() });
        if (state.dn1Series) state.dn1Series.applyOptions({ color: chartPurple() });
        if (state.ema9Series) state.ema9Series.applyOptions({ color: chartWarn() });
        if (state.ema21Series) state.ema21Series.applyOptions({ color: chartSpark() });
        if (state.cvdSeries) state.cvdSeries.applyOptions({ color: chartSpark() });
        if (state.gammaFlipLine) state.gammaFlipLine.applyOptions({ color: chartWarn() });
      } catch (e) { }
    }
    if (state.lastLiquidation && typeof paintLiquidationMap === "function") {
      try { paintLiquidationMap(state.lastLiquidation); } catch (e) { }
    }
    if (typeof drawOrderbookHeatmap === "function" && state.obPayload) {
      try { drawOrderbookHeatmap(); } catch (e) { }
    }
    if (typeof drawFootprint5m === "function" && state.fpPayload) {
      try { drawFootprint5m(); } catch (e) { }
    }
    if (typeof drawStrikeHeatmap === "function" && state.shmPayload) {
      try { drawStrikeHeatmap(); } catch (e) { }
    }

    // If TradingView widget is rendered, re-render it with matching theme
    if (cockpitChartState && cockpitChartState.engine === "tradingview") {
      try {
        renderTradingViewWidget(cockpitChartState.symbol, cockpitChartState.timeframe);
      } catch (e) { }
    }

    if (showNotification) {
      showToast( `${nextTheme === "light"? "Light": "Dark"} mode enabled`);
    }
  }

  function toggleTheme() {
    const next = state.theme === "light"? "dark": "light";
    applyTheme(next, true);
  }

  window.applyTheme = applyTheme;
  window.toggleTheme = toggleTheme;

  // -------------------------------------------------------------------------
  // Client-Side 1-Second State Machine Ticker
  // (Preserves exact logic from Streamlit _inject_rec_counter_ticker)
  // -------------------------------------------------------------------------
  function fmtSecs(s) {
    if (s < 0) s = 0;
    if (s < 60) return Math.floor(s) +"s";
    const m = Math.floor(s / 60);
    const rem = Math.floor(s % 60);
    if (m < 60) return m +"m"+ String(rem).padStart(2, "0") +"s";
    const h = Math.floor(m / 3600);
    const remM = Math.floor((s % 3600) / 60);
    return h +"h"+ String(remM).padStart(2, "0") +"m";
  }

  function updateRecCounters() {
    try {
      const now = Date.now() / 1000.0;
      const chips = document.querySelectorAll( ".rec-counter-chip");
      chips.forEach((el) => {
        const st = el.getAttribute( "data-latch-state");
        const fa = parseFloat(el.getAttribute( "data-first-active") || "0");
        const la = parseFloat(el.getAttribute( "data-last-active") || "0");
        if (st === "ACTIVE") {
          const dur = fa >0 ? now - fa : la >0 ? now - la : 0;
          el.textContent ="Active: "+ fmtSecs(dur);
          el.style.color ="var(--go)";
          el.style.borderColor ="var(--go)";
        } else if (st === "TARGET_HIT" || st === "TGT1_HIT" || st === "TGT2_HIT") {
          const elap = la >0 ? now - la : 0;
          el.textContent ="Target Hit (" + fmtSecs(elap) + " ago)";
          el.style.color ="var(--go)";
        } else if (st === "INVALIDATED") {
          const elap = la >0 ? now - la : 0;
          el.textContent ="Inval (" + fmtSecs(elap) + " ago)";
          el.style.color ="var(--stop)";
          el.style.borderColor ="var(--stop)";
        } else if (st === "DEGRADED") {
          if (la >0) {
            el.textContent ="Last Active: "+ fmtSecs(now - la) +"ago";
          } else {
            el.textContent ="Pending Active";
          }
          el.style.color ="var(--ink-mute)";
        }
      });
    } catch (e) { }
  }

  setInterval(updateRecCounters, 1000);
  setInterval(function () {
    try { ReliabilityController.pulseTickAge(); } catch (e) { /* ignore */ }
  }, 1000);

  // -------------------------------------------------------------------------
  // WebSocket Telemetry Connection (exponential reconnect + stale chip)
  // -------------------------------------------------------------------------
  function _wsReconnectDelayMs() {
    const attempt = Math.max(0, Number(state.wsReconnectAttempt) || 0);
    return Math.min(30000, 1000 * Math.pow(2, Math.min(attempt, 5)));
  }

  function scheduleWsReconnect(reason) {
    if (state.wsReconnectTimer) {
      clearTimeout(state.wsReconnectTimer);
      state.wsReconnectTimer = null;
    }
    const delay = _wsReconnectDelayMs();
    state.wsReconnectAttempt = (Number(state.wsReconnectAttempt) || 0) + 1;
    try {
      console.warn( `[reliability] telemetry WS reconnect in ${delay}ms (${reason || "close"}; attempt ${state.wsReconnectAttempt})`);
    } catch (e) { /* ignore */ }
    state.wsReconnectTimer = setTimeout(initWebSocket, delay);
  }

  function initWebSocket() {
    if (state.wsReconnectTimer) {
      clearTimeout(state.wsReconnectTimer);
      state.wsReconnectTimer = null;
    }
    if (state.ws) {
      try {
        state.ws.onclose = null;
        state.ws.onerror = null;
        state.ws.close();
      } catch (e) { }
      state.ws = null;
    }
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const host = window.location.host;
    const wsUrl =`${protocol}//${host}/ws/telemetry?symbol=${encodeURIComponent(state.symbol)}`;

    try {
      state.ws = new WebSocket(wsUrl);

      state.ws.onopen = () => {
        console.log( `WebSocket connected to /ws/telemetry for ${state.symbol}`);
        state.wsReconnectAttempt = 0;
        ReliabilityController.noteTick();
        try {
          state.ws.send(JSON.stringify({
            action: "subscribe",
            symbol: state.symbol,
            window: state.window || "current_week",
            ob_instrument: state.obInstrument || "FUT",
            fp_instrument: state.fpInstrument || "FUT",
            fp_bin_pts: _fpActiveBinPts(),
          }));
        } catch (e) { }
        const badge = document.getElementById( "quote-source-badge");
        if (badge) {
          badge.textContent ="WS 0ms";
          badge.style.color ="var(--spark)";
        }
      };

      state.ws.onmessage = (event) => {
        try {
          const tick = JSON.parse(event.data);
          ReliabilityController.noteTick();
          if (tick.type === "TICK" && tick.is_market_open) {
            handleLiveTickEdges(tick);
            scheduleLiveTickPaint(tick);
          } else {
            if (tick.orderbook_tip && !state.obPaused) {
      try { applyOrderbookTip(tick.orderbook_tip); } catch (e) { }
    }
    if (tick.footprint_tip) {
      try { applyFootprintTip(tick.footprint_tip); } catch (e) { }
    }
    paintWallKpisFromTick(tick);
            if (tick.type === "STATUS") {
              const clockEl = document.getElementById( "header-clock");
              if (clockEl && tick.ist_time) {
                const cleanTime = String(tick.ist_time).replace(/\bIST\b/gi, "").trim();
                clockEl.textContent =`${cleanTime} IST`;
              }
            }
          }
        } catch (err) { }
      };

      state.ws.onclose = () => {
        const badge = document.getElementById( "quote-source-badge");
        if (badge) {
          badge.textContent ="MTM 0ms";
          badge.style.color ="var(--ink-mute)";
        }
        scheduleWsReconnect( "close");
      };

      state.ws.onerror = () => {
        if (state.ws) state.ws.close();
      };
    } catch (e) {
      scheduleWsReconnect( "connect_error");
    }
  }

  let _pendingWsTick = null;
  let _wsTickRaf = 0;

  function handleLiveTickEdges(tick) {
    if (!tick) return;
    const tickSym = (tick.symbol || "").toUpperCase();
    const activeSym = (state.symbol || "").toUpperCase();
    if (!tickSym || !activeSym || tickSym !== activeSym) return;
    if (tick.spot != null) state.spot = tick.spot;
    // Siren intensity follows live spot spikes while blast is ACTIVE
    if (state.lastCockpitDash && state.lastCockpitDash.gamma_blast) {
      syncGammaBlastAudio(state.lastCockpitDash.gamma_blast, tick.spot);
    }
    // Sub-second wall / premium-cross edges from the live tick tape (expiry afternoon).
    // Ignore edges when the tick is a held chain/snapshot print (quote gap).
    const tickLive = !tick.spot_stale && tick.spot_source !== "chain" && tick.spot_source !== "snapshot";
    if (tickLive && tick.wall_event === "call_wall_cross") {
      showToast( `Spot through call wall ${Number(tick.call_wall || 0).toLocaleString( "en-IN")}`, "");
    } else if (tickLive && tick.wall_event === "put_wall_cross") {
      showToast( `Spot through put wall ${Number(tick.put_wall || 0).toLocaleString( "en-IN")}`, "");
    }
    const cross = tick.blast_live && tick.blast_live.last_cross;
    if (cross && cross.epoch && cross.epoch !== state._lastBlastCrossEpoch) {
      state._lastBlastCrossEpoch = cross.epoch;
      const dir = cross.to === "call_rich"? "up through": "down through";
      showToast( `Anchor parity crossed ${dir} ${Number(cross.strike || 0).toLocaleString( "en-IN")}`, "");
    }
  }

  function _syncLiveCardStaleStatus() {
    const nowS = Math.floor(Date.now() / 1000);
    if (state.obPayload && state.obPayload.dom && state.obPayload.dom.ts_epoch) {
      const p = state.obPayload;
      const ageS = Math.max(0, nowS - Number(p.dom.ts_epoch));
      const wasLive = Boolean(p.is_live);
      const nowLive = ageS <= 15;
      p.age_s = ageS;
      p.is_live = nowLive;
      const badgeEl = document.getElementById( "ob-depth-badge");
      if (badgeEl) {
        const depthN = Number(p.depth_levels || p.dom.depth_levels || 5);
        badgeEl.textContent = nowLive ? `${depthN}-level DOM · Live`: `${depthN}-level DOM · Stale (${ageS}s)`;
        badgeEl.classList.toggle( "is-stale", !nowLive);
      }
      if (wasLive && !nowLive) renderOrderbookDom(p);
    }
    if (state.fpPayload && state.fpPayload.source !== "raw_csv_replay" && state.fpPayload.last_tick_epoch) {
      const fp = state.fpPayload;
      const ageS = Math.max(0, nowS - Number(fp.last_tick_epoch));
      const nowLive = ageS <= 30;
      fp.age_s = ageS;
      if (Boolean(fp.is_live) !== nowLive || !nowLive) {
        fp.is_live = nowLive;
        const metaEl = document.getElementById( "fp-meta-pill");
        if (metaEl) {
          const bp = Number(fp.bin_pts || _fpActiveBinPts());
          metaEl.textContent =`${fp.label || state.fpInstrument} · ${bp}-pt bins${nowLive ? " · Live": ` · Stale (${ageS}s)`}`;
          metaEl.className =`structural-map-meta-pill ${nowLive ? "is-inside": "is-outside"}`;
        }
      }
    }
  }

  function flushPendingLiveTick() {
    _wsTickRaf = 0;
    const tick = _pendingWsTick;
    _pendingWsTick = null;
    if (!tick) return;
    if (tick.orderbook_tip && !state.obPaused) {
      try { applyOrderbookTip(tick.orderbook_tip); } catch (e) { }
    }
    if (tick.footprint_tip) {
      try { applyFootprintTip(tick.footprint_tip); } catch (e) { }
    }
    try { _syncLiveCardStaleStatus(); } catch (e) { }
    paintWallKpisFromTick(tick);
    handleLiveTick(tick);
  }

  function scheduleLiveTickPaint(tick) {
    _pendingWsTick = tick;
    if (document.hidden) return;
    if (!_wsTickRaf) {
      _wsTickRaf = window.requestAnimationFrame(flushPendingLiveTick);
    }
  }

  function handleLiveTick(tick) {
    if (!tick) return;
    // Strict symbol matching: never allow ticks without a symbol or from a different index to contaminate the active display
    const tickSym = (tick.symbol || "").toUpperCase();
    const activeSym = (state.symbol || "").toUpperCase();
    if (!tickSym || !activeSym || tickSym !== activeSym) {
      return;
    }

    state.spot = tick.spot;
    rememberSpotSot(tick);
    const spotEl = document.getElementById( "spot-price-display");
    if (spotEl) {
      const staleTag = tick.spot_stale || tick.spot_source === "chain" || tick.spot_source === "snapshot";
      if (tick.spot == null) {
        spotEl.textContent ="—";
      } else {
        const px =`₹${Number(tick.spot).toLocaleString( "en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}`;
        spotEl.textContent = staleTag ? `${px} · held`: px;
        spotEl.title = staleTag
          ? `Quote gap — showing ${tick.spot_source || "held"} print, not a live LTP`
          : "";
      }
    }
    // Keep exec strip spot aligned with the WS-driven header LTP.
    // Isolated so a bad last book cannot abort the rest of the tick paint.
    try {
      if (state.lastCockpitDash) {
        paintHeaderSession(
          headerExecFromBook(state.lastCockpitDash),
          headerCountdown(state.lastCockpitDash),
          true,
          marketOpenFrom(state.lastCockpitDash),
        );
      }
    } catch (_) { /* keep spot/fut/vix paint alive */ }
    const futEl = document.getElementById( "futures-price-display");
    if (futEl) {
      futEl.textContent = tick.future_price == null
        ? "—"
        : `₹${Number(tick.future_price).toLocaleString( "en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}`;
    }
    const basisEl = document.getElementById( "basis-display");
    if (basisEl) {
      const basis = Number(tick.basis);
      if (tick.basis == null || !Number.isFinite(basis)) {
        basisEl.textContent ="—";
        basisEl.style.color ="var(--ink-mute)";
      } else {
        const sign = basis >= 0 ? "+": "";
        basisEl.textContent =`${sign}${basis.toFixed(1)} pts`;
        basisEl.style.color = basis >= 0 ? "var(--go)": "var(--stop)";
      }
    }
    const clockEl = document.getElementById( "header-clock");
    if (clockEl && tick.ist_time) {
      const cleanTime = String(tick.ist_time).replace(/\bIST\b/gi, "").trim();
      clockEl.textContent =`${cleanTime} IST`;
    }
    if (tick.india_vix && tick.india_vix.last != null) {
      const vixEl = document.getElementById( "vix-display");
      if (vixEl) {
        const vixLast = Number(tick.india_vix.last).toFixed(2);
        const rawPct = tick.india_vix.pct_change;
        const vixPct = rawPct == null ? null : Number(rawPct);
        vixEl.textContent = vixPct == null || !Number.isFinite(vixPct)
          ? vixLast
          : `${vixLast} (${vixPct >0 ? "+": ""}${vixPct.toFixed(2)}%)`;
      }
    }

    // Feed Dhan live tick data into TradingView chart components
    feedDhanTickToTradingView(tick);
    paintRecLiveQuotes(tick.rec_quotes);
    patchCockpitDashFromTick(tick);
    if (state.lastCockpitDash) updateMarketAlertTape(state.lastCockpitDash);
  }

  function paintRecLiveQuotes(quotes) {
    if (!quotes || !quotes.length) return;
    quotes.forEach((q) => {
      const rid = q.rec_id;
      if (!rid) return;
      const ltpTxt =`₹${Number(q.ltp || 0).toFixed(1)}`;
      const t1Txt =`₹${Number(q.target_1 || 0).toFixed(1)}`;
      const t2Txt =`₹${Number(q.target_2 || 0).toFixed(1)}`;
      const slTxt =`₹${Number(q.stop_loss || 0).toFixed(1)}`;
      const pnlPts = Number(q.pnl_pts || 0);
      const pnlPct = Number(q.pnl_pct || 0);
      const pnlColor = pnlPts >= 0 ? "var(--go)": "var(--stop)";
      const pnlTxt =`MTM: ${pnlPts >= 0 ? "+": ""}₹${pnlPts.toFixed(1)} (${pnlPct >= 0 ? "+": ""}${pnlPct.toFixed(1)}%)`;

      const setTxt = (id, txt) => {
        const el = document.getElementById(id);
        if (el) el.textContent = txt;
      };
      setTxt( `rec-ltp-${rid}`, ltpTxt);
      setTxt( `rec-t1-${rid}`, `T1: ${t1Txt}`);
      setTxt( `rec-sl-${rid}`, `SL: ${slTxt}`);
      setTxt( `rec-t1-grid-${rid}`, t1Txt);
      setTxt( `rec-t2-grid-${rid}`, t2Txt);
      const mtm = document.getElementById( `rec-mtm-${rid}`);
      if (mtm) {
        mtm.textContent = pnlTxt;
        mtm.style.color = pnlColor;
      }
      const cockpitLtp = document.getElementById( `cockpit-rec-ltp-${rid}`);
      const cockpitT1 = document.getElementById( `cockpit-rec-t1-${rid}`);
      const cockpitSl = document.getElementById( `cockpit-rec-sl-${rid}`);
      if (cockpitLtp) cockpitLtp.textContent = ltpTxt;
      if (cockpitT1) cockpitT1.textContent = t1Txt;
      if (cockpitSl) cockpitSl.textContent = slTxt;
      const cockpitLtpFull = document.getElementById( `cockpit-rec-ltp-full-${rid}`);
      if (cockpitLtpFull) cockpitLtpFull.textContent = ltpTxt;
      const cockpitMtm = document.getElementById( `cockpit-rec-mtm-${rid}`);
      if (cockpitMtm) {
        cockpitMtm.textContent = pnlTxt;
        cockpitMtm.style.color = pnlColor;
      }
      const liveBadge = document.getElementById( `rec-live-badge-${rid}`);
      if (liveBadge) {
        liveBadge.textContent = q.is_ws_live ? "WS 0ms": "MTM";
        liveBadge.style.color = q.is_ws_live ? "var(--spark)": "var(--ink-mute)";
      }
    });
  }

  function feedDhanTickToTradingView(tick) {
    if (!tick) return;
    const px = Number(tick.spot || tick.future_price || 0);
    if (px <= 0) return;

    const tickSym = (tick.symbol || "").toUpperCase();
    const activeChartSym = (cockpitChartState.symbol || state.symbol || "").toUpperCase();
    if (!tickSym || !activeChartSym || tickSym !== activeChartSym) {
      return;
    }

    const tickTs = Math.floor(tick.timestamp || (Date.now() / 1000));
    // Rule 1 & Rule 8: IST Timestamp Shifting (+19,800s)
    const istTs = tickTs + 19800;

    // 1. Update Cockpit TradingView Chart (GEX Canvas) - only if tick strictly matches active chart index
    if (cockpitCandleSeries && cockpitChartState.engine === "gex_canvas") {
      const tfSecMap = { "1m": 60, "5m": 300, "15m": 900 };
      const intervalSec = tfSecMap[cockpitChartState.timeframe] || 300;
      const barTime = Math.floor(istTs / intervalSec) * intervalSec;

      if (!cockpitChartState.currentBar || cockpitChartState.currentBar.time !== barTime) {
        if (tick.latest_bar && tick.latest_bar.time === barTime) {
          cockpitChartState.currentBar = { ...tick.latest_bar };
        } else {
          cockpitChartState.currentBar = {
            time: barTime,
            open: px,
            high: px,
            low: px,
            close: px,
          };
        }
      } else {
        cockpitChartState.currentBar.high = Math.max(cockpitChartState.currentBar.high, px);
        cockpitChartState.currentBar.low = Math.min(cockpitChartState.currentBar.low, px);
        cockpitChartState.currentBar.close = px;
      }
      try {
        cockpitCandleSeries.update(cockpitChartState.currentBar);
      } catch (err) { }

      if (cockpitVwapSeries && tick.latest_bar && tick.latest_bar.vwap >0) {
        try {
          cockpitVwapSeries.update({ time: barTime, value: tick.latest_bar.vwap });
        } catch (err) { }
      }

      // Live HUD Badges Update
      const chlOhlc = document.getElementById( "chl-ohlc");
      if (chlOhlc && cockpitChartState.currentBar) {
        const cb = cockpitChartState.currentBar;
        chlOhlc.textContent =`O: ₹${cb.open.toFixed(1)} H: ₹${cb.high.toFixed(1)} L: ₹${cb.low.toFixed(1)} C: ₹${cb.close.toFixed(1)}`;
      }
      const tfBadge = document.getElementById( "cockpit-chart-badge");
      if (tfBadge) {
        const tfLabel = cockpitChartState.timeframe === "5m"? "5min": cockpitChartState.timeframe;
        tfBadge.innerHTML =`${tfLabel} · <span style="color:var(--go);font-weight:800">DHAN TICK ₹${px.toFixed(1)}</span>`;
      }
    }

    // 2. Update Sentinel Tape TradingView Chart - only if tick matches active sentinel index
    if (state.candlestickSeries && tickSym === (state.symbol || "").toUpperCase()) {
      const sTfSecMap = { "1m": 60, "3m": 180, "5m": 300, "15m": 900 };
      const sIntervalSec = sTfSecMap[sentinelState.timeframe] || 60;
      const sBarTime = Math.floor(istTs / sIntervalSec) * sIntervalSec;

      if (!sentinelState.currentBar || sentinelState.currentBar.time !== sBarTime) {
        if (tick.latest_bar && tick.latest_bar.time === sBarTime) {
          sentinelState.currentBar = { ...tick.latest_bar };
        } else {
          sentinelState.currentBar = {
            time: sBarTime,
            open: px,
            high: px,
            low: px,
            close: px,
          };
        }
      } else {
        sentinelState.currentBar.high = Math.max(sentinelState.currentBar.high, px);
        sentinelState.currentBar.low = Math.min(sentinelState.currentBar.low, px);
        sentinelState.currentBar.close = px;
      }
      try {
        state.candlestickSeries.update(sentinelState.currentBar);
      } catch (err) { }

      const shlOhlc = document.getElementById( "shl-ohlc");
      if (shlOhlc && sentinelState.currentBar) {
        const sb = sentinelState.currentBar;
        shlOhlc.textContent =`O: ₹${sb.open.toFixed(1)} H: ₹${sb.high.toFixed(1)} L: ₹${sb.low.toFixed(1)} C: ₹${sb.close.toFixed(1)}`;
      }
    }
  }

  // -------------------------------------------------------------------------
  // Data Loaders for All 11 Tabs
  // -------------------------------------------------------------------------
  function istMinutesNow() {
    const parts = new Intl.DateTimeFormat( "en-GB", {
      timeZone: "Asia/Kolkata",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).formatToParts(new Date());
    const hour = Number((parts.find((p) =>p.type === "hour") || {}).value || 0);
    const minute = Number((parts.find((p) =>p.type === "minute") || {}).value || 0);
    return hour * 60 + minute;
  }

  function isClientPreBellWindow() {
    const t = istMinutesNow();
    return t >= 8 * 60 + 45 && t <= 9 * 60 + 22;
  }

  function syncCockpitPreBellCard(serverFlag) {
    const el = document.getElementById( "cockpit-pre-market-card");
    if (!el) return;
    const show = Boolean(serverFlag) && isClientPreBellWindow();
    el.style.display = show ? "block": "none";
  }

  async function loadStatus() {
    if (_inflightPolls.status) return;
    _inflightPolls.status = true;
    _lastPollAt.status = Date.now();
    try {
      const ctx = requestContext();
      const res = await fetch( `/api/status?symbol=${encodeURIComponent(ctx.symbol)}&window=${encodeURIComponent(ctx.window)}`);
      const data = await res.json();
      if (isStaleRequest(ctx, data)) {
        markStaleReload("status");
        return;
      }
      rememberSpotSot(data);
      if (data.readiness) applyDegradeMode(data.readiness);
      ReliabilityController.setMarketOpen(Boolean(data.is_market_open));
      const wsLive = state.ws && state.ws.readyState === 1 && data.is_market_open;
      if (!wsLive) {
        state.spot = data.spot;
        const spotEl = document.getElementById( "spot-price-display");
        if (spotEl) {
          spotEl.textContent = data.spot
            ? `₹${Number(data.spot).toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`
            : "—";
        }
        const futEl = document.getElementById( "futures-price-display");
        if (futEl) {
          futEl.textContent = data.future_price == null
            ? "—"
            : `₹${Number(data.future_price).toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;
        }
        const basisEl = document.getElementById( "basis-display");
        if (basisEl) {
          const basis = Number(data.basis);
          if (data.basis == null || !Number.isFinite(basis)) {
            basisEl.textContent ="—";
            basisEl.style.color ="var(--ink-mute)";
          } else {
            const sign = basis >= 0 ? "+": "";
            basisEl.textContent =`${sign}${basis.toFixed(1)} pts`;
            basisEl.style.color = basis >= 0 ? "var(--go)": "var(--stop)";
          }
        }
      }
      const idxEl = document.getElementById( "header-index-label");
      if (idxEl) {
        idxEl.dataset.indexLabel = data.label;
        const active = document.querySelector( ".tab-pane.active");
        if (!active || active.id === "tab-cockpit") idxEl.textContent = data.label;
      }
      if (document.getElementById( "header-clock") && data.ist_time) {
        const cleanTime = String(data.ist_time).replace(/\bIST\b/gi, "").trim();
        document.getElementById( "header-clock").textContent =`${cleanTime} IST`;
      }
      document.getElementById( "active-expiry-target").textContent = data.expiry_target;
      document.getElementById( "active-dte-badge").textContent = plainChrome(data.dte_badge) || data.dte_badge || "—";
      document.getElementById( "active-mode-desc").textContent =`${plainChrome(data.mode_desc) || data.mode_desc || ""} · ${data.label}`;

      const ohlc = data.day_ohlc;
      if (ohlc) {
        document.getElementById( "day-hl-display").textContent =`${ohlc.high.toLocaleString( "en-IN")} / ${ohlc.low.toLocaleString( "en-IN")}`;
      }
      if (!wsLive) {
        const vixEl = document.getElementById( "vix-display");
        if (vixEl) {
          if (data.india_vix && data.india_vix.last != null && Number.isFinite(Number(data.india_vix.last))) {
            const vixLast = Number(data.india_vix.last).toFixed(2);
            const rawPct = data.india_vix.pct_change;
            const vixPct = rawPct == null ? null : Number(rawPct);
            vixEl.textContent = vixPct == null || !Number.isFinite(vixPct)
              ? vixLast
              : `${vixLast} (${vixPct >0 ? "+": ""}${vixPct.toFixed(2)}%)`;
          } else {
            vixEl.textContent ="—";
          }
        }
      }

      // Market Hours & Feed Mode Handling
      state.isMarketOpen = Boolean(data.is_market_open);
      if (typeof renderCockpitChart === "function") {
        renderCockpitChart(state.symbol, cockpitChartState.timeframe, cockpitChartState.engine);
      }
      ReliabilityController.setMarketOpen(state.isMarketOpen);
      if (data.pre_market && data.pre_market.opening_watch) {
        state.openingWatch = data.pre_market.opening_watch;
      }
      const quoteBoxLabel = document.getElementById( "quote-box-label");
      const quoteStatusDot = document.getElementById( "quote-status-dot");
      const feedBadge = document.getElementById( "quote-source-badge");
      const sessionPhaseBadge = document.getElementById( "session-phase-badge");
      const feedBanner = document.getElementById( "feed-mode-banner");
      const feedStatusBadge = document.getElementById( "feed-status-badge");
      const sessionTitleDisplay = document.getElementById( "session-title-display");
      const sessionSubstateDisplay = document.getElementById( "session-substate-display");

      if (!data.is_market_open && data.is_spot_ingest_open) {
        // Cash pre-open (09:00–09:15): index spot may tick; continuous session still closed.
        if (quoteBoxLabel) quoteBoxLabel.textContent ="Pre-open Spot";
        if (quoteStatusDot) quoteStatusDot.className ="live-dot";
        if (feedBadge) {
          feedBadge.textContent ="Pre-open";
          feedBadge.style.color ="var(--warn)";
          feedBadge.style.background ="rgba(245,158,11,0.12)";
          feedBadge.style.borderColor ="rgba(245,158,11,0.35)";
        }
        if (sessionPhaseBadge) {
          const badgeText = plainChrome((data.session_schedule && data.session_schedule.phase_badge) || data.session_label || "PRE-OPEN");
          sessionPhaseBadge.textContent = withMeridianIst(badgeText.toUpperCase());
          sessionPhaseBadge.className ="badge-active";
          sessionPhaseBadge.style.background ="rgba(245,158,11,0.15)";
          sessionPhaseBadge.style.color ="var(--warn)";
          sessionPhaseBadge.style.border ="1px solid rgba(245,158,11,0.35)";
        }
        if (feedBanner) {
          feedBanner.className ="feed-mode-banner live";
          feedBanner.style.borderColor ="rgba(245,158,11,0.35)";
          feedBanner.style.background ="rgba(245,158,11,0.04)";
        }
        if (feedStatusBadge) {
          feedStatusBadge.textContent = plainChrome(data.feed_badge) || "Pre-open spot";
          feedStatusBadge.style.color ="var(--warn)";
          feedStatusBadge.style.background ="rgba(245,158,11,0.15)";
        }
        if (sessionTitleDisplay) {
          sessionTitleDisplay.textContent = plainChrome(data.feed_title) || "Pre-open · index spot ingest";
          sessionTitleDisplay.style.color ="var(--warn)";
        }
        if (sessionSubstateDisplay) {
          sessionSubstateDisplay.textContent = plainChrome(data.feed_subtext) || "Index spot/VIX may print · futures from 09:15";
        }
      } else if (!data.is_market_open) {
        if (quoteBoxLabel) quoteBoxLabel.textContent ="Spot Close (EOD)";
        if (quoteStatusDot) quoteStatusDot.className ="offline-dot";
        if (feedBadge) {
          feedBadge.textContent ="EOD Close";
          feedBadge.style.color ="var(--ink-mute)";
          feedBadge.style.background ="var(--surface-2)";
          feedBadge.style.borderColor ="var(--line)";
        }
        if (sessionPhaseBadge) {
          const badgeText = plainChrome((data.session_schedule && data.session_schedule.phase_badge) || data.session_label || "MARKET CLOSED");
          sessionPhaseBadge.textContent = withMeridianIst(badgeText.toUpperCase());
          sessionPhaseBadge.className ="badge-active";
          sessionPhaseBadge.style.background ="rgba(239,68,68,0.15)";
          sessionPhaseBadge.style.color ="var(--stop)";
          sessionPhaseBadge.style.border ="1px solid rgba(239,68,68,0.3)";
        }
        if (feedBanner) {
          feedBanner.className ="feed-mode-banner offline";
          feedBanner.style.borderColor ="rgba(239,68,68,0.3)";
          feedBanner.style.background ="rgba(239,68,68,0.04)";
        }
        if (feedStatusBadge) {
          feedStatusBadge.textContent = plainChrome(data.feed_badge) || "Offline Snapshot";
          feedStatusBadge.style.color ="var(--stop)";
          feedStatusBadge.style.background ="rgba(239,68,68,0.15)";
        }
        if (sessionTitleDisplay) {
          sessionTitleDisplay.textContent = plainChrome(data.feed_title) || "Ingestion: Offline Snapshot";
          sessionTitleDisplay.style.color ="var(--ink-mute)";
        }
        if (sessionSubstateDisplay) {
          sessionSubstateDisplay.textContent = plainChrome(data.feed_subtext) || "Tick stream paused · Broker pollers idle";
        }
      } else {
        if (quoteBoxLabel) quoteBoxLabel.textContent ="Spot Live Quote";
        if (quoteStatusDot) quoteStatusDot.className ="live-dot";
        if (feedBadge) {
          feedBadge.textContent ="WS Live";
          feedBadge.style.color ="var(--spark)";
          feedBadge.style.background ="var(--spark-bg)";
          feedBadge.style.borderColor ="";
        }
        if (sessionPhaseBadge && data.session_label) {
          sessionPhaseBadge.textContent = withMeridianIst(plainChrome(data.session_label).toUpperCase());
          sessionPhaseBadge.style.background ="";
          sessionPhaseBadge.style.color ="";
          sessionPhaseBadge.style.border ="";
        }
        if (feedBanner) {
          feedBanner.className ="feed-mode-banner live";
          feedBanner.style.borderColor ="";
          feedBanner.style.background ="";
        }
        if (feedStatusBadge) {
          feedStatusBadge.textContent ="WebSocket Live";
          feedStatusBadge.style.color ="var(--go)";
          feedStatusBadge.style.background ="var(--go-bg)";
        }
        if (sessionTitleDisplay) {
          sessionTitleDisplay.textContent = plainChrome(data.feed_title) || "Ingestion: WebSocket Stream";
          sessionTitleDisplay.style.color ="var(--go)";
        }
        if (sessionSubstateDisplay) {
          sessionSubstateDisplay.textContent = plainChrome(data.feed_subtext) || "Live direct exchange tick stream";
        }
      }

      // The session line is in the header on every tab. Do not wait for the book paint.
      const spotNum = Number(data.spot);
      const spotTxt = Number.isFinite(spotNum) && spotNum >0 ? `₹${spotNum.toLocaleString( "en-IN")}`: "";
      const statusExec = data.is_market_open
        ? (spotTxt ? `Spot ${spotTxt}`: "")
        : (data.is_spot_ingest_open
          ? (spotTxt ? `Pre-open ${spotTxt}`: "")
          : (spotTxt ? `Snapshot Locked at ${spotTxt}`: ""));
      paintHeaderSession(statusExec, headerCountdown(data), false, Boolean(data.is_market_open || data.is_spot_ingest_open));

      // Ephemeral Pre-Bell briefing: 08:45–09:22 IST, client clock is the hard stop
      syncCockpitPreBellCard(data.is_pre_bell_ephemeral);
      if (data.is_pre_bell_ephemeral && isClientPreBellWindow()) {
        loadCockpit();
      }

      // Token manager status
      const tokPill = document.getElementById( "token-status-pill");
      if (tokPill) {
        if (data.dhan_token && data.dhan_token.present) {
          tokPill.textContent =`Active (${data.dhan_token.hours_left.toFixed(0)}h)`;
          tokPill.style.background ="var(--go-bg)";
          tokPill.style.color ="var(--go)";
        } else {
          tokPill.textContent ="Expired / None";
          tokPill.style.background ="var(--stop-bg)";
          tokPill.style.color ="var(--stop)";
        }
      }
      const autoRenew = document.getElementById( "dhan-auto-renew-toggle");
      if (autoRenew && !autoRenew.disabled) paintAutoRenew(data.dhan_token);
    } catch (e) {
      console.error( "Error loading status: ", e);
    } finally {
      _inflightPolls.status = false;
      if (_pendingReload.status) {
        _pendingReload.status = false;
        queueMicrotask(() =>loadStatus());
      }
    }
  }

  function paintAutoRenew(tok) {
    const box = document.getElementById("dhan-auto-renew-toggle");
    if (!box || !tok || typeof tok.auto_renew !== "boolean") return;
    box.checked = tok.auto_renew;
    const note = document.getElementById("dhan-auto-renew-note");
    if (note) {
      note.textContent = tok.auto_renew_note || "";
      note.hidden = !tok.auto_renew_note;
      note.style.color = tok.auto_renew_error ? "var(--stop)" : "var(--ink-mute)";
    }
  }

  function paintStrikeKpi(elId, node, subId) {
    const el = document.getElementById(elId);
    if (!el || !node) return;
    const val = Number(node.val);
    if (Number.isFinite(val) && val >0) {
      el.textContent =`₹${Math.round(val).toLocaleString( "en-IN")}`;
    } else if (node.sub && String(node.sub).indexOf( "expired") >= 0) {
      el.textContent ="Expired";
    } else if (node.val == null || val === 0) {
      el.textContent ="—";
    }
    if (subId && node.sub) {
      const subEl = document.getElementById(subId);
      if (subEl) {
        subEl.textContent = plainChrome(node.sub) || node.sub;
        subEl.title = subEl.textContent;
      }
    }
  }

  /** IST stamp for wall migration edges: DDMMM-HH:MM (e.g. 13Dec-21:30). */
  function _wallSparkWhen(ts) {
    if (!ts) return"";
    let raw = String(ts).trim();
    // Normalize"2026-12-14 10:10:20.010373+00:00"/ missing Z into a parseable UTC instant.
    if (/^\d{4}-\d{2}-\d{2} /.test(raw) && !/[zZ]|[+-]\d{2}:?\d{2}$/.test(raw)) {
      raw = raw.replace(" ", "T") +"Z";
    } else if (/^\d{4}-\d{2}-\d{2} /.test(raw)) {
      raw = raw.replace(" ", "T");
    } else if (/^\d{4}-\d{2}-\d{2}T/.test(raw) && !/[zZ]|[+-]\d{2}:?\d{2}$/.test(raw)) {
      raw +="Z";
    }
    const d = new Date(raw);
    if (!Number.isFinite(d.getTime())) return"";
    const parts = new Intl.DateTimeFormat( "en-GB", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).formatToParts(d);
    const pick = (type) => {
      const p = parts.find((x) =>x.type === type);
      return p ? p.value : "";
    };
    const day = pick( "day");
    // en-GB short month is"Dec"; strip trailing dot if a locale adds one.
    const month = (pick( "month") || "").replace(/\./g, "");
    let hour = pick( "hour");
    const minute = pick( "minute");
    if (!day || !month || !hour || !minute) return"";
    // Some engines emit"24"for 00:xx under hour12:false — normalize.
    if (hour === "24") hour ="00";
    return`${day}${month}-${hour}:${minute}`;
  }

  function _wallSparkEsc(s) {
    return String(s == null ? "": s).replace(/[&<>"]/g, (c) =>(
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]
    ));
  }

  function _wallSparkStateKey(state) {
    const s = String(state || "").toUpperCase();
    if (s === "DOMINANT") return"dominant";
    if (s === "CONTESTED") return"contested";
    if (s === "WEAKENING") return"weakening";
    if (s === "MIGRATING") return"migrating";
    if (s === "EXPIRED") return"expired";
    return"";
  }

  /** One node per distinct strike; status/dom refresh in place until the title moves. */
  function _wallSparkCollapsePoints(points) {
    const src = Array.isArray(points) ? points : [];
    const out = [];
    for (let i = 0; i < src.length; i += 1) {
      const p = src[i] || {};
      const strike = Number(p.strike);
      const tip = out.length ? out[out.length - 1] : null;
      if (tip && Number.isFinite(strike) && Number(tip.strike) === strike) {
        if (p.state) tip.state = p.state;
        if (p.dom != null) tip.dom = p.dom;
        if (p.last_seen) tip.last_seen = p.last_seen;
        if (p.provisional) tip.provisional = true;
        else if (p.provisional === false) delete tip.provisional;
        continue;
      }
      out.push(Object.assign({}, p));
    }
    return out;
  }

  function _wallSparkParseMs(ts) {
    if (!ts) return NaN;
    let raw = String(ts).trim();
    if (/^\d{4}-\d{2}-\d{2} /.test(raw) && !/[zZ]|[+-]\d{2}:?\d{2}$/.test(raw)) {
      raw = raw.replace(" ", "T") +"Z";
    } else if (/^\d{4}-\d{2}-\d{2} /.test(raw)) {
      raw = raw.replace(" ", "T");
    } else if (/^\d{4}-\d{2}-\d{2}T/.test(raw) && !/[zZ]|[+-]\d{2}:?\d{2}$/.test(raw)) {
      raw +="Z";
    }
    const ms = new Date(raw).getTime();
    return Number.isFinite(ms) ? ms : NaN;
  }

  function _wallSparkFormatTickParts(ms) {
    const d = new Date(ms);
    if (!Number.isFinite(d.getTime())) return { date: "", time: ""};
    const parts = new Intl.DateTimeFormat( "en-GB", {
      timeZone: "Asia/Kolkata",
      day: "2-digit",
      month: "short",
      hour: "2-digit",
      minute: "2-digit",
      hour12: false,
    }).formatToParts(d);
    const pick = (type) => {
      const p = parts.find((x) =>x.type === type);
      return p ? p.value : "";
    };
    let hour = pick( "hour");
    if (hour === "24") hour ="00";
    const month = (pick( "month") || "").replace(/\./g, "");
    return {
      date: `${pick( "day")}${month}`,
      time: `${hour}:${pick( "minute")}`,
    };
  }

  function _wallStateColor(state) {
    const key = _wallSparkStateKey(state);
    if (key === "dominant") return"var(--go)";
    if (key === "contested") return"var(--warn)";
    if (key === "weakening") return"var(--stop)";
    if (key === "migrating") return"var(--spark)";
    return"var(--ink-faint)";
  }

  function _wallSummaryChipHtml(label, mig) {
    if (!mig || !mig.wall) return"";
    const sideKey = label === "PW"? "pw": "cw";
    const k = Math.round(Number(mig.wall)).toLocaleString( "en-IN");
    const st = mig.state || "";
    const stKey = _wallSparkStateKey(st);
    const dom = mig.dominance != null ? `${Math.round(Number(mig.dominance) * 100)}%`: "";
    const next = mig.challenger_strike
      ? ` · next ${Math.round(Number(mig.challenger_strike)).toLocaleString( "en-IN")}`
      : "";
    return`<span class="wall-sum-item">`
      +`<span class="wall-sum-side wall-sum-side-${sideKey}">${label}</span>`
      +`<span class="wall-sum-k">${_wallSparkEsc(k)}</span>`
      + (stKey ? `<span class="wall-sum-st wall-sum-st-${stKey}">${_wallSparkEsc(st)}${_wallSparkEsc(dom)}</span>`: "")
      + (next ? `<span class="wall-sum-next">${_wallSparkEsc(next)}</span>`: "")
      +`</span>`;
  }

  /** Step-line SVG chart: dynamic strike Y-axis, dynamic IST time X-axis, CW/PW + Spot. */
  function _wallPathChartHtml(pack, spot, widthPx) {
    const spark = (pack && pack.spark) || {};
    const cwPts = _wallSparkCollapsePoints(spark.call || []);
    const pwPts = _wallSparkCollapsePoints(spark.put || []);
    const cwMig = (pack && pack.call) || null;
    const pwMig = (pack && pack.put) || null;

    const parseSeries = (pts, mig) => {
      const out = [];
      for (let i = 0; i < pts.length; i += 1) {
        const p = pts[i];
        const k = Number(p.strike);
        const tStart = _wallSparkParseMs(p.migrated_at || p.since || p.ts);
        const tEnd = _wallSparkParseMs(p.last_seen || p.ts || p.since);
        if (!Number.isFinite(k) || k <= 0 || !Number.isFinite(tStart)) continue;
        out.push({
          strike: k,
          tStart,
          tEnd: Number.isFinite(tEnd) && tEnd >= tStart ? tEnd : tStart,
          state: (i === pts.length - 1 && mig && mig.state) ? mig.state : (p.state || ""),
          dom: (i === pts.length - 1 && mig && mig.dominance != null) ? mig.dominance : p.dom,
          provisional: Boolean(p.provisional),
          when: _wallSparkWhen(p.migrated_at || p.since || p.ts),
        });
      }
      return out;
    };

    const cw = parseSeries(cwPts, cwMig);
    const pw = parseSeries(pwPts, pwMig);
    if (!cw.length && !pw.length) {
      return`<div class="wall-path-empty">No migration history yet for this expiry.</div>`;
    }

    const allPts = cw.concat(pw);
    const strikes = [];
    const slotSet = new Set();
    let tMax = -Infinity;
    for (let i = 0; i < allPts.length; i += 1) {
      const p = allPts[i];
      slotSet.add(p.tStart);
      if (p.tEnd >tMax) tMax = p.tEnd;
      strikes.push(p.strike);
    }
    const spotNum = Number(spot);
    const hasSpot = Number.isFinite(spotNum) && spotNum >0;
    if (hasSpot) strikes.push(spotNum);

    const slots = Array.from(slotSet).sort((a, b) =>a - b);
    if (!slots.length) {
      return`<div class="wall-path-empty">No timestamped wall history yet.</div>`;
    }
    // Add a trailing"latest"slot if last_seen is meaningfully past the last change.
    const lastSlotMs = slots[slots.length - 1];
    const hasTailSlot = Number.isFinite(tMax) && tMax >lastSlotMs + 60 * 1000;
    const xTicks = hasTailSlot ? slots.concat([tMax]) : slots.slice();
    const numSegs = Math.max(slots.length, 1);

    // Every strike the walls have held this expiry gets its own Y label.
    const wallStrikes = Array.from(new Set(allPts.map((p) =>Math.round(p.strike))))
      .sort((a, b) =>a - b);

    // Strike bounds: all wall strikes + spot, padded by half the tightest gap.
    let kMin = Math.min(...strikes);
    let kMax = Math.max(...strikes);
    let minGap = Infinity;
    for (let i = 1; i < wallStrikes.length; i += 1) {
      minGap = Math.min(minGap, wallStrikes[i] - wallStrikes[i - 1]);
    }
    if (!Number.isFinite(minGap) || minGap <= 0) minGap = 50;
    const padK = Math.max(minGap / 2, 25);
    kMin -= padK;
    kMax += padK;
    if (kMax <= kMin) kMax = kMin + 100;

    const padL = 54;
    const padR = 78;
    const padT = 12;
    const padB = 32;
    // Grow the plot so adjacent strikes sit ≥ 13px apart (capped); labels nudge if still tight.
    const LABEL_GAP = 13;
    const needPlotH = Math.ceil((LABEL_GAP * (kMax - kMin)) / minGap);
    const plotH = Math.min(320, Math.max(116, needPlotH));
    const H = padT + plotH + padB;

    // Fixed width per change on the time axis; scrolls horizontally if many changes.
    const SLOT_W = 68;
    const containerW = Math.max(420, Math.round(Number(widthPx) || 760));
    const neededW = padL + padR + numSegs * SLOT_W;
    const W = Math.max(containerW, neededW);
    const slotW = numSegs >0 ? Math.max(SLOT_W, (W - padL - padR) / numSegs) : SLOT_W;
    const plotEndX = padL + numSegs * slotW;

    const slotIdxByMs = new Map();
    for (let i = 0; i < slots.length; i += 1) {
      slotIdxByMs.set(slots[i], i);
    }
    const xOfSlot = (idx) =>padL + idx * slotW;
    const yOf = (k) =>padT + ((kMax - k) / (kMax - kMin)) * plotH;

    // Y axis: one gridline + label per wall strike. Labels are de-collided top→bottom
    // so every strike stays readable; a short leader marks the true level when nudged.
    let gridSvg ="";
    const yLabels = wallStrikes
      .map((k) =>({ k, y: yOf(k) }))
      .sort((a, b) =>a.y - b.y);
    let prevLy = -Infinity;
    for (let i = 0; i < yLabels.length; i += 1) {
      const lab = yLabels[i];
      lab.ly = Math.max(lab.y, prevLy + 11);
      prevLy = lab.ly;
    }
    const overflow = prevLy - (H - padB + 4);
    if (overflow >0) {
      for (let i = yLabels.length - 1; i >= 0; i -= 1) {
        const lab = yLabels[i];
        const maxLy = i === yLabels.length - 1 ? H - padB + 4 : yLabels[i + 1].ly - 11;
        lab.ly = Math.min(lab.ly, maxLy);
      }
    }
    for (let i = 0; i < yLabels.length; i += 1) {
      const { k, y, ly } = yLabels[i];
      gridSvg +=`<line x1="${padL}"y1="${y.toFixed(1)}"x2="${plotEndX.toFixed(1)}"y2="${y.toFixed(1)}"class="wall-chart-grid"/>`;
      if (Math.abs(ly - y) >1) {
        gridSvg +=`<line x1="${padL - 5}"y1="${ly.toFixed(1)}"x2="${padL}"y2="${y.toFixed(1)}"class="wall-chart-leader"/>`;
      }
      gridSvg +=`<text x="${padL - 7}"y="${(ly + 3).toFixed(1)}"text-anchor="end"class="wall-chart-axis">${k.toLocaleString( "en-IN")}</text>`;
    }

    // Fixed-width X ticks with two-line IST labels (DDMMM / HH:MM)
    for (let i = 0; i < xTicks.length; i += 1) {
      const ms = xTicks[i];
      const x = xOfSlot(i);
      const { date, time } = _wallSparkFormatTickParts(ms);
      gridSvg +=`<line x1="${x.toFixed(1)}"y1="${padT}"x2="${x.toFixed(1)}"y2="${H - padB}"class="wall-chart-grid-v"/>`;
      gridSvg +=`<text x="${x.toFixed(1)}"y="${H - padB + 12}"text-anchor="middle"class="wall-chart-axis">`
        +`<tspan x="${x.toFixed(1)}"dy="0">${_wallSparkEsc(date)}</tspan>`
        +`<tspan x="${x.toFixed(1)}"dy="11">${_wallSparkEsc(time)}</tspan>`
        +`</text>`;
    }

    // Spot reference line
    let spotSvg ="";
    if (hasSpot && spotNum >= kMin && spotNum <= kMax) {
      const ys = yOf(spotNum);
      spotSvg +=`<line x1="${padL}"y1="${ys.toFixed(1)}"x2="${plotEndX.toFixed(1)}"y2="${ys.toFixed(1)}"class="wall-chart-spot"/>`;
      spotSvg +=`<text x="${(plotEndX + 6).toFixed(1)}"y="${(ys + 3).toFixed(1)}"class="wall-chart-spot-lbl">${Math.round(spotNum).toLocaleString( "en-IN")}</text>`;
    }

    const renderSeries = (series, sideLabel, strokeColor) => {
      if (!series.length) return"";
      let d ="";
      for (let i = 0; i < series.length; i += 1) {
        const p = series[i];
        const x1 = xOfSlot(slotIdxByMs.get(p.tStart) || 0);
        const y = yOf(p.strike);
        const x2 = i < series.length - 1
          ? xOfSlot(slotIdxByMs.get(series[i + 1].tStart) || 0)
          : plotEndX;
        d += (i === 0 ? `M ${x1.toFixed(1)} ${y.toFixed(1)}`: `V ${y.toFixed(1)}`);
        d +=`H ${x2.toFixed(1)}`;
      }
      let out =`<path d="${d}"fill="none"stroke="${strokeColor}"stroke-width="2"stroke-linejoin="round"opacity="0.9"/>`;
      for (let i = 0; i < series.length; i += 1) {
        const p = series[i];
        const isTip = i === series.length - 1;
        const cx = isTip ? plotEndX : xOfSlot(slotIdxByMs.get(p.tStart) || 0);
        const cy = yOf(p.strike);
        const fill = p.provisional ? "var(--surface-1)": _wallStateColor(p.state);
        const r = isTip ? 4.5 : 3.2;
        const tip = [
`${sideLabel} ${Math.round(p.strike).toLocaleString( "en-IN")}`,
          p.state || null,
          p.when ? `from ${p.when}`: null,
          p.dom != null ? `dom ${Math.round(Number(p.dom) * 100)}%`: null,
          p.provisional ? "provisional": null,
        ].filter(Boolean).join(" · ");
        out +=`<circle cx="${cx.toFixed(1)}"cy="${cy.toFixed(1)}"r="${r}"fill="${fill}"stroke="${strokeColor}"stroke-width="${isTip ? 1.8 : 1.2}"${p.provisional ? 'stroke-dasharray="2 1.5"': ""}>`
          +`<title>${_wallSparkEsc(tip)}</title></circle>`;
      }
      const last = series[series.length - 1];
      const ly = yOf(last.strike);
      out +=`<text x="${(plotEndX + 6).toFixed(1)}"y="${(ly + 3).toFixed(1)}"class="wall-chart-tag"fill="${strokeColor}">${sideLabel} ${Math.round(last.strike).toLocaleString( "en-IN")}</text>`;
      return out;
    };

    const cwSvg = renderSeries(cw, "CW", "var(--stop)");
    const pwSvg = renderSeries(pw, "PW", "var(--go)");

    return`<svg class="wall-path-svg"width="${W}"height="${H}"viewBox="0 0 ${W} ${H}"role="img"aria-label="Call and Put wall strike path over time">`
      + gridSvg
      + spotSvg
      + pwSvg
      + cwSvg
      +`</svg>`;
  }

  function _paintWallKpiStateClass(subId, migration) {
    const el = document.getElementById(subId);
    if (!el) return;
    el.classList.remove(
"wall-kpi-dominant", "wall-kpi-contested", "wall-kpi-weakening",
"wall-kpi-migrating", "wall-kpi-expired",
    );
    const key = _wallSparkStateKey(migration && migration.state);
    if (key) el.classList.add( `wall-kpi-${key}`);
  }

  function paintWallExpirySpark(pack, spot) {
    const root = document.getElementById( "wall-expiry-spark");
    if (!root) return;
    if (!pack || (!pack.active_expiry && !(pack.spark && (pack.spark.call || []).length))) {
      root.style.display ="none";
      return;
    }
    root.style.display ="";
    const expEl = document.getElementById( "wall-expiry-label");
    if (expEl) {
      const raw = String(pack.active_expiry || "");
      const m = raw.match(/^(\d{4})-(\d{2})-(\d{2})$/);
      if (m) {
        const months = [ "Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
        const mon = months[Number(m[2]) - 1] || m[2];
        expEl.textContent =`${m[3]} ${mon} ${m[1]}`;
        expEl.title =`Expiry date ${raw}`;
      } else {
        expEl.textContent = raw || "—";
      }
    }
    const sumEl = document.getElementById( "wall-expiry-summary");
    if (sumEl) {
      sumEl.innerHTML = _wallSummaryChipHtml( "CW", pack.call) + _wallSummaryChipHtml( "PW", pack.put);
    }
    const priorEl = document.getElementById( "wall-expiry-prior");
    if (priorEl) {
      const pr = pack.prior_carry;
      if (pr && (pr.final_call_wall || pr.high_dwell_call)) {
        const bits = [ `Prior ${pr.expiry || ""} sealed`];
        if (pr.high_dwell_call) bits.push( `CW dwell@${Math.round(Number(pr.high_dwell_call)).toLocaleString( "en-IN")}`);
        if (pr.final_put_wall) bits.push( `PW ${Math.round(Number(pr.final_put_wall)).toLocaleString( "en-IN")}`);
        bits.push( "context only");
        priorEl.textContent = bits.join(" · ");
      } else {
        priorEl.textContent ="";
      }
    }
    const chartEl = document.getElementById( "wall-expiry-chart");
    if (chartEl) chartEl.innerHTML = _wallPathChartHtml(pack, spot, chartEl.clientWidth);
    _paintWallKpiStateClass( "kpi-call-wall-sub", pack.call);
    _paintWallKpiStateClass( "kpi-put-wall-sub", pack.put);
  }

  function paintWallKpisFromTick(tick) {
    if (!tick) return;
    const tickSym = (tick.symbol || "").toUpperCase();
    const activeSym = (state.symbol || "").toUpperCase();
    // Require a concrete tick symbol — empty symbol must not paint every tab.
    if (!tickSym || !activeSym || tickSym !== activeSym) return;
    const cw = Number(tick.call_wall);
    const pw = Number(tick.put_wall);
    const cwEl = document.getElementById( "kpi-call-wall");
    const pwEl = document.getElementById( "kpi-put-wall");
    if (cwEl && Number.isFinite(cw) && cw >0) {
      cwEl.textContent =`₹${Math.round(cw).toLocaleString( "en-IN")}`;
    }
    if (pwEl && Number.isFinite(pw) && pw >0) {
      pwEl.textContent =`₹${Math.round(pw).toLocaleString( "en-IN")}`;
    }
    // Always refresh flip from the published book tick — the"—"gate left stale
    // flip on screen after the first cockpit poll painted a value.
    const gfEl = document.getElementById( "kpi-gamma-flip");
    const gf = Number(tick.gamma_flip);
    if (gfEl && Number.isFinite(gf) && gf >0) {
      gfEl.textContent =`₹${Math.round(gf).toLocaleString( "en-IN")}`;
    }
  }

  function renderDirectionConfluence(pack) {
    const verdictEl = document.getElementById( "confluence-verdict");
    const headlineEl = document.getElementById( "confluence-headline");
    const tallyEl = document.getElementById( "confluence-tally");
    const gridEl = document.getElementById( "confluence-grid");
    if (!verdictEl || !gridEl) return;

    const conf = pack || {};
    const cells = Array.isArray(conf.cells) ? conf.cells : [];
    const verdict = conf.verdict || "NO READ";
    verdictEl.textContent = verdict;
    verdictEl.style.color = conf.color || "var(--spark)";
    if (headlineEl) {
      headlineEl.textContent = plainChrome(conf.headline)
        || "Bias, regime, PCR, flip, walls, skew, VIX, breadth, max pain, and futures positioning — all vote. Lean board, not a predictor.";
    }
    if (tallyEl) {
      const up = Number(conf.up_count || 0);
      const down = Number(conf.down_count || 0);
      const flat = Number(conf.flat_count || 0);
      const agree = conf.agreement_pct != null ? ` · ${Number(conf.agreement_pct).toFixed(0)}% agree`: "";
      tallyEl.innerHTML =`
        <span class="cf-up">${up} UP</span>
        <span class="cf-down">${down} DOWN</span>
        <span class="cf-flat">${flat} flat${agree}</span>
`;
    }

    if (!cells.length) {
      gridEl.innerHTML =`<div class="cf-cell lean-na"><span class="cf-label">Waiting</span><span class="cf-lean">—</span><span class="cf-detail">Confluence inputs still loading.</span></div>`;
      return;
    }

    gridEl.innerHTML = cells.map((cell) => {
      const lean = String(cell.lean || "NA").toUpperCase();
      const cls = lean === "UP"? "lean-up"
        : lean === "DOWN"? "lean-down"
          : lean === "FLAT"? "lean-flat"
            : "lean-na";
      const strength = Math.max(0, Math.min(1, Number(cell.strength) || 0));
      const alpha = lean === "UP" || lean === "DOWN"
        ? (0.10 + strength * 0.22).toFixed(3)
        : "";
      const style = alpha ? `style="--cf-alpha:${alpha}"`: "";
      const leanTxt = lean === "NA"? "—": lean;
      const detail = String(cell.detail || "").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      const label = String(cell.label || cell.key || "").replace(/</g, "&lt;").replace(/>/g, "&gt;");
      return`<div class="cf-cell ${cls}"${style} title="${detail}">
        <span class="cf-label">${label}</span>
        <span class="cf-lean">${leanTxt}</span>
        <span class="cf-detail">${detail}</span>
      </div>`;
    }).join( "");
  }

  function renderBookStructure(pack) {
    const card = document.getElementById( "book-structure-card");
    const bucketEl = document.getElementById( "book-structure-bucket");
    const playEl = document.getElementById( "book-structure-playbook");
    const newsEl = document.getElementById( "book-structure-news");
    const variantsEl = document.getElementById( "book-structure-variants");
    const legsEl = document.getElementById( "book-structure-legs");
    const whyEl = document.getElementById( "book-structure-why");
    const pricingEl = document.getElementById( "book-structure-pricing");
    const riskEl = document.getElementById( "book-structure-risk");
    if (!legsEl || !whyEl || !riskEl) return;
    // On expiry, Suggested Play yields to Gamma Blast + Study on the Expiry tab.
    const expiryOn = !!(pack && pack.is_expiry);
    if (card) card.style.display = expiryOn ? "none": "block";
    if (expiryOn) return;
    const candidates = (pack && pack.candidates) || [];
    if (bucketEl) bucketEl.textContent = (pack && pack.bucket_label) || "Middle concentration — wait";
    if (playEl) playEl.textContent = (pack && pack.playbook) || "";
    if (newsEl) {
      const ov = pack && pack.news_override;
      if (ov && ov.banner) {
        newsEl.style.display ="block";
        newsEl.textContent = ov.banner;
      } else {
        newsEl.style.display ="none";
        newsEl.textContent ="";
      }
    }
    if (variantsEl) variantsEl.innerHTML ="";
    state.structureVariant = 0;
    const paint = (idx) => {
      state.structureVariant = idx;
      const c = candidates[idx] || candidates[0];
      if (!c) {
        legsEl.textContent ="";
        whyEl.textContent ="Concentration gauge unavailable. Wait.";
        if (pricingEl) pricingEl.textContent ="";
        riskEl.textContent ="";
        return;
      }
      const legs = (c.legs || []).map((leg) => {
        const strike = Number(leg.strike).toLocaleString( "en-IN");
        return`${leg.action} ${strike} ${leg.right}`;
      });
      legsEl.textContent = c.name + (legs.length ? " · "+ legs.join(" · ") : "");
      whyEl.textContent = plainChrome(c.rationale) || c.rationale || "";
      if (pricingEl) {
        const p = c.pricing;
        if (p && p.credit_pts != null) {
          pricingEl.textContent =
`Credit ${p.credit_pts} pts · ₹${Number(p.credit_inr || 0).toLocaleString( "en-IN")}/lot ·`+
`BE ${Number(p.breakeven_low).toLocaleString( "en-IN")} / ${Number(p.breakeven_high).toLocaleString( "en-IN")}`;
        } else {
          pricingEl.textContent ="";
        }
      }
      const bits = [c.risk_note, c.exit_by, c.expiry_note].filter((s) =>s && s !== "—");
      riskEl.textContent = bits.join(" · ");
    };
    if (variantsEl && candidates.length >1) {
      candidates.forEach((c, i) => {
        const btn = document.createElement( "button");
        btn.type ="button";
        btn.className ="btn btn-secondary";
        btn.style.fontSize ="0.72rem";
        btn.style.padding ="4px 10px";
        btn.textContent = i === 0 ? "Primary": "Alternate";
        btn.addEventListener( "click", () =>paint(i));
        variantsEl.appendChild(btn);
      });
    }
    if (variantsEl && candidates.some((c) =>(c.legs || []).length)) {
      const trade = document.createElement( "button");
      trade.type ="button";
      trade.className ="btn btn-primary";
      trade.style.fontSize ="0.72rem";
      trade.style.padding ="4px 10px";
      trade.textContent ="Paper-trade this structure";
      trade.addEventListener( "click", () =>window.paperTradeStructure());
      variantsEl.appendChild(trade);
    }
    paint(0);
  }

  window.paperTradeStructure = async function () {
    try {
      const res = await fetch( "/api/journal/paper-structure", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({
          symbol: state.symbol,
          window: state.window,
          variant: state.structureVariant || 0,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        showToast(data.detail || "Structure was not booked");
        return;
      }
      playSuccessChime();
      showToast( `Paper trade ${data.trade_id.slice(-6)} · net ${data.net_premium}`);
      loadJournal();
    } catch (e) {
      showToast( "Paper trade failed");
    }
  };

  function paintLiquidationMap(data) {
    const reading = document.getElementById( "liquidation-reading");
    const flags = document.getElementById( "liquidation-flags");
    const canvas = document.getElementById( "liquidation-canvas");
    const payload = data || {};
    state.lastLiquidation = payload;
    if (reading) {
      reading.textContent = payload.reading || "Margin-stress map unavailable.";
    }
    if (flags) {
      const bits = [];
      if (payload.symbol) bits.push(payload.symbol);
      if (payload.margin_frac_long != null) bits.push( `r long ${(Number(payload.margin_frac_long) * 100).toFixed(2)}%`);
      if (payload.margin_frac_short != null) bits.push( `r short ${(Number(payload.margin_frac_short) * 100).toFixed(2)}%`);
      if (payload.square_off_frac != null) bits.push( `f ${payload.square_off_frac}`);
      if (payload.span_date) bits.push( `SPAN ${payload.span_date}`);
      bits.push(payload.client_split ? `client file ${payload.participant_date || ""}`: "total OI");
      if (payload.participant_stale) bits.push( "participant file stale");
      if (payload.roll_window) bits.push( "roll window");
      if (payload.tape_first_day && payload.tape_day) {
        bits.push( `tape ${payload.tape_first_day}–${payload.tape_day} (${payload.sessions_used} sessions)`);
      } else if (payload.tape_day) {
        bits.push( `tape ${payload.tape_day}`);
      }
      if (payload.tape_stale) bits.push( "tape older than SPAN file");
      flags.textContent = bits.join(" · ") || "—";
    }
    if (!canvas) return;
    const cssW = canvas.clientWidth || canvas.parentElement?.clientWidth || 900;
    const cssH = 360;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.floor(cssW * dpr);
    canvas.height = Math.floor(cssH * dpr);
    canvas.style.height =`${cssH}px`;
    const ctx = canvas.getContext( "2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, cssW, cssH);
    const bins = Array.isArray(payload.bins) ? payload.bins : [];
    const pal = _obTheme();
    ctx.font ="12px sans-serif";
    if (!bins.length) {
      ctx.fillStyle = pal.mute;
      ctx.fillText(payload.reason === "margin_frac_unset"? "Margin fraction unset": "No bands on this tape", 12, 28);
      return;
    }
    // Horizontal ladder: price runs top (high) to bottom (low). Long stress extends
    // left of the centre line, short stress extends right.
    const prices = bins.map((b) =>Number(b.price));
    if (payload.spot != null) prices.push(Number(payload.spot));
    const step = Number(payload.bin_step) || 50;
    const lo = Math.min(...prices) - step;
    const hi = Math.max(...prices) + step;
    const PAD_TOP = 22;
    const PAD_BOTTOM = 8;
    const LABEL_W = 70;
    const plotH = cssH - PAD_TOP - PAD_BOTTOM;
    const yOf = (p) =>PAD_TOP + ((hi - p) / (hi - lo)) * plotH;
    const midX = LABEL_W + (cssW - LABEL_W) / 2;
    const halfW = (cssW - LABEL_W) / 2 - 8;
    const maxLot = Math.max(
      1,
      ...bins.map((b) =>Math.max(
        Number(b.long_heat) || 0,
        Number(b.short_heat) || 0,
        Number(b.long_unwind) || 0,
        Number(b.short_unwind) || 0,
      )),
    );
    const rowH = Math.max(2, Math.min(10, (plotH / ((hi - lo) / step)) * 0.8));

    // Price gridlines and labels, on a round step that gives roughly 6-8 ticks.
    const rawTick = (hi - lo) / 7;
    const tickSteps = [25, 50, 100, 250, 500, 1000, 2000, 2500, 5000];
    const tick = tickSteps.find((s) =>s >= rawTick) || Math.ceil(rawTick / 1000) * 1000;
    ctx.textBaseline ="middle";
    ctx.textAlign ="right";
    ctx.fillStyle = pal.mute;
    for (let p = Math.ceil(lo / tick) * tick; p <= hi; p += tick) {
      const y = yOf(p);
      ctx.strokeStyle = pal.border;
      ctx.beginPath();
      ctx.moveTo(LABEL_W, y);
      ctx.lineTo(cssW - 8, y);
      ctx.stroke();
      ctx.fillText(p.toLocaleString( "en-IN"), LABEL_W - 6, y);
    }

    // Centre line and side headers.
    ctx.strokeStyle = pal.mute;
    ctx.beginPath();
    ctx.moveTo(midX, PAD_TOP);
    ctx.lineTo(midX, cssH - PAD_BOTTOM);
    ctx.stroke();
    ctx.textBaseline ="alphabetic";
    ctx.font ="11px sans-serif";
    ctx.textAlign ="right";
    ctx.fillStyle = pal.stop;
    ctx.fillText( "LONG stress ◀", midX - 6, 14);
    ctx.textAlign ="left";
    ctx.fillStyle = pal.go;
    ctx.fillText( "▶ SHORT stress", midX + 6, 14);

    bins.forEach((b) => {
      const y = yOf(Number(b.price));
      const longW = ((Number(b.long_heat) || 0) / maxLot) * halfW;
      const shortW = ((Number(b.short_heat) || 0) / maxLot) * halfW;
      ctx.fillStyle = pal.stop;
      ctx.globalAlpha = 0.5;
      ctx.fillRect(midX - longW, y - rowH / 2, longW, rowH);
      ctx.fillStyle = pal.go;
      ctx.fillRect(midX, y - rowH / 2, shortW, rowH);
      ctx.globalAlpha = 1;
      if (Number(b.long_unwind) >0) {
        const w = ((Number(b.long_unwind) || 0) / maxLot) * halfW;
        ctx.fillStyle = pal.stop;
        ctx.fillRect(midX - Math.max(w, 3), y - rowH / 2, 3, rowH);
      }
      if (Number(b.short_unwind) >0) {
        const w = ((Number(b.short_unwind) || 0) / maxLot) * halfW;
        ctx.fillStyle = pal.go;
        ctx.fillRect(midX + Math.max(w, 3) - 3, y - rowH / 2, 3, rowH);
      }
    });

    if (payload.spot != null) {
      const y = yOf(Number(payload.spot));
      ctx.strokeStyle = pal.primary;
      ctx.beginPath();
      ctx.moveTo(LABEL_W, y);
      ctx.lineTo(cssW - 8, y);
      ctx.stroke();
      ctx.fillStyle = pal.primary;
      ctx.textAlign ="left";
      ctx.textBaseline ="middle";
      ctx.font ="11px sans-serif";
      ctx.fillText( `spot ${Number(payload.spot).toLocaleString( "en-IN")}`, 4, y - 9);
    }
  }

  // ── Live Orderbook (20L / 5L DOM) Heatmap ────────────────────────────────
  function _obTheme() {
    const cs = getComputedStyle(document.documentElement);
    const v = (k, fb) =>(cs.getPropertyValue(k) || "").trim() || fb;
    return {
      bg: v( "--surface-2", "#0f172a"),
      border: v( "--line", "#1e293b"),
      fg: v( "--ink", "#f8fafc"),
      mute: v( "--ink-mute", "#94a3b8"),
      primary: v( "--spark", "#6B8CFF"),
      go: v( "--go", "#22c55e"),
      stop: v( "--stop", "#ef4444"),
      warn: v( "--warn", "#f59e0b"),
    };
  }

  function _bindOrderbookControls() {
    const tabs = document.getElementById( "ob-inst-tabs");
    if (tabs && !tabs.dataset.bound) {
      tabs.dataset.bound ="1";
      tabs.addEventListener( "click", (ev) => {
        const btn = ev.target.closest( "[data-ob-inst]");
        if (!btn) return;
        const nextInst = btn.getAttribute( "data-ob-inst") || "FUT";
        if (nextInst === state.obInstrument) return;
        state.obInstrument = nextInst;
        state.obHoverCol = -1;
        tabs.querySelectorAll( "[data-ob-inst]").forEach((b) => {
          const on = b.getAttribute( "data-ob-inst") === nextInst;
          b.classList.toggle( "active", on);
          b.setAttribute( "aria-selected", on ? "true": "false");
        });
        if (state.ws && state.ws.readyState === 1) {
          try {
            state.ws.send(JSON.stringify({ ob_instrument: nextInst }));
          } catch (e) { }
        }
        refreshOrderbookHeatmap(state.symbol);
      });
    }
    const pauseBtn = document.getElementById( "ob-pause-btn");
    if (pauseBtn && !pauseBtn.dataset.bound) {
      pauseBtn.dataset.bound ="1";
      pauseBtn.addEventListener( "click", () => {
        state.obPaused = !state.obPaused;
        pauseBtn.textContent = state.obPaused ? "Resume feed": "Pause feed";
      });
    }
    const expBtn = document.getElementById( "ob-expand-dom");
    if (expBtn && !expBtn.dataset.bound) {
      expBtn.dataset.bound ="1";
      expBtn.addEventListener( "click", () => {
        state.obExpand20 = !state.obExpand20;
        expBtn.textContent = state.obExpand20 ? "Show top 5L": "Expand 20L";
        if (state.obPayload) renderOrderbookDom(state.obPayload);
      });
    }
    const maxBtn = document.getElementById( "ob-maximize-btn");
    if (maxBtn && !maxBtn.dataset.bound) {
      maxBtn.dataset.bound ="1";
      maxBtn.addEventListener( "click", () => {
        window.toggleOrderbookHeatmapFullscreen();
      });
    }
    if (!window._obFsBound) {
      window._obFsBound = true;
      document.addEventListener( "fullscreenchange", () => {
        const obCard = document.getElementById( "orderbook-heatmap-card");
        const fpCard = document.getElementById( "footprint-5m-card");
        const obBtn = document.getElementById( "ob-maximize-btn");
        const fpBtn = document.getElementById( "fp-maximize-btn");
        const fs = document.fullscreenElement;
        if (obBtn) obBtn.textContent = fs === obCard ? "Exit": "Maximize";
        if (fpBtn) fpBtn.textContent = fs === fpCard ? "Exit": "Maximize";
        if (fs === obCard || (obCard && !fs)) {
          requestAnimationFrame(() => {
            drawOrderbookHeatmap();
            if (state.obPayload) renderOrderbookDom(state.obPayload);
          });
        }
        if (fs === fpCard || (fpCard && !fs)) {
          requestAnimationFrame(() =>drawFootprint5m());
        }
      });
    }
    const canvas = document.getElementById( "orderbook-hm-canvas");
    if (canvas && !canvas.dataset.bound) {
      canvas.dataset.bound ="1";
      canvas.addEventListener( "mousemove", (ev) => {
        const p = state.obPayload;
        const slices = (p && Array.isArray(p.slices)) ? p.slices : [];
        if (!slices.length) return;
        const rect = canvas.getBoundingClientRect();
        const plotW = Math.max(80, rect.width - 74);
        const relX = ev.clientX - rect.left - 8;
        if (relX < 0 || relX >plotW) {
          state.obHoverCol = -1;
          drawOrderbookHeatmap();
          return;
        }
        const idx = Math.max(0, Math.min(slices.length - 1, Math.floor((relX / plotW) * slices.length)));
        state.obHoverCol = idx;
        const sl = slices[idx];
        const ro = document.getElementById( "ob-hover-readout");
        if (ro && sl) {
          const b1 = (sl.bids && sl.bids[0]) ? sl.bids[0].qty : 0;
          const a1 = (sl.asks && sl.asks[0]) ? sl.asks[0].qty : 0;
          ro.textContent =`${sl.time || "--"} · LTP ${Number(sl.ltp || 0).toLocaleString( "en-IN")} · L1 ${b1}/${a1}`;
        }
        drawOrderbookHeatmap();
      });
      canvas.addEventListener( "mouseleave", () => {
        state.obHoverCol = -1;
        const ro = document.getElementById( "ob-hover-readout");
        if (ro) ro.textContent ="Hover chart to inspect";
        drawOrderbookHeatmap();
      });
    }
  }

  function renderOrderbookDom(payload) {
    const p = payload || {};
    const dom = p.dom;
    const rowsEl = document.getElementById( "ob-dom-rows");
    const spreadEl = document.getElementById( "ob-spread-lbl");
    const ltpEl = document.getElementById( "ob-ltp-pill");
    const imbEl = document.getElementById( "ob-imb-pill");
    const badgeEl = document.getElementById( "ob-depth-badge");
    const buyEl = document.getElementById( "ob-tot-buy");
    const sellEl = document.getElementById( "ob-tot-sell");
    const buyBar = document.getElementById( "ob-imb-buy-bar");
    const sellBar = document.getElementById( "ob-imb-sell-bar");
    const expBtn = document.getElementById( "ob-expand-dom");

    const tabs = document.getElementById( "ob-inst-tabs");
    if (tabs) {
      const sym = String(p.symbol || state.symbol || "NIFTY").toUpperCase();
      const mapLbl = {
        FUT: `${sym}-FUT`,
        ATM_CE: p.atm_ce_label || "ATM CE",
        ATM_PE: p.atm_pe_label || "ATM PE",
      };
      tabs.querySelectorAll( "[data-ob-inst]").forEach((b) => {
        const k = b.getAttribute( "data-ob-inst");
        if (mapLbl[k]) b.textContent = mapLbl[k];
      });
    }

    const depthN = Number(p.depth_levels || (dom && dom.depth_levels) || 5);
    const rawAge = dom && dom.ts_epoch
      ? Math.max(0, Math.floor(Date.now() / 1000 - Number(dom.ts_epoch)))
      : (p.age_s != null ? Number(p.age_s) : null);
    const isLive = Boolean(p.is_live && (rawAge == null || rawAge <= 15));
    const sessTag = p.session_date ? ` · ${String(p.session_date).slice(5)}`: "";
    if (badgeEl) {
      let badgeTxt =`${depthN}-level DOM`;
      if (dom) {
        if (isLive) badgeTxt +=" · Live";
        else if (p.prefill || p.source === "sqlite_wal") badgeTxt +=` · Stale · from DB${sessTag}`;
        else badgeTxt +=` · Stale${rawAge != null ? `(${rawAge}s)`: ""}`;
      }
      badgeEl.textContent = badgeTxt;
      badgeEl.classList.toggle( "is-stale", Boolean(dom && !isLive));
    }
    if (expBtn) expBtn.hidden = depthN <= 5;

    if (!dom || (!Array.isArray(dom.bids) && !Array.isArray(dom.asks))) {
      if (ltpEl) ltpEl.textContent ="LTP —";
      if (imbEl) imbEl.textContent ="Imb —";
      if (spreadEl) spreadEl.textContent ="—";
      if (buyEl) buyEl.textContent ="Buy —";
      if (sellEl) sellEl.textContent ="Sell —";
      if (rowsEl) rowsEl.innerHTML ='<div class="structural-map-empty">No depth slices yet (DB empty — active during market hours 09:15–15:30 IST).</div>';
      return;
    }

    const dec = Number(p.tick_size || 0.5) < 0.2 ? 2 : 1;
    const fmtPx = (v) =>v == null ? "—": Number(v).toLocaleString( "en-IN", { minimumFractionDigits: dec, maximumFractionDigits: dec });
    if (ltpEl) ltpEl.textContent =`LTP ${fmtPx(dom.ltp)}`;
    if (spreadEl) {
      const sp = (dom.best_ask != null && dom.best_bid != null) ? (Number(dom.best_ask) - Number(dom.best_bid)).toFixed(dec) : "—";
      spreadEl.textContent =`Spread ${sp}`;
    }

    const tBuy = Number(dom.tot_buy_qty || 0);
    const tSell = Number(dom.tot_sell_qty || 0);
    const tot = Math.max(1, tBuy + tSell);
    const imbPct = Math.round(((tBuy - tSell) / tot) * 100);
    const buyPct = Math.round((tBuy / tot) * 100);
    if (imbEl) {
      imbEl.textContent =`Imb ${imbPct >= 0 ? "+": ""}${imbPct}%`;
      imbEl.className =`structural-map-meta-pill ${imbPct >= 0 ? "is-inside": "is-outside"}`;
    }
    const fmtQty = (q) =>q >= 1000 ? `${(q / 1000).toFixed(1)}k`: String(q);
    if (buyEl) buyEl.textContent =`Buy ${fmtQty(tBuy)}`;
    if (sellEl) sellEl.textContent =`Sell ${fmtQty(tSell)}`;
    if (buyBar) buyBar.style.width =`${buyPct}%`;
    if (sellBar) sellBar.style.width =`${100 - buyPct}%`;

    const bids = Array.isArray(dom.bids) ? dom.bids : [];
    const asks = Array.isArray(dom.asks) ? dom.asks : [];
    const showN = state.obExpand20 ? Math.max(bids.length, asks.length) : Math.min(5, Math.max(bids.length, asks.length));
    const maxQty = Math.max(1, ...bids.slice(0, showN).map((x) =>Number(x.qty || 0)), ...asks.slice(0, showN).map((x) =>Number(x.qty || 0)));

    const bboHtml =`<div class="ob-dom-bbo"><span class="is-buy">Bid ${fmtPx(dom.best_bid)}</span><span class="is-mid">BBO</span><span class="is-sell">Ask ${fmtPx(dom.best_ask)}</span></div>`;
    const rowHtml = [];
    for (let i = 0; i < showN; i++) {
      const b = bids[i] || { qty: 0, orders: 0 };
      const a = asks[i] || { qty: 0, orders: 0 };
      const bw = Math.round((Number(b.qty || 0) / maxQty) * 100);
      const aw = Math.round((Number(a.qty || 0) / maxQty) * 100);
      const bPx = b.px != null && Number(b.px) >0 ? fmtPx(b.px) : "—";
      const aPx = a.px != null && Number(a.px) >0 ? fmtPx(a.px) : "—";
      rowHtml.push( `<div class="ob-dom-row">
        <div class="ob-dom-side"><div class="ob-dom-fill is-buy"style="width:${bw}%"></div><span class="ob-dom-ord">${b.orders || 0}</span><span class="ob-dom-px">${bPx}</span><span class="ob-dom-qty is-buy">${Number(b.qty || 0).toLocaleString( "en-IN")}</span></div>
        <div class="ob-dom-lvl">L${i + 1}</div>
        <div class="ob-dom-side"><div class="ob-dom-fill is-sell"style="width:${aw}%"></div><span class="ob-dom-qty is-sell">${Number(a.qty || 0).toLocaleString( "en-IN")}</span><span class="ob-dom-px">${aPx}</span><span class="ob-dom-ord">${a.orders || 0}</span></div>
      </div>`);
    }
    if (rowsEl) rowsEl.innerHTML = bboHtml + rowHtml.join( "");
  }

  window.toggleOrderbookHeatmapFullscreen = function () {
    const card = document.getElementById( "orderbook-heatmap-card");
    if (!card) return;
    if (document.fullscreenElement === card) {
      if (document.exitFullscreen) document.exitFullscreen();
      return;
    }
    if (document.fullscreenElement && document.exitFullscreen) {
      document.exitFullscreen().then(() =>card.requestFullscreen().catch(() => { })).catch(() => { });
      return;
    }
    card.requestFullscreen().catch(() => { });
  };

  window.toggleFootprintFullscreen = function () {
    const card = document.getElementById( "footprint-5m-card");
    if (!card) return;
    if (document.fullscreenElement === card) {
      if (document.exitFullscreen) document.exitFullscreen();
      return;
    }
    if (document.fullscreenElement && document.exitFullscreen) {
      document.exitFullscreen().then(() =>card.requestFullscreen().catch(() => { })).catch(() => { });
      return;
    }
    card.requestFullscreen().catch(() => { });
  };

  function drawOrderbookHeatmap() {
    const canvas = document.getElementById( "orderbook-hm-canvas");
    if (!canvas) return;
    const p = state.obPayload || {};
    const slices = Array.isArray(p.slices) ? p.slices : [];
    const pal = _obTheme();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const card = document.getElementById( "orderbook-heatmap-card");
    const maximized = document.fullscreenElement === card;
    const cssW = canvas.parentElement ? (canvas.parentElement.clientWidth || 560) : 560;
    let cssH = window.innerWidth < 640 ? 170 : 228;
    if (maximized) {
      const wrap = canvas.parentElement;
      const wrapH = wrap ? wrap.clientHeight : 0;
      cssH = Math.max(360, wrapH >40 ? wrapH - 8 : Math.floor(window.innerHeight * 0.72));
    }
    canvas.width = Math.floor(cssW * dpr);
    canvas.height = Math.floor(cssH * dpr);
    canvas.style.height =`${cssH}px`;
    const ctx = canvas.getContext( "2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, cssW, cssH);

    if (!slices.length) {
      ctx.fillStyle = pal.mute;
      ctx.font ="600 12px sans-serif";
      ctx.textAlign ="center";
      ctx.textBaseline ="middle";
      ctx.fillText( "No depth slices in memory or DB yet…", cssW / 2, cssH / 2);
      return;
    }

    const tick = Number(p.tick_size || 0.5);
    const dec = tick < 0.2 ? 2 : 1;
    const fmtPx = (v) =>Number(v).toLocaleString( "en-IN", { minimumFractionDigits: dec, maximumFractionDigits: dec });

    let minP = Infinity;
    let maxP = -Infinity;
    let maxQty = 1;
    let maxPrint = Number(p.lot_size || 65) * 20;
    slices.forEach((sl) => {
      (sl.bids || []).forEach((b) => {
        const px = Number(b.px);
        const q = Number(b.qty || 0);
        if (px >0 && px < minP) minP = px;
        if (px >0 && px >maxP) maxP = px;
        if (q >maxQty) maxQty = q;
      });
      (sl.asks || []).forEach((a) => {
        const px = Number(a.px);
        const q = Number(a.qty || 0);
        if (px >0 && px < minP) minP = px;
        if (px >0 && px >maxP) maxP = px;
        if (q >maxQty) maxQty = q;
      });
      if (sl.ltp >0) {
        minP = Math.min(minP, Number(sl.ltp));
        maxP = Math.max(maxP, Number(sl.ltp));
      }
      (sl.prints || []).forEach((pr) => {
        if (Number(pr.qty || 0) >maxPrint) maxPrint = Number(pr.qty);
      });
    });
    if (!Number.isFinite(minP) || !Number.isFinite(maxP)) return;
    const span = Math.max(tick * 6, maxP - minP);
    minP -= span * 0.08;
    maxP += span * 0.08;

    const padL = 8;
    const padR = 68;
    const padT = 10;
    const padB = 22;
    const plotW = Math.max(80, cssW - padL - padR);
    const plotH = Math.max(60, cssH - padT - padB);
    const yOf = (px) =>padT + ((maxP - px) / (maxP - minP)) * plotH;

    ctx.font ="600 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textBaseline ="middle";
    const gStep = Math.max(tick, Math.ceil((maxP - minP) / 4 / tick) * tick);
    for (let gp = Math.ceil(minP / gStep) * gStep; gp <= maxP; gp += gStep) {
      const y = Math.round(yOf(gp)) + 0.5;
      ctx.strokeStyle = pal.border;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(padL + plotW, y);
      ctx.stroke();
      ctx.fillStyle = pal.mute;
      ctx.textAlign ="left";
      ctx.fillText(fmtPx(gp), padL + plotW + 6, y);
    }

    const colW = plotW / slices.length;
    const cellH = Math.max(3, Math.min(14, (plotH / (maxP - minP)) * (tick * 1.8)));
    slices.forEach((sl, i) => {
      const x = padL + i * colW;
      (sl.bids || []).forEach((b) => {
        const a = Math.min(0.85, 0.14 + 0.72 * Math.pow(Number(b.qty || 0) / maxQty, 0.7));
        ctx.fillStyle =`rgba(34, 197, 94, ${a.toFixed(2)})`;
        ctx.fillRect(x, yOf(Number(b.px)) - cellH / 2, Math.ceil(colW) + 0.5, cellH);
      });
      (sl.asks || []).forEach((aRow) => {
        const a = Math.min(0.85, 0.14 + 0.72 * Math.pow(Number(aRow.qty || 0) / maxQty, 0.7));
        ctx.fillStyle =`rgba(239, 68, 68, ${a.toFixed(2)})`;
        ctx.fillRect(x, yOf(Number(aRow.px)) - cellH / 2, Math.ceil(colW) + 0.5, cellH);
      });
    });

    ctx.strokeStyle = pal.primary;
    ctx.lineWidth = 2;
    ctx.beginPath();
    let started = false;
    slices.forEach((sl, i) => {
      if (!sl.ltp || sl.ltp <= 0) { started = false; return; }
      const x = padL + (i + 0.5) * colW;
      const y = yOf(Number(sl.ltp));
      if (!started) { ctx.moveTo(x, y); started = true; }
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    slices.forEach((sl, i) => {
      const x = padL + (i + 0.5) * colW;
      (sl.prints || []).forEach((pr) => {
        if (!pr.px) return;
        const r = Math.max(3, Math.min(9, 3 + (Number(pr.qty || 0) / maxPrint) * 6));
        ctx.beginPath();
        ctx.arc(x, yOf(Number(pr.px)), r, 0, Math.PI * 2);
        ctx.fillStyle = pr.aggr === "buy"? "rgba(34,197,94,0.78)": (pr.aggr === "sell"? "rgba(239,68,68,0.78)": "rgba(148,163,184,0.7)");
        ctx.fill();
        ctx.strokeStyle = pal.fg;
        ctx.lineWidth = 1;
        ctx.stroke();
      });
    });

    ctx.fillStyle = pal.mute;
    ctx.textBaseline ="top";
    [0, Math.floor(slices.length / 2), slices.length - 1].forEach((idx, k) => {
      const sl = slices[idx];
      if (!sl || !sl.time) return;
      const x = padL + (idx + 0.5) * colW;
      ctx.textAlign = k === 0 ? "left": (k === 2 ? "right": "center");
      ctx.fillText(String(sl.time).slice(0, 5), x, padT + plotH + 5);
    });

    const last = slices[slices.length - 1];
    if (last && last.ltp >0) {
      const ly = Math.max(padT + 9, Math.min(padT + plotH - 9, yOf(Number(last.ltp))));
      ctx.fillStyle = pal.primary;
      ctx.fillRect(padL + plotW + 2, ly - 9, padR - 4, 18);
      ctx.fillStyle ="#0b1120";
      ctx.textAlign ="left";
      ctx.textBaseline ="middle";
      ctx.fillText(fmtPx(last.ltp), padL + plotW + 5, ly);
    }

    if (state.obHoverCol >= 0 && state.obHoverCol < slices.length) {
      const hx = padL + (state.obHoverCol + 0.5) * colW;
      ctx.strokeStyle = pal.warn;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, padT + plotH);
      ctx.stroke();
      ctx.setLineDash([]);
    }
  }

  function _obIstSessionDate(tsEpoch) {
    if (!tsEpoch) return null;
    try {
      const ms = Number(tsEpoch) * 1000;
      // IST = UTC+5:30
      const d = new Date(ms + (5.5 * 60 * 60 * 1000));
      const y = d.getUTCFullYear();
      const m = String(d.getUTCMonth() + 1).padStart(2, "0");
      const day = String(d.getUTCDate()).padStart(2, "0");
      return`${y}-${m}-${day}`;
    } catch (e) {
      return null;
    }
  }

  function applyOrderbookTip(tip) {
    if (!tip || !state.obPayload) return;
    if ((tip.symbol || "").toUpperCase() !== (state.symbol || "").toUpperCase()) return;
    if ((tip.instrument || "").toUpperCase() !== (state.obInstrument || "FUT").toUpperCase()) return;
    const p = state.obPayload;
    const tipDay = tip.session_date || _obIstSessionDate(tip.ts_epoch);
    const curDay = p.session_date || null;
    // Prefill / cross-session: replace slices — never append yesterday onto today (or vice versa).
    const mustReplace = Boolean(p.prefill) || (curDay && tipDay && curDay !== tipDay);
    p.dom = tip;
    p.depth_levels = Number(tip.depth_levels || p.depth_levels || 5);
    const ageS = tip.ts_epoch
      ? Math.max(0, Math.floor(Date.now() / 1000 - Number(tip.ts_epoch)))
      : (tip.age_s != null ? Number(tip.age_s) : 999);
    p.age_s = ageS;
    p.is_live = Boolean(tip.is_live) && ageS <= 15;
    if (tipDay) p.session_date = tipDay;
    p.source = tip.source || (p.is_live ? "live_ws": p.source);
    p.prefill = false;
    if (mustReplace) {
      p.slices = [tip];
    } else {
      const slices = Array.isArray(p.slices) ? p.slices : (p.slices = []);
      const last = slices[slices.length - 1];
      if (!last || Number(last.ts_epoch) !== Number(tip.ts_epoch)) {
        slices.push(tip);
        if (slices.length >90) slices.shift();
      } else {
        slices[slices.length - 1] = tip;
      }
    }
    renderOrderbookDom(p);
    drawOrderbookHeatmap();
  }

  async function refreshOrderbookHeatmap(symbol) {
    _bindOrderbookControls();
    const sym = String(symbol || state.symbol || "NIFTY").toUpperCase();
    const inst = state.obInstrument || "FUT";
    const win = state.window || "current_week";
    try {
      const res = await fetch( `/api/orderbook-heatmap?symbol=${encodeURIComponent(sym)}&instrument=${encodeURIComponent(inst)}&limit=90&window=${encodeURIComponent(win)}`);
      const data = await res.json().catch(() =>({}));
      if ((state.symbol || "").toUpperCase() !== sym || (state.obInstrument || "FUT") !== inst) return;
      state.obPayload = data;
      renderOrderbookDom(data);
      drawOrderbookHeatmap();
    } catch (err) {
      state.obPayload = { symbol: sym, instrument: inst, slices: [], dom: null };
      renderOrderbookDom(state.obPayload);
      drawOrderbookHeatmap();
    }
  }

  // ── 5-Minute Footprint Candles ───────────────────────────────────────────
  // leftW / rightW are sticky gutters; cells canvas is bars-only.
  const _FP_LAY = { leftW: 42, rightW: 66, topPad: 6, rowH: 25, timeH: 22, footRowH: 19, minColW: 118 };

  function _fpSizeCanvas(canvas, cssW, cssH, dpr) {
    if (!canvas) return null;
    const w = Math.max(1, Math.floor(cssW));
    const h = Math.max(1, Math.floor(cssH));
    canvas.width = Math.floor(w * dpr);
    canvas.height = Math.floor(h * dpr);
    canvas.style.width =`${w}px`;
    canvas.style.height =`${h}px`;
    const ctx = canvas.getContext( "2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return ctx;
  }

  function _fpClearCanvas(ctx, cssW, cssH, pal) {
    if (!ctx) return;
    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, cssW, cssH);
  }

  function _fpFmtK(v) {
    const n = Number(v || 0);
    const abs = Math.abs(n);
    const sign = n < 0 ? "−": "";
    return abs >= 1000 ? `${sign}${(abs / 1000).toFixed(1)}k`: `${sign}${Math.round(abs)}`;
  }

  function _fpFmtSignedK(v) {
    const n = Number(v || 0);
    if (n === 0) return"0";
    return`${n >0 ? "+": ""}${_fpFmtK(n)}`;
  }

  function _fpDefaultBin(sym, inst) {
    if (inst !== "FUT") return 1.0;
    const s = String(sym || "NIFTY").toUpperCase();
    return s === "NIFTY"? 5.0 : 20.0;
  }

  function _fpActiveBinPts() {
    return _fpDefaultBin(state.symbol, state.fpInstrument) * (state.fpBinMult || 1);
  }

  function _fpBuildPriceGrid(bars, binPts) {
    if (!bars.length) return [];
    let minP = Infinity;
    let maxP = -Infinity;
    bars.forEach((b) => {
      Object.keys(b.cells || {}).forEach((k) => {
        const p = Number(k);
        if (Number.isFinite(p)) {
          if (p < minP) minP = p;
          if (p >maxP) maxP = p;
        }
      });
      if (b.low >0) minP = Math.min(minP, Math.round(b.low / binPts) * binPts);
      if (b.high >0) maxP = Math.max(maxP, Math.round(b.high / binPts) * binPts);
    });
    if (!Number.isFinite(minP) || !Number.isFinite(maxP)) return [];
    const prices = [];
    // Prefer full session range; wrap scrolls when tall. Soft cap keeps pathological bins sane.
    const maxRows = 48;
    const step = binPts;
    let lo = Math.floor(minP / step) * step;
    let hi = Math.ceil(maxP / step) * step;
    if ((hi - lo) / step + 1 >maxRows) {
      const mid = Number(bars[bars.length - 1].close || (lo + hi) / 2);
      const half = Math.floor(maxRows / 2) * step;
      lo = Math.round((mid - half) / step) * step;
      hi = lo + (maxRows - 1) * step;
    }
    for (let p = hi; p >= lo - 1e-6; p -= step) {
      prices.push(Number(p.toFixed(2)));
    }
    return prices;
  }

  function _bindFootprintControls() {
    const mTabs = document.getElementById( "fp-mode-tabs");
    if (mTabs && !mTabs.dataset.bound) {
      mTabs.dataset.bound ="1";
      mTabs.addEventListener( "click", (ev) => {
        const btn = ev.target.closest( "[data-fp-mode]");
        if (!btn) return;
        state.fpMode = btn.getAttribute( "data-fp-mode") || "bidask";
        mTabs.querySelectorAll( "[data-fp-mode]").forEach((b) => {
          const on = b.getAttribute( "data-fp-mode") === state.fpMode;
          b.classList.toggle( "active", on);
          b.setAttribute( "aria-selected", on ? "true": "false");
        });
        drawFootprint5m();
      });
    }
    const iTabs = document.getElementById( "fp-inst-tabs");
    if (iTabs && !iTabs.dataset.bound) {
      iTabs.dataset.bound ="1";
      iTabs.addEventListener( "click", (ev) => {
        const btn = ev.target.closest( "[data-fp-inst]");
        if (!btn) return;
        const nextInst = btn.getAttribute( "data-fp-inst") || "FUT";
        if (nextInst === state.fpInstrument) return;
        state.fpInstrument = nextInst;
        state.fpHover = null;
        iTabs.querySelectorAll( "[data-fp-inst]").forEach((b) => {
          const on = b.getAttribute( "data-fp-inst") === nextInst;
          b.classList.toggle( "active", on);
          b.setAttribute( "aria-selected", on ? "true": "false");
        });
        if (state.ws && state.ws.readyState === 1) {
          try {
            state.ws.send(JSON.stringify({ fp_instrument: nextInst, fp_bin_pts: _fpActiveBinPts() }));
          } catch (e) { }
        }
        refreshFootprint5m(state.symbol);
      });
    }
    const binBtn = document.getElementById( "fp-bin-toggle");
    if (binBtn && !binBtn.dataset.bound) {
      binBtn.dataset.bound ="1";
      binBtn.addEventListener( "click", () => {
        state.fpBinMult = state.fpBinMult === 1 ? 2 : 1;
        binBtn.textContent =`Bin ${state.fpBinMult}×`;
        if (state.ws && state.ws.readyState === 1) {
          try {
            state.ws.send(JSON.stringify({ fp_bin_pts: _fpActiveBinPts() }));
          } catch (e) { }
        }
        refreshFootprint5m(state.symbol);
      });
    }
    const fpMaxBtn = document.getElementById( "fp-maximize-btn");
    if (fpMaxBtn && !fpMaxBtn.dataset.bound) {
      fpMaxBtn.dataset.bound ="1";
      fpMaxBtn.addEventListener( "click", () => {
        window.toggleFootprintFullscreen();
      });
    }
    const canvas = document.getElementById( "footprint-5m-canvas");
    if (canvas && !canvas.dataset.bound) {
      canvas.dataset.bound ="1";
      canvas.addEventListener( "mousemove", (ev) => {
        const p = state.fpPayload;
        const bars = (p && Array.isArray(p.bars)) ? p.bars : [];
        const prices = state._fpPrices || [];
        if (!bars.length || !prices.length) return;
        const rect = canvas.getBoundingClientRect();
        const x = ev.clientX - rect.left;
        const y = ev.clientY - rect.top;
        const colW = state._fpColW || _FP_LAY.minColW;
        const bIdx = Math.floor(x / colW);
        const rIdx = Math.floor((y - _FP_LAY.topPad) / _FP_LAY.rowH);
        const ro = document.getElementById( "fp-cell-readout");
        if (bIdx >= 0 && bIdx < bars.length && rIdx >= 0 && rIdx < prices.length) {
          state.fpHover = { bIdx, rIdx };
          const bar = bars[bIdx];
          const px = prices[rIdx];
          const key = Number(p.bin_pts) < 1 ? px.toFixed(2) : String(px);
          const pair = (bar.cells && (bar.cells[key] || bar.cells[String(px)])) || [0, 0];
          const bv = Number(pair[0] || 0);
          const av = Number(pair[1] || 0);
          const isPoc = Math.abs(px - Number(bar.bar_poc)) < 1e-3 ? " · Bar POC": "";
          const isB = (bar.buy_imbalances || []).some((v) =>Math.abs(v - px) < 1e-3) ? " · Buy Imb ≥3×": "";
          const isS = (bar.sell_imbalances || []).some((v) =>Math.abs(v - px) < 1e-3) ? " · Sell Imb ≥3×": "";
          if (ro) {
            ro.textContent =`${bar.time} @ ${px.toLocaleString( "en-IN")}: Bid ${bv.toLocaleString( "en-IN")} × Ask ${av.toLocaleString( "en-IN")} (Δ ${_fpFmtSignedK(av - bv)})${isPoc}${isB}${isS}`;
          }
        } else {
          state.fpHover = null;
          if (ro) ro.textContent ="Hover any cell to inspect Bid × Ask · sticky price / Δ·CVD";
        }
        drawFootprint5m();
      });
      canvas.addEventListener( "mouseleave", () => {
        state.fpHover = null;
        const ro = document.getElementById( "fp-cell-readout");
        if (ro) ro.textContent ="Hover any cell to inspect Bid × Ask · sticky price / Δ·CVD";
        drawFootprint5m();
      });
    }
  }

  function drawFootprint5m() {
    const canvas = document.getElementById( "footprint-5m-canvas");
    const priceCanvas = document.getElementById( "fp-price-axis");
    const metricsCanvas = document.getElementById( "fp-metrics-row");
    const cornerCanvas = document.getElementById( "fp-metrics-corner");
    const gutterCanvas = document.getElementById( "fp-left-gutter");
    const footRightCanvas = document.getElementById( "fp-foot-right");
    const sheet = document.getElementById( "fp-sheet");
    const wrap = document.getElementById( "fp-canvas-wrap");
    if (!canvas) return;
    const p = state.fpPayload || {};
    const bars = Array.isArray(p.bars) ? p.bars : [];
    const pal = _obTheme();
    const dpr = Math.min(window.devicePixelRatio || 1, 2);

    const metaEl = document.getElementById( "fp-meta-pill");
    const dPill = document.getElementById( "fp-delta-pill");
    const cPill = document.getElementById( "fp-cvd-pill");
    const iTabs = document.getElementById( "fp-inst-tabs");
    if (iTabs) {
      const sym = String(p.symbol || state.symbol || "NIFTY").toUpperCase();
      const mapLbl = {
        FUT: `${sym}-FUT`,
        ATM_CE: p.atm_ce_label || "ATM CE",
        ATM_PE: p.atm_pe_label || "ATM PE",
      };
      iTabs.querySelectorAll( "[data-fp-inst]").forEach((b) => {
        const k = b.getAttribute( "data-fp-inst");
        if (mapLbl[k]) b.textContent = mapLbl[k];
      });
    }
    const bp = Number(p.bin_pts || _fpActiveBinPts());
    if (metaEl) {
      let stateTag ="";
      let stateCls ="";
      if (p.source === "raw_csv_replay") {
        const sess = p.session_date ? ` · ${String(p.session_date).slice(5)}`: "";
        stateTag = p.prefill ? ` · Replay · from DB${sess}`: " · Replay";
        stateCls ="is-outside";
      } else if (bars.length) {
        const ageS = p.last_tick_epoch
          ? Math.max(0, Math.floor(Date.now() / 1000 - Number(p.last_tick_epoch)))
          : (p.age_s != null ? Number(p.age_s) : null);
        const isLive = Boolean(p.is_live && (ageS == null || ageS <= 30));
        if (isLive) {
          stateTag =" · Live";
          stateCls ="is-inside";
        } else if (p.prefill || p.source === "sqlite_wal") {
          const sess = p.session_date ? ` · ${String(p.session_date).slice(5)}`: "";
          stateTag =` · Stale · from DB${sess}`;
          stateCls ="is-outside";
        } else {
          stateTag =` · Stale${ageS != null ? `(${ageS}s)`: ""}`;
          stateCls ="is-outside";
        }
      }
      metaEl.textContent =`${p.label || state.fpInstrument} · ${bp}-pt bins${stateTag}`;
      metaEl.className =`structural-map-meta-pill${stateCls}`;
    }

    if (sheet) {
      sheet.style.setProperty( "--fp-left-w", `${_FP_LAY.leftW}px`);
      sheet.style.setProperty( "--fp-right-w", `${_FP_LAY.rightW}px`);
    }

    if (!bars.length) {
      if (dPill) { dPill.textContent ="Bar Δ —"; dPill.className ="structural-map-meta-pill"; }
      if (cPill) cPill.textContent ="CVD —";
      const cssW = wrap ? Math.max(280, wrap.clientWidth - _FP_LAY.leftW - _FP_LAY.rightW) : 520;
      const cssH = 180;
      const footH = _FP_LAY.timeH + 3 * _FP_LAY.footRowH + 4;
      const ctx = _fpSizeCanvas(canvas, cssW, cssH, dpr);
      _fpClearCanvas(ctx, cssW, cssH, pal);
      if (ctx) {
        ctx.fillStyle = pal.mute;
        ctx.font ="600 12px sans-serif";
        ctx.textAlign ="center";
        ctx.textBaseline ="middle";
        ctx.fillText( "No 5m footprint bars in memory or DB yet…", cssW / 2, cssH / 2);
      }
      _fpClearCanvas(_fpSizeCanvas(priceCanvas, _FP_LAY.rightW, cssH, dpr), _FP_LAY.rightW, cssH, pal);
      _fpClearCanvas(_fpSizeCanvas(gutterCanvas, _FP_LAY.leftW, cssH, dpr), _FP_LAY.leftW, cssH, pal);
      _fpClearCanvas(_fpSizeCanvas(metricsCanvas, cssW, footH, dpr), cssW, footH, pal);
      _fpClearCanvas(_fpSizeCanvas(cornerCanvas, _FP_LAY.leftW, footH, dpr), _FP_LAY.leftW, footH, pal);
      _fpClearCanvas(_fpSizeCanvas(footRightCanvas, _FP_LAY.rightW, footH, dpr), _FP_LAY.rightW, footH, pal);
      return;
    }

    const lastBar = bars[bars.length - 1];
    if (dPill) {
      dPill.textContent =`Bar Δ ${_fpFmtSignedK(lastBar.delta)}`;
      dPill.className =`structural-map-meta-pill ${Number(lastBar.delta) >= 0 ? "is-inside": "is-outside"}`;
    }
    if (cPill) cPill.textContent =`CVD ${_fpFmtSignedK(lastBar.cvd)}`;

    const prices = _fpBuildPriceGrid(bars, bp);
    state._fpPrices = prices;
    const wrapInner = wrap ? Math.max(0, wrap.clientWidth - _FP_LAY.leftW - _FP_LAY.rightW) : 0;
    const minCellsW = bars.length * _FP_LAY.minColW;
    const cellsW = Math.max(wrapInner || 0, minCellsW);
    const colW = cellsW / bars.length;
    state._fpColW = colW;
    const gridH = prices.length * _FP_LAY.rowH;
    const cellsH = _FP_LAY.topPad + gridH;
    const footH = _FP_LAY.timeH + 3 * _FP_LAY.footRowH + 4;
    const yTop = _FP_LAY.topPad;
    const maxP = prices[0] + bp * 0.5;
    const minP = prices[prices.length - 1] - bp * 0.5;
    const yOf = (px) =>yTop + ((maxP - px) / Math.max(0.01, maxP - minP)) * gridH;

    const ctx = _fpSizeCanvas(canvas, cellsW, cellsH, dpr);
    const pctx = _fpSizeCanvas(priceCanvas, _FP_LAY.rightW, cellsH, dpr);
    const gctx = _fpSizeCanvas(gutterCanvas, _FP_LAY.leftW, cellsH, dpr);
    const mctx = _fpSizeCanvas(metricsCanvas, cellsW, footH, dpr);
    const cctx = _fpSizeCanvas(cornerCanvas, _FP_LAY.leftW, footH, dpr);
    const rctx = _fpSizeCanvas(footRightCanvas, _FP_LAY.rightW, footH, dpr);
    _fpClearCanvas(ctx, cellsW, cellsH, pal);
    _fpClearCanvas(pctx, _FP_LAY.rightW, cellsH, pal);
    _fpClearCanvas(gctx, _FP_LAY.leftW, cellsH, pal);
    _fpClearCanvas(mctx, cellsW, footH, pal);
    _fpClearCanvas(cctx, _FP_LAY.leftW, footH, pal);
    _fpClearCanvas(rctx, _FP_LAY.rightW, footH, pal);
    if (!ctx || !pctx || !mctx || !cctx) return;

    ctx.font ="600 12px ui-monospace, SFMono-Regular, Menlo, monospace";
    pctx.font = ctx.font;
    mctx.font = ctx.font;
    cctx.font = ctx.font;
    if (gctx) gctx.font = ctx.font;
    if (rctx) rctx.font = ctx.font;

    for (let r = 0; r <= prices.length; r++) {
      const y = yTop + r * _FP_LAY.rowH + 0.5;
      ctx.strokeStyle = pal.border;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(0, y);
      ctx.lineTo(cellsW, y);
      ctx.stroke();
      pctx.strokeStyle = pal.border;
      pctx.beginPath();
      pctx.moveTo(0, y);
      pctx.lineTo(_FP_LAY.rightW, y);
      pctx.stroke();
    }

    pctx.fillStyle = pal.mute;
    pctx.textAlign ="left";
    pctx.textBaseline ="middle";
    prices.forEach((px, r) => {
      pctx.fillText(px.toLocaleString( "en-IN"), 7, yTop + (r + 0.5) * _FP_LAY.rowH);
    });

    const timeY = 0;
    const footY = _FP_LAY.timeH;
    [ "Δ", "Vol", "CVD"].forEach((lbl, idx) => {
      cctx.fillStyle = pal.mute;
      cctx.textAlign ="right";
      cctx.textBaseline ="middle";
      cctx.fillText(lbl, _FP_LAY.leftW - 8, footY + (idx + 0.5) * _FP_LAY.footRowH);
    });
    cctx.fillStyle = pal.mute;
    cctx.textAlign ="center";
    cctx.fillText( "t", _FP_LAY.leftW / 2, timeY + _FP_LAY.timeH / 2);

    let maxCellDelta = 1;
    bars.forEach((b) => {
      Object.values(b.cells || {}).forEach((pair) => {
        const d = Math.abs(Number(pair[1] || 0) - Number(pair[0] || 0));
        if (d >maxCellDelta) maxCellDelta = d;
      });
    });

    bars.forEach((bar, bIdx) => {
      const x0 = bIdx * colW;
      const cellX = x0 + 16;
      const cellW = colW - 20;
      const wickX = x0 + 7;

      ctx.strokeStyle = pal.border;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(x0 + 0.5, yTop);
      ctx.lineTo(x0 + 0.5, cellsH);
      ctx.stroke();

      const isBull = Number(bar.close) >= Number(bar.open);
      const barClr = isBull ? pal.go : pal.stop;
      ctx.strokeStyle = barClr;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(wickX, Math.max(yTop, Math.min(yTop + gridH, yOf(Number(bar.high)))));
      ctx.lineTo(wickX, Math.max(yTop, Math.min(yTop + gridH, yOf(Number(bar.low)))));
      ctx.stroke();

      const yo = Math.max(yTop, Math.min(yTop + gridH, yOf(Number(bar.open))));
      const yc = Math.max(yTop, Math.min(yTop + gridH, yOf(Number(bar.close))));
      ctx.fillStyle = barClr;
      ctx.fillRect(wickX - 3.5, Math.min(yo, yc), 7, Math.max(4, Math.abs(yc - yo)));

      const buySet = new Set((bar.buy_imbalances || []).map((v) =>Number(v)));
      const sellSet = new Set((bar.sell_imbalances || []).map((v) =>Number(v)));
      prices.forEach((px, rIdx) => {
        const k1 = bp < 1 ? px.toFixed(2) : String(px);
        const pair = (bar.cells && (bar.cells[k1] || bar.cells[String(px)])) || null;
        if (!pair) return;
        const bv = Number(pair[0] || 0);
        const av = Number(pair[1] || 0);
        if (bv + av <= 0) return;

        const ry = yTop + rIdx * _FP_LAY.rowH + 2;
        const rh = _FP_LAY.rowH - 4;
        const net = av - bv;
        const norm = Math.min(1, Math.abs(net) / maxCellDelta);
        const isBuyI = buySet.has(px);
        const isSellI = sellSet.has(px);

        if (state.fpMode === "imb") {
          ctx.fillStyle = isBuyI ? "rgba(34,197,94,0.36)": (isSellI ? "rgba(239,68,68,0.36)": "rgba(148,163,184,0.12)");
        } else {
          const alpha = 0.14 + 0.42 * norm;
          ctx.fillStyle = net >= 0 ? `rgba(34,197,94,${alpha.toFixed(2)})`: `rgba(239,68,68,${alpha.toFixed(2)})`;
        }
        ctx.fillRect(cellX, ry, cellW, rh);

        if (Math.abs(px - Number(bar.bar_poc)) < 1e-3) {
          ctx.strokeStyle = pal.warn;
          ctx.lineWidth = 1.5;
          ctx.strokeRect(cellX + 0.5, ry + 0.5, cellW - 1, rh - 1);
        }
        if (state.fpHover && state.fpHover.bIdx === bIdx && state.fpHover.rIdx === rIdx) {
          ctx.strokeStyle = pal.primary;
          ctx.lineWidth = 1.5;
          ctx.strokeRect(cellX + 0.5, ry + 0.5, cellW - 1, rh - 1);
        }

        ctx.textBaseline ="middle";
        const cy = ry + rh / 2;
        if (state.fpMode === "delta") {
          ctx.textAlign ="center";
          ctx.fillStyle = net >= 0 ? pal.go : pal.stop;
          ctx.fillText(_fpFmtSignedK(net), cellX + cellW / 2, cy);
        } else {
          const midX = cellX + cellW / 2;
          ctx.textAlign ="right";
          ctx.fillStyle = isSellI ? pal.stop : pal.fg;
          ctx.fillText(_fpFmtK(bv), midX - 6, cy);
          ctx.textAlign ="center";
          ctx.fillStyle = pal.mute;
          ctx.fillText( "×", midX, cy);
          ctx.textAlign ="left";
          ctx.fillStyle = isBuyI ? pal.go : pal.fg;
          ctx.fillText(_fpFmtK(av), midX + 6, cy);
        }
      });

      mctx.fillStyle = pal.mute;
      mctx.textAlign ="center";
      mctx.textBaseline ="middle";
      mctx.fillText(String(bar.time || "--"), x0 + colW / 2, timeY + _FP_LAY.timeH / 2);

      mctx.fillStyle = Number(bar.delta) >= 0 ? pal.go : pal.stop;
      mctx.fillText(_fpFmtSignedK(bar.delta), x0 + colW / 2, footY + 0.5 * _FP_LAY.footRowH);

      mctx.fillStyle = pal.fg;
      mctx.fillText(_fpFmtK(bar.tot_vol), x0 + colW / 2, footY + 1.5 * _FP_LAY.footRowH);

      mctx.fillStyle = Number(bar.cvd) >= 0 ? pal.primary : pal.stop;
      mctx.fillText(_fpFmtSignedK(bar.cvd), x0 + colW / 2, footY + 2.5 * _FP_LAY.footRowH);
    });

    const ly = Math.max(yTop + 10, Math.min(yTop + gridH - 10, yOf(Number(lastBar.close))));
    pctx.fillStyle = pal.primary;
    pctx.fillRect(3, ly - 10, _FP_LAY.rightW - 6, 20);
    pctx.fillStyle ="#0b1120";
    pctx.textAlign ="left";
    pctx.textBaseline ="middle";
    pctx.fillText(Number(lastBar.close).toLocaleString( "en-IN"), 7, ly);
  }

  function applyFootprintTip(tip) {
    if (!tip || !tip.bar || !state.fpPayload) return;
    if ((tip.symbol || "").toUpperCase() !== (state.symbol || "").toUpperCase()) return;
    if ((tip.instrument || "").toUpperCase() !== (state.fpInstrument || "FUT").toUpperCase()) return;
    if (Math.abs(Number(tip.bin_pts || 0) - _fpActiveBinPts()) >1e-4) return;
    const tipDay = tip.session_date || _obIstSessionDate(tip.last_tick_epoch) || _obIstSessionDate(Date.now() / 1000);
    const curDay = state.fpPayload.session_date || null;
    // Prefill / cross-session: replace bars — never merge yesterday with today.
    const mustReplace = Boolean(state.fpPayload.prefill) || (curDay && tipDay && curDay !== tipDay);
    state.fpPayload.source = tip.source || "live_ws";
    state.fpPayload.last_tick_epoch = tip.last_tick_epoch ?? state.fpPayload.last_tick_epoch;
    const ageS = tip.last_tick_epoch
      ? Math.max(0, Math.floor(Date.now() / 1000 - Number(tip.last_tick_epoch)))
      : (tip.age_s != null ? Number(tip.age_s) : null);
    state.fpPayload.age_s = ageS;
    state.fpPayload.is_live = Boolean(tip.is_live) && (ageS == null || ageS <= 30);
    if (tipDay) state.fpPayload.session_date = tipDay;
    state.fpPayload.prefill = false;
    const incoming = tip.bar;
    if (mustReplace) {
      state.fpPayload.bars = [incoming];
    } else {
      const bars = Array.isArray(state.fpPayload.bars) ? state.fpPayload.bars : (state.fpPayload.bars = []);
      const ix = bars.findIndex((b) =>Number(b.bar_ts) === Number(incoming.bar_ts));
      if (ix >= 0) bars[ix] = incoming;
      else {
        bars.push(incoming);
        if (bars.length >18) bars.shift();
      }
    }
    drawFootprint5m();
  }

  async function refreshFootprint5m(symbol) {
    _bindFootprintControls();
    const sym = String(symbol || state.symbol || "NIFTY").toUpperCase();
    const inst = state.fpInstrument || "FUT";
    const bp = _fpActiveBinPts();
    const win = state.window || "current_week";
    try {
      const res = await fetch( `/api/footprint-5m?symbol=${encodeURIComponent(sym)}&instrument=${encodeURIComponent(inst)}&bin_pts=${encodeURIComponent(bp)}&bars=18&window=${encodeURIComponent(win)}`);
      const data = await res.json().catch(() =>({}));
      if ((state.symbol || "").toUpperCase() !== sym || (state.fpInstrument || "FUT") !== inst) return;
      state.fpPayload = data;
      drawFootprint5m();
    } catch (err) {
      state.fpPayload = { symbol: sym, instrument: inst, bin_pts: bp, bars: [] };
      drawFootprint5m();
    }
  }

  function _ofiTypeShort(t) {
    const s = String(t || "");
    if (s.startsWith( "FP_")) return s.replace(/^FP_/, "FP·");
    if (s.startsWith( "HM_")) return s.replace(/^HM_/, "HM·");
    if (s.startsWith( "CROSS_")) return s.replace(/^CROSS_/, "X·");
    return s || "—";
  }

  function _ofiOccurredAt(ins) {
    const ev = (ins && ins.evidence) || {};
    const bars = Array.isArray(ev.bar_times) ? ev.bar_times : [];
    const raw = ins.occurred_at || (bars.length ? bars[bars.length - 1] : null)
      || ins.time_last || ins.time_ist || ev.last_time || ev.to || "";
    return String(raw || "").trim();
  }

  function _ofiTimeLabel(ins) {
    // Lead with latest hit so recent-first sort matches what the eye reads.
    const last = _ofiOccurredAt(ins);
    const first = String(ins.time_first || "").trim();
    if (last && first && first !== last) return`${last} ← ${first}`;
    return last || first || "—";
  }

  function _ofiSpanMinutes(ins) {
    const last = _ofiOccurredAt(ins);
    const first = String(ins.time_first || "").trim();
    if (!last || !first) return 0;
    const parse = (t) => {
      const p = String(t).split(":");
      if (p.length < 2) return null;
      const h = Number(p[0]); const m = Number(p[1]);
      if (!Number.isFinite(h) || !Number.isFinite(m)) return null;
      return h * 60 + m;
    };
    const a = parse(first); const b = parse(last);
    if (a == null || b == null) return 0;
    return Math.max(0, b - a);
  }

  function paintOrderflowInsights(payload, symbol) {
    const list = document.getElementById( "ofi-list");
    const levelsRow = document.getElementById( "ofi-levels-row");
    const covPill = document.getElementById( "ofi-cov-pill");
    const nPill = document.getElementById( "ofi-n-pill");
    const metaPill = document.getElementById( "ofi-meta-pill");
    const noteEl = document.getElementById( "ofi-note");
    if (!list || !levelsRow) return;
    const sym = String(symbol || state.symbol || "NIFTY").toUpperCase();
    const by = (payload && payload.by_symbol) || {};
    const pack = by[sym] || payload || {};
    const rawInsights = Array.isArray(pack.insights)
      ? pack.insights
      : (Array.isArray(payload && payload.insights) ? payload.insights.filter((i) =>!i.symbol || i.symbol === sym) : []);
    // Recent-first: last occurrence, then shorter span, then strength.
    const insights = rawInsights.slice().sort((a, b) => {
      const al = _ofiOccurredAt(a);
      const bl = _ofiOccurredAt(b);
      if (al !== bl) return bl.localeCompare(al);
      const as = _ofiSpanMinutes(a);
      const bs = _ofiSpanMinutes(b);
      if (as !== bs) return as - bs;
      return Number(b.strength || 0) - Number(a.strength || 0);
    });
    const cov = pack.coverage || {};
    // Chips follow list order (recent first), not price sort.
    const levels = (() => {
      const out = [];
      const seen = new Set();
      insights.forEach((ins) => {
        const lvl = Number(ins.level);
        if (!Number.isFinite(lvl) || seen.has(lvl)) return;
        seen.add(lvl);
        out.push(lvl);
      });
      return out;
    })();
    if (metaPill) metaPill.textContent =`${sym}-FUT · persisted`;
    if (covPill) {
      const thin = Boolean(cov.thin);
      const nDepth = Number(cov.depth_slices || 0);
      const nFp = Number(cov.footprint_bars || 0);
      covPill.textContent = thin
        ? `Thin · ${nDepth} depth · ${nFp} fp`
        : `${nDepth} depth · ${nFp} fp`;
    }
    if (nPill) nPill.textContent =`${levels.length} level${levels.length === 1 ? "": "s"}`;
    if (noteEl) {
      noteEl.textContent = cov.note
        || (payload && payload.disclaimer)
        || "Persisted location map from depth stacks + 5m footprint. Not a direction call.";
    }

    levelsRow.innerHTML ="";
    const metaByLevel = {};
    insights.forEach((ins) => {
      const lvl = Number(ins.level);
      if (!Number.isFinite(lvl)) return;
      if (metaByLevel[lvl]) return; // first = most recent in sorted list
      const side = String(ins.side || "").toLowerCase();
      metaByLevel[lvl] = { side, time: _ofiOccurredAt(ins), label: _ofiTimeLabel(ins) };
    });
    levels.slice(0, 16).forEach((lvl) => {
      const chip = document.createElement( "span");
      const meta = metaByLevel[Number(lvl)] || {};
      const side = meta.side || "";
      const tLabel = meta.time || "";
      chip.className =`ofi-level-chip${side === "buy"? "is-buy": side === "sell"? "is-sell": ""}`;
      chip.textContent = tLabel
        ? `${Number(lvl).toLocaleString( "en-IN")} · ${tLabel}`
        : Number(lvl).toLocaleString( "en-IN");
      chip.title =`Persisted OrderFlow level ${lvl}${meta.label ? ` · ${meta.label}`: ""}`;
      levelsRow.appendChild(chip);
    });

    list.innerHTML ="";
    if (cov.thin || cov.open_gap) {
      const warn = document.createElement( "div");
      warn.className ="ofi-row is-thin-note";
      warn.textContent = cov.note || "Coverage thin — levels provisional.";
      list.appendChild(warn);
    }
    if (!insights.length) {
      const empty = document.createElement( "div");
      empty.className ="structural-map-empty";
      empty.textContent ="No persisted heatmap/footprint levels yet for this session.";
      list.appendChild(empty);
      return;
    }
    insights.slice(0, 18).forEach((ins) => {
      const row = document.createElement( "div");
      const side = String(ins.side || "").toLowerCase();
      row.className =`ofi-row${side === "buy"? "is-buy": side === "sell"? "is-sell": ""}`;
      const lvl = Number(ins.level);
      const lo = ins.level_lo != null ? Number(ins.level_lo) : null;
      const hi = ins.level_hi != null ? Number(ins.level_hi) : null;
      let lvlTxt = Number.isFinite(lvl) ? lvl.toLocaleString( "en-IN") : "—";
      if (Number.isFinite(lo) && Number.isFinite(hi) && lo !== hi) {
        lvlTxt =`${lo.toLocaleString( "en-IN")}–${hi.toLocaleString( "en-IN")}`;
      }
      const timeEl = document.createElement( "div");
      timeEl.className ="ofi-time";
      timeEl.textContent = _ofiTimeLabel(ins);
      timeEl.title = _ofiTimeLabel(ins);
      const lvlEl = document.createElement( "div");
      lvlEl.className ="ofi-lvl";
      lvlEl.textContent = lvlTxt;
      const typeEl = document.createElement( "div");
      typeEl.className ="ofi-type";
      typeEl.textContent = _ofiTypeShort(ins.insight_type);
      const sumEl = document.createElement( "div");
      sumEl.className ="ofi-sum";
      sumEl.textContent = ins.summary || "";
      // Time first so recent-first order is obvious while scanning the list.
      row.appendChild(timeEl);
      row.appendChild(lvlEl);
      row.appendChild(typeEl);
      row.appendChild(sumEl);
      list.appendChild(row);
    });
  }

  async function refreshOrderflowInsights(symbol) {
    const sym = String(symbol || state.symbol || "NIFTY").toUpperCase();
    try {
      // Refresh all three FUT books so Sensex thin coverage is visible even when Nifty is selected.
      const res = await fetch( `/api/orderflow-insights?all_symbols=1&refresh=1`);
      const data = await res.json().catch(() =>({}));
      if ((state.symbol || "").toUpperCase() !== sym) return;
      state.ofiPayload = data;
      paintOrderflowInsights(data, sym);
    } catch (err) {
      state.ofiPayload = { insights: [], levels: [], by_symbol: {} };
      paintOrderflowInsights(state.ofiPayload, sym);
    }
  }

  async function refreshLiquidationMap(symbol) {
    try {
      const res = await fetch( `/api/liquidation?symbol=${encodeURIComponent(symbol || "")}`);
      const data = await res.json().catch(() =>({}));
      if ((state.symbol || "").toUpperCase() !== String(symbol || "").toUpperCase()) return;
      paintLiquidationMap(data);
    } catch (err) {
      paintLiquidationMap({
        reading: "Margin-stress map could not be read.",
        empty: true,
        reason: "error",
      });
    }
  }

  // ── 2D Strike Heatmap (Strike × Expiry | Strike × Time) ──────────────────
  let _shmReqSeq = 0;
  let _shmAbortCtrl = null;

  function _shmResetReadout() {
    const ro = document.getElementById( "shm-hover-readout");
    if (ro) ro.textContent ="Hover a cell to inspect strike, GEX, OI & IV";
  }

  function _shmFmtCompact(val, unit, signed = true) {
    if (val == null || !Number.isFinite(Number(val))) return"—";
    const n = Number(val);
    if (unit === "pct") return`${n.toFixed(1)}%`;
    if (Math.abs(n) < 1e-9) return"0";
    const sign = signed ? (n >0 ? "+": "−") : "";
    const abs = Math.abs(n);
    if (unit === "lots") {
      const lotSign = signed ? (n >0 ? "+": "-") : "";
      if (abs >= 1e5) return`${lotSign}${(abs / 1e5).toFixed(1)}L`;
      if (abs >= 1e3) return`${lotSign}${(abs / 1e3).toFixed(1)}k`;
      return`${lotSign}${Math.round(abs)}`;
    }
    if (abs >= 1e7) return`${sign}${(abs / 1e7).toFixed(1)}Cr`;
    if (abs >= 1e5) return`${sign}${(abs / 1e5).toFixed(1)}L`;
    if (abs >= 1e3) return`${sign}${(abs / 1e3).toFixed(1)}k`;
    return`${sign}${Math.round(abs)}`;
  }

  function _shmCellColor(val, minV, maxV, metric, isLight) {
    if (val == null || !Number.isFinite(Number(val))) {
      return isLight ? "rgba(148,163,184,0.08)": "rgba(30,41,59,0.35)";
    }
    const n = Number(val);
    // Net GEX: positive = call-heavy (call/crimson), negative = put-heavy (put/pine).
    const posRgb = isLight ? [185, 28, 28] : [224, 90, 79];
    const negRgb = isLight ? [15, 118, 110] : [42, 157, 143];
    const grossRgb = isLight ? [124, 58, 237] : [168, 85, 247];
    const ivRgb = isLight ? [217, 119, 6] : [245, 158, 11];
    const diverging = metric === "net_gex" || metric === "net_dex" || metric === "net_oi" || metric === "net_doi";
    if (diverging) {
      const absMax = Math.max(1e-6, Math.abs(minV || 0), Math.abs(maxV || 0));
      const norm = Math.max(-1, Math.min(1, n / absMax));
      const alpha = 0.08 + 0.78 * Math.pow(Math.abs(norm), 0.76);
      const rgb = norm >= 0 ? posRgb : negRgb;
      return`rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${alpha.toFixed(2)})`;
    }
    const span = (maxV || 0) - (minV || 0);
    const norm = span >1e-6 ? Math.max(0, Math.min(1, (n - (minV || 0)) / span)) : (n >0 ? 0.65 : 0);
    const alpha = 0.12 + 0.78 * Math.pow(norm, 0.85);
    const rgb = metric === "iv"? ivRgb : grossRgb;
    return`rgba(${rgb[0]}, ${rgb[1]}, ${rgb[2]}, ${alpha.toFixed(2)})`;
  }

  function _bindStrikeHeatmapControls() {
    const modeTabs = document.getElementById( "shm-mode-tabs");
    if (modeTabs && !modeTabs.dataset.bound) {
      modeTabs.dataset.bound ="1";
      modeTabs.addEventListener( "click", (ev) => {
        const btn = ev.target.closest( "[data-shm-mode]");
        if (!btn) return;
        const nextMode = btn.getAttribute( "data-shm-mode") || "expiry";
        if (nextMode === state.shmMode) return;
        state.shmMode = nextMode;
        state.shmHover = null;
        _shmResetReadout();
        modeTabs.querySelectorAll( "[data-shm-mode]").forEach((b) => {
          const on = b.getAttribute( "data-shm-mode") === nextMode;
          b.classList.toggle( "active", on);
          b.setAttribute( "aria-selected", on ? "true": "false");
        });
        const badge = document.getElementById( "shm-mode-badge");
        if (badge) badge.textContent = nextMode === "time"? "Strike × Time": "Strike × Expiry";
        refreshStrikeHeatmap(state.symbol);
      });
    }
    const metSel = document.getElementById( "shm-metric-select");
    if (metSel && !metSel.dataset.bound) {
      metSel.dataset.bound ="1";
      metSel.addEventListener( "change", () => {
        state.shmMetric = metSel.value || "net_gex";
        state.shmHover = null;
        _shmResetReadout();
        refreshStrikeHeatmap(state.symbol);
      });
    }
    const canvas = document.getElementById( "strike-heatmap-canvas");
    if (canvas && !canvas.dataset.bound) {
      canvas.dataset.bound ="1";
      canvas.addEventListener( "mousemove", (ev) => {
        const meta = state.shmRenderMeta;
        const p = state.shmPayload;
        if (!meta || !p || !Array.isArray(p.strikes) || !p.strikes.length || !Array.isArray(p.x_labels) || !p.x_labels.length) return;
        const rect = canvas.getBoundingClientRect();
        const x = ev.clientX - rect.left;
        const y = ev.clientY - rect.top;
        if (x < meta.padL || x >meta.padL + meta.plotW || y < meta.padT || y >meta.padT + meta.plotH) {
          if (state.shmHover) { state.shmHover = null; drawStrikeHeatmap(); }
          return;
        }
        const c = Math.max(0, Math.min(p.x_labels.length - 1, Math.floor((x - meta.padL) / meta.colW)));
        const r = Math.max(0, Math.min(p.strikes.length - 1, Math.floor((y - meta.padT) / meta.rowH)));
        state.shmHover = { r, c };
        const cell = (p.cells && p.cells[r] && p.cells[r][c]) || {};
        const stk = p.strikes[r];
        const xLbl = p.x_labels[c];
        const ro = document.getElementById( "shm-hover-readout");
        if (ro) {
          const gexTxt = cell.net_gex == null ? "—": _shmFmtCompact(cell.net_gex, "inr", true);
          const cOi = cell.call_oi == null ? "—": Number(cell.call_oi).toLocaleString( "en-IN");
          const pOi = cell.put_oi == null ? "—": Number(cell.put_oi).toLocaleString( "en-IN");
          const ivTxt = cell.iv == null ? "—": `${Number(cell.iv).toFixed(1)}%`;
          const doiTxt = (cell.call_doi == null && cell.put_doi == null)
            ? ""
            : ` · ΔOI ${cell.call_doi == null ? "—": Number(cell.call_doi).toLocaleString( "en-IN")}/${cell.put_doi == null ? "—": Number(cell.put_doi).toLocaleString( "en-IN")}`;
          ro.textContent =`K ${Number(stk).toLocaleString( "en-IN")} · ${xLbl} · Bal ${gexTxt} · OI C ${cOi} / P ${pOi}${doiTxt} · IV ${ivTxt}`;
        }
        drawStrikeHeatmap();
      });
      canvas.addEventListener( "mouseleave", () => {
        state.shmHover = null;
        _shmResetReadout();
        drawStrikeHeatmap();
      });
    }
    if (!window._shmResizeBound) {
      window._shmResizeBound = true;
      window.addEventListener( "resize", () => {
        if (state.shmPayload) drawStrikeHeatmap();
      });
    }
  }

  function drawStrikeHeatmap() {
    const canvas = document.getElementById( "strike-heatmap-canvas");
    if (!canvas) return;
    const parentW = canvas.parentElement ? canvas.parentElement.clientWidth : 0;
    if (!parentW) return;

    const p = state.shmPayload || {};
    const pal = _obTheme();
    const isLight = resolveThemeAlias(document.documentElement.getAttribute( "data-theme")) === "light" ||
      (document.body && document.body.classList.contains( "theme-light"));

    const spotPill = document.getElementById( "shm-spot-pill");
    if (spotPill) {
      const sp = Number(p.spot || 0);
      const bookSp = Number(p.book_spot || p.chain_spot || sp || 0);
      const fl = p.walls && p.walls.flip != null ? Number(p.walls.flip) : null;
      const bookSuffix = (sp >0 && bookSp >0 && Math.abs(sp - bookSp) >= 5)
        ? `(Book ₹${Math.round(bookSp).toLocaleString( "en-IN")})`
        : "";
      spotPill.textContent = sp >0
        ? `Spot ₹${sp.toLocaleString( "en-IN")}${bookSuffix}${fl ? ` · Flip ₹${Math.round(fl).toLocaleString( "en-IN")}`: ""}`
        : "Spot —";
    }
    const statusPill = document.getElementById( "shm-status-pill");
    if (statusPill) {
      const stale = Boolean(p.oi_stale || p.is_degraded || p.fetch_error);
      const asOf = p.oi_as_of_ist ? String(p.oi_as_of_ist) : "";
      statusPill.hidden = !(stale || asOf);
      if (stale) {
        statusPill.textContent = p.fetch_error
          ? "Stale cache"
          : `${p.is_degraded ? "Degraded book": "Stale OI"}${asOf ? ` · ${asOf}`: ""}`;
        statusPill.className ="structural-map-meta-pill is-outside";
      } else if (asOf) {
        statusPill.textContent =`OI ${asOf}`;
        statusPill.className ="structural-map-meta-pill";
      }
    }
    const noteEl = document.getElementById( "shm-note");
    if (noteEl) {
      const baseNote = p.note || p.error || (
        p.mode === "time"
          ? "Intraday per-strike snapshots under short_call_short_put. Line = book spot."
          : "Per-(strike, expiry) exposure under short_call_short_put. Dashed line = book spot."
      );
      noteEl.textContent = (p.oi_as_of_ist && !baseNote.includes(p.oi_as_of_ist))
        ? `${baseNote} · As of ${p.oi_as_of_ist}`
        : baseNote;
    }

    const met = p.metric || state.shmMetric || "net_gex";
    const meta = p.metric_meta || {};
    const isSeq = meta.scale ? (meta.scale === "sequential") : (met === "gross_gex" || met === "iv");
    const legLo = document.getElementById( "shm-leg-lo");
    const legHi = document.getElementById( "shm-leg-hi");
    const legGrad = document.getElementById( "shm-leg-grad");
    if (legLo) legLo.textContent = meta.lo_label || (met === "iv"? "Low IV": (met === "gross_gex"? "Low |GEX|": "Low"));
    if (legHi) legHi.textContent = meta.hi_label || (met === "iv"? "High IV": (met === "gross_gex"? "Peak |GEX|": "High"));
    if (legGrad) {
      const cRgb = (isLight ? [22, 163, 74] : [34, 197, 94]).join( ", ");
      const pRgb = (isLight ? [220, 38, 38] : [239, 68, 68]).join( ", ");
      const gRgb = (isLight ? [124, 58, 237] : [168, 85, 247]).join( ", ");
      const iRgb = (isLight ? [217, 119, 6] : [245, 158, 11]).join( ", ");
      if (isSeq) {
        const sRgb = met === "iv"? iRgb : gRgb;
        legGrad.style.background =`linear-gradient(90deg, rgba(${sRgb},0.12), rgba(${sRgb},0.90))`;
      } else {
        legGrad.style.background =`linear-gradient(90deg, rgba(${pRgb},0.86), transparent, rgba(${cRgb},0.86))`;
      }
    }

    const strikes = Array.isArray(p.strikes) ? p.strikes : [];
    const xLabels = Array.isArray(p.x_labels) ? p.x_labels : [];
    const cells = Array.isArray(p.cells) ? p.cells : [];
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cssW = Math.max(320, parentW);
    const cssH = strikes.length ? Math.max(260, Math.min(390, strikes.length * 20 + 44)) : 240;
    canvas.width = Math.floor(cssW * dpr);
    canvas.height = Math.floor(cssH * dpr);
    canvas.style.width ="100%";
    canvas.style.height =`${cssH}px`;

    const ctx = canvas.getContext( "2d");
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.fillStyle = pal.bg;
    ctx.fillRect(0, 0, cssW, cssH);

    if (!strikes.length || !xLabels.length) {
      state.shmRenderMeta = null;
      ctx.fillStyle = pal.mute;
      ctx.font ="600 12px sans-serif";
      ctx.textAlign ="center";
      ctx.textBaseline ="middle";
      ctx.fillText(p.note || p.error || "No strike heatmap data available yet.", cssW / 2, cssH / 2);
      return;
    }

    const padL = 72;
    const padR = 110;
    const padT = 12;
    const padB = 26;
    const plotW = Math.max(120, cssW - padL - padR);
    const plotH = Math.max(100, cssH - padT - padB);
    const rowH = plotH / strikes.length;
    const colW = plotW / xLabels.length;
    const minV = Number(p.min_val || 0);
    const maxV = Number(p.max_val || 0);
    const unit = meta.unit || (met === "iv"? "pct": (met === "net_oi" || met === "net_doi"? "lots": "inr"));
    const signedFmt = !isSeq;

    for (let r = 0; r < strikes.length; r++) {
      const y = padT + r * rowH;
      const row = cells[r] || [];
      for (let c = 0; c < xLabels.length; c++) {
        const x = padL + c * colW;
        const cell = row[c] || {};
        ctx.fillStyle = _shmCellColor(cell.v, minV, maxV, met, isLight);
        ctx.fillRect(x + 0.5, y + 0.5, Math.max(1, colW - 1), Math.max(1, rowH - 1));
        if (cell.v != null && colW >= 54 && rowH >= 17) {
          ctx.fillStyle = pal.fg;
          ctx.font ="600 11px ui-monospace, SFMono-Regular, Menlo, monospace";
          ctx.textAlign ="center";
          ctx.textBaseline ="middle";
          ctx.fillText(_shmFmtCompact(cell.v, unit, signedFmt), x + colW / 2, y + rowH / 2);
        }
      }
    }

    const step = Number(p.strike_step || 50);
    // Use book_spot/chain_spot for grid ATM row & dashed line so overlay never drifts from greeks.
    const spot = Number(p.book_spot || p.chain_spot || p.spot || 0);
    const walls = p.walls || {};
    const closestRow = (lvl) => {
      if (lvl == null || !Number.isFinite(Number(lvl))) return -1;
      let bestIdx = -1;
      let bestDist = Infinity;
      strikes.forEach((s, idx) => {
        const d = Math.abs(Number(s) - Number(lvl));
        if (d < bestDist) { bestDist = d; bestIdx = idx; }
      });
      return bestDist <= step * 0.75 ? bestIdx : -1;
    };
    const cwRow = closestRow(walls.call_wall);
    const pwRow = closestRow(walls.put_wall);
    const magRow = closestRow(walls.magnet);
    const flipRow = closestRow(walls.flip);
    const atmRow = closestRow(spot);

    ctx.font ="600 11px ui-monospace, SFMono-Regular, Menlo, monospace";
    ctx.textBaseline ="middle";
    for (let r = 0; r < strikes.length; r++) {
      const stk = Number(strikes[r]);
      const cy = padT + (r + 0.5) * rowH;
      ctx.fillStyle = r === atmRow ? pal.primary : pal.mute;
      ctx.textAlign ="right";
      ctx.fillText(stk.toLocaleString( "en-IN"), padL - 8, cy);

      const tags = [];
      if (r === cwRow) tags.push({ lbl: "CALL", color: pal.stop });
      if (r === pwRow) tags.push({ lbl: "PUT", color: pal.go });
      if (r === magRow) tags.push({ lbl: "MAG", color: cssToken( "--purple", "#c4b5fd") });
      if (r === flipRow) tags.push({ lbl: "FLIP", color: pal.primary });
      if (tags.length) {
        let tx = padL + plotW + 8;
        ctx.textAlign ="left";
        ctx.font ="700 11px sans-serif";
        tags.forEach((t, ti) => {
          const text = ti < tags.length - 1 ? `${t.lbl}·`: t.lbl;
          ctx.fillStyle = t.color;
          ctx.fillText(text, tx, cy);
          tx += ctx.measureText(text).width + 2;
        });
        ctx.font ="600 11px ui-monospace, SFMono-Regular, Menlo, monospace";
      }
    }

    ctx.fillStyle = pal.mute;
    ctx.font ="600 11px sans-serif";
    ctx.textAlign ="center";
    ctx.textBaseline ="top";
    const lblStep = p.mode === "expiry"? 1 : Math.max(1, Math.ceil(xLabels.length / (plotW < 420 ? 4 : 8)));
    for (let c = 0; c < xLabels.length; c += lblStep) {
      ctx.fillText(String(xLabels[c]), padL + (c + 0.5) * colW, padT + plotH + 6);
    }

    // Spot line / path overlay
    const topStrike = Number(strikes[0]) + step / 2;
    const botStrike = Number(strikes[strikes.length - 1]) - step / 2;
    if (topStrike >botStrike) {
      const yForSpot = (sp) =>padT + ((topStrike - sp) / (topStrike - botStrike)) * plotH;
      ctx.save();
      ctx.strokeStyle = pal.primary;
      ctx.lineWidth = 2;
      if (p.mode === "time" && Array.isArray(p.spot_series) && p.spot_series.length >1) {
        ctx.beginPath();
        let started = false;
        p.spot_series.forEach((sp, c) => {
          if (sp == null || Number(sp) <= 0) { started = false; return; }
          const x = padL + (c + 0.5) * colW;
          const y = Math.max(padT, Math.min(padT + plotH, yForSpot(Number(sp))));
          if (!started) { ctx.moveTo(x, y); started = true; }
          else ctx.lineTo(x, y);
        });
        ctx.stroke();
      } else if (spot >0) {
        const sy = Math.max(padT, Math.min(padT + plotH, Math.round(yForSpot(spot)) + 0.5));
        ctx.setLineDash([5, 4]);
        ctx.beginPath();
        ctx.moveTo(padL, sy);
        ctx.lineTo(padL + plotW, sy);
        ctx.stroke();
      }
      ctx.restore();
    }

    if (state.shmHover && state.shmHover.r >= 0 && state.shmHover.r < strikes.length && state.shmHover.c >= 0 && state.shmHover.c < xLabels.length) {
      const hx = padL + state.shmHover.c * colW;
      const hy = padT + state.shmHover.r * rowH;
      ctx.strokeStyle = pal.fg;
      ctx.lineWidth = 1.5;
      ctx.strokeRect(hx + 0.5, hy + 0.5, Math.max(1, colW - 1), Math.max(1, rowH - 1));
    }

    state.shmRenderMeta = { padL, padT, plotW, plotH, rowH, colW };
  }

  async function refreshStrikeHeatmap(symbol) {
    _bindStrikeHeatmapControls();
    const sym = String(symbol || state.symbol || "NIFTY").toUpperCase();
    const mode = state.shmMode || "expiry";
    const metric = state.shmMetric || "net_gex";
    const win = state.window || "current_week";
    const reqSeq = ++_shmReqSeq;
    const prevKey = state.shmPayload && state.shmPayload.symbol ? `${state.shmPayload.symbol}:${state.shmPayload.mode}:${state.shmPayload.metric}`: "";
    const curKey =`${sym}:${mode}:${metric}`;
    if (prevKey !== curKey) {
      state.shmHover = null;
      _shmResetReadout();
    }
    if (_shmAbortCtrl) {
      try { _shmAbortCtrl.abort(); } catch (e) { }
    }
    _shmAbortCtrl = typeof AbortController !== "undefined"? new AbortController() : null;
    try {
      const res = await fetch(
`/api/strike-heatmap?symbol=${encodeURIComponent(sym)}&mode=${encodeURIComponent(mode)}&metric=${encodeURIComponent(metric)}&window=${encodeURIComponent(win)}`,
        _shmAbortCtrl ? { signal: _shmAbortCtrl.signal } : undefined
      );
      const data = await res.json().catch(() =>({}));
      if (
        reqSeq !== _shmReqSeq
        || (state.symbol || "").toUpperCase() !== sym
        || (state.shmMode || "expiry") !== mode
        || (state.shmMetric || "net_gex") !== metric
        || (state.window || "current_week") !== win
      ) {
        return;
      }
      if (!res.ok) {
        const msg = data.note || data.error || `Strike heatmap unavailable (HTTP ${res.status})`;
        if (state.shmPayload && !state.shmPayload.empty && String(state.shmPayload.symbol || "").toUpperCase() === sym) {
          state.shmPayload = { ...state.shmPayload, fetch_error: true, note: msg };
        } else {
          state.shmPayload = { symbol: sym, mode, metric, empty: true, strikes: [], x_labels: [], cells: [], note: msg };
        }
        drawStrikeHeatmap();
        return;
      }
      state.shmPayload = data;
      drawStrikeHeatmap();
    } catch (err) {
      if (err && err.name === "AbortError") return;
      if (reqSeq !== _shmReqSeq) return;
      if (state.shmPayload && !state.shmPayload.empty && String(state.shmPayload.symbol || "").toUpperCase() === sym) {
        state.shmPayload = { ...state.shmPayload, fetch_error: true };
      } else {
        state.shmPayload = { symbol: sym, mode, metric, empty: true, strikes: [], x_labels: [], cells: [], note: "Strike heatmap could not be loaded."};
      }
      drawStrikeHeatmap();
    }
  }

  function paintGoSrChip(sr) {
    const chip = document.getElementById( "go-sr-chip");
    if (!chip) return;
    const ideas = Array.isArray(sr && sr.ideas) ? sr.ideas : [];
    const live = ideas.filter((i) =>i && (i.paper_trade_id || i.idea_id));
    if (!live.length) {
      chip.hidden = true;
      chip.textContent ="";
      return;
    }
    const top = live[0];
    const strike = Math.round(Number(top.opt_strike) || Number(top.sr_strike) || 0);
    const tier = String(top.tier || "PROMOTE");
    const side = String(top.sr_side || top.opt_type || "").toUpperCase();
    const paper = top.paper_trade_id ? " · paper": "";
    chip.hidden = false;
    chip.textContent =`SR ${strike}${side ? " " + side : ""} ${tier}${paper}`;
    chip.title ="StrikeSR idea (fade of a stored cash level, paper only). Click to jump to the ladder.";
    if (!chip.dataset.jumpWired) {
      // One click from the GO strip to the Strike S/R card, no tab hunting.
      chip.dataset.jumpWired ="1";
      chip.style.cursor ="pointer";
      chip.setAttribute( "role", "button");
      chip.tabIndex = 0;
      const jump = () => {
        const card = document.getElementById( "strike-sr-card");
        if (card) card.scrollIntoView({ behavior: "smooth", block: "start"});
      };
      chip.addEventListener( "click", jump);
      chip.addEventListener( "keydown", (ev) => {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          jump();
        }
      });
    }
  }

  function paintStrikeSrLadder(ladder, spot) {
    const el = document.getElementById( "strike-sr-ladder");
    if (!el) return;
    const items = Array.isArray(ladder && ladder.items) ? ladder.items : [];
    if (!items.length) {
      el.innerHTML =`<div class="structural-map-empty">No stored levels or POCs yet.</div>`;
      return;
    }
    const esc = (s) =>String(s == null ? "": s).replace(/[&<>"]/g, (c) =>(
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
    const fmt = (n) =>Math.round(Number(n) || 0).toLocaleString( "en-IN");
    const nxtUp = ladder.next_above && Number(ladder.next_above.price);
    const nxtDn = ladder.next_below && Number(ladder.next_below.price);
    const chaseT = ladder.chase && ladder.chase.target && Number(ladder.chase.target.price);
    const isPoc = (it) =>it.type === "TPO_POC" || it.type === "VPOC";
    const rowHtml = (it) => {
      const st = String(it.status || "active");
      const price = Number(it.price);
      const isFvg = it.type === "FVG";
      const isOb = it.type === "OB";
      const isZone = isFvg || isOb;
      const glyph = isOb ? "▣": isFvg ? "▭": isPoc(it) ? "◆": "▬";
      const pending = st === "active" && !!it.pending_run_ts;
      const badge = st === "swept"? "SWEPT": st === "run"? "RUN": st === "developing"? "DEV"
        : st === "filled"? "FILLED": pending ? "RUN? ": "";
      const isNext = !isZone && st === "active" && (price === nxtUp || price === nxtDn);
      const isChase = !isZone && st === "active" && chaseT === price;
      const priceTxt = isZone
        ? `${fmt(it.zone_low)}–${fmt(it.zone_high)}`
        : fmt(price);
      const steps = it.distance_steps != null
        ? `${it.distance_steps >0 ? "+": ""}${Number(it.distance_steps).toFixed(1)} st`: "";
      const cls = [
"sr-ladder-row",
`st-${esc(st)}`,
        isOb ? "is-ob": isFvg ? "is-fvg": isPoc(it) ? "is-poc": "is-sr",
        isNext ? "is-next": "",
        isChase ? "is-chase": "",
      ].filter(Boolean).join(" ");
      let tipText ="";
      if (isFvg) tipText ="15m fair value gap. Map zone: FILLED when a 15m bar trades into it. Not a target.";
      if (isOb) tipText ="15m order block (impulse bar of an FVG). Map zone: FILLED when a 15m bar trades into it. Not a target.";
      if (isPoc(it) && it.basis != null) tipText =`cash-basis; futures basis ${Number(it.basis).toFixed(1)}`;
      if (!isPoc(it) && !isZone && Array.isArray(it.reject_times) && it.reject_times.length) {
        const pb = Number(it.max_pullback_steps || 0);
        const tfSet = Array.isArray(it.reject_tfs)
          ? [...new Set(it.reject_tfs.map(String))] : [];
        const tfs = tfSet.length === 1 && tfSet[0] === "45m"? " · 45m": "";
        tipText =`rejects ${it.reject_times.join(" · ")}${tfs}${pb >= 2 ? ` · pullback ${pb.toFixed(1)} steps`: ""}`;
      }
      const tip = tipText ? `title="${esc(tipText)}"`: "";
      return`<div class="${cls}"${tip}>
        <span class="sr-ladder-glyph">${glyph}</span>
        <span class="sr-ladder-price">${priceTxt}</span>
        <span class="sr-ladder-label">${esc(it.label)}${!isPoc(it) && it.session_date ? ` · ${esc(String(it.session_date).slice(5))}`: ""}</span>
        ${badge ? `<span class="sr-ladder-badge b-${pending ? "pending": esc(st)}"${pending ? `title="Possible RUN since ${esc(String(it.pending_run_ts).slice(11, 16))} — wick through, close inside one strike. Confirmed by a 15m close one strike beyond; a close back = SWEPT."`: ""}>${badge}</span>`: ""}
        ${it.unverified ? `<span class="sr-ladder-badge b-unchecked"title="${esc( `No stored cash 15m bars for ${(it.unchecked_days || []).join( ", ")}. This level may have been swept, run or filled while unwatched; still shown ACTIVE.`)}">UNCHECKED</span>`: ""}
        ${isChase ? `<span class="sr-ladder-badge b-chase">CHASE ${esc(ladder.chase.direction)}</span>`: (isNext ? `<span class="sr-ladder-badge b-next">NEXT</span>`: "")}
        <span class="sr-ladder-dist">${steps}</span>
      </div>`;
    };
    const spotRow = Number(spot) >0
      ? { __spot: true, price: Number(spot) } : null;
    const rows = [];
    let placed = !spotRow;
    items.forEach((it) => {
      if (!placed && Number(it.price) < spotRow.price) {
        rows.push( `<div class="sr-ladder-spot"><span>▶ spot ${fmt(spotRow.price)}</span></div>`);
        placed = true;
      }
      rows.push(rowHtml(it));
    });
    if (!placed) rows.push( `<div class="sr-ladder-spot"><span>▶ spot ${fmt(spotRow.price)}</span></div>`);
    const chase = ladder.chase;
    const line = chase
      ? `<div class="sr-ladder-chase">After ${esc(chase.because)}: next unmitigated level ${esc(String(chase.direction).toLowerCase())} → ${
        chase.target ? `${fmt(chase.target.price)} (${esc(chase.target.label)}, ${Math.abs(Number(chase.target.distance_steps)).toFixed(1)} strikes)`: "none stored"}</div>`
      : `<div class="sr-ladder-chase">Next unmitigated: ${
        ladder.next_above ? `above ${fmt(ladder.next_above.price)} (${esc(ladder.next_above.label)})`: "above —"} · ${
        ladder.next_below ? `below ${fmt(ladder.next_below.price)} (${esc(ladder.next_below.label)})`: "below —"}</div>`;
    el.innerHTML =`<div class="strike-sr-label">Chase ladder · ACTIVE until swept/run</div>${rows.join( "")}${line}
      <div class="sr-ladder-note">${esc(ladder.rule || "")}</div>`;
  }

  // ── Strike S/R recommendation card ──────────────────────────────────────
  // Pure helpers (no DOM / state) so tests can run them under JavaScriptCore.

  function strikeSrHm(ts) {
    const m = String(ts || "").match(/T(\d{2}:\d{2})/);
    return m ? m[1] : "";
  }

  // The idea's own lifecycle: it is minted ( "triggered") when spot reaches a stored level,
  // then closes at its spot target or spot invalidation. Closed ideas stay on the card.
  function strikeSrIdeaStatus(idea) {
    const st = String((idea && idea.status) || "ACTIVE").toUpperCase();
    if (st === "TARGET_HIT") return { key: "target", label: "TARGET HIT", closed: true };
    if (st === "INVALIDATED") return { key: "inval", label: "INVALIDATED", closed: true };
    if (st === "SESSION_END") return { key: "end", label: "SESSION END", closed: true };
    if (st === "ACTIVE") {
      return idea && idea.paper_trade_id
        ? { key: "active", label: "ACTIVE · PAPER OPEN", closed: false }
        : { key: "watch", label: "ACTIVE · NO PAPER", closed: false };
    }
    return { key: "other", label: st.replace(/_/g, " "), closed: true };
  }

  function strikeSrIdeaHtml(idea) {
    const esc = (s) =>String(s == null ? "": s).replace(/[&<>"]/g, (c) =>(
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
    const fmtInr = (n) =>`₹${Math.round(Number(n) || 0).toLocaleString( "en-IN")}`;
    const fmtSigned = (n) =>`${n >= 0 ? "+": "−"}${fmtInr(Math.abs(n))}`;
    const fmtPx = (n) =>`₹${(Number(n) || 0).toFixed(1)}`;
    const fmtLvl = (n) =>Math.round(Number(n) || 0).toLocaleString( "en-IN");
    const strike = Math.round(Number(idea.opt_strike) || 0);
    const optType = String(idea.opt_type || "").toUpperCase();
    const lot = Number(idea.lot_size) || 0;
    const entry = Number(idea.option_entry) || 0;
    const tgtPx = Number(idea.option_target) || 0;
    const slPx = Number(idea.option_sl) || 0;
    const spotTgt = Number(idea.spot_target) || 0;
    const inval = Number(idea.spot_invalidation) || 0;
    const risk = Number(idea.max_loss_inr) || 0;
    const isPut = optType === "PE";
    const invalRule = isPut ? "5m close above": "5m close below";
    const fadeSide = idea.sr_side === "R"? "resistance": "support";
    const tierNow = (idea.meta && idea.meta.tier_now) || "";
    const tierTxt =`${idea.tier || ""}${tierNow && tierNow !== idea.tier ? `at entry (now ${tierNow})`: ""}`;
    const gainTxt = lot && tgtPx >entry ? `(+${fmtInr((tgtPx - entry) * lot)}/lot)`: "";
    const lossTxt = lot && slPx < entry ? `(−${fmtInr((entry - slPx) * lot)}/lot)`: "";
    const status = strikeSrIdeaStatus(idea);
    const paper = idea.paper_trade_id
      ? `<span class="sr-idea-paper">Paper ${esc(idea.paper_trade_id)}</span>`
      : (status.closed
        ? `<span class="sr-idea-paper">no paper trade</span>`
        : `<button type="button"class="btn-ghost strike-sr-confirm-paper"data-idea-id="${esc(idea.idea_id)}">Paper</button>`);

    // Timeline: when it triggered, then either the live mark or how it closed.
    const trigHm = strikeSrHm(idea.created_ts);
    const trigSpot = Number(idea.spot_entry) || 0;
    const times = [];
    times.push( `<span>Triggered ${esc(trigHm || "—")}${trigSpot ? ` · spot ${fmtLvl(trigSpot)}`: ""}</span>`);
    if (status.closed) {
      const exitPx = Number(idea.exit_price);
      const hasExit = Number.isFinite(exitPx) && exitPx >0 && entry >0;
      const pts = hasExit ? exitPx - entry : null;
      const cls = pts == null ? "": (pts >= 0 ? "is-win": "is-loss");
      const closedHm = strikeSrHm(idea.outcome_ts);
      times.push( `<span>Closed ${esc(closedHm || "—")}</span>`);
      const basis = String((idea.meta && idea.meta.exit_basis) || "");
      if (hasExit && basis.indexOf( "assumed") === 0) {
        // The exit is a level the engine booked, not a premium it saw: no P&L figure.
        const what = basis === "assumed_option_sl"? "stop": "target";
        times.push( `<span title="No live premium at the close; the ${what} premium was booked. Real fill unknown.">Booked at ${what} ${fmtPx(exitPx)} · assumed, fill not observed</span>`);
      } else if (hasExit && (basis === "last_mark" || String(idea.status || "").toUpperCase() === "SESSION_END")) {
        // A prior mark kept on the idea, not a fill seen at the close. Still show P&L vs entry,
        // but never label it as Exit.
        const inr = lot ? ` · ${fmtSigned(pts * lot)}/lot`: "";
        times.push( `<span class="${cls}"title="Last premium mark kept on the idea; not an observed fill at the close.">Last mark ${fmtPx(exitPx)} (${pts >= 0 ? "+": "−"}${Math.abs(pts).toFixed(1)}pts${inr})</span>`);
      } else if (hasExit) {
        const inr = lot ? ` · ${fmtSigned(pts * lot)}/lot`: "";
        times.push( `<span class="${cls}">Exit ${fmtPx(exitPx)} (${pts >= 0 ? "+": "−"}${Math.abs(pts).toFixed(1)}pts${inr})</span>`);
      } else {
        times.push( `<span>Exit price not recorded</span>`);
      }
    } else {
      const ltp = Number(idea.current_ltp);
      if (Number.isFinite(ltp) && ltp >0 && entry >0) {
        const pts = ltp - entry;
        const markHm = strikeSrHm(idea.updated_ts);
        times.push( `<span class="${pts >= 0 ? "is-win": "is-loss"}">Mark ${fmtPx(ltp)} (${pts >= 0 ? "+": "−"}${Math.abs(pts).toFixed(1)}pts)${markHm ? ` · ${esc(markHm)}`: ""}</span>`);
      } else {
        times.push( `<span>No premium mark yet</span>`);
      }
    }

    return`<div class="strike-sr-rec ${status.closed ? "is-closed": "is-open"} st-${status.key}"data-idea-id="${esc(idea.idea_id)}">
      <div class="sr-rec-head">
        <span class="sr-rec-title">Buy ${strike} ${esc(optType)}</span>
        <span class="sr-rec-status st-${status.key}">${esc(status.label)}</span>
        <span class="sr-rec-sub">fade ${esc(fadeSide)} ${fmtLvl(idea.sr_strike)} · ${esc(tierTxt)}${lot ? ` · lot ${lot}`: ""}</span>
        ${paper}
      </div>
      <div class="sr-rec-times">${times.join( "")}</div>
      <dl class="sr-rec-grid">
        <div><dt title="Premium at the first mint; frozen for the study">Entry</dt><dd>${fmtPx(entry)}</dd></div>
        <div><dt>Target</dt><dd>${fmtPx(tgtPx)}${gainTxt}<span class="sr-rec-aux">spot ${fmtLvl(spotTgt)} (2 strikes)</span></dd></div>
        <div><dt>Stop loss</dt><dd>${fmtPx(slPx)}${lossTxt}</dd></div>
        <div><dt>Invalidate</dt><dd>${invalRule} ${fmtLvl(inval)} (spot, 1 strike against)</dd></div>
      </dl>
      <div class="sr-rec-risk">Premium at risk: ${fmtInr(risk)}${lot ? `for ${lot} qty`: ""}</div>
    </div>`;
  }

  function paintStrikeSr(payload) {
    const spotEl = document.getElementById( "strike-sr-spot");
    const resEl = document.getElementById( "strike-sr-resistances");
    const supEl = document.getElementById( "strike-sr-supports");
    const ideasEl = document.getElementById( "strike-sr-ideas");
    const effEl = document.getElementById( "strike-sr-efficiency");
    const brEl = document.getElementById( "strike-sr-broken");
    const autoEl = document.getElementById( "strike-sr-auto-paper");
    if (!resEl || !supEl) return;
    const sr = payload || {};
    state.lastStrikeSr = sr;
    paintGoSrChip(sr);
    paintStrikeSrLadder(sr.ladder, Number(sr.spot));
    const spot = Number(sr.spot);
    if (spotEl) {
      spotEl.textContent = spot >0 ? `Spot ${Math.round(spot).toLocaleString( "en-IN")}`: "Spot —";
    }
    if (autoEl && typeof sr.auto_paper === "boolean" && !autoEl.dataset.bound) {
      autoEl.checked = !!sr.auto_paper;
    } else if (autoEl && typeof sr.auto_paper === "boolean" && document.activeElement !== autoEl) {
      autoEl.checked = !!sr.auto_paper;
    }
    const tierClass = (t) => {
      const u = String(t || "PROMOTE").toUpperCase();
      if (u === "GOLD+") return"tier-goldplus";
      if (u === "GOLD") return"tier-gold";
      return"tier-promote";
    };
    const fmtRejectTime = (t) => {
      const s = String(t || "");
      if (s.includes("T")) {
        const m = s.match(/T(\d{2}:\d{2})/);
        return m ? m[1] : s.slice(11, 16);
      }
      return s.length >= 5 ? s.slice(0, 5) : s;
    };
    const rowHtml = (lv) => {
      const times = (lv.reject_times || []).slice(0, 4).map(fmtRejectTime).join(" · ");
      const n = lv.reject_count || (lv.reject_times || []).length || 0;
      const dist = lv.distance_to_spot;
      const distTxt = (dist === 0 || dist) ? `${dist >0 ? "+": ""}${Math.round(dist)}pts`: "";
      const pb = Number(lv.max_pullback_steps || 0);
      const pbTxt = pb >= 2 ? ` · pb ${pb.toFixed(1)}`: "";
      return`<div class="strike-sr-row">
        <span class="sr-strike">${Math.round(Number(lv.strike) || 0)}</span>
        <span class="sr-tier ${tierClass(lv.tier)}">${lv.tier || "PROMOTE"}</span>
        <span class="sr-meta">${lv.side || ""}×${n} ${times}${pbTxt}${lv.carried ? ` · from ${String(lv.session_date || "").slice(5)}`: ""}</span>
        <span class="sr-dist">${distTxt}</span>
      </div>`;
    };
    const ideaHtml = strikeSrIdeaHtml;
    const resistances = Array.isArray(sr.resistances) ? sr.resistances : [];
    const supports = Array.isArray(sr.supports) ? sr.supports : [];
    const broken = Array.isArray(sr.broken) ? sr.broken : [];
    const ideas = Array.isArray(sr.ideas) ? sr.ideas : [];
    resEl.innerHTML = resistances.length
      ? `<div class="strike-sr-label">Resistances (above)</div>${resistances.map(rowHtml).join( "")}`
      : `<div class="structural-map-empty">No active resistance rejects.</div>`;
    supEl.innerHTML = supports.length
      ? `<div class="strike-sr-label">Supports (below)</div>${supports.map(rowHtml).join( "")}`
      : `<div class="structural-map-empty">No active support rejects.</div>`;
    // Closed recommendations stay on the card for the session, below the active ones.
    const ideasDone = Array.isArray(sr.ideas_done) ? sr.ideas_done : [];
    const activeIds = new Set(ideas.map((x) =>String(x.idea_id)));
    const doneOnly = ideasDone.filter((x) =>!activeIds.has(String(x.idea_id)));
    ideasEl.innerHTML = (ideas.length || doneOnly.length)
        ? `<div class="strike-sr-label">Recommendations (paper) · ${ideas.length} active · ${doneOnly.length} closed</div>${ideas.concat(doneOnly).map(ideaHtml).join( "")}`
        : `<div class="structural-map-empty">No fade recommendation yet today: spot has not been within 1.5 strikes of a stored level.</div>`;
    ideasEl.querySelectorAll( ".strike-sr-confirm-paper").forEach((btn) => {
      btn.addEventListener( "click", async () => {
        const id = btn.getAttribute( "data-idea-id");
        if (!id) return;
        btn.disabled = true;
        try {
          const r = await fetch( `/api/strike-sr/ideas/${encodeURIComponent(id)}/confirm-paper`, { method: "POST"});
          if (!r.ok) throw new Error( `HTTP ${r.status}`);
          const idea = await r.json();
          showToast( `Paper ${idea.paper_trade_id || id}`, "");
          const next = Array.isArray(sr.ideas) ? sr.ideas.slice() : [];
          const ix = next.findIndex((x) =>String(x.idea_id) === String(id));
          if (ix >= 0) next[ix] = { ...next[ix], ...idea };
          else next.unshift(idea);
          paintStrikeSr({ ...sr, ideas: next });
        } catch (err) {
          showToast( `Paper failed: ${err.message || err}`, "");
          btn.disabled = false;
        }
      });
    });
    if (effEl) {
      const e = sr.efficiency || {};
      const closed = Number(e.closed) || 0;
      if (closed || e.open) {
        const wr = e.win_rate != null ? `${Math.round(Number(e.win_rate) * 100)}%`: "—";
        effEl.textContent =`Paper today: ${e.open || 0} open · ${closed} closed · WR ${wr} · net ₹${Number(e.net_pnl || 0).toLocaleString( "en-IN")}`;
      } else {
        effEl.textContent ="Paper today: no Strike S/R trades yet.";
      }
    }
    if (brEl) {
      brEl.innerHTML = broken.length
        ? `Broken / invalidated: ${broken.map((b) =>`${Math.round(b.strike)} (${b.status})`).join(" · ")}`
        : "";
    }
    processStrikeSrAlerts(sr.alerts || []);
  }

  (function bindStrikeSrAutoPaper() {
    const autoEl = document.getElementById( "strike-sr-auto-paper");
    if (!autoEl || autoEl.dataset.bound) return;
    autoEl.dataset.bound ="1";
    autoEl.addEventListener( "change", async () => {
      try {
        const r = await fetch( "/api/strike-sr/auto-paper", {
          method: "POST",
          headers: { "Content-Type": "application/json"},
          body: JSON.stringify({ enabled: !!autoEl.checked }),
        });
        if (!r.ok) throw new Error( `HTTP ${r.status}`);
        const j = await r.json();
        autoEl.checked = !!j.auto_paper;
        showToast( `Strike S/R auto paper ${j.auto_paper ? "ON": "OFF"}`, "");
      } catch (err) {
        showToast( `Auto paper toggle failed: ${err.message || err}`, "");
      }
    });
  })();

  // A toast is for something that just happened. The server re-sends every unacknowledged
  // alert on each poll, and the seen-set used to live in memory only, so a page refresh
  // replayed them all (including days-old ones). Now: seen ids persist in localStorage, and
  // anything older than the freshness window is marked seen without a toast.
  const STRIKE_SR_ALERT_FRESH_MS = 10 * 60 * 1000;
  const STRIKE_SR_SEEN_KEY ="cubera_strike_sr_alerts_seen";
  const STRIKE_SR_SEEN_KEEP_MS = 36 * 60 * 60 * 1000;
  const STRIKE_SR_SEEN_MAX = 300;

  function strikeSrAlertAgeMs(createdTs, nowMs) {
    // JS Date only guarantees 3 fractional digits; the store writes 6.
    const t = Date.parse(String(createdTs || "").replace(/(\.\d{3})\d+/, "$1"));
    return Number.isFinite(t) ? nowMs - t : null;
  }

  // Returns { fresh, seen }: alerts to toast now, and the updated seen map (id ->epoch ms).
  function pickFreshStrikeSrAlerts(alerts, seenIn, nowMs) {
    const seen = {};
    for (const k of Object.keys(seenIn || {})) {
      if (nowMs - Number(seenIn[k]) <= STRIKE_SR_SEEN_KEEP_MS) seen[k] = Number(seenIn[k]);
    }
    const fresh = [];
    for (const a of Array.isArray(alerts) ? alerts : []) {
      const eid = String(a.event_id || a.message || "");
      if (!eid || seen[eid] != null) continue;
      seen[eid] = nowMs;
      const age = strikeSrAlertAgeMs(a.created_ts, nowMs);
      // No usable timestamp, or older than the window (or implausibly in the future): no toast.
      if (age == null || age >STRIKE_SR_ALERT_FRESH_MS || age < -60000) continue;
      fresh.push(a);
    }
    const ids = Object.keys(seen);
    if (ids.length >STRIKE_SR_SEEN_MAX) {
      ids.sort((x, y) =>seen[y] - seen[x]);
      ids.slice(STRIKE_SR_SEEN_MAX).forEach((k) => { delete seen[k]; });
    }
    return { fresh, seen };
  }

  function loadStrikeSrSeen() {
    try {
      const raw = localStorage.getItem(STRIKE_SR_SEEN_KEY);
      const obj = raw ? JSON.parse(raw) : {};
      return obj && typeof obj === "object" && !Array.isArray(obj) ? obj : {};
    } catch (err) {
      console.warn( "Strike S/R seen-alert read failed", err);
      return {};
    }
  }

  function saveStrikeSrSeen(seen) {
    try {
      localStorage.setItem(STRIKE_SR_SEEN_KEY, JSON.stringify(seen));
    } catch (err) {
      console.warn( "Strike S/R seen-alert write failed", err);
    }
  }

  function isStrikeSrRecommendationAlert(a) {
    const eid = String((a && a.event_id) || "");
    if (eid.startsWith( "idea_")) return true;
    const tier = String((a && a.tier) || "").toUpperCase();
    return tier === "PROMOTE" || tier === "GOLD" || tier === "GOLD+";
  }

  function processStrikeSrAlerts(alerts) {
    if (!Array.isArray(alerts) || !alerts.length) return;
    const now = Date.now();
    if (!state.strikeSrAlertSeen) state.strikeSrAlertSeen = loadStrikeSrSeen();
    const picked = pickFreshStrikeSrAlerts(alerts, state.strikeSrAlertSeen, now);
    state.strikeSrAlertSeen = picked.seen;
    saveStrikeSrSeen(picked.seen);
    let whistled = false;
    for (const a of picked.fresh) {
      const tier = String(a.tier || "").toUpperCase();
      const isIdea = String(a.event_id || "").startsWith( "idea_");
      const icon = isIdea ? "": (tier === "GOLD+"? "": (tier === "GOLD"? "": ""));
      showToast(a.message || `Strike S/R ${tier}`, icon);
      if (
        !whistled
        && isStrikeSrRecommendationAlert(a)
        && (now - (state.lastAlertSoundTime || 0)) >= ALERT_BELL_COOLDOWN_MS
      ) {
        // Only burn the shared cooldown when the whistle actually starts.
        // A suspended AudioContext queues pendingStrikeSrWhistle instead.
        if (playStrikeSrWhistle()) {
          state.lastAlertSoundTime = now;
        }
        whistled = true;
      }
    }
  }

  function paintStructuralMap(smap) {
    const spotEl = document.getElementById( "structural-map-spot");
    const vaPill = document.getElementById( "structural-map-va-pill");
    const basisPill = document.getElementById( "structural-map-basis-pill");
    const filtersEl = document.getElementById( "structural-map-filters");
    const summaryEl = document.getElementById( "structural-map-summary");
    const focusEl = document.getElementById( "structural-map-focus");
    const chaseEl = document.getElementById( "structural-map-chase");
    const map = smap || {};
    state.lastStructuralMap = map;

    const levels = Array.isArray(map.levels) ? map.levels : [];
    const cl = map.chase_ladder && typeof map.chase_ladder === "object"? map.chase_ladder : null;
    const spot = (cl && cl.spot != null) ? Number(cl.spot) : (map.spot != null ? Number(map.spot) : null);

    // Chart: VPOC + nearest supply/demand only (walls/flip already on tape).
    const echo = { supply: null, demand: null, vpoc: 0 };
    levels.forEach((lv) => {
      if (lv.id === "vpoc") echo.vpoc = Number(lv.price) || 0;
      if (lv.kind === "sd" && lv.side === "supply" && !echo.supply) {
        echo.supply = { mid: Number(lv.price) || 0 };
      }
      if (lv.kind === "sd" && lv.side === "demand" && !echo.demand) {
        echo.demand = { mid: Number(lv.price) || 0 };
      }
    });
    if (typeof cockpitChartState !== "undefined") {
      cockpitChartState.structuralEcho = echo;
    }

    const esc = (s) =>String(s == null ? "": s).replace(/[&<>"]/g, (c) =>(
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]
    ));
    const fmtInr = (n) =>Math.round(Number(n) || 0).toLocaleString( "en-IN");

    if (spotEl) {
      spotEl.textContent = spot != null ? `Spot ₹${spot.toLocaleString( "en-IN")}`: "Spot —";
    }
    if (vaPill) {
      if (cl && cl.inside_tpo_va === true) {
        vaPill.textContent ="Inside Prior VA";
        vaPill.className ="structural-map-meta-pill is-inside";
        vaPill.hidden = false;
      } else if (cl && cl.inside_tpo_va === false) {
        vaPill.textContent ="Outside Prior VA";
        vaPill.className ="structural-map-meta-pill is-outside";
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
        basisPill.textContent =`Basis ${b >= 0 ? "+": ""}${Math.round(b)}`;
        basisPill.title = note || "Futures minus cash basis applied to VP levels";
        basisPill.className ="structural-map-meta-pill is-inside";
        basisPill.hidden = false;
      } else if (st === "rejected" || st === "unavailable") {
        basisPill.textContent = st === "rejected"? "Basis rejected": "Basis unavailable";
        basisPill.title = note || "VP/S/D not painted as cash — basis fail-loud";
        basisPill.className ="structural-map-meta-pill is-outside";
        basisPill.hidden = false;
      } else {
        basisPill.hidden = true;
      }
    }
    if (filtersEl && !filtersEl.dataset.bound) {
      filtersEl.dataset.bound ="1";
      filtersEl.addEventListener( "click", (ev) => {
        const btn = ev.target.closest( "[data-sm-filter]");
        if (!btn) return;
        state.smFilter = btn.getAttribute( "data-sm-filter") || "focus";
        if (state.lastStructuralMap) paintStructuralMap(state.lastStructuralMap);
      });
    }
    if (!focusEl) return;

    const zonesAll = cl && Array.isArray(cl.zones) ? cl.zones : [];
    if (!zonesAll.length) {
      if (summaryEl) summaryEl.textContent ="No structural levels in this snapshot yet.";
      focusEl.innerHTML ='<div class="structural-map-empty">No structural levels in this snapshot yet.</div>';
      if (chaseEl) chaseEl.innerHTML ="";
      return;
    }

    const counts = {
      focus: zonesAll.filter((z) =>z.focus).length,
      all: zonesAll.length,
      tpovp: zonesAll.filter((z) =>z.is_tpovp).length,
      conf: zonesAll.filter((z) =>z.confluence).length,
    };
    const activeFilter = state.smFilter || "focus";
    if (filtersEl) {
      filtersEl.querySelectorAll( "[data-sm-filter]").forEach((btn) => {
        const key = btn.getAttribute( "data-sm-filter");
        const on = key === activeFilter;
        btn.classList.toggle( "active", on);
        btn.setAttribute( "aria-selected", on ? "true": "false");
        const base = key === "focus"? "Nearest": key === "all"? "All": key === "tpovp"? "TPO + VP": "Confluence";
        btn.textContent =`${base} (${counts[key] ?? 0})`;
      });
    }

    const filtered = zonesAll.filter((z) => {
      if (activeFilter === "focus") return Boolean(z.focus);
      if (activeFilter === "tpovp") return Boolean(z.is_tpovp);
      if (activeFilter === "conf") return Boolean(z.confluence);
      return true;
    });

    if (summaryEl) {
      summaryEl.textContent =`${filtered.length} of ${cl.n_zones} zones · ${cl.n_confluence} confluence${cl.tpo_shape ? ` · ${cl.tpo_shape}`: ""}`;
    }

    if (!filtered.length) {
      focusEl.innerHTML ='<div class="structural-map-empty">No zones match this filter.</div>';
    } else {
      const vaBits = [];
      if (cl.tpo_va && cl.tpo_va.val && cl.tpo_va.vah) {
        vaBits.push( `TPO VA ${fmtInr(cl.tpo_va.val)}–${fmtInr(cl.tpo_va.vah)}`);
      }
      if (cl.vp_va && cl.vp_va.val && cl.vp_va.vah) {
        vaBits.push( `VP VA ${fmtInr(cl.vp_va.val)}–${fmtInr(cl.vp_va.vah)}`);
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
        const cls = [ "structural-map-row"];
        if (z.role === "chase") cls.push( "is-chase");
        else if (z.role === "next") cls.push( "is-next");
        else if (z.confluence) cls.push( "is-overlap");
        if (z.status === "developing") cls.push( "is-developing");
        if (z.status === "swept" || z.status === "run") cls.push( "is-mitigated");

        const tagsHtml = (z.tags || [])
          .map((t) =>`<span class="sm-tag tone-${esc(t.tone || "mute")}">${esc(plainChrome(t.text) || t.text)}</span>`)
          .join( "");
        const subHtml = z.sub ? `<span class="sm-sub"title="${esc(z.sub)}">${esc(z.sub)}</span>`: "";

        const badges = [];
        if (z.badge) {
          badges.push( `<span class="sm-badge tone-${esc(z.badge_tone || "mute")}">${esc(plainChrome(z.badge) || z.badge)}</span>`);
        }
        if (z.unverified) {
          badges.push( '<span class="sm-badge tone-warn"title="Missing stored 15m bars on a carried session">UNCHECKED</span>');
        }
        const sign = Number(z.dist_pts) >= 0 ? "+": "−";
        const absPts = Math.abs(Math.round(Number(z.dist_pts) || 0)).toLocaleString( "en-IN");
        const absSt = Math.abs(Number(z.dist_steps) || 0).toFixed(1);
        const distTxt = spot != null ? `${sign}${absPts} (${sign}${absSt} st)`: "";

        rowsHtml.push( `<div class="${cls.join(" ")}">
          <span class="sm-price">${esc(z.price_text)}</span>
          <span class="sm-tags">${tagsHtml}${subHtml}</span>
          <span class="sm-badges">${badges.join( "")}</span>
          <span class="sm-dist">${esc(distTxt)}</span>
        </div>`);
      });
      if (!spotPlaced) rowsHtml.push(spotBanner);
      focusEl.innerHTML = rowsHtml.join( "");
    }

    if (chaseEl) {
      const ch = cl.chase;
      let chaseLine ="";
      if (ch) {
        const tgt = ch.target
          ? `${fmtInr(ch.target.price)} (${esc(ch.target.label)}, ${Math.abs(Number(ch.target.distance_steps || 0)).toFixed(1)} st)`
          : "none stored";
        chaseLine =`<div class="sm-chase-line"><b>MAP STATE ${esc(ch.direction)} (CHASE)</b> ·  After ${esc(ch.because)}: next unmitigated → <b>${tgt}</b> ·  <i>not a trade cue</i></div>`;
      } else {
        const up = cl.next_above ? `above ${fmtInr(cl.next_above.price)} (${esc(cl.next_above.tag || cl.next_above.label)})`: "above —";
        const dn = cl.next_below ? `below ${fmtInr(cl.next_below.price)} (${esc(cl.next_below.tag || cl.next_below.label)})`: "below —";
        chaseLine =`<div class="sm-chase-line">Next unmitigated TPO/VP: ${up} · ${dn}</div>`;
      }
      chaseEl.innerHTML =`${chaseLine}<div>${esc(cl.rule || "")}</div>`;
    }
  }

  function _paintLlmSourceBadge(el, payload) {
    if (!el) return;
    const src = String((payload && payload.text_source) || "heuristic").toLowerCase();
    const isGenai = src === "genai";
    const model = (payload && payload.llm_model) ? ` · ${payload.llm_model}`: "";
    el.textContent = isGenai ? `GenAI${model}`: "Heuristic";
    el.classList.toggle( "is-genai", isGenai);
    el.title = isGenai ? "Prose rephrased by local/cloud LLM from stamped facts": "Deterministic template prose";
  }

  function paintSessionReads(data) {
    const flow = data.positioning_flow || {};
    const chop = data.choppiness || {};
    const card = document.getElementById( "card-positioning");
    const headline = document.getElementById( "positioning-headline");
    const overnight = document.getElementById( "positioning-overnight");
    const live = document.getElementById( "positioning-live");
    const chopHead = document.getElementById( "chop-headline");
    const chopLine = document.getElementById( "chop-line");
    if (headline) headline.textContent = plainChrome(flow.headline) || "—";
    if (overnight) overnight.textContent = plainChrome(flow.overnight_line) || flow.overnight_line || "";
    if (live) live.textContent = plainChrome(flow.live_line) || flow.live_line || "";
    if (card) card.classList.toggle( "alert-on", Boolean(flow.alert));
    _paintLlmSourceBadge(document.getElementById( "positioning-llm-source"), flow);
    if (chopHead) chopHead.textContent = plainChrome(chop.headline) || "—";
    if (chopLine) chopLine.textContent = plainChrome(chop.line) || chop.line || "";
    _paintLlmSourceBadge(document.getElementById( "chop-llm-source"), chop);
  }

  function paintParticipantHoldings(book) {
    const body = document.getElementById( "participant-body");
    const dateEl = document.getElementById( "participant-date");
    if (dateEl) dateEl.textContent = book && book.date ? book.date : "";
    if (!body) return;
    const rows = (book && book.rows) || [];
    const cell = (value) =>value == null ? "—": Number(value).toLocaleString( "en-IN");
    body.innerHTML = rows.length
      ? rows.map((row) =>`<tr><td>${row.participant}</td><td>${cell(row.fut_long)}</td><td>${cell(row.fut_short)}</td><td>${cell(row.opt_call_long)}</td><td>${cell(row.opt_call_short)}</td><td>${cell(row.opt_put_long)}</td><td>${cell(row.opt_put_short)}</td></tr>`).join( "")
      : '<tr><td colspan="7">No participant file.</td></tr>';
  }

  // --- Decisive GO firing lane (Phase 0) ---------------------------------
  function syncGoToolbar() {
    document.querySelectorAll( "[data-go-mode]").forEach((btn) => {
      btn.setAttribute( "aria-pressed", btn.getAttribute( "data-go-mode") === state.goMode ? "true": "false");
    });
    document.querySelectorAll( "[data-go-delta]").forEach((btn) => {
      btn.setAttribute( "aria-pressed", String(parseFloat(btn.getAttribute( "data-go-delta"))) === String(state.goDelta) ? "true": "false");
    });
    const deltaGroup = document.getElementById( "go-delta-group");
    if (deltaGroup) deltaGroup.style.display = state.goMode === "directional"? "": "none";
  }

  function paintGoWorkingBanner(working) {
    const el = document.getElementById( "go-working-banner");
    if (!el) return;
    if (!working || !working.message) {
      el.hidden = true;
      el.textContent ="";
      el.removeAttribute( "data-advisory");
      return;
    }
    const n = working.open_count != null ? working.open_count : ((working.open || []).length || 0);
    el.hidden = false;
    el.dataset.advisory = working.advisory || "manage";
    el.innerHTML =`<b>Working open</b> ·  ${plainChrome(working.message) || working.message}`+
      (n >1 ? `<span class="go-muted">(${n} open)</span>`: "");
  }

  function renderGoLane(decision) {
    state.lastGoDecision = decision;
    const strip = document.getElementById( "go-posture-strip");
    const pill = document.getElementById( "go-state-pill");
    const thesis = document.getElementById( "go-posture-thesis");
    const levels = document.getElementById( "go-posture-levels");
    const card = document.getElementById( "go-primary-card");
    if (!strip || !card || !decision) return;

    // Preserve collapsed sections across coalesced GO refreshes (innerHTML wipe).
    const prevWhy = card.querySelector( "details.go-why");
    if (prevWhy) state.goWhyOpen = !!prevWhy.open;
    const prevMore = card.querySelector( "details.go-more");
    if (prevMore) state.goMoreOpen = !!prevMore.open;

    const st = decision.state || "HOLD";
    strip.className ="go-posture-strip go-state-"+ String(st).toLowerCase();
    if (pill) pill.textContent =`${st} ${decision.score != null ? Number(decision.score).toFixed(0) : ""}`.trim();
    if (thesis) thesis.textContent =`${plainChrome(decision.strategy_key) || "—"} · ${plainChrome(decision.thesis) || decision.thesis || ""}`;
    const ctx = decision.context || {};
    if (levels) {
      levels.textContent = [
        ctx.spot != null ? `Spot ${Number(ctx.spot).toFixed(0)}`: null,
        ctx.put_wall != null ? `PW ${Number(ctx.put_wall).toFixed(0)}`: null,
        ctx.flip != null ? `Flip ${Number(ctx.flip).toFixed(0)}`: null,
        ctx.call_wall != null ? `CW ${Number(ctx.call_wall).toFixed(0)}`: null,
        ctx.abs_gex_bucket ? `|GEX| ${ctx.abs_gex_bucket}`: null,
        ctx.oi_ts ? `OI ${ctx.oi_ts}`: null,
        ctx.lot_size ? `lot ${ctx.lot_size}`: null,
      ].filter(Boolean).join(" · ");
    }
    paintGoSrChip(state.lastStrikeSr || null);

    const legs = decision.contracts || [];
    const strikeLine = legs.length
      ? legs.map((L) =>
`${L.action || ""} ${L.opt_type || L.type || ""} ${L.strike}`
          + (L.expiry ? `(${L.expiry})`: "")
        ).join(" · ").replace(/\s+/g, " ").trim()
      : "—";
    const legsDetail = legs.length
      ? legs.map((L) =>
`${L.action} ${L.opt_type} ${L.strike}`
          + (L.expiry ? `(${L.expiry})`: "")
          + (L.ltp != null ? `@₹${Number(L.ltp).toFixed(1)}`: "")
          + (L.delta_target != null ? `δ${Number(L.delta_target).toFixed(2)}`: "")
        ).join(" · ")
      : "No contracts";

    const risk = decision.risk || {};
    const tgt = decision.targets || {};
    const inval = decision.invalidation || {};
    const fmtPrem = (v) =>(v != null && Number(v) >0) ? ( "₹"+ Number(v).toFixed(1)) : null;
    const fmtSpot = (v) =>(v != null && Number(v) >0) ? ( "spot"+ Number(v).toFixed(0)) : null;
    const goT1 = fmtPrem(tgt.t1) || fmtSpot(tgt.spot_t1) || "—";
    const goT2 = fmtPrem(tgt.t2) || fmtSpot(tgt.spot_t2) || "—";
    const goSl = fmtPrem(tgt.sl) || fmtSpot(tgt.spot_sl)
      || (inval.spot_level != null ? ( "spot"+ Number(inval.spot_level).toFixed(0)) : "—");
    const trailLabel = tgt.trail_rule || "—";
    const evidence = decision.evidence || [];
    const whyRows = evidence.map((e) => {
      const ok = e.pass ? `<span class="go-pass">PASS</span>`: `<span class="go-fail">FAIL</span>`;
      const val = typeof e.value === "object"? JSON.stringify(e.value) : String(e.value);
      return`<tr><td>${e.label || e.factor}</td><td>${val}</td><td>${e.threshold || ""}</td><td>${ok}</td><td>${e.source_ref || ""}</td></tr>`;
    }).join( "");

    const flagBits = [];
    if ((decision.hard_blocks || []).length) {
      flagBits.push( `<span class="go-flag is-hard">${(decision.hard_blocks || []).join( ", ")}</span>`);
    }
    if ((decision.soft_flags || []).length) {
      flagBits.push( `<span class="go-flag">${(decision.soft_flags || []).join( ", ")}</span>`);
    }

    const creditLabel = risk.credit_or_debit == null ? "—"
      : (Number(risk.credit_or_debit) >= 0
        ? `+${Number(risk.credit_or_debit).toFixed(1)} cr`
        : `${Number(risk.credit_or_debit).toFixed(1)} db`);
    const beLo = risk.breakeven_low != null ? Number(risk.breakeven_low).toFixed(0)
      : (tgt.breakeven_low != null ? Number(tgt.breakeven_low).toFixed(0) : null);
    const beHi = risk.breakeven_high != null ? Number(risk.breakeven_high).toFixed(0)
      : (tgt.breakeven_high != null ? Number(tgt.breakeven_high).toFixed(0) : null);
    const beLine = (beLo || beHi) ? `${beLo || "—"} / ${beHi || "—"}`: "—";
    const ivRv = risk.iv_rv != null ? `${Number(risk.iv_rv) >= 0 ? "+": ""}${Number(risk.iv_rv).toFixed(1)}`: null;
    const maxLossLabel = risk.max_loss_inr != null
      ? "₹"+ Number(risk.max_loss_inr).toLocaleString( "en-IN")
      : (risk.margin_est_inr != null ? "marg ₹"+ Number(risk.margin_est_inr).toLocaleString( "en-IN") : "—");
    const maxProfitLabel = risk.max_profit_inr != null
      ? "₹"+ Number(risk.max_profit_inr).toLocaleString( "en-IN") : "—";
    const spotInval = inval.spot_level != null ? Number(inval.spot_level).toFixed(0) : "—";

    card.innerHTML =`
      <div class="go-blotter">
        <div class="go-blotter-top">
          <span class="go-card-title">${decision.mode || "—"}</span>
          <span class="go-enter-badge">${decision.strategy_key || "GO"}</span>
          <div class="go-kv-row">
            <span class="go-kv"><i>Strike</i><b>${strikeLine}</b></span>
            <span class="go-kv"><i>Tgt</i><b>${goT1}${goT2 !== "—"? "/"+ goT2 : ""}</b></span>
            <span class="go-kv"><i>SL</i><b>${goSl}</b></span>
            <span class="go-kv"><i>Trail</i><b>${trailLabel}</b></span>
            <span class="go-kv go-digest-inline"><i>15m</i><b id="go-digest-summary"></b></span>
          </div>
          <div class="go-actions">
            ${String(st).toUpperCase() === "FIRE"? `
            <button type="button"class="btn btn-primary"id="go-stage-btn">Stage</button>
            <button type="button"class="btn btn-secondary"id="go-skip-btn">Skip</button>
`: ""}
            <span id="go-manage-row"class="go-manage-row"></span>
          </div>
        </div>
        <div class="go-blotter-links">
          <details class="go-more"${state.goMoreOpen ? "open": ""}>
            <summary>Details</summary>
            <div class="go-legs-line">${legsDetail}</div>
            <div class="go-kv-row go-kv-wrap">
              <span class="go-kv"><i>Enter</i><b>${decision.enter_rule || "—"} · ${decision.size_tier || "—"}</b></span>
              <span class="go-kv"><i>Cr/Db</i><b>${creditLabel}</b></span>
              <span class="go-kv"><i>MaxL</i><b>${maxLossLabel}</b></span>
              <span class="go-kv"><i>MaxP</i><b>${maxProfitLabel}</b></span>
              <span class="go-kv"><i>BE</i><b>${beLine}</b></span>
              <span class="go-kv"><i>Inval</i><b>${spotInval}</b></span>
              <span class="go-kv"><i>EV/touch</i><b>${tgt.ev != null ? Number(tgt.ev).toFixed(1) : "—"}/${tgt.touch_p != null ? Number(tgt.touch_p).toFixed(2) : "—"}</b></span>
              ${ivRv != null ? `<span class="go-kv"><i>IV−RV</i><b>${ivRv}</b></span>`: ""}
              ${risk.margin_est_inr != null ? `<span class="go-kv"><i>Marg</i><b>₹${Number(risk.margin_est_inr).toLocaleString( "en-IN")}</b></span>`: ""}
            </div>
            ${flagBits.length ? `<div class="go-flags">${flagBits.join( "")}</div>`: ""}
            ${inval.rule ? `<div class="go-muted go-thesis-one">${inval.rule}</div>`: ""}
            <div id="go-greeks-line"class="go-greeks-line"></div>
            <div id="go-payoff-wrap"></div>
            <div class="go-session-block">
              <div id="go-ritual-chips"class="go-ritual-chips"role="group"aria-label="Session ritual">
                <button type="button"class="go-ritual-chip"data-ritual="prebell"title="Optional · does not block FIRE">Pre-bell</button>
                <button type="button"class="go-ritual-chip"data-ritual="firstblock"title="Optional · does not block FIRE">First block</button>
                <button type="button"class="go-ritual-chip"data-ritual="eod"title="Optional · does not block FIRE">EOD</button>
                <label class="go-muted go-pref-label"title="Paper journal only — not broker execution">
                  <input type="checkbox"id="go-auto-stage-toggle">Auto-stage
                </label>
                <label class="go-muted go-pref-label">
                  <input type="checkbox"id="go-fire-webhook-toggle">Webhook
                </label>
              </div>
              <div id="go-digest"class="go-digest"aria-live="polite">
                <div id="go-digest-bites"class="go-digest-bites">${state.goDigestBitesHtml || ""}</div>
              </div>
            </div>
          </details>
          <details class="go-why"${state.goWhyOpen ? "open": ""}>
            <summary>Why</summary>
            <table><thead><tr><th>Factor</th><th>Value</th><th>Threshold</th><th>Result</th><th>Source</th></tr></thead>
            <tbody>${whyRows || "<tr><td colspan='5'>No evidence</td></tr>"}</tbody></table>
          </details>
        </div>
      </div>
`;

    const stageBtn = document.getElementById( "go-stage-btn");
    const skipBtn = document.getElementById( "go-skip-btn");
    if (stageBtn) stageBtn.onclick = () =>stageGoDecision();
    if (skipBtn) skipBtn.onclick = () =>skipGoDecision();
    const whyEl = card.querySelector( "details.go-why");
    if (whyEl) {
      whyEl.addEventListener( "toggle", () => {
        state.goWhyOpen = !!whyEl.open;
      });
    }
    const moreEl = card.querySelector( "details.go-more");
    if (moreEl) {
      moreEl.addEventListener( "toggle", () => {
        state.goMoreOpen = !!moreEl.open;
      });
    }
    const digestEl = document.getElementById( "go-digest-summary");
    if (digestEl) {
      digestEl.textContent = String(state.goDigestSummary || "15m…").replace(/^15m · /, "");
    }
    syncGoRitualChips();
    syncGoAutoStageToggle();
    syncGoWebhookToggle();
    enrichGoManagePanel(decision);
  }

  function renderGoPayoffSvg(payoff) {
    const pts = (payoff && payoff.points) || [];
    if (pts.length < 2) return"";
    const w = 360, h = 72, pad = 6;
    const xs = pts.map((p) =>p.spot);
    const ys = pts.map((p) =>p.pnl_inr);
    const xmin = Math.min(...xs), xmax = Math.max(...xs);
    const ymin = Math.min(...ys, 0), ymax = Math.max(...ys, 0);
    const xspan = Math.max(xmax - xmin, 1);
    const yspan = Math.max(ymax - ymin, 1);
    const xy = (p) => {
      const x = pad + ((p.spot - xmin) / xspan) * (w - 2 * pad);
      const y = h - pad - ((p.pnl_inr - ymin) / yspan) * (h - 2 * pad);
      return`${x.toFixed(1)},${y.toFixed(1)}`;
    };
    const poly = pts.map(xy).join(" ");
    const zeroY = h - pad - ((0 - ymin) / yspan) * (h - 2 * pad);
    let spotLine ="";
    if (payoff.spot != null) {
      const sx = pad + ((Number(payoff.spot) - xmin) / xspan) * (w - 2 * pad);
      spotLine =`<line x1="${sx}"y1="${pad}"x2="${sx}"y2="${h - pad}"stroke="var(--ink-faint)"stroke-dasharray="3 3"/>`;
    }
    return`<svg class="go-payoff-svg"viewBox="0 0 ${w} ${h}"role="img"aria-label="Expiry payoff">
      <line x1="${pad}"y1="${zeroY}"x2="${w - pad}"y2="${zeroY}"stroke="var(--line)"/>
      ${spotLine}
      <polyline fill="none"stroke="var(--go)"stroke-width="2"points="${poly}"/>
    </svg>
    <div class="go-muted"style="font-size:0.68rem">Expiry P&amp;L · min ₹${payoff.min_pnl_inr ?? "—"} · max ₹${payoff.max_pnl_inr ?? "—"}</div>`;
  }

  function renderGoSmileLine(smile) {
    if (!smile || !smile.points || !smile.points.length) return"";
    const pts = smile.points.filter((p) =>p.iv_pct != null);
    if (!pts.length) return"";
    const cells = pts.map((p) => {
      const label = p.side === "ATM"? "ATM": `${p.side} ${Math.round(p.delta * 100)}Δ`;
      return`<span class="go-smile-pt"><small>${label}</small><b>${Number(p.iv_pct).toFixed(1)}</b></span>`;
    }).join( "");
    const sk = [];
    if (smile.skew_25d_pct != null) sk.push( `25Δ skew ${smile.skew_25d_pct >= 0 ? "+": ""}${smile.skew_25d_pct}`);
    if (smile.skew_10d_pct != null) sk.push( `10Δ ${smile.skew_10d_pct >= 0 ? "+": ""}${smile.skew_10d_pct}`);
    return`<div class="go-smile-line">${cells}${sk.length ? `<span class="go-muted">${sk.join(" · ")}</span>`: ""}</div>`;
  }

  function renderGoPerLegGreeks(greeks) {
    const legs = (greeks && greeks.per_leg) || [];
    if (!legs.length) return"";
    return`<table class="go-legs go-greeks-legs"><thead><tr><th>Leg</th><th>Δ</th><th>Γ</th><th>Vega</th><th>Θ</th></tr></thead>
      <tbody>${legs.map((L) =>
`<tr><td>${L.action} ${L.opt_type} ${L.strike}</td><td>${L.delta}</td><td>${L.gamma}</td><td>${L.vega}</td><td>${L.theta}</td></tr>`
      ).join( "")}</tbody></table>`;
  }

  async function enrichGoManagePanel(decision) {
    if (!decision) return;
    const mode = decision.mode || state.goMode;
    const gEl = document.getElementById( "go-greeks-line");
    const pEl = document.getElementById( "go-payoff-wrap");
    const mEl = document.getElementById( "go-manage-row");
    try {
      const url =`/api/go/structure/payoff?symbol=${encodeURIComponent(state.symbol)}&window=${encodeURIComponent(state.window || "current_week")}&mode=${encodeURIComponent(mode)}`;
      const res = await fetch(url);
      const data = await res.json();
      if (!res.ok) return;
      const net = (data.greeks && data.greeks.net) || {};
      if (gEl) {
        if (net.delta != null) {
          gEl.innerHTML =`Net Δ ${net.delta} · Γ ${net.gamma} · Vega ${net.vega} · Θ ${net.theta}`
            + (data.greeks.note ? ` · <span class="go-muted">${data.greeks.note}</span>`: "")
            + renderGoPerLegGreeks(data.greeks)
            + (mode !== "directional"? renderGoSmileLine(data.smile) : "");
        } else if (data.greeks_unavailable || data.iv_pct == null) {
          gEl.innerHTML =`<span class="go-muted">Greeks withheld — live ATM IV unavailable (no 0.14 fill).</span>`;
        }
      }
      if (mode === "directional") {
        if (mEl) {
          mEl.innerHTML =`
            <button type="button"class="btn btn-secondary go-manage-btn"data-go-action="trail">Trail</button>
            <button type="button"class="btn btn-secondary go-manage-btn"data-go-action="flatten">Flatten</button>`;
          mEl.querySelectorAll( ".go-manage-btn").forEach((btn) => {
            btn.onclick = () =>goManageAction(btn.getAttribute( "data-go-action"));
          });
        }
        return;
      }
      if (pEl) {
        const payoffSvg = (data.payoff && (data.payoff.points || []).length)
          ? renderGoPayoffSvg(data.payoff)
          : "";
        pEl.innerHTML = payoffSvg + renderGoSmileLine(data.smile);
        // Skip what-if when HOLD / no contracts — empty scenarios are noise.
        const hasContracts = (decision.contracts || []).length >0
          || ((data.payoff && (data.payoff.points || []).length) >0);
        if (hasContracts) {
          fetch( `/api/go/whatif?symbol=${encodeURIComponent(state.symbol)}&window=${encodeURIComponent(state.window || "current_week")}&mode=${encodeURIComponent(mode)}`)
            .then((r) =>r.json())
            .then((wf) => {
              if (!pEl) return;
              if (wf.error) {
                pEl.insertAdjacentHTML( "beforeend",
`<div class="go-muted"style="font-size:0.68rem;margin-top:6px">${plainChrome(wf.message || wf.error) || wf.message || wf.error}</div>`);
                return;
              }
              const rows = (wf.whatif && wf.whatif.scenarios) || [];
              if (!rows.length) return;
              const mid = rows.filter((s) =>Math.abs(s.shock_pct) <= 1.0);
              if (!mid.length) return;
              pEl.insertAdjacentHTML( "beforeend",
`<div class="go-muted"style="font-size:0.68rem;margin-top:6px">What-if (Black-76)</div>
                 <table class="go-legs"><thead><tr><th>Shock</th><th>Spot</th><th>P&amp;L ₹</th></tr></thead>
                 <tbody>${mid.map((s) =>`<tr><td>${s.shock_pct}%</td><td>${s.spot}</td><td>${s.pnl_inr}</td></tr>`).join( "")}</tbody></table>`);
            }).catch((err) =>notePrefCatch( "GO whatif", err));
        }
      }
      if (mEl) {
        const acts = data.manage_actions || [];
        mEl.innerHTML = acts.slice(0, 4).map((a) =>
`<button type="button"class="btn btn-secondary go-manage-btn"data-go-action="${a.action}"title="${a.detail || ""}">${a.label}</button>`
        ).join( "");
        mEl.querySelectorAll( ".go-manage-btn").forEach((btn) => {
          btn.onclick = () =>goManageAction(btn.getAttribute( "data-go-action"));
        });
      }
    } catch (e) { /* non-fatal */ }
  }

  async function goManageAction(action) {
    if (!state.lastGoDecision || !action) return;
    try {
      const res = await fetch( "/api/go/action", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ decision: state.lastGoDecision, action }),
      });
      const data = await res.json();
      if (!res.ok) {
        showToast(data.detail || "Manage action failed");
        return;
      }
      if (action === "flatten" && data.pnl && data.pnl.net_pnl_inr != null) {
        const n = Number(data.pnl.net_pnl_inr);
        const s =`₹${Math.abs(n).toLocaleString( "en-IN", { maximumFractionDigits: 0 })}`;
        showToast( `Flatten settled · net ${n < 0 ? "−": n >0 ? "+": ""}${s}`);
      } else if (data.trade_id) {
        showToast( `${action} staged · ${data.trade_id} — confirm at broker`);
      } else {
        showToast(data.detail || data.status || action);
      }
      loadGoOpenPanel();
      if (typeof loadGoDeskFeed === "function") loadGoDeskFeed();
    } catch (e) {
      showToast( "Manage action failed");
    }
  }

  async function closeGoOpen(decisionId) {
    if (!decisionId) return;
    try {
      const res = await fetch( "/api/go/close", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ decision_id: decisionId, exit_reason: "MANUAL"}),
      });
      const data = await res.json().catch(() =>({}));
      if (!res.ok) {
        showToast(data.detail || "Close failed");
        return;
      }
      const pnl = data.pnl || {};
      if (pnl.net_pnl_inr != null) {
        const n = Number(pnl.net_pnl_inr);
        const s =`₹${Math.abs(n).toLocaleString( "en-IN", { maximumFractionDigits: 0 })}`;
        showToast( `Closed · net ${n < 0 ? "−": n >0 ? "+": ""}${s}`);
      } else {
        showToast( "Closed staged GO");
      }
      invalidateGoOpenCache();
      loadGoOpenPanel();
      loadGoAlerts();
      if (typeof loadGoDeskFeed === "function") loadGoDeskFeed();
    } catch (e) {
      showToast( "Close failed");
    }
  }

  async function refreshGoOpenMarks() {
    try {
      await fetch( `/api/go/alerts?symbol=${encodeURIComponent(state.symbol)}&refresh=true`);
      invalidateGoOpenCache();
      loadGoOpenPanel();
      showToast( "Open marks refreshed");
    } catch (e) {
      showToast( "Mark refresh failed");
    }
  }

  function syncGoRitualChips() {
    const key =`cubera_go_ritual_${new Date().toISOString().slice(0, 10)}`;
    let done = {};
    try { done = JSON.parse(localStorage.getItem(key) || "{}"); } catch (e) { done = {}; }
    document.querySelectorAll( ".go-ritual-chip").forEach((btn) => {
      const id = btn.getAttribute( "data-ritual");
      btn.classList.toggle( "is-done", !!done[id]);
      btn.onclick = () => {
        done[id] = !done[id];
        localStorage.setItem(key, JSON.stringify(done));
        btn.classList.toggle( "is-done", !!done[id]);
      };
    });
  }

  async function loadGoDesk() {
    return runSingleFlight( "goDesk", async () => {
      syncGoToolbar();
      syncGoRitualChips();
      syncGoAutoStageToggle();
      syncGoWebhookToggle();
      loadGoDigest();
      loadGoOpenPanel();
      const ctx = requestContext();
      try {
        const url =`/api/go/decision?symbol=${encodeURIComponent(ctx.symbol)}&window=${encodeURIComponent(ctx.window)}&mode=${encodeURIComponent(state.goMode)}&delta_pref=${encodeURIComponent(state.goDelta)}`;
        const res = await fetch(url);
        const data = await res.json().catch(() =>({}));
        if (isStaleRequest(ctx, data)) {
          markStaleReload("goDesk");
          return;
        }
        if (!(await noteFetchResult( "GO Desk", res, data))) {
          const card = document.getElementById( "go-primary-card");
          if (card) card.innerHTML =`<div class="go-muted">${data.detail || "GO desk unavailable"}</div>`;
          return;
        }
        if (isStaleRequest(ctx, data)) {
          markStaleReload("goDesk");
          return;
        }
        if (data.decision) renderGoLane(data.decision);
        paintGoWorkingBanner(data.working);
        if (data.notify && data.notify.status === "sent") {
          showToast( "FIRE webhook sent");
        }
        if (data.auto_stage && data.auto_stage.status === "auto_staged") {
          showToast( `Auto-staged ${data.auto_stage.trade_id} · paper P&L study`);
          invalidateGoOpenCache();
          loadGoOpenPanel();
        } else if (data.auto_stage && data.auto_stage.status === "blocked_conflict") {
          showToast( "Auto-stage blocked — opposite open still LIVE");
        }
        loadGoAlerts();
      } catch (err) {
        setFetchDegraded( "GO Desk", err.message || "network error");
        const card = document.getElementById( "go-primary-card");
        if (card) card.innerHTML =`<div class="go-muted">GO desk error</div>`;
      }
    });
  }

  function syncGoAutoStageToggle() {
    const el = document.getElementById( "go-auto-stage-toggle");
    if (!el || el._goBound) return;
    el._goBound = true;
    const saved = localStorage.getItem( "cubera_go_auto_stage_fire");
    // Default ON for efficiency study unless user explicitly turned off
    el.checked = saved !== "0";
    const push = () => {
      localStorage.setItem( "cubera_go_auto_stage_fire", el.checked ? "1": "0");
      fetch( "/api/go/prefs", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ auto_stage_fire: !!el.checked }),
      }).catch((err) =>notePrefCatch( "GO prefs", err));
    };
    el.addEventListener( "change", push);
    push();
  }

  function syncGoWebhookToggle() {
    const el = document.getElementById( "go-fire-webhook-toggle");
    if (!el || el._goBound) return;
    el._goBound = true;
    const saved = localStorage.getItem( "cubera_go_fire_webhook");
    if (saved === "1") el.checked = true;
    el.addEventListener( "change", () => {
      localStorage.setItem( "cubera_go_fire_webhook", el.checked ? "1": "0");
      const url = localStorage.getItem( "cubera_go_webhook_url") || "";
      fetch( "/api/go/prefs", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ fire_webhook: !!el.checked, webhook_url: url }),
      }).catch((err) =>notePrefCatch( "GO prefs", err));
      if (el.checked && !url) {
        const entered = window.prompt( "FIRE webhook URL (Telegram bot or generic JSON POST): ", "");
        if (entered) {
          localStorage.setItem( "cubera_go_webhook_url", entered.trim());
          fetch( "/api/go/prefs", {
            method: "POST",
            headers: { "Content-Type": "application/json"},
            body: JSON.stringify({ fire_webhook: true, webhook_url: entered.trim() }),
          }).catch((err) =>notePrefCatch( "GO prefs", err));
        } else {
          el.checked = false;
          localStorage.setItem( "cubera_go_fire_webhook", "0");
        }
      }
    });
    // push saved prefs on load
    if (el.checked) {
      const url = localStorage.getItem( "cubera_go_webhook_url") || "";
      if (url) {
        fetch( "/api/go/prefs", {
          method: "POST",
          headers: { "Content-Type": "application/json"},
          body: JSON.stringify({ fire_webhook: true, webhook_url: url }),
        }).catch((err) =>notePrefCatch( "GO prefs", err));
      }
    }
  }

  async function loadGoAlerts() {
    const strip = document.getElementById( "go-alerts-strip");
    if (!strip) return;
    try {
      const res = await fetch( `/api/go/alerts?symbol=${encodeURIComponent(state.symbol)}&refresh=true`);
      const data = await res.json();
      if (!res.ok) return;
      const alerts = data.alerts || [];
      if (!alerts.length) {
        strip.innerHTML = data.refreshed_marks
          ? `<div class="go-muted">Open marks refreshed (${data.refreshed_marks}) · no alerts</div>`
          : "";
        return;
      }
      strip.innerHTML = alerts.slice(0, 6).map((a) =>
`<div class="go-alert is-${a.severity || "info"}">${plainChrome(a.message) || a.message || ""}</div>`
      ).join( "");
    } catch (e) { /* non-fatal */ }
  }

  async function loadGoDigest() {
    try {
      const res = await fetch( `/api/go/digest?symbol=${encodeURIComponent(state.symbol)}&minutes=15`);
      const data = await res.json();
      if (!res.ok) {
        state.goDigestSummary ="15m · unavailable";
        state.goDigestBitesHtml ="";
      } else {
        state.goDigestSummary ="15m · "+ (data.summary || "Quiet");
        const bites = data.bites || [];
        state.goDigestBitesHtml = bites.length
          ? bites.map((b) =>`<span class="go-digest-bite">${b}</span>`).join( "")
          : "";
      }
    } catch (e) {
      state.goDigestSummary ="15m · unavailable";
      state.goDigestBitesHtml ="";
    }
    const sumEl = document.getElementById( "go-digest-summary");
    if (sumEl) {
      const bare = String(state.goDigestSummary || "").replace(/^15m · /, "");
      sumEl.textContent = sumEl.closest( ".go-digest-inline")
        ? bare
        : (state.goDigestSummary || "15m…");
    }
    const bitesEl = document.getElementById( "go-digest-bites");
    if (bitesEl) bitesEl.innerHTML = state.goDigestBitesHtml || "";
  }

  async function loadGoOpenPanel() {
    const root = document.getElementById( "go-open-panel");
    if (!root) return;
    try {
      const ctx = requestContext();
      const cached = await fetchGoOpenCached(ctx.symbol, ctx.window);
      if (!cached || !cached.ok) return;
      if (cached.key && cached.key !== `${ctx.symbol}|${ctx.window}`) return;
      if (isStaleRequest(ctx, cached.data)) return;
      const data = cached.data || {};
      const opens = data.open || [];
      if (!opens.length) {
        root.innerHTML ="";
        return;
      }
      root.innerHTML =`<div class="go-open-head">
          <span class="go-muted">Open staged · live Greeks</span>
          <button type="button"class="btn btn-secondary go-open-refresh-marks"style="font-size:0.68rem;padding:2px 8px">Refresh marks</button>
        </div>`+
        opens.slice(0, 4).map((o) => {
          const net = (o.greeks && o.greeks.net) || {};
          const gLine = net.delta != null
            ? `Δ ${net.delta} · Γ ${net.gamma} · V ${net.vega} · Θ ${net.theta}`
            : "Greeks —";
          const trail = o.trail_armed ? ` · trail ${o.trail_stop}`: "";
          let mtm ="";
          if (o.unrealized_pnl_inr != null) {
            const n = Number(o.unrealized_pnl_inr);
            const s =`₹${Math.abs(n).toLocaleString( "en-IN", { maximumFractionDigits: 0 })}`;
            mtm =` · MTM ${n < 0 ? "−": n >0 ? "+": ""}${s}`;
          }
          const did = o.decision_id || "";
          return`<div class="go-open-row"data-decision-id="${did}">
            <span>${o.mode} · ${o.strategy_key || "—"} · MFE ${o.mfe ?? "—"} / MAE ${o.mae ?? "—"}${trail}${mtm}</span>
            <span class="go-open-greeks">${gLine}</span>
            <span class="go-open-actions">
              <button type="button"class="btn btn-secondary go-open-close"data-decision-id="${did}"title="Settle paper P&amp;L at last mark — no broker send">Close</button>
            </span>
          </div>`;
        }).join( "");
      const refreshBtn = root.querySelector( ".go-open-refresh-marks");
      if (refreshBtn) refreshBtn.onclick = () =>refreshGoOpenMarks();
      root.querySelectorAll( ".go-open-close").forEach((btn) => {
        btn.onclick = () =>closeGoOpen(btn.getAttribute( "data-decision-id"));
      });
    } catch (e) { /* non-fatal */ }
  }

  async function loadGoScorecard() {
    const root = document.getElementById( "go-scorecard");
    if (!root) return;
    try {
      const ctx = requestContext();
      const [effRes, openCached, btRes, wrRes] = await Promise.all([
        fetch( `/api/go/efficiency?symbol=${encodeURIComponent(ctx.symbol)}`),
        fetchGoOpenCached(ctx.symbol, ctx.window).catch(() =>({ ok: false, data: { open: [] } })),
        fetch( `/api/go/backtest-slice?symbol=${encodeURIComponent(ctx.symbol)}`),
        fetch( `/api/go/writer/risk?portfolio=true&window=${encodeURIComponent(ctx.window)}`),
      ]);
      if (isStaleRequest(ctx, null)) return;
      if (openCached && openCached.key && openCached.key !== `${ctx.symbol}|${ctx.window}`) return;
      const eff = await effRes.json();
      const openPayload = (openCached && openCached.data) || { open: [] };
      const bt = await btRes.json().catch(() =>({ templates: [] }));
      const wr = await wrRes.json().catch(() =>({ books: [] }));
      const c = eff.counts || {};
      const set = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = v; };
      set( "go-sc-emit", String(c.EMIT || 0));
      set( "go-sc-stage", String(c.STAGE || 0));
      set( "go-sc-skip", String(c.SKIP || 0));
      set( "go-sc-edge", eff.edge_ratio != null ? `${eff.edge_ratio}×`: "—");
      const pnl = eff.pnl || {};
      const fmtInr = (v) => {
        if (v == null || Number.isNaN(Number(v))) return"—";
        const n = Number(v);
        const s =`₹${Math.abs(n).toLocaleString( "en-IN", { maximumFractionDigits: 0 })}`;
        return n < 0 ? `−${s}`: n >0 ? `+${s}`: s;
      };
      set( "go-sc-net", fmtInr(pnl.net_pnl_inr));
      set( "go-sc-wr", pnl.win_rate != null
        ? `${Math.round(pnl.win_rate * 100)}% (${pnl.wins ?? 0}/${pnl.closed_count ?? 0})`
        : "—");
      const sess = eff.session || {};
      const sp = sess.pnl || {};
      const sessRoot = document.getElementById( "go-sc-session");
      if (sessRoot) sessRoot.dataset.verdict = sess.verdict || "";
      set( "go-sc-session-date", sess.date || "—");
      const verdictLabel = ({
        thin_sample: "Thin sample",
        paper_edge_positive: "Paper edge +",
        paper_edge_negative: "Paper edge −",
        mixed: "Mixed",
      })[sess.verdict] || "—";
      set( "go-sc-session-verdict", verdictLabel);
      set( "go-sc-session-line", sess.line || "Paper FIRE book after costs · descriptive only");
      set( "go-sc-sess-fire", String(sess.emit_fire ?? 0));
      set( "go-sc-sess-stage", String((sess.counts || {}).STAGE ?? 0));
      set( "go-sc-sess-skip", String((sess.counts || {}).SKIP ?? 0));
      set( "go-sc-sess-stage-rate", sess.stage_rate_vs_fire_emit != null ? String(sess.stage_rate_vs_fire_emit) : "—");
      set( "go-sc-sess-skip-rate", sess.skip_rate_vs_fire_emit != null ? String(sess.skip_rate_vs_fire_emit) : "—");
      set( "go-sc-sess-edge", sess.edge_ratio != null ? `${sess.edge_ratio}×`: "—");
      set( "go-sc-sess-net", fmtInr(sp.net_pnl_inr));
      set( "go-sc-sess-wr", sp.win_rate != null
        ? `${Math.round(sp.win_rate * 100)}% (${sp.wins ?? 0}/${sp.closed_count ?? 0})`
        : `— / open ${sess.open_positions ?? 0}`);
      set( "go-sc-sess-mtm", fmtInr(sess.unrealized_pnl_inr));
      const sub = document.getElementById( "go-scorecard-sub");
      if (sub) {
        const pf = pnl.profit_factor != null ? ` · PF ${pnl.profit_factor}`: "";
        const lat = (eff.process || {}).median_emit_to_stage_sec;
        const latStr = lat != null ? ` · emit→stage ${lat}s`: "";
        const sessNet = sess.pnl && sess.pnl.net_pnl_inr != null ? ` · today net ${fmtInr(sess.pnl.net_pnl_inr)}`: "";
        sub.textContent =`stage/FIRE ${eff.stage_rate_vs_fire_emit ?? "—"} · skip/FIRE ${eff.skip_rate_vs_fire_emit ?? "—"} · open ${eff.open_positions ?? 0}${pf}${latStr}${sessNet}`;
      }
      const modeBody = document.querySelector( "#go-sc-mode-table tbody");
      if (modeBody) {
        const modes = eff.by_mode || {};
        const keys = Object.keys(modes);
        modeBody.innerHTML = keys.length
          ? keys.map((m) => {
            const r = modes[m];
            return`<tr><td>${m}</td><td>${r.EMIT || 0}</td><td>${r.STAGE || 0}</td><td>${r.SKIP || 0}</td><td>${r.FIRE || 0}</td></tr>`;
          }).join( "")
          : `<tr><td colspan="5">No emits yet</td></tr>`;
      }
      const btBody = document.querySelector( "#go-sc-bt-table tbody");
      if (btBody) {
        const tpls = bt.templates || [];
        btBody.innerHTML = tpls.length
          ? tpls.slice(0, 8).map((t) =>
`<tr><td>${t.strategy_key}</td><td>${t.emit_fire}</td><td>${t.staged}</td><td>${t.edge_ratio != null ? t.edge_ratio +"×": "—"}</td></tr>`
          ).join( "")
          : `<tr><td colspan="4">No FIRE templates yet</td></tr>`;
      }
      const stratBody = document.querySelector( "#go-sc-strat-table tbody");
      if (stratBody) {
        const rows = Object.entries(eff.by_strategy_key || {});
        stratBody.innerHTML = rows.length
          ? rows.map(([k, v]) =>`<tr><td>${k}</td><td>${v}</td></tr>`).join( "")
          : `<tr><td colspan="2">—</td></tr>`;
      }
      const wrBody = document.querySelector( "#go-sc-writer-table tbody");
      if (wrBody) {
        const books = wr.books || [];
        wrBody.innerHTML = books.length
          ? books.map((b) => {
            if (b.error) return`<tr><td>${b.symbol}</td><td colspan="3">${b.error}</td></tr>`;
            const ivrv = b.iv_rv != null ? `${Number(b.iv_rv) >= 0 ? "+": ""}${Number(b.iv_rv).toFixed(1)}`: "—";
            const marg = b.margin_est_inr != null ? `₹${Number(b.margin_est_inr).toLocaleString( "en-IN")}`: "—";
            return`<tr><td>${b.symbol}</td><td>${b.state || "—"}</td><td>${ivrv}</td><td>${marg}</td></tr>`;
          }).join( "")
          : `<tr><td colspan="4">—</td></tr>`;
      }
      const wrSum = document.getElementById( "go-sc-writer-sum");
      if (wrSum) {
        wrSum.textContent = wr.margin_open_sum_proxy != null
          ? `Portfolio margin proxy Σ ₹${Number(wr.margin_open_sum_proxy).toLocaleString( "en-IN")} · not exchange SPAN`
          : "";
      }
      const procEl = document.getElementById( "go-sc-process");
      if (procEl) {
        const p = eff.process || {};
        const cm = (pnl.cost_model || {}).note || "₹20×2 + 0.5pt×legs×lot RT";
        procEl.innerHTML = [
`Evidence complete: <b>${p.evidence_complete_pct != null ? p.evidence_complete_pct +"%": "—"}</b>`,
`Trail armed (open): <b>${p.trail_armed_open ?? 0}</b>`,
`Lunch-chop emits: <b>${eff.lunch_emit_count ?? 0}</b>`,
`Avg MFE / MAE: <b>${eff.avg_mfe ?? "—"} / ${eff.avg_mae ?? "—"}</b>`,
`Gross / net closed: <b>${fmtInr(pnl.gross_pnl_inr)} / ${fmtInr(pnl.net_pnl_inr)}</b>`,
`Costs Σ brok/slip: <b>${fmtInr(pnl.brokerage_cost_sum)} / ${fmtInr(pnl.slippage_cost_sum)}</b>`,
`<span class="go-muted">${cm}</span>`,
`FIRE templates: <b>${bt.fire_emits ?? 0}</b> emit · <b>${bt.staged ?? 0}</b> staged`,
        ].join( "<br>");
      }
      const openEl = document.getElementById( "go-sc-open");
      if (openEl) {
        const opens = openPayload.open || [];
        openEl.innerHTML = opens.length
          ? `<div class="go-muted"style="margin-bottom:4px">Open staged</div>`+
            opens.slice(0, 8).map((o) => {
              const net = (o.greeks && o.greeks.net) || {};
              const g = net.delta != null ? ` · Δ ${net.delta}`: "";
              const u = o.unrealized_pnl_inr != null ? ` · MTM ${fmtInr(o.unrealized_pnl_inr)}`: "";
              return`<div style="font-family:var(--mono);font-size:0.72rem">${o.mode} · ${o.strategy_key || "—"} · MFE ${o.mfe} / MAE ${o.mae}${o.trail_armed ? " · trail"+ o.trail_stop : ""}${u}${g}</div>`;
            }).join( "")
          : "";
      }
      const hourBody = document.querySelector( "#go-sc-hour-table tbody");
      if (hourBody) {
        const hours = Object.entries(eff.by_hour || {});
        hourBody.innerHTML = hours.length
          ? hours.map(([h, r]) =>
`<tr><td>${h}</td><td>${r.EMIT || 0}</td><td>${r.FIRE || 0}</td><td>${r.STAGE || 0}</td><td>${r.SKIP || 0}</td></tr>`
          ).join( "")
          : `<tr><td colspan="5">—</td></tr>`;
      }
      const dowBody = document.querySelector( "#go-sc-dow-table tbody");
      if (dowBody) {
        const dows = Object.entries(eff.by_dow || {});
        dowBody.innerHTML = dows.length
          ? dows.map(([d, r]) =>
`<tr><td>${d}</td><td>${r.EMIT || 0}</td><td>${r.FIRE || 0}</td><td>${r.STAGE || 0}</td><td>${r.SKIP || 0}</td></tr>`
          ).join( "")
          : `<tr><td colspan="5">—</td></tr>`;
      }
      const lunchEl = document.getElementById( "go-sc-lunch");
      if (lunchEl) {
        lunchEl.innerHTML = [
`Emits with lunch_chop soft-flag: <b>${eff.lunch_emit_count ?? 0}</b>`,
`Staged from that cohort: <b>${eff.lunch_stage_count ?? 0}</b>`,
`Soft size-down only — does not hard-block FIRE.`,
        ].join( "<br>");
      }
    } catch (e) {
      console.error( "GO scorecard", e);
    }
  }

  async function stageGoDecision() {
    if (!state.lastGoDecision) return;
    try {
      const res = await fetch( "/api/go/stage", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ decision: state.lastGoDecision }),
      });
      const data = await res.json();
      if (!res.ok) {
        showToast(data.detail || "Stage failed");
        return;
      }
      showToast( `Staged ${data.trade_id} — confirm at broker`);
      invalidateGoOpenCache();
      if (typeof loadGoDeskFeed === "function") loadGoDeskFeed();
      loadGoOpenPanel();
      loadGoDigest();
    } catch (e) {
      showToast( "Stage failed");
    }
  }

  async function skipGoDecision() {
    if (!state.lastGoDecision) return;
    try {
      const res = await fetch( "/api/go/skip", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ decision: state.lastGoDecision }),
      });
      const data = await res.json();
      if (!res.ok) {
        showToast(data.detail || "Skip failed");
        return;
      }
      showToast( `Skipped FIRE · ${data.skip_id}`);
      if (typeof loadGoDeskFeed === "function") loadGoDeskFeed();
    } catch (e) {
      showToast( "Skip failed");
    }
  }

  document.addEventListener( "click", (ev) => {
    const t = ev.target;
    if (!(t instanceof HTMLElement)) return;
    if (t.hasAttribute( "data-go-mode")) {
      state.goMode = t.getAttribute( "data-go-mode");
      localStorage.setItem( "cubera_go_mode", state.goMode);
      state.goWhyOpen = false;
      state.goMoreOpen = false;
      state.goDeskWhyOpen = {};
      state.goDeskMoreOpen = {};
      fetch( "/api/go/prefs", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ mode: state.goMode }),
      }).catch((err) =>notePrefCatch( "GO prefs", err));
      requestGoDeskRefresh( "mode", { immediate: true });
      return;
    }
    if (t.hasAttribute( "data-go-delta")) {
      state.goDelta = parseFloat(t.getAttribute( "data-go-delta"));
      localStorage.setItem( "cubera_go_delta", String(state.goDelta));
      fetch( "/api/go/prefs", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ delta_pref: state.goDelta }),
      }).catch((err) =>notePrefCatch( "GO prefs", err));
      requestGoDeskRefresh( "delta", { immediate: true });
      return;
    }
    if (t.id === "go-refresh-btn") requestGoDeskRefresh( "manual", { immediate: true });
    if (t.id === "go-scorecard-refresh") loadGoScorecard();

  });

  function formatLeadersValue(metric, value) {
    const n = Number(value);
    if (!Number.isFinite(n)) return"—";
    if (metric === "gamma") {
      const a = Math.abs(n);
      const sign = n < 0 ? "-": "";
      if (a >= 1e12) return`${sign}${(a / 1e12).toFixed(2)}T`;
      if (a >= 1e9) return`${sign}${(a / 1e9).toFixed(2)}B`;
      if (a >= 1e6) return`${sign}${(a / 1e6).toFixed(2)}M`;
      return n.toLocaleString( "en-IN", { maximumFractionDigits: 0 });
    }
    if (metric === "dltp") {
      const sign = n >0 ? "+": "";
      return`${sign}${n.toLocaleString( "en-IN", { maximumFractionDigits: 2 })}`;
    }
    if (metric === "doi" || metric === "dvol") {
      const sign = n >0 ? "+": "";
      return`${sign}${n.toLocaleString( "en-IN", { maximumFractionDigits: 0 })}`;
    }
    return n.toLocaleString( "en-IN", { maximumFractionDigits: 0 });
  }

  function leadersMetricNote(pack, metric) {
    if (metric === "gamma") {
      return"Gamma = short_call_short_put magnitude · walls are concentration.";
    }
    if (metric === "dvol") {
      const base ="ΔVol = session Δ vs first journal stamp — not vs prev close.";
      return pack && pack.dvol_partial
        ? `${base} No session baseline yet — showing day volume so far.`
        : base;
    }
    if (metric === "dltp") return"ΔLTP = last − previous close (nearest expiry).";
    if (metric === "doi") return"ΔOI = change in open interest (window expiries).";
    if (metric === "oi") return"OI in lots (summed across window expiries).";
    if (metric === "volume") return"Day cumulative traded volume.";
    return"";
  }

  function paintStrikeLeaders(pack) {
    if (pack) state.lastStrikeLeaders = pack;
    const data = pack || state.lastStrikeLeaders;
    const metric = state.strikeLeadersMetric || "gamma";
    const asofEl = document.getElementById( "strike-leaders-asof");
    const noteEl = document.getElementById( "strike-leaders-note");
    const ceBody = document.getElementById( "strike-leaders-ce-body");
    const peBody = document.getElementById( "strike-leaders-pe-body");
    if (!ceBody || !peBody) return;

    const tabs = document.querySelectorAll( "#strike-leaders-tabs [data-leaders-metric]");
    tabs.forEach((btn) => {
      const on = btn.getAttribute( "data-leaders-metric") === metric;
      btn.classList.toggle( "active", on);
      btn.setAttribute( "aria-selected", on ? "true": "false");
    });

    if (asofEl) {
      asofEl.textContent = data && data.oi_asof ? `OI ${data.oi_asof}`: "OI —";
    }
    if (noteEl) noteEl.textContent = leadersMetricNote(data, metric);

    const side = (data && data.metrics && data.metrics[metric]) || { ce: [], pe: [] };
    const fill = (tbody, rows, wingColor) => {
      tbody.innerHTML ="";
      if (!rows || !rows.length) {
        const tr = document.createElement( "tr");
        tr.innerHTML ='<td colspan="4"style="text-align:left;color:var(--ink-mute)">No strikes</td>';
        tbody.appendChild(tr);
        return;
      }
      rows.forEach((row, i) => {
        const tr = document.createElement( "tr");
        const strike = Number(row.strike);
        const ltp = row.ltp == null || row.ltp === ""? null : Number(row.ltp);
        tr.innerHTML =`
          <td>${i + 1}</td>
          <td>₹${Number.isFinite(strike) ? strike.toLocaleString( "en-IN") : "—"}</td>
          <td style="color:${wingColor}">${formatLeadersValue(metric, row.value)}</td>
          <td>${ltp == null || !Number.isFinite(ltp) ? "—": ltp.toLocaleString( "en-IN", { maximumFractionDigits: 2 })}</td>
`;
        tbody.appendChild(tr);
      });
    };
    fill(ceBody, side.ce || [], "var(--stop)");
    fill(peBody, side.pe || [], "var(--go)");
  }

  function bindStrikeLeadersTabs() {
    const root = document.getElementById( "strike-leaders-tabs");
    if (!root || root.dataset.bound === "1") return;
    root.dataset.bound ="1";
    root.addEventListener( "click", (ev) => {
      const btn = ev.target.closest( "[data-leaders-metric]");
      if (!btn) return;
      state.strikeLeadersMetric = btn.getAttribute( "data-leaders-metric") || "gamma";
      paintStrikeLeaders(state.lastStrikeLeaders);
    });
  }

  function refreshCockpitSurfaceMaps(requestedSym) {
    if (state.activeTab === "tab-sentinel") {
      refreshStrikeHeatmap(requestedSym);
      refreshOrderbookHeatmap(requestedSym);
      refreshFootprint5m(requestedSym);
      refreshOrderflowInsights(requestedSym);
      return;
    }
    if (state.activeTab === "tab-analytics") {
      refreshLiquidationMap(requestedSym);
    }
  }

  async function loadCockpit() {
    if (_inflightPolls.cockpit) {
      markStaleReload("cockpit");
      return;
    }
    _inflightPolls.cockpit = true;
    _lastPollAt.cockpit = Date.now();
    try {
      const ctx = requestContext();
      const requestedSym = ctx.symbol;
      refreshCockpitSurfaceMaps(requestedSym);
      const res = await fetch( `/api/cockpit-data?symbol=${encodeURIComponent(ctx.symbol)}&window=${encodeURIComponent(ctx.window)}`);
      const data = await res.json().catch(() =>({}));
      if (!(await noteFetchResult( "Cockpit", res, data))) {
        // Stale-while-revalidate: keep last good book on screen — never invent walls/spot.
        const last = ReliabilityController.lastBook();
        if (last && last.kpis && String(last.symbol || "").toUpperCase() === requestedSym) {
          const age = last.fetched_at || last.as_of || last.data_refreshed_at || "prior";
          setFetchDegraded( "Cockpit", `stale_while_revalidate (${age})`, { toast: false });
        }
        return;
      }
      if (isStaleRequest(ctx, data)) {
        markStaleReload("cockpit");
        return;
      }

      if (!data.kpis) {
        // Empty payload must not clear the last good paint to placeholders.
        setFetchDegraded( "Cockpit", "empty_book", { toast: false });
        return;
      }
      ReliabilityController.rememberBook(data);
      // Share coalesce with signal-driven refreshes (absorb poll+signal bursts).
      requestGoDeskRefresh( "cockpit_poll", { immediate: true });
      paintHeaderSession(headerExecFromBook(data), headerCountdown(data), true, marketOpenFrom(data));
      // Spot SoT: quote/WS owns the header LTP. Do not overwrite the book payload's
      // spot (ladder/KPI distances were computed server-side). Only seed state.spot
      // from the book when the telemetry socket is not already driving it.
      rememberSpotSot(data);
      const wsDrivingSpot = state.ws && state.ws.readyState === 1 && marketOpenFrom(data);
      if (!wsDrivingSpot && Number(data.spot) >0) {
        state.spot = Number(data.spot);
      }
      const valueLine = document.getElementById( "value-area-line");
      if (valueLine) valueLine.textContent = (data.value_area && data.value_area.text) || "No prior value area.";
      paintStructuralMap(data.structural_map);
      paintStrikeSr(data.strike_sr);
      paintParticipantHoldings(data.participant_holdings);
      paintSessionReads(data);
      syncCockpitPreBellCard(data.is_pre_bell_ephemeral);
      paintStrikeKpi( "kpi-call-wall", data.kpis.call_wall, "kpi-call-wall-sub");
      paintStrikeKpi( "kpi-put-wall", data.kpis.put_wall, "kpi-put-wall-sub");
      paintWallExpirySpark(data.wall_expiry, data.spot);

      // Walls / flip / max-pain remain in kpis payload + structural map; KPI DOM cards removed.
      if (data.kpis.gamma_flip) {
        const gfEl = document.getElementById( "kpi-gamma-flip");
        const gfSubEl = document.getElementById( "kpi-gamma-flip-sub");
        const rawGf = data.kpis.gamma_flip.raw !== undefined ? data.kpis.gamma_flip.raw : data.kpis.gamma_flip.val;
        const numGf = Number(rawGf);
        if (gfEl) {
          if (numGf >0) {
            gfEl.textContent =`₹${Math.round(numGf).toLocaleString( "en-IN")}`;
          } else if (typeof data.kpis.gamma_flip.val === "string" && data.kpis.gamma_flip.val.startsWith( "₹")) {
            gfEl.textContent = data.kpis.gamma_flip.val;
          } else if (data.kpis.gamma_flip.val && data.kpis.gamma_flip.val !== "None" && data.kpis.gamma_flip.val !== 0) {
            gfEl.textContent = String(data.kpis.gamma_flip.val);
          } else {
            gfEl.textContent ="None (Unbounded)";
          }
        }
        if (gfSubEl && data.kpis.gamma_flip.sub) {
          gfSubEl.textContent = plainChrome(data.kpis.gamma_flip.sub) || data.kpis.gamma_flip.sub;
          gfSubEl.title = gfSubEl.textContent;
        }
      }

      const mpEl = document.getElementById( "kpi-max-pain");
      const mpSubEl = document.getElementById( "kpi-max-pain-sub");
      if (mpEl && data.kpis.max_pain) {
        const mp = data.kpis.max_pain.val;
        mpEl.textContent = mp == null ? "—": `₹${Number(mp).toLocaleString( "en-IN")}`;
      }
      if (mpSubEl && data.kpis.max_pain) {
        mpSubEl.textContent = plainChrome(data.kpis.max_pain.sub) || data.kpis.max_pain.sub;
        mpSubEl.title = mpSubEl.textContent;
      }

      const dbEl = document.getElementById( "kpi-directional-bias");
      const dbModeEl = document.getElementById( "kpi-directional-bias-mode");
      if (dbEl && data.kpis.directional_bias) {
        dbEl.textContent = data.kpis.directional_bias.val;
        const rawScore = parseFloat(data.kpis.directional_bias.raw !== undefined ? data.kpis.directional_bias.raw : data.kpis.directional_bias.val);
        dbEl.style.color = rawScore >= 0.4 ? "var(--go)": (rawScore <= -0.4 ? "var(--stop)": "var(--spark)");
      }
      if (dbModeEl && data.kpis.directional_bias) {
        dbModeEl.textContent = plainChrome(data.kpis.directional_bias.sub) || data.kpis.directional_bias.sub;
        dbModeEl.title = dbModeEl.textContent;
      }

      if (data.kpis.regime) {
        document.getElementById( "kpi-regime").textContent = plainChrome(data.kpis.regime.val) || data.kpis.regime.val;
        const regimeMode = document.getElementById( "kpi-regime-mode");
        const hp = data.kpis.hedge_pressure && data.kpis.hedge_pressure.val;
        const conflictNote = data.kpis.regime.conflict_note || "";
        const baseSub = hp
          ? `Hedge pressure: ${plainChrome(hp) || hp}`
          : (plainChrome(data.kpis.regime.sub) || data.kpis.regime.sub || "");
        const regimeSub = conflictNote ? `CONFLICT: ${plainChrome(conflictNote) || conflictNote} · ${baseSub}`: baseSub;
        regimeMode.textContent = regimeSub;
        regimeMode.title = regimeSub;
      }
      if (data.kpis.net_gex) {
        document.getElementById( "kpi-net-gex").textContent = data.kpis.net_gex.val;
        const netSub = document.getElementById( "kpi-net-gex-sub");
        if (netSub) {
          const dex = data.kpis.net_dex;
          const sub = dex && dex.val
            ? `${data.kpis.net_gex.sub || "Call−put GEX"} · DEX ${dex.val}`
            : (data.kpis.net_gex.sub || "");
          netSub.textContent = sub;
          netSub.title = sub;
        }
      }
      if (data.kpis.pcr_oi) {
        document.getElementById( "kpi-pcr").textContent = data.kpis.pcr_oi.val == null ? "—": data.kpis.pcr_oi.val;
        const pcrSub = document.getElementById( "kpi-pcr-sub");
        if (pcrSub && data.kpis.pcr_oi.sub) {
          pcrSub.textContent = plainChrome(data.kpis.pcr_oi.sub) || data.kpis.pcr_oi.sub;
          pcrSub.title = pcrSub.textContent;
        }
      }
      renderBookStructure(data.structures);
      renderDirectionConfluence(data.direction_confluence);

      if (data.market_breadth) {
        const mb = data.market_breadth;
        const bEl = document.getElementById( "cockpit-breadth-val");
        if (bEl) {
          if (mb.advances == null || mb.declines == null) {
            bEl.textContent ="—";
            bEl.title ="Sector breadth unavailable";
            bEl.style.color ="var(--ink-mute)";
          } else {
            const ratioTxt = mb.ratio == null ? "—": `${mb.ratio}x`;
            bEl.textContent =`${mb.advances} Adv / ${mb.declines} Dec (${ratioTxt})`;
            bEl.title = bEl.textContent;
            bEl.style.color = mb.ratio == null ? "var(--ink-mute)": (mb.ratio >= 1.0 ? "var(--go)": "var(--stop)");
          }
        }
      }

      // Pre-Market Discovery Summary & 5-Strike Opening Shocks
      if (data.pre_market) {
        const pm = data.pre_market;
        const discovered = Boolean(pm.is_discovered && Number(pm.discovered_spot) >0);
        const discSpot = discovered ? Number(pm.discovered_spot) : 0;
        const gapPts = discovered ? Number(pm.gap_pts || 0) : 0;
        const gapPct = discovered ? Number(pm.gap_pct || 0) : 0;
        const signStr = gapPts >= 0 ? "+": "";

        const discEl = document.getElementById( "pm-indicative-open");
        if (discEl) {
          discEl.textContent = discovered
            ? `₹${discSpot.toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`
            : (pm.prev_close ? `Prev ₹${Number(pm.prev_close).toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`: "—");
        }
        const gapEl = document.getElementById( "pm-opening-gap");
        if (gapEl) {
          if (discovered) {
            gapEl.textContent =`${signStr}${gapPts.toFixed(1)} pts (${signStr}${gapPct.toFixed(2)}%)`;
            gapEl.style.color = gapPts >= 0 ? "var(--go)": "var(--stop)";
          } else {
            gapEl.textContent ="Awaiting 09:08 match";
            gapEl.style.color ="var(--ink-mute)";
          }
        }
        const wallsEl = document.getElementById( "pm-walls");
        if (wallsEl) {
          // Premarket seal only — never borrow live KPI walls into the discovery card.
          const cw = Number(pm.call_wall || 0);
          const pw = Number(pm.put_wall || 0);
          wallsEl.textContent = cw >0 && pw >0
            ? (Math.abs(cw - pw) < 1
              ? `${cw.toLocaleString( "en-IN")} shared gamma strike`
              : `${cw.toLocaleString( "en-IN")} / ${pw.toLocaleString( "en-IN")}`)
            : "—";
        }
        const playEl = document.getElementById( "pm-favored-play");
        if (playEl) playEl.textContent = discovered ? (pm.favored_play || "—") : "Setup only · no open yet";
        const badgeEl = document.getElementById( "pm-regime-badge");
        if (badgeEl) {
          if (discovered) {
            badgeEl.textContent = plainChrome(pm.regime_badge) || "PRE-MARKET DISCOVERY";
          } else if (pm.is_morning_briefing) {
            badgeEl.textContent = plainChrome(pm.regime_badge) || "PRIOR-SESSION BOOK";
          } else if (pm.phase_code === "PRE_MARKET_DISCOVERY") {
            badgeEl.textContent = plainChrome(pm.regime_badge) || "EQUILIBRIUM DISCOVERY";
          } else if (pm.phase_code === "PRE_MARKET_ENTRY") {
            badgeEl.textContent = plainChrome(pm.regime_badge) || "PRE-OPEN COLLECTION";
          } else {
            badgeEl.textContent = plainChrome(pm.regime_badge || pm.phase_label) || "AWAITING OPEN";
          }
          if (pm.regime_color) badgeEl.style.color = pm.regime_color;
        }
        const briefingEl = document.getElementById( "pm-briefing-text");
        if (briefingEl) briefingEl.textContent = pm.regime_briefing || pm.briefing || pm.status_text || "Prior-session gamma strikes. Equilibrium prints around 09:08 IST.";
        const atEl = document.getElementById( "pm-discovered-at");
        if (atEl) {
          if (discovered && pm.discovered_at) atEl.textContent =`${datedClock(pm.discovered_at, pm.date)} Discovery`;
          else if (pm.is_morning_briefing) {
            const oiShown = pm.oi_as_of_display || formatValidStamp(pm.oi_as_of);
            atEl.textContent = oiShown ? `OI ${oiShown}`: "OI time unavailable";
          }
          else atEl.textContent ="09:08 IST Discovery";
        }

        const playbookSlot = document.getElementById( "pm-playbook-slot");
        if (playbookSlot) {
          const wasOpen = Boolean(window._pmPlaybookOpen);
          playbookSlot.innerHTML = renderPreMarketPlaybookHtml(pm, discovered, {
            openAttr: wasOpen ? "open": "",
            marginTop: "0",
          });
        }
        const watchSlot = document.getElementById( "pm-opening-watch-slot");
        if (watchSlot) {
          state.openingWatch = pm.opening_watch || null;
          watchSlot.innerHTML = renderOpeningWatchHtml(pm.opening_watch, { marginTop: "0"});
        }

        // Straddle badge + shock matrix. Empty [] used to wipe the table; only redraw
        // when a usable seal is present. Keep the last good DOM otherwise.
        const straddleEl = document.getElementById( "pm-straddle-badge");
        const shockBody = document.getElementById( "pm-shocks-body");
        const shockRows = Array.isArray(pm.projected_strikes) ? pm.projected_strikes : [];
        const straddlePrev = Number(pm.atm_straddle_prev);
        const shocksUsable = Number.isFinite(straddlePrev) && straddlePrev >0 && shockRows.length >0;
        if (straddleEl && shocksUsable) {
          const straddleProj = Number(pm.atm_straddle_projected) || 0;
          const straddlePct = Number(pm.straddle_shock_pct) || 0;
          const straddleClr = straddlePct >= 0 ? "var(--go)": "var(--stop)";
          const sealedTag = pm.shocks_sealed ? '<span style="color:var(--ink-faint);font-size:0.62rem">sealed</span>': "";
          straddleEl.innerHTML =`ATM Straddle: ₹${straddlePrev.toFixed(1)} <b>₹${straddleProj.toFixed(1)}</b> (<span style="color:${straddleClr};font-weight:700">${(straddlePct >= 0 ? "+": "")}${straddlePct.toFixed(1)}%</span>)${sealedTag}`;
        }
        if (shockBody && shocksUsable) {
          shockBody.innerHTML ="";
          const strikesMap = {};
          shockRows.forEach((s) => {
            strikesMap[s.strike] = strikesMap[s.strike] || {};
            strikesMap[s.strike][s.side] = s;
          });

          Object.keys(strikesMap)
            .sort((a, b) =>parseFloat(a) - parseFloat(b))
            .forEach((sk) => {
              const ce = strikesMap[sk].CE || { prev_ltp: 0, projected_open_ltp: 0, shock_pct: 0, shock_pts: 0 };
              const pe = strikesMap[sk].PE || { prev_ltp: 0, projected_open_ltp: 0, shock_pct: 0, shock_pts: 0 };
              const isAtm = ce.is_atm || pe.is_atm;
              const tr = document.createElement( "tr");
              if (isAtm) tr.className ="atm-shock-row";

              const ceClr = ce.shock_pts >= 0 ? "var(--go)": "var(--stop)";
              const peClr = pe.shock_pts >= 0 ? "var(--go)": "var(--stop)";
              const atmStar = isAtm ? '<span class="atm-star">ATM</span>': "";

              tr.innerHTML =`
                <td style="color:var(--ink-mute)">₹${Number(ce.prev_ltp || 0).toFixed(1)}</td>
                <td style="color:var(--go);font-weight:700">₹${Number(ce.projected_open_ltp || 0).toFixed(1)}</td>
                <td style="color:${ceClr};font-weight:700">${Number(ce.shock_pct || 0) >= 0 ? "+": ""}${Number(ce.shock_pct || 0).toFixed(0)}%</td>
                <td style="font-weight:800;color:var(--ink);font-family:var(--mono)">${parseFloat(sk).toLocaleString( "en-IN")}${atmStar}</td>
                <td style="color:var(--ink-mute)">₹${Number(pe.prev_ltp || 0).toFixed(1)}</td>
                <td style="color:var(--stop);font-weight:700">₹${Number(pe.projected_open_ltp || 0).toFixed(1)}</td>
                <td style="color:${peClr};font-weight:700">${Number(pe.shock_pct || 0) >= 0 ? "+": ""}${Number(pe.shock_pct || 0).toFixed(0)}%</td>
`;
              shockBody.appendChild(tr);
            });
        }
      }

      // OrderFlow Alerts (Tape) — viewport shows ~3; keep a longer recent list to scroll
      const alertsContainer = document.getElementById( "cockpit-orderflow-alerts-container");
      if (alertsContainer && data.orderflow_alerts) {
        processSentinelSignals(data.orderflow_alerts, requestedSym);
        alertsContainer.innerHTML ="";
        const tapeAlerts = data.orderflow_alerts.slice(0, 20);
        tapeAlerts.forEach((a) => {
          const div = document.createElement( "div");
          const st = (a.status || (a.outcome ? a.outcome.status : null) || "ACTIVE").toUpperCase();

          let stClass ="signal-active";
          let stBadge =`<span class="rec-state-tag"style="background:rgba(16,185,129,.15);color:var(--go);border:1px solid rgba(16,185,129,.35);padding:1px 5px;border-radius:4px;font-size:0.62rem;font-weight:800">ACTIVE</span>`;
          if (st === "INVALIDATED") {
            stClass ="signal-invalidated";
            stBadge =`<span class="rec-state-tag"style="background:rgba(239,68,68,.15);color:var(--stop);border:1px solid rgba(239,68,68,.35);padding:1px 5px;border-radius:4px;font-size:0.62rem;font-weight:800">INVALIDATED</span>`;
          } else if (st === "TARGET_HIT") {
            stClass ="signal-target-hit";
            stBadge =`<span class="rec-state-tag"style="background:rgba(14,165,233,.15);color:var(--spark);border:1px solid rgba(14,165,233,.35);padding:1px 5px;border-radius:4px;font-size:0.62rem;font-weight:800">TARGET HIT</span>`;
          }

          div.className =`signal-card ${stClass}`;
          const scoreClr = a.score >= 80 ? "var(--go)": a.score >= 65 ? "var(--spark)": "var(--warn)";
          const invalVal = Number(a.invalidation_level || 0);
          const invalText = invalVal >0 ? `₹${invalVal.toLocaleString( "en-IN")}`: "None";

          div.innerHTML =`
            <div style="display:flex;justify-content:space-between;align-items:center">
              <div style="display:flex;align-items:center;gap:6px">
                <span style="font-family:var(--mono);font-size:0.7rem;color:var(--ink-faint)">${a.time}</span>
                <b style="font-size:0.8rem;color:var(--spark)">${a.type}</b>
                <span style="font-size:0.65rem;background:var(--surface-3);padding:1px 6px;border-radius:3px">${a.category}</span>
                ${stBadge}
              </div>
              <span style="font-size:0.72rem;font-weight:800;color:${scoreClr}">${a.score}/100</span>
            </div>
            <div class="signal-insight"style="font-size:0.72rem;color:var(--ink);line-height:1.3">${plainChrome(a.insight_text) || a.insight_text || ""}</div>
            <div style="display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap;font-size:0.66rem;color:var(--ink-mute);font-family:var(--mono);border-top:1px dashed var(--line);padding-top:3px">
              <span>Delta: <b style="color:${a.delta >= 0 ? "var(--go)": "var(--stop)"}">${a.delta >= 0 ? "+": ""}${a.delta}</b></span>
              <span>RVOL: <b>${a.rvol_tod}x</b></span>
              <span>5m Inval: <b style="color:var(--stop)">${invalText}</b></span>
              ${sentinelTargetMarkup(a)}
            </div>
`;
          alertsContainer.appendChild(div);
        });
      }

      // Active Paper Positions in Cockpit
      try {
        const jRes = await fetch( `/api/journal?symbol=${state.symbol}`);
        const jData = await jRes.json();
        const mtmBadge = document.getElementById( "cockpit-open-mtm-badge");
        if (mtmBadge) {
          const mtm = jData.total_unrealized_mtm || 0;
          mtmBadge.textContent =`MTM: ${mtm >= 0 ? "+": ""}₹${mtm.toLocaleString( "en-IN")}`;
          mtmBadge.style.color = mtm >= 0 ? "var(--go)": "var(--stop)";
        }
        const openBody = document.getElementById( "cockpit-open-positions-body");
        if (openBody && jData.open_positions) {
          openBody.innerHTML ="";
          if (jData.open_positions.length === 0) {
            openBody.innerHTML ='<tr><td colspan="5"style="text-align:center;padding:12px;color:var(--ink-mute)">No active positions</td></tr>';
          } else {
            jData.open_positions.slice(0, 4).forEach((p) => {
              const tr = document.createElement( "tr");
              tr.innerHTML =`
                <td><b>${(plainChrome(p.strategy) || p.strategy || "").slice(0, 18)}</b></td>
                <td>${p.lot_size}</td>
                <td>₹${p.entry_prem.toFixed(1)}</td>
                <td>₹${p.current_prem.toFixed(1)}</td>
                <td style="color:${p.unrealized_pnl >= 0 ? "var(--go)": "var(--stop)"};font-weight:700">${p.unrealized_pnl >= 0 ? "+": ""}₹${p.unrealized_pnl.toLocaleString( "en-IN")}</td>
`;
              openBody.appendChild(tr);
            });
          }
        }
      } catch (e) { }

      // Gamma blast card
      const gbBadge = document.getElementById( "gamma-blast-badge");
      const gbDesc = document.getElementById( "gamma-blast-desc");
      const gbScore = document.getElementById( "gamma-blast-score");
      const gbCard = document.getElementById( "gamma-blast-card");

      if (gbBadge) gbBadge.textContent = plainChrome(data.gamma_blast && data.gamma_blast.badge) || "—";
      if (gbDesc) {
        gbDesc.textContent = plainChrome(data.gamma_blast.description) || data.gamma_blast.description || "";
        gbDesc.title = plainChrome(data.gamma_blast.description) || data.gamma_blast.description || "";
      }
      const gb = data.gamma_blast || {};
      const scoreLabel = document.getElementById( "gamma-blast-score-label");
      // PRD Feature 3: confirmed crossover grade is the primary 0–100; location score is secondary.
      const crossScore = gb.cross_score != null && gb.cross_score !== ""? Number(gb.cross_score) : null;
      const locScore = gb.location_score != null && gb.location_score !== ""
        ? Number(gb.location_score)
        : (gb.score != null && gb.score !== ""? Number(gb.score) : null);
      const primaryScore = (gb.is_expiry && Number.isFinite(crossScore)) ? crossScore : locScore;
      if (gbScore) {
        gbScore.textContent = primaryScore == null || !Number.isFinite(primaryScore) ? "—": `${primaryScore} / 100`;
        if (gb.is_expiry && Number.isFinite(crossScore) && Number.isFinite(locScore)) {
          gbScore.title =`Crossover grade (PRD). Location score ${locScore}.`;
        } else {
          gbScore.title ="";
        }
      }
      if (scoreLabel) {
        const guide = scoreLabel.querySelector( "a.gamma-blast-guide-link");
        const guideHtml = guide ? guide.outerHTML : "";
        if (gb.is_expiry && Number.isFinite(crossScore)) {
          scoreLabel.innerHTML =`Crossover grade · 0–100 ${guideHtml}`;
        } else if (gb.is_expiry) {
          scoreLabel.innerHTML =`Location score · waiting on cross ${guideHtml}`;
        } else {
          scoreLabel.innerHTML =`Location score · 13:00 clock ${guideHtml}`;
        }
      }

      const scoreVal = primaryScore;
      let themeColor ="var(--go)";
      if (scoreVal >= 60 || (gb.state === "TRIGGERED") || (Number.isFinite(crossScore) && crossScore >= 60)) {
        themeColor ="var(--stop)";
      } else if (scoreVal >= 35 || (gb.state === "COILING")) {
        themeColor ="var(--spark)";
      }

      if (gbBadge) gbBadge.style.color = themeColor;
      if (gbCard) gbCard.style.borderLeftColor = themeColor;

      // Live gamma-blast audio: coiling heartbeat / active siren
      if (data.gamma_blast) {
        const gb = data.gamma_blast;
        syncGammaBlastAudio(gb, data.spot != null ? data.spot : state.spot);
        renderGammaBlastDeskStrip(gb);
        // Same study gate as the siren. Preview never arms. FAKE / WATCH+ stay quiet.
        // IGNITION is a separate 6s desk cue — never labeled COIL or BLAST.
        if (
          gb.ignition_notice
          && gb.ignition_key
          && state.ignitionHeard !== gb.ignition_key
          && !_expiryPreviewOn
          && studyAllowsSiren(gb)
          && !String(gb.cross_grade || gb.sustain_grade || "").toUpperCase().includes("FAKE")
        ) {
          state.ignitionHeard = gb.ignition_key;
          state.blastIgnitionUntil = Date.now() + 6000;
          if (state.blastAudioMode !== "active" && state.soundEnabled) {
            startGammaBlastHeartbeat({ durationMs: 6000 });
          }
          syncGammaBlastAudioChip(gb, {});
        }
      }
      renderExpiryDesk(data);
      // Crossover watch body is owned by renderExpiryDesk (Expiry tab). Do not overwrite
      // it with the legacy cockpit crossover_watch block — that mixed sample preview with
      // the live book and duplicated the new chart card.
      const magnetBody = document.getElementById( "magnet-path-body");
      if (magnetBody) {
        const path = data.magnet_path || [];
        magnetBody.textContent = path.length
          ? path.map((row) =>`${formatValidStamp(row.date) || row.date} ₹${Number(row.magnet).toLocaleString( "en-IN")}`).join(" · ")
          : "No captured sessions.";
      }
      const futState = document.getElementById( "futures-state");
      if (futState) {
        const fut = data.futures_state;
        const futAsOf = fut && fut.as_of ? formatValidStamp(fut.as_of) : "";
        futState.textContent = fut
          ? `${fut.state}${futAsOf ? ` · ${futAsOf}`: ""}`
          : "No futures open-interest change on this read.";
      }

      // Update Cockpit TradingView Live Chart
      if (typeof updateCockpitChart === "function") {
        updateCockpitChart(data);
      }

      // Strike Leaders (top-3 CE|PE by metric)
      paintStrikeLeaders(data.strike_leaders);

      // Gamma Price Ladder
      const ladderFlipVal = document.getElementById( "ladder-flip-val");
      if (ladderFlipVal) {
        const rawGf = (data.kpis && data.kpis.gamma_flip && data.kpis.gamma_flip.raw) || data.gamma_flip;
        const numGf = Number(rawGf);
        if (numGf >0) {
          ladderFlipVal.textContent =`₹${Math.round(numGf).toLocaleString( "en-IN")}`;
        } else {
          ladderFlipVal.textContent ="None";
        }
      }
      const ladderDexFlipVal = document.getElementById( "ladder-dex-flip-val");
      if (ladderDexFlipVal) {
        const rawDf = (data.kpis && data.kpis.net_dex && data.kpis.net_dex.dex_flip) || data.dex_flip;
        const numDf = Number(rawDf);
        if (numDf >0) {
          ladderDexFlipVal.textContent =`₹${Math.round(numDf).toLocaleString( "en-IN")}`;
        } else {
          ladderDexFlipVal.textContent ="None";
        }
      }

      const tbody = document.getElementById( "gamma-ladder-body");
      if (tbody) {
        tbody.innerHTML ="";
        data.ladder.forEach((row) => {
          const tr = document.createElement( "tr");
          tr.className =`ladder-row ${row.is_spot ? "spot-row": ""}`;

          let badgeHtml ="";
          if (row.is_call_wall) badgeHtml +='<span class="ladder-badge"style="background:rgba(239,68,68,.15);color:var(--stop)">CALL WALL</span>';
          if (row.is_put_wall) badgeHtml +='<span class="ladder-badge"style="background:rgba(34,197,94,.15);color:var(--go)">PUT WALL</span>';
          if (row.is_call_challenger) badgeHtml +='<span class="ladder-badge"title="Same-side near-band Δ|gex| challenger this expiry — forming, not named wall yet."style="background:rgba(239,68,68,.08);color:var(--stop)">NEXT CALL</span>';
          if (row.is_put_challenger) badgeHtml +='<span class="ladder-badge"title="Same-side near-band Δ|gex| challenger this expiry — forming, not named wall yet."style="background:rgba(34,197,94,.08);color:var(--go)">NEXT PUT</span>';
          if (row.is_ex_call_wall) badgeHtml +='<span class="ladder-badge"title="Previous call-wall title this expiry (just migrated).">EX CALL</span>';
          if (row.is_ex_put_wall) badgeHtml +='<span class="ladder-badge"title="Previous put-wall title this expiry (just migrated).">EX PUT</span>';
          if (row.is_prior_expiry_wall) badgeHtml +='<span class="ladder-badge"title="Sealed prior-expiry wall / high-dwell — context only, not a live wall."style="background:rgba(148,163,184,.15);color:var(--ink-faint)">PRIOR EXP</span>';
          if (row.is_call_delta_wall) badgeHtml +='<span class="ladder-badge"style="background:var(--warn-bg);color:var(--warn)">CALL δ-WALL</span>';
          if (row.is_put_delta_wall) badgeHtml +='<span class="ladder-badge"style="background:var(--spark-bg);color:var(--spark)">PUT δ-WALL</span>';
          if (row.is_gamma_flip) badgeHtml +='<span class="ladder-badge"title="Spot-profile zero crossing of call−put GEX, shown on the nearest listed strike. The per-strike balance can change sign elsewhere."style="background:rgba(107,140,255,.15);color:var(--spark)">GAMMA FLIP</span>';
          if (row.is_dex_flip) badgeHtml +='<span class="ladder-badge"title="Spot-profile zero crossing of net DEX inventory (−δ·OI·scale), shown on the nearest listed strike. Inventory map only — not a direction call."style="background:var(--go-bg);color:var(--go)">DEX FLIP</span>';
          if (row.is_max_pain) badgeHtml +='<span class="ladder-badge"style="background:rgba(234,179,8,.15);color:var(--warn)">MAX PAIN</span>';
          if (row.is_magnet) badgeHtml +='<span class="ladder-badge"title="Strike with the largest total |call GEX + put GEX| (peak gross gamma). Not a pull."style="background:rgba(168,85,247,.15);color:var(--purple)">MAGNET</span>';
          if (row.is_put_oi) badgeHtml +='<span class="ladder-badge"style="background:rgba(34,197,94,.08);color:var(--go)">PUT OI</span>';
          if (row.is_call_oi) badgeHtml +='<span class="ladder-badge"style="background:rgba(239,68,68,.08);color:var(--stop)">CALL OI</span>';
          if (row.is_spot) badgeHtml +='<span class="ladder-badge"style="background:var(--spark);color:#fff">ATM SPOT</span>';
          if (row.is_prior_high) badgeHtml +='<span class="ladder-badge">PRIOR HIGH</span>';
          if (row.is_prior_low) badgeHtml +='<span class="ladder-badge">PRIOR LOW</span>';
          if (row.is_prior_close) badgeHtml +='<span class="ladder-badge">PRIOR CLOSE</span>';
          if (row.is_structural_overlap) badgeHtml +='<span class="ladder-badge"style="background:rgba(245,158,11,.18);color:var(--warn)">OVERLAP</span>';
          if (row.is_vpoc) badgeHtml +='<span class="ladder-badge"style="background:rgba(107,140,255,.12);color:var(--spark)">VPOC</span>';
          if (row.is_supply) badgeHtml +='<span class="ladder-badge"style="background:rgba(239,68,68,.12);color:var(--stop)">SUPPLY</span>';
          if (row.is_demand) badgeHtml +='<span class="ladder-badge"style="background:rgba(34,197,94,.12);color:var(--go)">DEMAND</span>';
          const doiText = (row.call_doi == null && row.put_doi == null)
            ? "—"
            : `${row.call_doi == null ? "—": (row.call_doi >0 ? "+": "") + Number(row.call_doi).toLocaleString( "en-IN")} / ${row.put_doi == null ? "—": (row.put_doi >0 ? "+": "") + Number(row.put_doi).toLocaleString( "en-IN")}`;
          const netDex = Number(row.net_dex || 0);
          const dexText =`${netDex >= 0 ? "+": ""}${netDex.toLocaleString( "en-IN")}`;

          tr.innerHTML =`
            <td>₹${row.strike.toLocaleString( "en-IN")}</td>
            <td>${badgeHtml || "—"}</td>
            <td style="color:var(--stop)">${row.call_gex.toLocaleString( "en-IN")}</td>
            <td style="color:var(--go)">${row.put_gex.toLocaleString( "en-IN")}</td>
            <td style="color:${row.net_gex >= 0 ? "var(--go)": "var(--stop)"}">${row.net_gex >= 0 ? "+": ""}${row.net_gex.toLocaleString( "en-IN")}</td>
            <td style="color:${netDex >= 0 ? "var(--go)": "var(--stop)"};font-family:var(--mono)">${dexText}</td>
            <td style="font-family:var(--mono)">${doiText}</td>
`;
          tbody.appendChild(tr);
        });
      }

      const oi = data.standing_oi || {};
      const fmtCentre = (v) =>(v == null || v === ""? "—": `₹${Number(v).toLocaleString( "en-IN", { maximumFractionDigits: 1 })}`);
      const putOiEl = document.getElementById( "standing-oi-put");
      const callOiEl = document.getElementById( "standing-oi-call");
      const oiNoteEl = document.getElementById( "standing-oi-note");
      if (putOiEl) {
        putOiEl.textContent = fmtCentre(oi.put_centre);
        if (oi.put_top) putOiEl.textContent +=` · largest ${fmtCentre(oi.put_top)}`;
      }
      if (callOiEl) {
        callOiEl.textContent = fmtCentre(oi.call_centre);
        if (oi.call_top) callOiEl.textContent +=` · largest ${fmtCentre(oi.call_top)}`;
      }
      if (oiNoteEl) oiNoteEl.textContent = oi.note || "";

      // Active Cockpit Recommendations (Pinned + Fresh within 10m)
      const pinnedContainer = document.getElementById( "pinned-setups-container");
      const recCountEl = document.getElementById( "cockpit-rec-count");
      const recSubEl = document.getElementById( "cockpit-rec-subtitle");

      const recs = data.cockpit_recommendations || (data.pinned_setups || []).map((p) =>({
        ...p,
        is_pinned: true,
        is_fresh: false,
      }));
      const totalCards = data.total_cockpit_cards !== undefined ? data.total_cockpit_cards : recs.length;
      const pinnedCount = data.pinned_count !== undefined ? data.pinned_count : (data.pinned_setups ? data.pinned_setups.length : 0);
      const freshCount = data.fresh_count !== undefined ? data.fresh_count : 0;

      if (recCountEl) recCountEl.textContent = totalCards;
      if (recSubEl) {
        if (totalCards >0) {
          recSubEl.textContent = freshCount >0
            ? `${pinnedCount} Pinned · ${freshCount} Fresh (< 10m Flash)`
            : `${pinnedCount} Pinned Card${pinnedCount !== 1 ? "s": ""}`;
        } else {
          recSubEl.textContent ="Cockpit Watchlist · Preserved across scans";
        }
      }

      if (pinnedContainer) {
        if (totalCards === 0) {
          pinnedContainer.innerHTML =`
            <div style="background:var(--surface-2);border:1px dashed var(--line);border-radius:8px;padding:22px 20px;text-align:center;margin-bottom:14px">
              <div style="font-size:1.3rem;margin-bottom:6px"></div>
              <div style="font-weight:700;font-size:.84rem;color:var(--ink)">No Pinned or Fresh Setups in Cockpit</div>
              <div style="font-size:.76rem;color:var(--ink-mute);max-width:540px;margin:4px auto 0;line-height:1.4">
                Browse active Grade A+ setups in the <b>Trade Recommendations</b> tab and click <b>Pin Card</b>. Fresh recommendations generated within the last 10 minutes will also surface here automatically with a flashing <b style="color:var(--spark)">NEW</b> badge.
              </div>
            </div>
`;
        } else {
          const ceCards = recs.filter((r) =>String(r.side).toUpperCase() === "CE");
          const peCards = recs.filter((r) =>String(r.side).toUpperCase() === "PE");

          function renderCardItem(c) {
            const sideColor = String(c.side).toUpperCase() === "CE"? "var(--go)": "var(--stop)";
            const badgeHtml = c.is_fresh
              ? '<span style="background:var(--warn-bg);color:var(--warn);border:1px solid var(--warn);font-size:0.65rem;font-weight:800;padding:2px 6px;border-radius:4px;letter-spacing:0.04em">NEW (&lt; 10m)</span>'
              : '<span style="background:rgba(0,180,216,0.18);color:var(--spark);border:1px solid var(--spark);font-size:0.65rem;font-weight:800;padding:2px 6px;border-radius:4px;letter-spacing:0.04em">PINNED</span>';

            const ltp = Number(c.current_ltp || c.entry_ltp || c.initial_ltp || 0).toFixed(1);
            const entryLtp = Number(c.entry_ltp || c.initial_ltp || ltp).toFixed(1);
            const t1 = Number(c.target_1 || 0).toFixed(1);
            const t2 = Number(c.target_2 || 0).toFixed(1);
            const sl = Number(c.stop_loss || 0).toFixed(1);
            const score = c.quality_score || c.current_score || c.initial_score || 85;
            const invalNum = Number(c.spot_invalidation || 0);

            if (!window._expandedCockpitCards) window._expandedCockpitCards = new Set();
            const isExpanded = window._expandedCockpitCards.has(c.rec_id);

            // MTM PnL
            const pnlPts = Number(c.pnl_pts != null ? c.pnl_pts : (Number(ltp) - Number(entryLtp))).toFixed(1);
            const pnlPct = Number(c.pnl_pct != null ? c.pnl_pct : (Number(entryLtp) >0 ? ((Number(ltp) - Number(entryLtp)) / Number(entryLtp)) * 100 : 0)).toFixed(1);
            const pnlColor = Number(pnlPts) >= 0 ? "var(--go)": "var(--stop)";
            const pnlSign = Number(pnlPts) >= 0 ? "+": "";

            // Position sizing
            const defaultLots = 1;
            const defaultQty = c.lot_size || (String(c.symbol).includes("SENSEX") ? 20 : (String(c.symbol).includes("BANKNIFTY") ? 30 : 65));
            const pos = c.pos_size || {
              suggested_lots: defaultLots,
              total_quantity: defaultQty,
              capital_outlay_inr: Math.round(Number(ltp) * defaultQty),
              portfolio_pct: 1.5,
              max_risk_inr: Math.round(Math.max(1, (Number(ltp) - Number(sl))) * defaultQty),
              target_1_pnl_inr: Math.round(Math.max(1, (Number(t1) - Number(ltp))) * defaultQty),
              target_2_pnl_inr: Math.round(Math.max(1, (Number(t2) - Number(ltp))) * defaultQty),
              sizing_rationale: "Default 1.5% capital risk allocation",
            };

            // Defined-risk spread alternative
            let spreadBoxHtml ="";
            if (c.spread_alternative) {
              const sp = c.spread_alternative;
              const maxProfitPts = sp.max_profit != null ? sp.max_profit : (sp.max_profit_pts || 0);
              const maxLossPts = sp.max_loss != null ? sp.max_loss : (sp.max_loss_pts || 0);
              const maxProfitInr = sp.max_profit_inr != null ? sp.max_profit_inr : Math.round(maxProfitPts * pos.total_quantity);
              const maxLossInr = sp.max_loss_inr != null ? sp.max_loss_inr : Math.round(maxLossPts * pos.total_quantity);
              const beSpot = sp.breakeven_spot != null ? sp.breakeven_spot : (sp.breakeven || 0);
              const netDebit = sp.net_debit != null ? sp.net_debit : (sp.net_cost || 0);

              spreadBoxHtml =`
                <div style="background:rgba(107,140,255,0.06);border:1px solid rgba(107,140,255,0.25);border-radius:6px;padding:8px 12px;margin:8px 0;font-size:0.74rem">
                  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
                    <span style="font-weight:800;color:var(--spark)">Defined-Risk Spread: ${sp.spread_name || "Debit Vertical"}</span>
                    <span style="font-family:var(--mono);color:var(--ink-mute)">Net Debit: ₹${Number(netDebit).toFixed(1)}</span>
                  </div>
                  <div style="display:flex;justify-content:space-between;font-family:var(--mono);color:var(--ink)">
                    <span>Max Gain: <b style="color:var(--go)">+₹${Number(maxProfitInr).toLocaleString( "en-IN")} (+${Number(maxProfitPts).toFixed(1)} pts)</b></span>
                    <span>Max Risk: <b style="color:var(--stop)">-₹${Number(maxLossInr).toLocaleString( "en-IN")} (-${Number(maxLossPts).toFixed(1)} pts)</b></span>
                    <span>Breakeven: <b>₹${Number(beSpot).toLocaleString( "en-IN", { minimumFractionDigits: 1 })}</b></span>
                  </div>
                </div>
`;
            }

            // Invalidation & Trigger details
            const entryTrigger = c.entry_trigger || "Microstructure institutional orderflow alignment";
            const invalText = c.spot_invalidation_text || (invalNum >0 ? `Spot breaches invalidation strike ₹${invalNum.toLocaleString( "en-IN")}`: "Defined stop breach");
            const invalBuffer = Number(c.inval_buffer != null ? c.inval_buffer : 0);
            const invalBreached = Boolean(c.inval_breached);
            const invalStatusHtml = invalBreached
              ? `<span style="font-size:0.7rem;font-weight:750;color:var(--stop)">INVALIDATED (-${Math.abs(invalBuffer).toFixed(0)} pts)</span>`
              : `<span style="font-size:0.7rem;font-weight:750;color:var(--go)">Active (+${invalBuffer.toFixed(0)} pts buffer)</span>`;

            // State Machine badge
            const stCode = (c.latch_state || "ACTIVE").toUpperCase();
            let stateBadgeHtml ="";
            if (stCode === "ACTIVE" || stCode === "LATCHED") {
              stateBadgeHtml =`<span style="background:rgba(34,197,94,.15);color:var(--go);border:1px solid rgba(34,197,94,.4);padding:2px 7px;border-radius:4px;font-size:0.68rem;font-weight:800">LATCHED</span>`;
            } else if (stCode === "TARGET_HIT") {
              stateBadgeHtml =`<span style="background:rgba(34,197,94,.15);color:var(--go);border:1px solid rgba(34,197,94,.4);padding:2px 7px;border-radius:4px;font-size:0.68rem;font-weight:800">TARGET HIT</span>`;
            } else if (stCode === "INVALIDATED") {
              stateBadgeHtml =`<span style="background:rgba(239,68,68,.15);color:var(--stop);border:1px solid rgba(239,68,68,.4);padding:2px 7px;border-radius:4px;font-size:0.68rem;font-weight:800">INVALIDATED</span>`;
            } else {
              stateBadgeHtml =`<span style="background:rgba(107,140,255,.15);color:var(--spark);border:1px solid rgba(107,140,255,.4);padding:2px 7px;border-radius:4px;font-size:0.68rem;font-weight:800">QUALIFIED</span>`;
            }

            // Probabilities & Greeks — never invent 0.65 / 0.35 / 18.5 / ±0.50
            const pT1 = (c.p_touch_target_1 != null && Number(c.p_touch_target_1) >0)
              ? Math.round(Number(c.p_touch_target_1) * 100) : null;
            const pSl = (c.p_touch_sl != null && Number(c.p_touch_sl) >0)
              ? Math.round(Number(c.p_touch_sl) * 100) : null;
            const evPts = (c.net_ev_pts != null && Number.isFinite(Number(c.net_ev_pts)))
              ? Number(c.net_ev_pts).toFixed(1) : null;
            const deltaApprox = (c.delta_approx != null && Number.isFinite(Number(c.delta_approx)))
              ? Number(c.delta_approx).toFixed(2) : null;

            // Rationale & Tags
            const rationaleText = plainChrome(c.rationale) || c.rationale || "—";
            const tags = Array.isArray(c.catalyst_tags) ? c.catalyst_tags : [];
            const tagsHtml = tags.map((t) =>`<span style="font-size:0.68rem;background:var(--surface-3);color:var(--ink-mute);padding:2px 7px;border-radius:4px;border:1px solid var(--line)">${plainChrome(t) || t}</span>`).join( "");

            // Score trajectory
            let trajectoryHtml ="";
            if (Array.isArray(c.score_history) && c.score_history.length >1) {
              const histStr = c.score_history.map((s) =>`<b>${s.score != null ? s.score : s}</b>`).join(" → ");
              trajectoryHtml =`
                <div style="font-size:0.68rem;color:var(--ink-mute);background:var(--surface-3);padding:4px 8px;border-radius:4px;margin-top:6px;display:flex;justify-content:space-between">
                  <span>Score Trajectory: ${histStr}</span>
                  <span style="color:var(--go);font-weight:750">● Momentum Confirmed</span>
                </div>
`;
            }

            const pinBtnHtml = c.is_pinned
              ? `<button class="btn btn-secondary"onclick="event.stopPropagation();window.unpinCard( '${c.rec_id}')"style="font-size:0.70rem;padding:3px 7px">Pinned (Remove)</button>`
              : `<button class="btn btn-secondary"onclick="event.stopPropagation();window.toggleBookmark( '${c.rec_id}')"style="font-size:0.70rem;padding:3px 7px">Pin Card</button>`;

            const execBtnHtml =`<button class="btn btn-primary"onclick="event.stopPropagation();window.executePaperTrade( '${c.rec_id}', '${c.option_symbol || ""}', ${c.strike}, '${c.side}', ${Number(ltp)}, ${pos.suggested_lots})"style="font-size:0.70rem;padding:3px 9px">Execute</button>`;

            return`
              <div id="cockpit-card-${c.rec_id}"class="cockpit-rec-card ${isExpanded ? "is-expanded": ""}">
                <!-- Mini Card Header (Clickable to Toggle) -->
                <div class="cockpit-card-mini-header"onclick="window.toggleCockpitCardDetails( '${c.rec_id}')"title="Click to expand/collapse full strategy details">
                  <div style="display:flex;align-items:center;gap:6px">
                    ${badgeHtml}
                    <b style="color:${sideColor};font-size:0.88rem">${plainChrome(c.option_symbol) || (c.symbol + " " + c.strike + " " + c.side)}</b>
                    <span style="font-size:0.68rem;background:var(--surface-3);color:var(--spark);padding:2px 6px;border-radius:4px;font-weight:750">${plainChrome(c.play_badge) || "STRATEGY"}</span>
                  </div>
                  <div style="display:flex;align-items:center;gap:8px">
                    <span style="font-size:0.74rem;color:var(--ink-mute)">Score: <b style="color:var(--spark)">${score}/100</b></span>
                    <span id="cockpit-card-chevron-${c.rec_id}"style="font-size:0.72rem;color:var(--spark);font-weight:700">${isExpanded ? "▲": "▼"}</span>
                  </div>
                </div>

                <!-- Mini Key Metrics Strip (LTP, T1, SL, Invalidation) -->
                <div class="cockpit-card-mini-strip"onclick="window.toggleCockpitCardDetails( '${c.rec_id}')"title="Click to view full card details">
                  <span>LTP: <b id="cockpit-rec-ltp-${c.rec_id}"style="color:var(--ink)">₹${ltp}</b></span>
                  <span>T1: <b id="cockpit-rec-t1-${c.rec_id}"style="color:var(--go)">₹${t1}</b></span>
                  <span>SL: <b id="cockpit-rec-sl-${c.rec_id}"style="color:var(--stop)">₹${sl}</b></span>
                  ${invalNum >0 ? `<span>Inval: <b id="cockpit-rec-inval-${c.rec_id}"style="color:var(--stop)">₹${invalNum.toFixed(0)}</b></span>`: ""}
                </div>

                <!-- Action Controls Strip for Mini Card -->
                <div class="cockpit-card-mini-actions">
                  <span id="cockpit-card-toggle-text-${c.rec_id}"onclick="window.toggleCockpitCardDetails( '${c.rec_id}')"style="font-size:0.72rem;font-weight:750;color:var(--spark);cursor:pointer;display:inline-flex;align-items:center;gap:4px">
                    ${isExpanded ? "▲ Hide Full Details": "▼ View Full Card Details"}
                  </span>
                  <div style="display:flex;gap:6px">
                    ${pinBtnHtml}
                    ${execBtnHtml}
                  </div>
                </div>

                <!-- Full Card Details (Expanded On Click) -->
                <div id="cockpit-card-full-${c.rec_id}"class="cockpit-card-full-body"style="display:${isExpanded ? "block": "none"}">
                  <!-- Expanded Header Row -->
                  <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;flex-wrap:wrap;gap:6px">
                    <div style="display:flex;align-items:center;gap:6px">
                      <span class="rec-counter-chip"style="font-size:0.70rem;padding:2px 6px">${plainChrome(c.active_label) || "Active"}</span>
                      ${stateBadgeHtml}
                      <span style="font-size:0.74rem;font-weight:750;color:${c.conviction_color || "var(--spark)"}">
                        Score ${score}/100 (${c.conviction_label || "Active Thesis"})
                      </span>
                    </div>
                    <span style="font-size:0.74rem;color:var(--ink-mute)">R:R <b>${c.risk_reward_ratio || "—"}</b></span>
                  </div>

                  <!-- Expanded LTP & MTM Strip -->
                  <div class="rec-ltp-block"style="margin-bottom:8px">
                    <span id="cockpit-rec-ltp-full-${c.rec_id}"class="rec-ltp-large"style="color:var(--ink);font-size:1.3rem">₹${ltp}</span>
                    <span style="font-size:0.70rem;background:var(--spark-bg);color:${c.is_ws_live ? "var(--spark)": "var(--ink-mute)"};padding:2px 6px;border-radius:4px;font-family:var(--mono);font-weight:700">${c.is_ws_live ? "WS 0ms": "MTM"}</span>
                    <span style="font-size:0.70rem;background:var(--surface-3);color:var(--ink-mute);padding:2px 6px;border-radius:4px;font-family:var(--mono)">Entry: ₹${entryLtp}</span>
                    <span id="cockpit-rec-mtm-${c.rec_id}"style="font-size:0.70rem;font-weight:750;font-family:var(--mono);color:${pnlColor}">
                      MTM: ${pnlSign}₹${pnlPts} (${pnlSign}${pnlPct}%)
                    </span>
                    <span style="font-size:0.70rem;background:rgba(34,197,94,.1);color:var(--go);padding:2px 6px;border-radius:4px;font-family:var(--mono)">T1: ₹${t1}</span>
                    ${Number(t2) >0 ? `<span style="font-size:0.70rem;background:rgba(34,197,94,.1);color:var(--go);padding:2px 6px;border-radius:4px;font-family:var(--mono)">T2: ₹${t2}</span>`: ""}
                    <span style="font-size:0.70rem;background:rgba(239,68,68,.1);color:var(--stop);padding:2px 6px;border-radius:4px;font-family:var(--mono)">SL: ₹${sl}</span>
                  </div>

                  <!-- Position Sizing Outlay Strip -->
                  <div style="background:var(--surface-3);border:1px solid var(--line);border-radius:6px;padding:7px 10px;margin:8px 0;font-size:0.74rem;display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px">
                    <span><b>${pos.suggested_lots} Lots</b> (${pos.total_quantity} Qty) · Outlay: <b>₹${Number(pos.capital_outlay_inr).toLocaleString( "en-IN")}</b> (${Number(pos.portfolio_pct).toFixed(1)}% Port)</span>
                    <span style="color:var(--ink-mute)">${pos.sizing_rationale}</span>
                  </div>

                  <!-- Trigger & Spot Invalidation Box -->
                  <div style="background:rgba(0,0,0,0.22);border:1px solid var(--line);border-radius:6px;padding:8px 10px;margin:8px 0;font-size:0.76rem">
                    <div><b>Trigger:</b>${entryTrigger}</div>
                    <div style="margin-top:6px;padding-top:6px;border-top:1px dashed var(--line);display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:4px">
                      <span style="color:var(--stop)"><b>Spot Invalidation:</b>₹${invalNum >0 ? invalNum.toLocaleString( "en-IN") : "—"} — ${invalText}${spotTargetBesideInval(c)}</span>
                      ${invalStatusHtml}
                    </div>
                  </div>

                  <!-- Key Levels 4-Grid -->
                  <div class="rec-levels-grid"style="padding:8px 10px;margin:8px 0">
                    <div class="rec-lvl-item">
                      <small>Spot Inval / SL</small>
                      <b style="color:var(--stop)">₹${invalNum >0 ? invalNum.toLocaleString( "en-IN") : sl}</b>
                      <span style="font-size:0.66rem;color:var(--stop)">Max Risk -₹${Number(pos.max_risk_inr).toLocaleString( "en-IN")}</span>
                    </div>
                    <div class="rec-lvl-item">
                      <small>Target 1</small>
                      <b style="color:var(--go)">₹${t1}</b>
                      <span style="font-size:0.66rem;color:var(--go)">+₹${Number(pos.target_1_pnl_inr).toLocaleString( "en-IN")}</span>
                    </div>
                    <div class="rec-lvl-item">
                      <small>Target 2</small>
                      <b style="color:var(--go)">₹${t2}</b>
                      <span style="font-size:0.66rem;color:var(--go)">+₹${Number(pos.target_2_pnl_inr).toLocaleString( "en-IN")}</span>
                    </div>
                    <div class="rec-lvl-item">
                      <small>Risk : Reward</small>
                      <b style="color:var(--spark)">${c.risk_reward_ratio || "1 : 2.5"}</b>
                      <span style="font-size:0.66rem;color:var(--ink-mute)">Quality ${score}/100</span>
                    </div>
                  </div>

                  ${spreadBoxHtml}

                  <!-- Probabilities & Delta Strip -->
                  <div style="display:flex;justify-content:space-between;font-size:0.72rem;color:var(--ink-mute);font-family:var(--mono);background:var(--surface-3);padding:5px 8px;border-radius:4px;margin:6px 0">
                    <span>P(T1): <b style="color:var(--go)">${pT1 != null ? pT1 +"%": "—"}</b> ·  P(SL): <b style="color:var(--stop)">${pSl != null ? pSl +"%": "—"}</b></span>
                    <span>EV: <b style="color:var(--go)">${evPts != null ? "+"+ evPts +"pts": "—"}</b> ·  Δ ~${deltaApprox != null ? deltaApprox : "—"}</span>
                  </div>

                  <!-- Institutional Setup Narrative & Catalyst Tags -->
                  <div style="font-size:0.76rem;color:var(--ink-mute);margin:6px 0">${rationaleText}</div>
                  ${tags.length >0 ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin:6px 0">${tagsHtml}</div>`: ""}

                  ${trajectoryHtml}

                  <!-- Expanded Action Buttons -->
                  <div style="display:flex;justify-content:space-between;align-items:center;margin-top:10px;padding-top:8px;border-top:1px dashed var(--line);gap:6px">
                    <button class="btn btn-secondary"onclick="window.toggleCockpitCardDetails( '${c.rec_id}')"style="font-size:0.70rem;padding:4px 9px">
                      ▲ Collapse Card
                    </button>
                    <button class="btn btn-primary"onclick="window.executePaperTrade( '${c.rec_id}', '${c.option_symbol || ""}', ${c.strike}, '${c.side}', ${Number(ltp)}, ${pos.suggested_lots})"style="font-size:0.70rem;padding:4px 12px">
                       Paper-Trade ${pos.suggested_lots} Lots (₹${Number(pos.capital_outlay_inr).toLocaleString( "en-IN")})
                    </button>
                  </div>
                </div>
              </div>
`;
          }

          pinnedContainer.innerHTML =`
            <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(280px, 1fr));gap:12px">
              <div>
                <div style="font-size:0.75rem;font-weight:750;color:var(--go);margin-bottom:6px;display:flex;justify-content:space-between">
                  <span>CALL SETUPS (${ceCards.length})</span>
                </div>
                ${ceCards.length >0 ? ceCards.map(renderCardItem).join( "") : '<div style="font-size:0.75rem;color:var(--ink-mute);padding:8px">No active Call setups</div>'}
              </div>
              <div>
                <div style="font-size:0.75rem;font-weight:750;color:var(--stop);margin-bottom:6px;display:flex;justify-content:space-between">
                  <span>PUT SETUPS (${peCards.length})</span>
                </div>
                ${peCards.length >0 ? peCards.map(renderCardItem).join( "") : '<div style="font-size:0.75rem;color:var(--ink-mute);padding:8px">No active Put setups</div>'}
              </div>
            </div>
`;
        }
      }

      // Update the alert tape message
      updateMarketAlertTape(data);

      // Session commentary mini-card (non-blocking; own fetch/TTL on the API).
      refreshCockpitCommentaryMini(requestedSym);
    } catch (e) {
      console.error( "Error loading cockpit: ", e);
    } finally {
      _inflightPolls.cockpit = false;
      if (_pendingReload.cockpit) {
        _pendingReload.cockpit = false;
        queueMicrotask(() =>loadCockpit());
      }
    }
  }

  function _commMiniEscape(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .split( '"').join( "&quot;");
  }

  function _commMiniTimeShort(timeStr) {
    const raw = String(timeStr || "");
    //"16-12-2026 11:31:25 IST"→"11:31"
    const m = raw.match(/(\d{1,2}:\d{2})(?::\d{2})?/);
    return m ? m[1] : raw.slice(0, 5) || "--:--";
  }

  function _commMiniBodySnippet(body, limit) {
    const raw = String(body || "").replace(/\s+/g, " ").trim();
    if (!raw) return"";
    const cap = Number(limit) >0 ? Number(limit) : 140;
    if (raw.length <= cap) return raw;
    const cut = raw.slice(0, cap);
    const at = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("; "), cut.lastIndexOf(", "), cut.lastIndexOf(" "));
    const head = (at >= 60 ? cut.slice(0, at) : cut).trim().replace(/[.,;:]+$/, "");
    return`${head}…`;
  }

  function paintCockpitCommentaryMini(data) {
    const list = document.getElementById( "cockpit-comm-mini-list");
    if (!list) return;

    const cards = ((data && (data.cards || data.entries)) || []).filter((c) =>!c.is_placeholder);
    if (!cards.length) {
      list.innerHTML ='<div class="cockpit-comm-mini-empty">No session notes yet.</div>';
      return;
    }

    const lineHtml = (c) => {
      const t = _commMiniTimeShort(c.time_str || c.time || "");
      const head = plainChrome(c.headline || c.topic) || "—";
      // Stored narrator prose (GenAI rewrite when verified; else template). No new LLM call on poll.
      const snippet = _commMiniBodySnippet(plainChrome(c.body) || c.body, 140);
      const src = String(c.text_source || "heuristic").toLowerCase();
      const isGenai = src === "genai" || c.template_fallback === false;
      const model = c.llm_model ? ` · ${_commMiniEscape(c.llm_model)}`: "";
      const badge =`<span class="session-read-llm-source cockpit-comm-mini-src${isGenai ? "is-genai": ""}"title="Story prose source">${isGenai ? `GenAI${model}`: "Heuristic"}</span>`;
      const bodyHtml = snippet
        ? `<div class="cockpit-comm-mini-body">${_commMiniEscape(snippet)}</div>`
        : "";
      return`<div class="cockpit-comm-mini-line"><span class="cockpit-comm-mini-time">${_commMiniEscape(t)}</span><div class="cockpit-comm-mini-main"><div class="cockpit-comm-mini-top"><span class="cockpit-comm-mini-text">${_commMiniEscape(head)}</span>${badge}</div>${bodyHtml}</div></div>`;
    };

    // API is newest-first — keep that so the latest notes fill the viewport; scroll for older.
    list.innerHTML = cards.map(lineHtml).join( "");
    list.scrollTop = 0;
  }

  async function refreshCockpitCommentaryMini(symbol) {
    const list = document.getElementById( "cockpit-comm-mini-list");
    if (!list) return;
    const sym = String(symbol || state.symbol || "NIFTY").toUpperCase();
    try {
      const res = await fetch( `/api/session-commentary?symbol=${encodeURIComponent(sym)}&window=1D`);
      const data = await res.json().catch(() =>null);
      if (!res.ok || !data) {
        if (!list.innerHTML) {
          list.innerHTML ='<div class="cockpit-comm-mini-empty">Commentary unavailable.</div>';
        }
        return;
      }
      if (String(state.symbol || "").toUpperCase() !== sym) return;
      paintCockpitCommentaryMini(data);
    } catch (e) {
      if (!list.innerHTML) {
        list.innerHTML ='<div class="cockpit-comm-mini-empty">Commentary unavailable.</div>';
      }
    }
  }

  // -------------------------------------------------------------------------
  // Cockpit TradingView Live Chart Module (Selected Index, 1m, 5min, 15m)
  // -------------------------------------------------------------------------
  const cockpitChartState = {
    symbol: "NIFTY",
    timeframe: "5m", //"1m"|"5m"|"15m"
    engine: "gex_canvas", //"gex_canvas"(TV Lightweight Canvas with Live Dhan Ticks) |"tv_widget"
    height: 520,
    cw: 0,
    pw: 0,
    flip: 0,
    structuralEcho: {},
    dragInitialized: false,
  };

  let cockpitGexChart = null;
  let cockpitCandleSeries = null;
  let cockpitVwapSeries = null;
  let cockpitUp1Series = null;
  let cockpitDn1Series = null;
  let cockpitEma9Series = null;
  let cockpitEma21Series = null;
  let cockpitDeltaSeries = null;
  let cockpitCwLine = null;
  let cockpitPwLine = null;
  let cockpitFlipLine = null;
  let cockpitDexFlipLine = null;
  let cockpitPdhLine = null;
  let cockpitPdlLine = null;
  let cockpitPocLine = null;
  let cockpitVpocLine = null;
  let cockpitSupplyLine = null;
  let cockpitDemandLine = null;

  function updateCockpitChart(data) {
    if (data && data.kpis) {
      cockpitChartState.cw = Number(data.kpis.call_wall ? data.kpis.call_wall.val : 0) || 0;
      cockpitChartState.pw = Number(data.kpis.put_wall ? data.kpis.put_wall.val : 0) || 0;
      cockpitChartState.flip = Number(data.kpis.gamma_flip ? data.kpis.gamma_flip.val : 0) || 0;

      const cwEl = document.getElementById( "cockpit-legend-cw-val");
      const pwEl = document.getElementById( "cockpit-legend-pw-val");
      const flipEl = document.getElementById( "cockpit-legend-flip-val");
      if (cwEl) cwEl.textContent = cockpitChartState.cw ? `₹${cockpitChartState.cw.toLocaleString( "en-IN")}`: "--";
      if (pwEl) pwEl.textContent = cockpitChartState.pw ? `₹${cockpitChartState.pw.toLocaleString( "en-IN")}`: "--";
      if (flipEl) flipEl.textContent = cockpitChartState.flip ? `₹${cockpitChartState.flip.toLocaleString( "en-IN")}`: "--";
    }

    renderCockpitChart(state.symbol, cockpitChartState.timeframe, cockpitChartState.engine);
  }

  function renderCockpitChart(symbol, tf) {
    cockpitChartState.symbol = (symbol || state.symbol || "NIFTY").toUpperCase();
    cockpitChartState.timeframe = tf || cockpitChartState.timeframe || "5m";
    cockpitChartState.engine ="gex_canvas";

    const symBadge = document.getElementById( "cockpit-chart-symbol-badge");
    if (symBadge) symBadge.textContent = cockpitChartState.symbol;

    const chlSym = document.getElementById( "chl-sym");
    if (chlSym) chlSym.textContent = cockpitChartState.symbol;

    const openKnown = typeof state.isMarketOpen === "boolean";
    const isClosed = state.isMarketOpen === false || state.market_state === "CLOSED";
    const tfBadge = document.getElementById( "cockpit-chart-badge");
    if (tfBadge) {
      const tfName = cockpitChartState.timeframe === "5m"? "5min": cockpitChartState.timeframe;
      tfBadge.textContent = !openKnown && state.market_state !== "CLOSED"
        ? `${tfName} · —`
        : (isClosed ? `${tfName} · EOD (CLOSED)`: `${tfName} · LIVE`);
      tfBadge.style.color = isClosed || !openKnown ? "var(--ink-mute)": "var(--go)";
      tfBadge.style.borderColor = isClosed || !openKnown ? "var(--line)": "rgba(34, 197, 94, 0.4)";
    }

    const symTag = document.getElementById( "legend-sym-tag");
    if (symTag) symTag.textContent =`INDEX: ${cockpitChartState.symbol}`;

    const tfTag = document.getElementById( "legend-tf-tag");
    if (tfTag) tfTag.textContent =`Timeframe: ${cockpitChartState.timeframe === "5m"? "5min": cockpitChartState.timeframe}`;

    // Update Timeframe button active states
    [ "1m", "5m", "15m"].forEach((t) => {
      const btn = document.getElementById( `btn-cockpit-tf-${t}`);
      if (btn) {
        btn.className = t === cockpitChartState.timeframe ? "btn btn-primary": "btn btn-secondary";
      }
    });

    const gexContainer = document.getElementById( "cockpit-gex-canvas-container");
    const hoverHud = document.getElementById( "cockpit-hover-legend");
    if (gexContainer) gexContainer.style.display ="block";
    if (hoverHud) hoverHud.style.display ="flex";

    loadCockpitGexCanvas(cockpitChartState.symbol, cockpitChartState.timeframe);
    initCockpitChartDragHandle();
  }

  function renderTradingViewWidget(symbol, tf) {
    const mount = document.getElementById( "cockpit-tv-widget-container");
    if (!mount) return;
    mount.innerHTML ="";

    const tvSymbol = symbol === "SENSEX"? "BSE:SENSEX": `NSE:${symbol}`;
    const intervalMap = { "1m": "1", "5m": "5", "15m": "15"};
    const interval = intervalMap[tf] || "5";

    const tvMountId ="tv_chart_container_"+ Math.random().toString(36).substring(7);
    const wrapper = document.createElement( "div");
    wrapper.id = tvMountId;
    wrapper.style.width ="100%";
    wrapper.style.height ="100%";
    mount.appendChild(wrapper);

    const isLight = resolveThemeAlias(state.theme) === "light";
    const tvTheme = isLight ? "light": "dark";
    const tvBg = chartWell();
    const tvGrid = chartGrid();

    if (typeof TradingView !== "undefined" && TradingView.widget) {
      try {
        new TradingView.widget({
          autosize: true,
          symbol: tvSymbol,
          interval: interval,
          timezone: "Asia/Kolkata",
          theme: tvTheme,
          style: "1",
          locale: "en",
          toolbar_bg: tvBg,
          enable_publishing: false,
          allow_symbol_change: false, // Strict symbol binding to selected index
          container_id: tvMountId,
          hide_side_toolbar: false,
          withdateranges: true,
          save_image: false,
          backgroundColor: tvBg,
          gridColor: tvGrid,
        });
        return;
      } catch (err) {
        console.warn( "TradingView widget constructor failed, using embed iframe fallback: ", err);
      }
    }

    wrapper.innerHTML =`<iframe src="https://s.tradingview.com/widgetembed/?symbol=${encodeURIComponent(tvSymbol)}&interval=${interval}&theme=${tvTheme}&style=1&timezone=Asia%2FKolkata&locale=en"style="width:100%;height:100%;border:none;border-radius:6px"allowfullscreen></iframe>`;
  }

  async function loadCockpitGexCanvas(symbol, tf) {
    const mount = document.getElementById( "cockpit-gex-canvas-container");
    if (!mount || !window.LightweightCharts) return;

    const targetSym = (symbol || cockpitChartState.symbol || state.symbol || "NIFTY").toUpperCase();

    if (!cockpitGexChart) {
      mount.innerHTML ="";
      const isCanvasLight = resolveThemeAlias(state.theme) === "light";
      cockpitGexChart = window.LightweightCharts.createChart(mount, {
        width: mount.clientWidth || 850,
        height: cockpitChartState.height,
        layout: {
          background: { color: chartWell() },
          textColor: chartInk()
        },
        grid: {
          vertLines: { color: chartGrid() },
          horzLines: { color: chartGrid() }
        },
        crosshair: { mode: window.LightweightCharts.CrosshairMode.Normal },
        rightPriceScale: {
          borderColor: isCanvasLight ? "rgba(203, 213, 225, 0.8)": "rgba(51, 65, 85, 0.45)",
          autoScale: true,
          scaleMargins: { top: 0.08, bottom: 0.25 },
        },
        handleScale: {
          axisPressedMouseMove: { time: true, price: true },
          axisDoubleClickReset: { time: true, price: true },
          mouseWheel: true,
          pinch: true,
        },
        handleScroll: {
          mouseWheel: false, // Directly zoom candles with mouse wheel without needing Ctrl
          pressedMouseMove: true,
          horzTouchDrag: true,
          vertTouchDrag: true,
        },
        timeScale: {
          timeVisible: true,
          secondsVisible: false,
          borderColor: "rgba(51, 65, 85, 0.45)",
          barSpacing: 12,
          minBarSpacing: 3,
          rightOffset: 6,
        },
        localization: {
          timeFormatter: (ts) =>istChartStamp(ts) || String(ts),
        },
      });

      cockpitCandleSeries = cockpitGexChart.addCandlestickSeries({
        upColor: chartGo(),
        downColor: wallCallColor(),
        borderVisible: true,
        borderUpColor: chartGo(),
        borderDownColor: wallCallColor(),
        wickUpColor: chartGo(),
        wickDownColor: wallCallColor(),
        title: "Price",
        autoscaleInfoProvider: (original) => {
          const res = original();
          if (res !== null && res.priceRange) {
            let min = res.priceRange.minValue;
            let max = res.priceRange.maxValue;
            const range = Math.max(max - min, 20);
            const cw = cockpitChartState.cw || 0;
            const pw = cockpitChartState.pw || 0;
            // Expand to include Call Wall / Put Wall if reasonably close, without crushing candle bodies
            if (cw >0 && cw >= min && cw <= max + range * 0.8) {
              max = Math.max(max, cw + 10);
            }
            if (pw >0 && pw <= max && pw >= min - range * 0.8) {
              min = Math.min(min, pw - 10);
            }
            return {
              priceRange: { minValue: min, maxValue: max },
              margins: res.margins,
            };
          }
          return res;
        },
      });

      cockpitVwapSeries = cockpitGexChart.addLineSeries({
        color: chartPurple(),
        lineWidth: 1.5,
        title: "VWAP",
      });

      cockpitUp1Series = cockpitGexChart.addLineSeries({
        color: chartPurple(),
        lineWidth: 1,
        lineStyle: window.LightweightCharts.LineStyle ? window.LightweightCharts.LineStyle.Dashed : 2,
        title: "+1σ",
      });

      cockpitDn1Series = cockpitGexChart.addLineSeries({
        color: chartPurple(),
        lineWidth: 1,
        lineStyle: window.LightweightCharts.LineStyle ? window.LightweightCharts.LineStyle.Dashed : 2,
        title: "-1σ",
      });

      cockpitEma9Series = cockpitGexChart.addLineSeries({
        color: chartWarn(),
        lineWidth: 2,
        title: "EMA 9",
      });

      cockpitEma21Series = cockpitGexChart.addLineSeries({
        color: chartSpark(),
        lineWidth: 2,
        title: "EMA 21",
      });

      cockpitDeltaSeries = cockpitGexChart.addHistogramSeries({
        priceFormat: { type: "volume"},
        priceScaleId: "cockpit_delta_scale",
        title: "Δ Vol",
      });
      cockpitGexChart.priceScale( "cockpit_delta_scale").applyOptions({
        scaleMargins: { top: 0.82, bottom: 0 },
      });

      // Crosshair move HUD
      cockpitGexChart.subscribeCrosshairMove((param) => {
        if (!param || !param.time || !param.seriesData) return;
        const c = param.seriesData.get(cockpitCandleSeries);
        const v = param.seriesData.get(cockpitVwapSeries);
        const d = param.seriesData.get(cockpitDeltaSeries);
        const e9 = param.seriesData.get(cockpitEma9Series);
        const e21 = param.seriesData.get(cockpitEma21Series);

        const chlTime = document.getElementById( "chl-time");
        const chlOhlc = document.getElementById( "chl-ohlc");
        const chlVwap = document.getElementById( "chl-vwap");
        const chlEma = document.getElementById( "chl-ema");
        const chlDelta = document.getElementById( "chl-delta");

        if (chlTime && param.time) {
          const ts = typeof param.time === "number"? param.time : param.time.timestamp;
          if (ts) {
            chlTime.textContent = istChartStamp(ts);
          }
        }
        if (chlOhlc && c) {
          chlOhlc.textContent =`O: ₹${c.open.toFixed(1)} H: ₹${c.high.toFixed(1)} L: ₹${c.low.toFixed(1)} C: ₹${c.close.toFixed(1)}`;
        }
        if (chlVwap && v) {
          chlVwap.textContent =`VWAP: ₹${v.value.toFixed(1)}`;
        }
        if (chlEma && e9 && e21) {
          chlEma.textContent =`EMA 9/21: ₹${e9.value.toFixed(1)} / ₹${e21.value.toFixed(1)}`;
        }
        if (chlDelta && d) {
          chlDelta.textContent =`Δ: ${(d.value || 0).toLocaleString( "en-IN")}`;
        }
      });

      window.addEventListener( "resize", () => {
        if (cockpitGexChart && mount) {
          cockpitGexChart.applyOptions({ width: mount.clientWidth });
        }
      });
    }

    try {
      const res = await fetch( `/api/sentinel-tape?symbol=${encodeURIComponent(targetSym)}&timeframe=${encodeURIComponent(tf)}`);
      const data = await res.json();

      // Guard against race conditions: only update series if still matching active symbol
      const currentActive = (cockpitChartState.symbol || state.symbol || "").toUpperCase();
      if (targetSym !== currentActive || (data.symbol && data.symbol.toUpperCase() !== currentActive)) {
        return;
      }

      const candles = (data.bars || []).map((b) =>({
        time: b.time,
        open: b.open,
        high: b.high,
        low: b.low,
        close: b.close,
      }));

      cockpitCandleSeries.setData(candles);
      if (candles.length >0) {
        cockpitChartState.currentBar = { ...candles[candles.length - 1] };
      }

      const vwapData = (data.bars || []).filter((b) =>b.vwap >0).map((b) =>({ time: b.time, value: b.vwap }));
      cockpitVwapSeries.setData(vwapData);

      const up1Data = (data.bars || []).filter((b) =>b.up1 >0).map((b) =>({ time: b.time, value: b.up1 }));
      cockpitUp1Series.setData(up1Data);

      const dn1Data = (data.bars || []).filter((b) =>b.dn1 >0).map((b) =>({ time: b.time, value: b.dn1 }));
      cockpitDn1Series.setData(dn1Data);

      function calcEMA(candlesArr, period) {
        if (!candlesArr || candlesArr.length === 0) return [];
        const k = 2.0 / (period + 1.0);
        let ema = candlesArr[0].close;
        const resArr = [];
        for (let i = 0; i < candlesArr.length; i++) {
          const c = candlesArr[i].close;
          ema = c * k + ema * (1.0 - k);
          resArr.push({ time: candlesArr[i].time, value: Math.round(ema * 100) / 100 });
        }
        return resArr;
      }

      cockpitEma9Series.setData(calcEMA(candles, 9));
      cockpitEma21Series.setData(calcEMA(candles, 21));

      const deltaData = (data.bars || []).map((b) =>({
        time: b.time,
        value: b.delta,
        color: b.delta >= 0 ? "rgba(16, 185, 129, 0.45)": "rgba(239, 68, 68, 0.45)",
      }));
      cockpitDeltaSeries.setData(deltaData);

      // GEX/DEX walls/flips + sparse structural echo (VPOC, S/D mids only)
      if (cockpitCwLine) cockpitCandleSeries.removePriceLine(cockpitCwLine);
      if (cockpitPwLine) cockpitCandleSeries.removePriceLine(cockpitPwLine);
      if (cockpitFlipLine) cockpitCandleSeries.removePriceLine(cockpitFlipLine);
      if (cockpitDexFlipLine) cockpitCandleSeries.removePriceLine(cockpitDexFlipLine);
      if (cockpitPdhLine) { cockpitCandleSeries.removePriceLine(cockpitPdhLine); cockpitPdhLine = null; }
      if (cockpitPdlLine) { cockpitCandleSeries.removePriceLine(cockpitPdlLine); cockpitPdlLine = null; }
      if (cockpitPocLine) { cockpitCandleSeries.removePriceLine(cockpitPocLine); cockpitPocLine = null; }
      if (cockpitVpocLine) cockpitCandleSeries.removePriceLine(cockpitVpocLine);
      if (cockpitSupplyLine) cockpitCandleSeries.removePriceLine(cockpitSupplyLine);
      if (cockpitDemandLine) cockpitCandleSeries.removePriceLine(cockpitDemandLine);
      cockpitCwLine = cockpitPwLine = cockpitFlipLine = cockpitDexFlipLine = null;
      cockpitVpocLine = cockpitSupplyLine = cockpitDemandLine = null;

      if (data.call_wall >0) {
        cockpitChartState.cw = data.call_wall;
        cockpitCwLine = cockpitCandleSeries.createPriceLine({
          price: data.call_wall,
          color: wallCallColor(),
          lineWidth: 2,
          lineStyle: 1,
          axisLabelVisible: true,
          title: "Call gamma",
        });
      }
      if (data.put_wall >0) {
        cockpitChartState.pw = data.put_wall;
        cockpitPwLine = cockpitCandleSeries.createPriceLine({
          price: data.put_wall,
          color: wallPutColor(),
          lineWidth: 2,
          lineStyle: 1,
          axisLabelVisible: true,
          title: "Put gamma",
        });
      }
      if (data.gamma_flip >0) {
        cockpitFlipLine = cockpitCandleSeries.createPriceLine({
          price: data.gamma_flip,
          color: chartWarn(),
          lineWidth: 1.5,
          lineStyle: 2,
          axisLabelVisible: true,
          title: "Gamma Flip",
        });
      }
      if (Number(data.dex_flip) >0) {
        cockpitDexFlipLine = cockpitCandleSeries.createPriceLine({
          price: Number(data.dex_flip),
          color: chartGo(),
          lineWidth: 1.5,
          lineStyle: 2,
          axisLabelVisible: true,
          title: "DEX Flip",
        });
      }
      const echo = cockpitChartState.structuralEcho || {};
      if (echo.vpoc >0) {
        cockpitVpocLine = cockpitCandleSeries.createPriceLine({
          price: echo.vpoc,
          color: chartSpark(),
          lineWidth: 1,
          lineStyle: 2,
          axisLabelVisible: true,
          title: "VPOC",
        });
      }
      if (echo.supply && echo.supply.mid >0) {
        cockpitSupplyLine = cockpitCandleSeries.createPriceLine({
          price: echo.supply.mid,
          color: wallCallColor(),
          lineWidth: 1,
          lineStyle: 3,
          axisLabelVisible: true,
          title: "Supply",
        });
      }
      if (echo.demand && echo.demand.mid >0) {
        cockpitDemandLine = cockpitCandleSeries.createPriceLine({
          price: echo.demand.mid,
          color: wallPutColor(),
          lineWidth: 1,
          lineStyle: 3,
          axisLabelVisible: true,
          title: "Demand",
        });
      }

      // Initial Render: Fit the most recent 65 candles at a bold, comfortable width instead of squishing all intraday bars
      const totalBars = candles.length;
      cockpitChartState.totalBars = totalBars;
      if (totalBars >0) {
        const visibleBars = Math.min(totalBars, 65);
        cockpitGexChart.timeScale().setVisibleLogicalRange({
          from: Math.max(0, totalBars - visibleBars),
          to: totalBars + 5,
        });
      } else {
        cockpitGexChart.timeScale().fitContent();
      }

      setTimeout(() => {
        if (cockpitGexChart && mount) {
          cockpitGexChart.applyOptions({ width: mount.clientWidth });
        }
      }, 50);
    } catch (err) {
      console.error( "Error loading Cockpit GEX Canvas: ", err);
    }
  }

  window.resetCockpitChartFit = function () {
    if (!cockpitGexChart) return;
    try {
      cockpitGexChart.priceScale( "right").applyOptions({ autoScale: true });
      const totalBars = cockpitChartState.totalBars || 65;
      const visibleBars = Math.min(totalBars, 65);
      cockpitGexChart.timeScale().setVisibleLogicalRange({
        from: Math.max(0, totalBars - visibleBars),
        to: totalBars + 5,
      });
    } catch (e) {
      if (cockpitGexChart) cockpitGexChart.timeScale().fitContent();
    }
  };

  window.switchCockpitTimeframe = function (tf) {
    cockpitChartState.timeframe = tf;
    renderCockpitChart(state.symbol, tf, cockpitChartState.engine);
  };

  window.switchCockpitChartEngine = function (engine) {
    cockpitChartState.engine = engine;
    renderCockpitChart(state.symbol, cockpitChartState.timeframe, engine);
  };

  window.setCockpitChartHeight = function (h) {
    cockpitChartState.height = h;
    const vp = document.getElementById( "cockpit-chart-viewport");
    if (vp) vp.style.height =`${h}px`;
    if (cockpitGexChart && cockpitChartState.engine === "gex_canvas") {
      cockpitGexChart.applyOptions({ height: h });
    }
  };

  window.toggleCockpitChartFullscreen = function () {
    const card = document.getElementById( "cockpit-tv-card");
    if (!card) return;
    if (!document.fullscreenElement) {
      card.requestFullscreen().catch(() => { });
    } else {
      if (document.exitFullscreen) document.exitFullscreen();
    }
  };

  window.openCockpitPopoutChart = function () {
    const sym = state.symbol || "NIFTY";
    const tf = cockpitChartState.timeframe || "5m";
    const engine ="gex_canvas";
    const url =`/chart/tradingview?symbol=${encodeURIComponent(sym)}&timeframe=${encodeURIComponent(tf)}&engine=${encodeURIComponent(engine)}`;
    window.open(url, "_blank", "width=1280,height=820,menubar=no,toolbar=no,location=no,status=no,resizable=yes");
  };

  function initCockpitChartDragHandle() {
    if (cockpitChartState.dragInitialized) return;
    const dragHandle = document.getElementById( "cockpit-chart-drag");
    const vp = document.getElementById( "cockpit-chart-viewport");
    if (!dragHandle || !vp) return;

    cockpitChartState.dragInitialized = true;
    let isDragging = false;
    let startY = 0;
    let startH = 0;

    dragHandle.addEventListener( "mousedown", (e) => {
      isDragging = true;
      startY = e.clientY;
      startH = vp.clientHeight;
      document.body.style.cursor ="ns-resize";
      e.preventDefault();
    });

    window.addEventListener( "mousemove", (e) => {
      if (!isDragging) return;
      const delta = e.clientY - startY;
      const newH = Math.max(340, Math.min(1000, startH + delta));
      window.setCockpitChartHeight(newH);
    });

    window.addEventListener( "mouseup", () => {
      if (isDragging) {
        isDragging = false;
        document.body.style.cursor ="";
      }
    });
  }

  // -------------------------------------------------------------------------
  // Alert tape: one plain sentence, the levels, and one next step.
  // -------------------------------------------------------------------------
  const TAPE_HOLD_MS = 75000;
  const TAPE_SIGNAL_MIN_SCORE = 70;
  // Soft floor for CONTINUATION_/CVD_DIVERGENCE_ in chase zones (2-week sample).
  const CHASE_TAPE_MIN_SCORE = 65;
  const TAPE_SIGNAL_MAX_AGE_S = 300;
  const CALL_CHASE_ZONES = { ABOVE_CALL_WALL: 1, ABOVE_MAGNET: 1, TEST_CALL: 1 };
  const PUT_CHASE_ZONES = { BELOW_PUT_WALL: 1, BELOW_MAGNET: 1, TEST_PUT: 1 };

  function isMomentumTapeType(type) {
    const t = String(type || "").toUpperCase();
    return t === "CONTINUATION_BULL" || t === "CONTINUATION_BEAR"
      || t === "CVD_DIVERGENCE_BULL" || t === "CVD_DIVERGENCE_BEAR";
  }

  function chaseSideForZone(zone) {
    const z = String(zone || "").toUpperCase();
    if (CALL_CHASE_ZONES[z]) return"CALL";
    if (PUT_CHASE_ZONES[z]) return"PUT";
    return"";
  }

  function tapeScoreFloorForZone(zone, type) {
    if (chaseSideForZone(zone) && isMomentumTapeType(type)) {
      return Math.min(TAPE_SIGNAL_MIN_SCORE, CHASE_TAPE_MIN_SCORE);
    }
    return TAPE_SIGNAL_MIN_SCORE;
  }

  function tapeInr(val) {
    return`₹${Math.round(Number(val) || 0).toLocaleString( "en-IN")}`;
  }

  function classifyTapeZone(spot, cw, pw, step) {
    spot = Number(spot) || 0;
    cw = Number(cw) || 0;
    pw = Number(pw) || 0;
    step = Math.max(Number(step) || 50, 1);
    if (spot <= 0) return { zone: "UNKNOWN", label: "No spot", through_pts: 0, step };
    const sameWall = cw >0 && pw >0 && Math.abs(cw - pw) <= Math.max(0.51, step * 0.01);
    if (sameWall) {
      const mag = cw;
      const dist = spot - mag;
      if (dist < -step) return { zone: "BELOW_MAGNET", through_pts: mag - spot, step, magnet: mag };
      if (dist >step) return { zone: "ABOVE_MAGNET", through_pts: spot - mag, step, magnet: mag };
      return { zone: "TEST_MAGNET", through_pts: Math.abs(dist), step, magnet: mag };
    }
    const oriented = cw >pw && pw >0;
    const crossed = pw >cw && cw >0;
    if (!crossed && pw >0 && spot <= pw - step) return { zone: "BELOW_PUT_WALL", through_pts: pw - spot, step };
    if (!crossed && cw >0 && spot >= cw + step) return { zone: "ABOVE_CALL_WALL", through_pts: spot - cw, step };
    if (oriented && (cw - pw) <= 2 * step && spot >pw && spot < cw) {
      return { zone: "PINNED", through_pts: 0, step };
    }
    let nearPut = pw >0 && Math.abs(spot - pw) <= step;
    const nearCall = cw >0 && Math.abs(spot - cw) <= step;
    if (nearPut && nearCall && Math.abs(spot - cw) < Math.abs(spot - pw)) nearPut = false;
    if (nearPut) return { zone: "TEST_PUT", through_pts: Math.abs(spot - pw), step };
    if (nearCall) return { zone: "TEST_CALL", through_pts: Math.abs(spot - cw), step };
    if (oriented && spot >pw && spot < cw) return { zone: "PINNED", through_pts: 0, step };
    return { zone: "UNSITUATED", through_pts: 0, step };
  }

  function tapeAlertEpoch(alert, nowTs) {
    if (!alert) return null;
    if (alert.ts != null && Number.isFinite(Number(alert.ts))) {
      let val = Number(alert.ts);
      if (val >1e12) val /= 1000;
      return val;
    }
    const clock = String(alert.time || "").trim().split(" ")[0];
    if (!clock || clock.split(":").length < 2) return null;
    const parts = clock.split(":");
    const now = new Date(nowTs * 1000);
    const ist = new Date(now.getTime() + (now.getTimezoneOffset() * 60000) + 19800000);
    ist.setHours(Number(parts[0]) || 0, Number(parts[1]) || 0, Number(parts[2]) || 0, 0);
    return ist.getTime() / 1000;
  }

  function pickFreshTapeSignal(alerts, nowTs, zone) {
    let best = null;
    let bestTs = -1;
    (alerts || []).forEach((alert) => {
      const status = String(alert.status || "NEW").toUpperCase();
      if (status === "FAILED" || status === "REPLACED") return;
      const floor = tapeScoreFloorForZone(zone, alert.type);
      if (Number(alert.score || 0) < floor) return;
      const ts = tapeAlertEpoch(alert, nowTs);
      if (ts == null) return;
      const age = nowTs - ts;
      if (age < 0 || age >TAPE_SIGNAL_MAX_AGE_S) return;
      if (ts >= bestTs) {
        bestTs = ts;
        best = Object.assign({}, alert, { _ts: ts, _age_s: age, _score_floor: floor });
      }
    });
    return best;
  }

  function patchCockpitDashFromTick(tick) {
    if (!state.lastCockpitDash || !tick) return;
    const tickSym = String(tick.symbol || "").toUpperCase();
    const dashSym = String(state.lastCockpitDash.symbol || state.symbol || "").toUpperCase();
    if (!tickSym || !dashSym || tickSym !== dashSym) return;
    const dash = state.lastCockpitDash;
    // Quote lane may refresh display spot. Walls/flip only update when the tick
    // carries a positive chain value (server omits SQLite stand-ins).
    if (tick.spot) dash.spot = tick.spot;
    if (tick.ist_time) dash.as_of_time = tick.ist_time;
    dash.kpis = dash.kpis || {};
    if (Number(tick.call_wall) >0) {
      dash.kpis.call_wall = Object.assign({}, dash.kpis.call_wall || {}, { val: Number(tick.call_wall) });
    }
    if (Number(tick.put_wall) >0) {
      dash.kpis.put_wall = Object.assign({}, dash.kpis.put_wall || {}, { val: Number(tick.put_wall) });
    }
    if (Number(tick.gamma_flip) >0) {
      dash.kpis.gamma_flip = Object.assign({}, dash.kpis.gamma_flip || {}, {
        val: Number(tick.gamma_flip),
        raw: Number(tick.gamma_flip),
      });
    }
    if (tick.is_market_open === false) dash.is_market_open = false;
    if (tick.is_market_open === true) dash.is_market_open = true;
  }

  function evaluateMarketAlertState(dash) {
    if (!dash || !dash.kpis) return null;
    const spot = Number(dash.spot || 0);
    if (spot <= 0) return null;

    const kpis = dash.kpis || {};
    const cw = Number(kpis.call_wall ? kpis.call_wall.val : 0);
    const pw = Number(kpis.put_wall ? kpis.put_wall.val : 0);
    const flip = Number((kpis.gamma_flip && (kpis.gamma_flip.raw !== undefined ? kpis.gamma_flip.raw : kpis.gamma_flip.val)) || dash.gamma_flip || 0);
    const step = Number(dash.strike_step || 50) || 50;
    const regime = String(kpis.regime ? kpis.regime.val : "NEUTRAL").toUpperCase();
    const blast = dash.gamma_blast || {};
    const blastScore = blastPrimaryScore(blast);
    const isExpiryBlast = blastSignalTrusted(blast);
    const isExpiryPin = !isExpiryBlast && (() => {
      const gb = blast || {};
      if (!gb.is_expiry || gb.spot_stalled) return false;
      if (!blastIsPin(gb)) return false;
      const score = Number(gb.score || 0);
      if (!(score >= 60)) return false;
      const rawState = String(gb.state || "").toUpperCase();
      const badge = String(gb.badge || "").toUpperCase();
      if (rawState !== "TRIGGERED" && !badge.includes("COMPRESS")) return false;
      if (gb.cover_known !== true && gb.cover_known !== 1 && gb.cover_known !== "1") return false;
      if (gb.primary_strike == null || gb.primary_strike === "") return false;
      if (gb.ignition_pts == null || gb.proximity_pts == null || gb.regime_pts == null) return false;
      return true;
    })();
    const breadth = dash.market_breadth || {};
    const adv = Number(breadth.advances || 0);
    const dec = Number(breadth.declines || 0);
    const nowTs = state.replayMode && Number.isFinite(state.replayAsOf) ? state.replayAsOf : Date.now() / 1000;

    const isClosed = dash.is_market_open === false || dash.market_state === "CLOSED";
    const isPreBell = Boolean(dash.is_pre_bell_ephemeral);
    const isMorning = dash.session_phase === "PRE_MARKET_SETUP" || Boolean(dash.is_morning_briefing);
    const rawClock = String(dash.as_of_time || "").trim();
    const todayIso = new Date().toLocaleDateString( "en-CA", { timeZone: "Asia/Kolkata"});
    const timeStr = /^\d{2}-\d{2}-\d{4}\s+\d{2}:\d{2}/.test(rawClock)
      ? (/\bIST\b/i.test(rawClock) ? rawClock : `${rawClock} IST`)
      : datedClock(
        rawClock || new Date().toLocaleTimeString( "en-GB", { hour12: false, timeZone: "Asia/Kolkata"}),
        todayIso,
      );
    const hmsOf = (text) => {
      const match = String(text || "").match(/(\d{2}:\d{2}:\d{2})/);
      return match ? match[1] : "";
    };
    const snapAsOf = String(dash.snapshot_as_of || "").trim();
    const geo = classifyTapeZone(spot, cw, pw, step);
    const zone = geo.zone;
    const nearFlip = flip >0 && Math.abs(spot - flip) <= step;
    const wallChase = (() => {
      // Prefer server-composed chase; else score dash.wall_events locally.
      if (dash.market_alert && dash.market_alert.wall_chase) {
        return {
          active: true,
          side: String(dash.market_alert.wall_chase_side || ""),
          n: Number(dash.market_alert.wall_chase_n || 0),
          window_s: 45 * 60,
        };
      }
      const kept = [];
      (dash.wall_events || []).forEach((ev) => {
        const kind = String(ev.kind || ev.tag || "").toUpperCase();
        const hl = String(ev.headline || "");
        const isWall = kind.includes("WALL_BREAK") || kind.includes("WALL_MIGRATION")
          || /broken|migrated/i.test(hl);
        if (!isWall) return;
        let ts = Number(ev.ts);
        if (!Number.isFinite(ts) && ev.timestamp) {
          const d = Date.parse(ev.timestamp);
          if (Number.isFinite(d)) ts = d / 1000;
        }
        if (!Number.isFinite(ts)) return;
        if (ts >1e12) ts /= 1000;
        const age = nowTs - ts;
        if (age < 0 || age >45 * 60) return;
        let side = String(ev.side || "").toUpperCase();
        if (side !== "CALL" && side !== "PUT") {
          if (/call/i.test(hl)) side ="CALL";
          else if (/put/i.test(hl)) side ="PUT";
          else return;
        }
        kept.push({ side, ts });
      });
      const counts = { CALL: 0, PUT: 0 };
      kept.forEach((e) => { counts[e.side] += 1; });
      const side = counts.CALL >= counts.PUT ? "CALL": "PUT";
      const n = counts[side];
      return { active: n >= 2, side: n >= 2 ? side : "", n, window_s: 45 * 60 };
    })();
    const sig = (isPreBell || isClosed) ? null : pickFreshTapeSignal(dash.orderflow_alerts, nowTs, zone);
    const pack = (fields) =>Object.assign({
      timestamp: timeStr,
      zone,
      through_pts: Math.round((geo.through_pts || 0) * 10) / 10,
      signal_type: (sig && sig.type) || "",
      signal_score: sig ? Number(sig.score || 0) : 0,
      wall_chase: Boolean(wallChase.active),
      wall_chase_side: wallChase.side || "",
      wall_chase_n: Number(wallChase.n || 0),
    }, fields);

    const bookLine = regime === "POSITIVE"
      ? "Call-heavy: calls hold more gamma."
      : regime === "NEGATIVE"
        ? "Put-heavy: puts hold more gamma."
        : "";
    const breadthLine = (adv || dec) ? `Breadth is ${adv} up and ${dec} down.`: "";
    const flipLine = !(flip >0)
      ? ""
      : nearFlip
        ? `The flip is ${tapeInr(flip)}, one strike from price.`
        : `The flip is ${tapeInr(flip)}.`;
    const snapClause = snapAsOf && hmsOf(snapAsOf) !== hmsOf(timeStr)
      ? `The gamma snapshot is from ${snapAsOf}.`
      : "";
    const say = (...parts) =>parts.map((p) =>String(p || "").trim()).filter(Boolean).join(" ");
    const signalLabel = (s) =>String((s && s.type) || "SIGNAL").replace(/_/g, " ");
    const signalSide = (s) => {
      if (!s) return"";
      const cat = String(s.category || "").toUpperCase();
      if (cat === "BULLISH") return"CALL";
      if (cat === "BEARISH") return"PUT";
      return"";
    };
    const DECISIVE = {
      BELOW_MAGNET: 1, ABOVE_MAGNET: 1, BELOW_PUT_WALL: 1,
      ABOVE_CALL_WALL: 1, TEST_PUT: 1, TEST_CALL: 1,
    };
    const MIDDLE = { TEST_MAGNET: 1, PINNED: 1, UNSITUATED: 1, UNKNOWN: 1 };
    const gradeConfidence = (stance, z, signal, sessionClosed) => {
      const reasons = [];
      const decisive = !sessionClosed && Boolean(DECISIVE[z]);
      const fresh = Boolean(signal);
      const side = signalSide(signal);
      const agrees = (stance === "CALL WATCH" && side === "CALL")
        || (stance === "PUT WATCH" && side === "PUT");
      let bits = 0;
      if (decisive) {
        bits += 1;
        reasons.push( `Zone ${String(z).replace(/_/g, " ")} is decisive.`);
      } else {
        reasons.push(sessionClosed
          ? "Session is closed — no live trade window."
          : "Zone is not decisive.");
      }
      if (fresh) {
        bits += 1;
        const floor = Number((signal && signal._score_floor) || TAPE_SIGNAL_MIN_SCORE);
        reasons.push( `Fresh orderflow print ≥${floor}: ${signalLabel(signal)}.`);
      } else {
        const floor = chaseSideForZone(z) ? CHASE_TAPE_MIN_SCORE : TAPE_SIGNAL_MIN_SCORE;
        reasons.push( `No fresh orderflow print ≥${floor}.`);
      }
      if ((stance === "CALL WATCH" || stance === "PUT WATCH") && agrees) {
        bits += 1;
        reasons.push( `${signalLabel(signal)} agrees with ${stance}.`);
      } else if (stance === "CALL WATCH" || stance === "PUT WATCH") {
        reasons.push( `Orderflow does not agree with ${stance}.`);
      } else if (MIDDLE[z] || sessionClosed) {
        reasons.push( "Middle map or off-hours — agreement bit is off.");
      } else {
        reasons.push( "STAY OUT — agreement bit is off.");
      }
      let grade;
      if (stance === "STAY OUT") grade = (bits >= 2 || decisive) ? "MED": "LOW";
      else if (bits >= 3) grade ="HIGH";
      else if (bits >= 2 || decisive) grade ="MED";
      else grade ="LOW";
      return { grade, reasons };
    };
    const regimeType = (reg, spotVal, flipVal, sessionLabel) => {
      if (sessionLabel) return sessionLabel;
      const word = String(reg || "").toUpperCase();
      if (flipVal >0 && spotVal >0) {
        const inPos = spotVal >= flipVal;
        if (word === "POSITIVE" && !inPos) return"Caution";
        if (word === "NEGATIVE" && inPos) return"Caution";
      }
      if (word === "POSITIVE") return"Call-heavy";
      if (word === "NEGATIVE") return"Put-heavy";
      if (word === "FLAT") return"Balanced";
      return"Book unclear";
    };
    const playbookLine = (where, trigger, kill, stance, note) => {
      const watch = stance === "CALL WATCH" || stance === "PUT WATCH";
      const trig = String(trigger || "").trim().replace(/\.+$/, "");
      const killTxt = String(kill || "").trim().replace(/\.+$/, "");
      let action ="";
      if (watch) {
        action = killTxt ? `${trig}; out if ${killTxt}.`: `${trig}.`;
        action =`${action} Stop beyond the wall, never at the magnet.`;
      } else if (trig) {
        action =`${trig}.`;
      }
      return say(where, note, action);
    };
    const voice = ({
      scenario, badge, theme, headline, stance, confidence, where, drivers, trigger, kill,
      regimeLabel,
    }) => {
      const label = String(regimeLabel || regimeType(regime, spot, flip)).trim();
      const playbook = playbookLine(where, trigger, kill, stance, String(drivers || "").trim());
      const message =`${label} · ${stance} · ${confidence}\n${playbook}`.trim();
      return pack({
        scenario,
        badge: String(badge || ""),
        theme,
        headline,
        meaning: "",
        stance,
        confidence,
        regime_type: label,
        playbook,
        message,
        trigger,
        kill,
        outcome: message,
        drivers: playbook,
        risk: playbook,
        body: message,
        action: playbook,
        diagnostics: playbook,
        text_source: "heuristic",
        llm_model: null,
      });
    };

    if (isMorning) {
      const pm = dash.pre_market || {};
      const oi = String(pm.oi_as_of_display || formatValidStamp(pm.oi_as_of) || snapAsOf || "unavailable");
      const staleBook = Boolean(pm.snapshot_stale);
      const fii = pm.fii_bias || "—";
      const cvdNum = Number(pm.prior_session_cvd);
      const cvdTxt = Number.isFinite(cvdNum) ? (cvdNum >= 0 ? "+": "") + cvdNum.toFixed(0) : "—";
      const brief = String(pm.status_text || "").trim()
        || `The last close stands against call wall ${tapeInr(cw)}, put wall ${tapeInr(pw)}, and flip ${tapeInr(flip)}.`;
      const extras = [ `Open interest is as of ${oi}.`];
      if (fii && fii !== "—") extras.push( `FII bias is ${fii}.`);
      if (cvdTxt !== "—") extras.push( `Yesterday's futures delta was ${cvdTxt}.`);
      const where = staleBook
        ? "Yesterday's book is withheld — the saved snapshot is not the last close."
        : say(
"Yesterday's book until options open at 09:15.",
          brief,
`Call wall ${tapeInr(cw)}, put wall ${tapeInr(pw)}.`,
          extras.join(" "),
        );
      const graded = gradeConfidence( "STAY OUT", zone, null, true);
      return voice({
        scenario: "MORNING_BRIEFING",
        badge: "YESTERDAY'S BOOK",
        theme: "alert-tape-spark",
        headline: "Before the open",
        stance: "STAY OUT",
        confidence: graded.grade,
        where,
        drivers: "",
        trigger: "Cash auction at 09:00; opening print near 09:08, then options at 09:15.",
        kill: "Any fill before 09:15 is a guess",
        regimeLabel: "Yesterday's book",
      });
    }

    if (isPreBell) {
      const discovered = Boolean(dash.pre_market && dash.pre_market.is_discovered);
      const graded = gradeConfidence( "STAY OUT", zone, null, true);
      return voice({
        scenario: "PRE_OPEN_SETUP",
        badge: discovered ? "OPENING PRICE IN": "PRE-OPEN",
        theme: "alert-tape-warn",
        headline: "Pre-open auction",
        stance: "STAY OUT",
        confidence: graded.grade,
        where: say(
"Auction on yesterday's walls; options open at 09:15.",
`Call wall ${tapeInr(cw)}, put wall ${tapeInr(pw)}.`,
`Price on screen ${tapeInr(spot)}.`,
        ),
        drivers: "",
        trigger: discovered
          ? "Compare the 09:08 print with these walls, then wait for 09:15."
          : "Wait for the 09:08 print, then options at 09:15.",
        kill: "Any fill before 09:15 is a guess",
        regimeLabel: "Pre-open",
      });
    }

    if (isClosed) {
      const graded = gradeConfidence( "STAY OUT", zone, null, true);
      return voice({
        scenario: "MARKET_CLOSED",
        badge: "SESSION CLOSED",
        theme: "alert-tape-spark",
        headline: "Session closed",
        stance: "STAY OUT",
        confidence: graded.grade,
        where: say(
"Cash closed at 15:30. This is the last snapshot.",
`Price ${tapeInr(spot)}; call wall ${tapeInr(cw)}; put wall ${tapeInr(pw)}.`,
        ),
        drivers: "",
        trigger: "Next session open. Plan against these walls overnight.",
        kill: "A new overnight buy can gap against you while premium decays",
        regimeLabel: "Session closed",
      });
    }

    const pts = String(Math.round(geo.through_pts || 0));
    const magnet = tapeInr(geo.magnet || cw || pw);
    const sigSide = signalSide(sig);
    const zoneMeta = {
      BELOW_MAGNET: {
        scenario: "BELOW_SUPPORT",
        badge: "BELOW THE CLUSTER",
        theme: "alert-tape-stop",
        headline: "Price is under the only big gamma strike",
        stance: "STAY OUT",
        where: `The only big gamma strike is up at ${magnet}, ${pts} points above price.`,
        drivers: "",
        trigger: `Reclaim above ${magnet}.`,
        kill: `Still below ${magnet}`,
      },
      ABOVE_MAGNET: {
        scenario: "ABOVE_RESISTANCE",
        badge: "ABOVE THE CLUSTER",
        theme: "alert-tape-spark",
        headline: "Price is over the only big gamma strike",
        stance: "STAY OUT",
        where: `Price is ${pts} points above the only big gamma strike at ${magnet}.`,
        drivers: "",
        trigger: `Pull back within one strike of ${magnet}.`,
        kill: `Further extension away from ${magnet} without tape`,
      },
      TEST_MAGNET: {
        scenario: "TEST_MAGNET",
        badge: "ONE STRIKE",
        theme: "alert-tape-warn",
        headline: "Call and put gamma share one strike",
        stance: "STAY OUT",
        where: `Call gamma and put gamma sit on one strike, ${magnet}, so there is no range.`,
        drivers: "",
        trigger: "Wait until the call strike and the put strike separate.",
        kill: "Sitting on the one-strike map",
      },
      BELOW_PUT_WALL: {
        scenario: "BELOW_SUPPORT",
        badge: "UNDER PUT WALL",
        theme: "alert-tape-stop",
        headline: "Put wall is behind price",
        stance: "STAY OUT",
        where: `The put wall at ${tapeInr(pw)} is already ${pts} points above price.`,
        drivers: "",
        trigger: `Reclaim above ${tapeInr(pw)}.`,
        kill: `Still below ${tapeInr(pw)}`,
      },
      ABOVE_CALL_WALL: {
        scenario: "ABOVE_RESISTANCE",
        badge: "OVER CALL WALL",
        theme: "alert-tape-spark",
        headline: "Call wall is behind price",
        stance: "STAY OUT",
        where: `Price is ${pts} points above the call wall at ${tapeInr(cw)}.`,
        drivers: "",
        trigger: `Pull back within one strike of ${tapeInr(cw)}.`,
        kill: `Further extension above ${tapeInr(cw)} without tape`,
      },
      TEST_PUT: {
        scenario: "TEST_PUT",
        badge: "TESTING PUT WALL",
        theme: "alert-tape-stop",
        headline: "Price is at the put wall",
        stance: sigSide === "PUT"? "PUT WATCH": "STAY OUT",
        where: `Price is at the put wall ${tapeInr(pw)}.`,
        drivers: "",
        trigger: sigSide === "PUT"
          ? `Hold below ${tapeInr(pw)} with tape agreement.`
          : `A put only stays in play after a hold below ${tapeInr(pw)} with tape agreement.`,
        kill: `Reclaim above ${tapeInr(pw)}`,
      },
      TEST_CALL: {
        scenario: "TEST_CALL",
        badge: "TESTING CALL WALL",
        theme: "alert-tape-spark",
        headline: "Price is at the call wall",
        stance: sigSide === "CALL"? "CALL WATCH": "STAY OUT",
        where: `Price is at the call wall ${tapeInr(cw)}.`,
        drivers: "",
        trigger: sigSide === "CALL"
          ? `5-minute hold above ${tapeInr(cw)} with tape agreement.`
          : `A call only stays in play after a 5-minute hold above ${tapeInr(cw)} with tape agreement.`,
        kill: `Fail back below ${tapeInr(cw)}`,
      },
      PINNED: {
        scenario: "SIDEWAYS_CHOP",
        badge: "BETWEEN WALLS",
        theme: "alert-tape-warn",
        headline: "Price is between the walls",
        stance: "STAY OUT",
        where: `Price sits between the put wall ${tapeInr(pw)} and the call wall ${tapeInr(cw)}.`,
        drivers: "",
        trigger: `Clear ${tapeInr(cw)} for a call watch, or clear ${tapeInr(pw)} for a put watch.`,
        kill: "Sitting between the walls",
      },
      UNSITUATED: {
        scenario: "UNSITUATED",
        badge: "WALLS UNCLEAR",
        theme: "alert-tape-warn",
        headline: "No clean range around price",
        stance: "STAY OUT",
        where: "The call strike and the put strike do not form a range around price.",
        drivers: "",
        trigger: "Wait until the strikes line up. Until then the orderflow tape is the only read.",
        kill: "Premium paid on an unclear map",
      },
    };
    const base = Object.assign({}, zoneMeta[zone] || zoneMeta.UNSITUATED);
    if (zone === "UNSITUATED" && pw >cw && cw >0) {
      base.headline ="Put wall is above the call wall";
      base.where =`The put wall ${tapeInr(pw)} sits above the call wall ${tapeInr(cw)}, so they do not form a range.`;
    }

    if (sig && MIDDLE[zone]) {
      if (sigSide === "CALL") {
        base.stance ="CALL WATCH";
        base.trigger =`Hold the bullish tape idea; clear ${tapeInr(cw)} if walls are split.`;
      } else if (sigSide === "PUT") {
        base.stance ="PUT WATCH";
        base.trigger =`Hold the bearish tape idea; clear ${tapeInr(pw)} if walls are split.`;
      }
    }

    // Extension promote: ABOVE_CALL / ABOVE_MAGNET + CONT tape → CALL WATCH (2-week sample).
    const extLvl = tapeInr(cw || geo.magnet || pw);
    if (base.stance === "STAY OUT" && sigSide === "CALL" && CALL_CHASE_ZONES[zone]) {
      base.stance ="CALL WATCH";
      base.trigger =`Hold above ${extLvl} with tape agreement; stop beyond the last broken call wall, never at the magnet.`;
      base.kill =`Fail back below ${extLvl}`;
    } else if (base.stance === "STAY OUT" && sigSide === "PUT" && PUT_CHASE_ZONES[zone]) {
      base.stance ="PUT WATCH";
      base.trigger =`Hold below ${tapeInr(pw || geo.magnet || cw)} with tape agreement; stop beyond the last broken put wall, never at the magnet.`;
      base.kill =`Reclaim above ${tapeInr(pw || geo.magnet || cw)}`;
    }

    if (sig) {
      const insight = String(sig.insight_text || signalLabel(sig)).replace(/\.+$/, "").trim();
      const inval = Number(sig.invalidation_level || 0);
      const cat = String(sig.category || "").toUpperCase();
      let theme = base.theme;
      if (cat === "BULLISH") theme ="alert-tape-go";
      else if (cat === "BEARISH") theme ="alert-tape-stop";
      else if (cat === "CAUTION") theme ="alert-tape-warn";
      let drivers = base.drivers;
      if (insight) drivers =`The orderflow tape just printed: ${insight}. ${drivers}`;
      if ((base.stance === "CALL WATCH" && sigSide === "PUT")
        || (base.stance === "PUT WATCH" && sigSide === "CALL")) {
        base.stance ="STAY OUT";
      }
      let kill = base.kill;
      if (inval >0) kill =`Price gets back through ${tapeInr(inval)}`;
      base.scenario ="TAPE_"+ String(sig.type || "SIGNAL");
      base.badge =`${signalLabel(sig)} · ${base.badge}`;
      base.theme = theme;
      base.drivers = drivers;
      base.kill = kill;
    }

    if (wallChase.active && wallChase.side
      && (sigSide === wallChase.side
        || (wallChase.side === "CALL" && base.stance === "CALL WATCH")
        || (wallChase.side === "PUT" && base.stance === "PUT WATCH"))) {
      if (base.stance === "STAY OUT" && sigSide === wallChase.side) {
        base.stance = wallChase.side === "CALL"? "CALL WATCH": "PUT WATCH";
      }
      if (!String(base.badge || "").includes("WALL CHASE")) {
        base.badge =`WALL CHASE ×${wallChase.n || 0} · ${base.badge}`;
      }
      if (!String(base.drivers || "").toLowerCase().includes("wall chase")) {
        base.drivers = say(
`Wall chase: ${wallChase.n || 0}× same-side break in 45m (${wallChase.side}).`,
          base.drivers,
        );
      }
    }

    const stance = base.stance;
    const graded = gradeConfidence(stance, zone, sig, false);

    if (isExpiryBlast) {
      base.badge =`EXPIRY BLAST ${blastScore} · ${base.badge}`;
      base.drivers = say(
`Expiry blast ${blastScore}/100 — parity watch only, not a buy.`,
        base.drivers,
      );
    } else if (isExpiryPin) {
      base.badge =`EXPIRY PIN ${blastScore} · ${base.badge}`;
      base.drivers = say(
`Expiry pin/compress ${blastScore} — concentration, not an expansion blast.`,
        base.drivers,
      );
    }

    return voice({
      scenario: base.scenario,
      badge: base.badge,
      theme: base.theme,
      headline: base.headline,
      stance,
      confidence: graded.grade,
      where: base.where,
      drivers: base.drivers,
      trigger: base.trigger,
      kill: base.kill,
    });
  }

  function updateMarketAlertTape(dash) {
    // Prefer server-composed alert (deterministic regime + playbook).
    const serverAlert = dash && dash.market_alert && typeof dash.market_alert === "object"
      ? dash.market_alert
      : null;
    const candidate = serverAlert || evaluateMarketAlertState(dash);
    const container = document.getElementById( "cockpit-alert-tape");
    if (!container || !candidate) return;

    const now = Date.now();
    const latch = state.tapeLatch;
    let alert = candidate;
    if (latch && latch.scenario && latch.zone) {
      const zoneChanged = candidate.zone !== latch.zone;
      const held = (now - latch.at) < TAPE_HOLD_MS;
      if (!zoneChanged && held && candidate.scenario !== latch.scenario) {
        alert = Object.assign({}, latch.alert, {
          timestamp: candidate.timestamp,
          diagnostics: candidate.diagnostics,
          through_pts: candidate.through_pts,
        });
      }
    }
    state.tapeLatch = {
      scenario: alert.scenario,
      zone: alert.zone,
      at: (latch && latch.scenario === alert.scenario && latch.zone === alert.zone) ? latch.at : now,
      alert,
    };

    const deskId = container.getAttribute( "data-desk-widget");
    container.className =`alert-tape ${alert.theme}` + (deskId ? " desk-widget": "");
    if (deskId) container.setAttribute( "data-desk-widget", deskId);
    const tsEl = document.getElementById( "alert-tape-timestamp");
    if (tsEl) tsEl.textContent = alert.timestamp;
    const badgeEl = document.getElementById( "alert-tape-badge");
    if (badgeEl) badgeEl.textContent = plainChrome(alert.badge) || alert.stance || "—";
    const llmSrcEl = document.getElementById( "alert-tape-llm-source");
    if (llmSrcEl) llmSrcEl.hidden = true;

    const track = document.getElementById( "alert-tape-track");
    const message = String(alert.message || alert.outcome || alert.body || "").trim();
    const paintSig =`${alert.scenario}|${alert.theme}|${message}|${alert.badge || ""}`;
    if (track && state.lastTapePaintSig !== paintSig) {
      state.lastTapePaintSig = paintSig;
      const tapeEsc = (value) =>String(value || "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
      const parts = message.split( "\n").map((p) =>p.trim()).filter(Boolean);
      const regimeLine = plainChrome(parts[0] || `${alert.regime_type || "Book unclear"} · ${alert.stance || "STAY OUT"}`);
      const playbookLine = plainChrome(parts.slice(1).join(" ") || alert.playbook || alert.drivers || "");
      track.innerHTML =`
        <div class="alert-tape-line">
          <p class="tape-regime-line">${tapeEsc(regimeLine)}</p>
          ${playbookLine ? `<p class="tape-playbook-line">${tapeEsc(playbookLine)}</p>`: ""}
        </div>
`;
    }

    // Ring only on meaningful stance transitions — not every TAPE_* / zone scenario flap
    // (those flipped all day on 20 Nov and rang the bell every ~45s).
    const sym = (state.symbol || "NIFTY").toUpperCase();
    const lastScenario = state.lastAlertScenarios[sym] || null;
    const stance = String(alert.stance || "STAY OUT");
    const lastStance = state.lastAlertStanceSound[sym];
    const stanceChanged = lastStance != null && lastStance !== stance;
    // Entering CALL/PUT WATCH only — exits and TAPE_*/zone flaps stay silent.
    const enteringWatch = stanceChanged
      && (stance === "CALL WATCH" || stance === "PUT WATCH")
      && lastStance !== "CALL WATCH"
      && lastStance !== "PUT WATCH";

    if (alert.scenario !== lastScenario) {
      state.lastAlertScenarios[sym] = alert.scenario;
      state.lastAlertScenario = alert.scenario;
    }

    if (enteringWatch) {
      const now = Date.now();
      if (now - state.lastAlertSoundTime >ALERT_BELL_COOLDOWN_MS) {
        if (!state.audioCtx || state.audioCtx.state === "suspended") {
          state.pendingAlertBell = true;
          state.pendingAlertBellTime = now;
        }
        playTraderBellRing();
        state.lastAlertSoundTime = now;
      }

      fetch( "/api/commentary/log-market-alert", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({
          symbol: sym,
          scenario: alert.scenario,
          badge: alert.badge,
          headline: alert.badge,
          stance: alert.stance,
          confidence: alert.confidence,
          regime_type: alert.regime_type,
          playbook: alert.playbook,
          message: alert.message || alert.outcome,
          outcome: alert.message || alert.outcome,
          drivers: alert.playbook || alert.drivers,
          risk: alert.playbook || alert.risk,
          kill: alert.kill,
          trigger: alert.trigger,
          zone: alert.zone,
          spot: state.spot || (state.lastCockpitDash && state.lastCockpitDash.spot) || 0,
          call_wall: state.lastCockpitDash && state.lastCockpitDash.kpis
            && state.lastCockpitDash.kpis.call_wall && state.lastCockpitDash.kpis.call_wall.val,
          put_wall: state.lastCockpitDash && state.lastCockpitDash.kpis
            && state.lastCockpitDash.kpis.put_wall && state.lastCockpitDash.kpis.put_wall.val,
          body: alert.message || alert.outcome,
          action_advice: alert.playbook || alert.risk,
          diagnostics: alert.playbook || alert.drivers,
        }),
      }).catch((err) =>console.warn( "Failed to log alert to commentary: ", err));
    }
    if (lastStance == null || stanceChanged) {
      state.lastAlertStanceSound[sym] = stance;
    }
  }

  window.onTargetEngineParamsChange = function () {
    const hSelect = document.getElementById( "te-horizon-select");
    const mSelect = document.getElementById( "te-mode-select");
    if (hSelect) state.teHorizon = parseInt(hSelect.value) || 120;
    if (mSelect) state.teMode = mSelect.value || "heuristic";
    loadTargetEngine();
  };

  function renderRankedCandidates(candidates, features) {
    const body = document.getElementById( "te-candidates-body");
    const feat = document.getElementById( "te-features-body");
    if (body) {
      if (!candidates.length) {
        body.innerHTML ='<div style="color:var(--ink-mute);font-size:0.8rem">No ranked structure on this read.</div>';
      } else {
        body.innerHTML = candidates.slice(0, 4).map((c) =>`
          <div style="display:grid;grid-template-columns:1.4fr repeat(5, 1fr);gap:8px;font-size:0.78rem;padding:6px 0;border-top:1px solid var(--line)">
            <div><b>${c.structure_type || "Structure"}</b><div style="color:var(--ink-mute)">${c.option_type} ${Number(c.strike).toLocaleString( "en-IN")} · ${c.scenario}</div></div>
            <div>Score<br><b>${c.score}</b></div>
            <div>Entry<br><b>₹${c.entry_ltp}</b></div>
            <div>T1<br><b>₹${c.target_1}</b></div>
            <div>Stop<br><b>₹${c.stop_loss}</b></div>
            <div>R:R<br><b>${c.risk_reward}</b></div>
          </div>`).join( "");
      }
    }
    if (feat) {
      if (!features.length) {
        feat.innerHTML ="";
      } else {
        feat.innerHTML =`<div style="font-size:0.72rem;color:var(--ink-mute);margin-bottom:4px">Feature values used by the dial</div>`+
          features.slice(0, 12).map((f) =>`<span style="display:inline-block;margin:0 10px 4px 0;font-size:0.72rem;font-family:var(--mono)">${f.name} ${f.value}</span>`).join( "");
      }
    }
  }

  async function loadTargetEngine() {
    return runSingleFlight( "targetEngine", async () => {
    try {
      const ctx = requestContext();
      const horizon = state.teHorizon || 120;
      const mode = state.teMode || "heuristic";
      const res = await fetch( `/api/target-engine?symbol=${encodeURIComponent(ctx.symbol)}&window=${encodeURIComponent(ctx.window)}&horizon=${horizon}&mode=${mode}`);
      const data = await res.json();
      if (isStaleRequest(ctx, data)) {
        markStaleReload("targetEngine");
        return;
      }

      if (data.error || !data.dial) {
        const why = data.message || data.error || "Target Engine needs live spot and ATM IV.";
        const dialVerdict = document.getElementById( "dial-verdict");
        if (dialVerdict) {
          dialVerdict.textContent ="UNAVAILABLE";
          dialVerdict.style.color ="var(--spark)";
        }
        const scoreEl = document.getElementById( "dial-score-num");
        if (scoreEl) scoreEl.textContent ="—";
        const convBadge = document.getElementById( "dial-conviction-badge");
        if (convBadge) convBadge.textContent ="NO FILL";
        showToast(why, "");
        return;
      }

      const dialVerdict = document.getElementById( "dial-verdict");
      if (dialVerdict) {
        dialVerdict.textContent = plainChrome(data.dial.verdict) || data.dial.verdict;
        if (data.dial.color) dialVerdict.style.color = data.dial.color;
      }
      document.getElementById( "dial-score-num").textContent =`${data.dial.score} / 100`;
      const convBadge = document.getElementById( "dial-conviction-badge");
      if (convBadge) {
        convBadge.textContent = plainChrome(data.dial.conviction_label) || "CONVICTION";
        const vc = (data.dial.verdict || "").toUpperCase();
        convBadge.style.background = vc.includes("BEAR") ? "var(--stop-bg)": (vc.includes("BULL") ? "var(--go-bg)": "var(--spark-bg, rgba(250,204,21,.12))");
        convBadge.style.color = data.dial.color || "var(--ink)";
      }

      // 1. Dominant Scenario & Multi-Color Segmented Probability Bar
      if (data.scenario_set) {
        const sc = data.scenario_set;
        const domScen = sc.dominant_scenario ? sc.dominant_scenario.toUpperCase() : "—";
        const probs = sc.probabilities || {};
        const pBull = probs.bull || 0;
        const pBase = probs.base || 0;
        const pBear = probs.bear || 0;
        const maxProb = Math.max(pBull, pBase, pBear);

        const domEl = document.getElementById( "te-dominant-scenario");
        if (domEl) {
          domEl.textContent =`${domScen} (${(maxProb * 100).toFixed(1)}%)`;
          domEl.style.color = domScen.includes("BULL") ? "var(--go)": (domScen.includes("BEAR") ? "var(--stop)": "var(--spark)");
        }

        const edgeBadge = document.getElementById( "te-edge-badge");
        if (edgeBadge) {
          const noEdge = !!(sc.no_edge || (sc.edge_label || "").includes("NO") || (sc.edge_label || "").includes("RANGE LED"));
          edgeBadge.textContent = sc.edge_label || (noEdge ? "NO EDGE — RANGE DOMINANT": "CONFIRMED EDGE");
          edgeBadge.style.background = noEdge ? "#78350f": "#064e3b";
          edgeBadge.style.borderColor = noEdge ? "rgba(245,158,11,0.4)": "rgba(16,185,129,0.3)";
        }

        const convEl = document.getElementById( "te-conviction-val");
        if (convEl) convEl.textContent =`${((sc.conviction || 0) * 100).toFixed(0)}%`;

        const spotEl = document.getElementById( "te-spot-val");
        if (spotEl) spotEl.textContent =`₹${data.spot.toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;

        // Segmented Progress Bar
        const barBull = document.getElementById( "te-bar-bull");
        if (barBull) {
          barBull.style.width =`${(pBull * 100).toFixed(1)}%`;
          barBull.title =`Bull: ${(pBull * 100).toFixed(1)}%`;
        }
        const barBase = document.getElementById( "te-bar-base");
        if (barBase) {
          barBase.style.width =`${(pBase * 100).toFixed(1)}%`;
          barBase.title =`Base: ${(pBase * 100).toFixed(1)}%`;
        }
        const barBear = document.getElementById( "te-bar-bear");
        if (barBear) {
          barBear.style.width =`${(pBear * 100).toFixed(1)}%`;
          barBear.title =`Bear: ${(pBear * 100).toFixed(1)}%`;
        }

        // Probability Labels
        const lblBull = document.getElementById( "te-prob-bull");
        if (lblBull) lblBull.textContent =`${(pBull * 100).toFixed(1)}%`;
        const lblBase = document.getElementById( "te-prob-base");
        if (lblBase) lblBase.textContent =`${(pBase * 100).toFixed(1)}%`;
        const lblBear = document.getElementById( "te-prob-bear");
        if (lblBear) lblBear.textContent =`${(pBear * 100).toFixed(1)}%`;
      }

      // 2. Tri-Scenario Target Cards with P(Touch), P(Close Beyond), and Forecast IV
      if (data.targets) {
        const horizonTxt =`${data.horizon || 120}m`;
        [ "te-bull-horizon-badge", "te-base-horizon-badge", "te-bear-horizon-badge"].forEach((id) => {
          const el = document.getElementById(id);
          if (el) el.textContent = horizonTxt;
        });

        if (data.targets.bull) {
          const b = data.targets.bull;
          const tgtEl = document.getElementById( "te-bull-target-val") || document.getElementById( "target-bull-val");
          if (tgtEl) tgtEl.textContent =`₹${b.target.toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;
          const stopEl = document.getElementById( "te-bull-stop-val");
          if (stopEl) stopEl.textContent =`₹${b.stop.toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;
          const pTouchEl = document.getElementById( "te-bull-ptouch");
          if (pTouchEl) pTouchEl.textContent =`${((b.p_touch_target || b.p_touch || 0) * 100).toFixed(1)}%`;
          const pCloseEl = document.getElementById( "te-bull-pclose");
          if (pCloseEl) pCloseEl.textContent =`${((b.p_close_beyond || 0) * 100).toFixed(1)}%`;
          const ivEl = document.getElementById( "te-bull-iv");
          if (ivEl) ivEl.textContent = b.forecast_iv == null ? "—": `${(b.forecast_iv * 100).toFixed(2)}%`;
          const ancEl = document.getElementById( "te-bull-anchor");
          if (ancEl) ancEl.textContent = b.reason || "—";
        }
        if (data.targets.base) {
          const b = data.targets.base;
          const tgtEl = document.getElementById( "te-base-target-val") || document.getElementById( "target-base-val");
          if (tgtEl) tgtEl.textContent =`₹${b.target.toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;
          const stopEl = document.getElementById( "te-base-stop-val");
          if (stopEl) stopEl.textContent =`₹${b.stop.toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;
          const pTouchEl = document.getElementById( "te-base-ptouch");
          if (pTouchEl) pTouchEl.textContent =`${((b.p_touch_target || b.p_touch || 0) * 100).toFixed(1)}%`;
          const pCloseEl = document.getElementById( "te-base-pclose");
          if (pCloseEl) pCloseEl.textContent =`${((b.p_close_beyond || 0) * 100).toFixed(1)}%`;
          const ivEl = document.getElementById( "te-base-iv");
          if (ivEl) ivEl.textContent = b.forecast_iv == null ? "—": `${(b.forecast_iv * 100).toFixed(2)}%`;
          const ancEl = document.getElementById( "te-base-anchor");
          if (ancEl) ancEl.textContent = b.reason || "Range centre";
        }
        if (data.targets.bear) {
          const b = data.targets.bear;
          const tgtEl = document.getElementById( "te-bear-target-val") || document.getElementById( "target-bear-val");
          if (tgtEl) tgtEl.textContent =`₹${b.target.toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;
          const stopEl = document.getElementById( "te-bear-stop-val");
          if (stopEl) stopEl.textContent =`₹${b.stop.toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;
          const pTouchEl = document.getElementById( "te-bear-ptouch");
          if (pTouchEl) pTouchEl.textContent =`${((b.p_touch_target || b.p_touch || 0) * 100).toFixed(1)}%`;
          const pCloseEl = document.getElementById( "te-bear-pclose");
          if (pCloseEl) pCloseEl.textContent =`${((b.p_close_beyond || 0) * 100).toFixed(1)}%`;
          const ivEl = document.getElementById( "te-bear-iv");
          if (ivEl) ivEl.textContent = b.forecast_iv == null ? "—": `${(b.forecast_iv * 100).toFixed(2)}%`;
          const ancEl = document.getElementById( "te-bear-anchor");
          if (ancEl) ancEl.textContent = b.reason || "Put-gamma strike";
        }
      }

      // Update Reference Anchors Status Strip
      const fmtLvl = (v) =>`₹${Number(v).toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;
      const ceInvalEl = document.getElementById( "ladder-ce-inval");
      if (ceInvalEl && data.targets && data.targets.bull) ceInvalEl.textContent = fmtLvl(data.targets.bull.stop);
      const ceTgt1El = document.getElementById( "ladder-ce-tgt1");
      if (ceTgt1El && data.targets && data.targets.base) ceTgt1El.textContent = fmtLvl(data.targets.base.target);
      const ceTgt2El = document.getElementById( "ladder-ce-tgt2");
      if (ceTgt2El && data.targets && data.targets.bull) ceTgt2El.textContent = fmtLvl(data.targets.bull.target);

      const peInvalEl = document.getElementById( "ladder-pe-inval");
      if (peInvalEl && data.targets && data.targets.bear) peInvalEl.textContent = fmtLvl(data.targets.bear.stop);
      const peTgt1El = document.getElementById( "ladder-pe-tgt1");
      if (peTgt1El && data.targets && data.targets.base) peTgt1El.textContent = fmtLvl(data.targets.base.target);
      const peTgt2El = document.getElementById( "ladder-pe-tgt2");
      if (peTgt2El && data.targets && data.targets.bear) peTgt2El.textContent = fmtLvl(data.targets.bear.target);

      const spotDisp = document.getElementById( "ladder-spot-display");
      if (spotDisp) spotDisp.textContent =`₹${data.spot.toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;
      const atmDisp = document.getElementById( "ladder-atm-display");
      if (atmDisp) atmDisp.textContent =`${data.atm_strike ? Math.round(data.atm_strike) : Math.round(data.spot)}`;

      // Populate 11-Strike Dual-Wing Target / SL Matrix
      const ladderBody = document.getElementById( "strike-ladder-body");
      if (ladderBody && data.ladder) {
        ladderBody.innerHTML ="";
        data.ladder.forEach((row) => {
          const tr = document.createElement( "tr");
          if (row.is_atm) tr.className ="atm-row";

          const ce = row.ce; // null wing → dash cells (never invent ₹0)
          const pe = row.pe;
          const dash ="—";
          const fmtInr = (v) =>(v == null || Number.isNaN(Number(v))) ? dash : `₹${Number(v).toLocaleString( "en-IN")}`;
          const fmtPx = (v) =>(v == null || Number.isNaN(Number(v))) ? dash : `₹${Number(v).toFixed(1)}`;
          const fmtPts = (v, sign) =>(v == null || Number.isNaN(Number(v))) ? "": `${sign}${Number(v).toFixed(1)}`;
          const cePnlClr = (ce && (ce.tgt1_inr || 0) >= 0) ? "var(--go)": "var(--stop)";
          const pePnlClr = (pe && (pe.tgt1_inr || 0) >= 0) ? "var(--go)": "var(--stop)";
          const ceRrCls ="rr-med";
          const peRrCls ="rr-med";
          const greekLine = (wing) => {
            if (!wing || (wing.delta == null && wing.iv == null)) return"";
            const d = wing.delta == null ? "": `Δ ${Number(wing.delta).toFixed(2)}`;
            const iv = wing.iv == null ? "": `IV ${Number(wing.iv).toFixed(1)}%`;
            return [d, iv].filter(Boolean).join(" · ");
          };
          const wingCell = (wing, kind) => {
            if (!wing) return`<td style="color:var(--ink-faint)">${dash}</td>`;
            if (kind === "ltp") {
              return`<td style="color:var(--spark);font-weight:700">${fmtPx(wing.ltp)}<div class="sub-pts"style="color:var(--ink-faint)">${greekLine(wing)}</div></td>`;
            }
            if (kind === "sl") {
              return`<td style="color:var(--stop);font-weight:700">${fmtPx(wing.opt_sl)}<div class="sub-pts"style="color:var(--stop)">${fmtPts(wing.sl_pts, "-")}</div></td>`;
            }
            if (kind === "t1") {
              return`<td style="color:var(--go);font-weight:700">${fmtPx(wing.opt_tgt1)}<div class="sub-pts"style="color:var(--go)">${fmtPts(wing.tgt1_pts, "+")}</div></td>`;
            }
            if (kind === "t2") {
              return`<td style="color:var(--go);font-weight:700">${fmtPx(wing.opt_tgt2)}<div class="sub-pts"style="color:var(--go)">${fmtPts(wing.tgt2_pts, "+")}</div></td>`;
            }
            if (kind === "rr") {
              return`<td><span class="rr-badge-ladder ${wing === ce ? ceRrCls : peRrCls}">${wing.rr_str || dash}</span><div class="sub-pts"style="color:var(--ink-mute)">P: ${wing.p_touch_tgt1 == null ? dash : wing.p_touch_tgt1 +"%"}</div></td>`;
            }
            if (kind === "pnl") {
              const clr = wing === ce ? cePnlClr : pePnlClr;
              return`<td style="color:${clr};font-weight:700">${fmtInr(wing.tgt1_inr)}<div class="sub-pts"style="color:var(--ink-faint)">T2: ${fmtInr(wing.tgt2_inr)}</div></td>`;
            }
            return`<td>${dash}</td>`;
          };

          const strikeTag = row.is_atm
            ? `₹${row.strike.toLocaleString( "en-IN")} <span class="atm-star">ATM</span>`
            : `₹${row.strike.toLocaleString( "en-IN")}`;

          tr.innerHTML =`
            ${wingCell(ce, "pnl")}
            ${wingCell(ce, "rr")}
            ${wingCell(ce, "t2")}
            ${wingCell(ce, "t1")}
            ${wingCell(ce, "sl")}
            ${wingCell(ce, "ltp")}
            <td class="col-strike">${strikeTag}</td>
            ${wingCell(pe, "ltp")}
            ${wingCell(pe, "sl")}
            ${wingCell(pe, "t1")}
            ${wingCell(pe, "t2")}
            ${wingCell(pe, "rr")}
            ${wingCell(pe, "pnl")}
`;
          ladderBody.appendChild(tr);
        });
        const lotChip = document.getElementById( "ladder-lot-size");
        if (lotChip) lotChip.textContent = data.lot_size ? String(data.lot_size) : "—";
        const wsChip = document.getElementById( "ladder-ws-status");
        if (wsChip) {
          const live = (data.ladder_meta && data.ladder_meta.live_ticks) || 0;
          wsChip.textContent = live >0 ? `${live} live ticks`: "Chain snapshot";
        }
        renderRankedCandidates(data.candidates || [], data.features || []);
        state.teData = data;
        rememberSpotSot(data);

        // Update Preset Buttons with active target levels
        const btnBull = document.getElementById( "te-btn-preset-bull");
        if (btnBull && data.targets && data.targets.bull) {
          btnBull.textContent =`Bull Preset (+1σ: ₹${Math.round(data.targets.bull.target)})`;
        }
        const btnBear = document.getElementById( "te-btn-preset-bear");
        if (btnBear && data.targets && data.targets.bear) {
          btnBear.textContent =`Bear Preset (-1σ: ₹${Math.round(data.targets.bear.target)})`;
        }
        const btnBase = document.getElementById( "te-btn-preset-base");
        if (btnBase && data.targets && data.targets.base) {
          btnBase.textContent =`Base (Range: ₹${Math.round(data.targets.base.target)})`;
        }

        // Populate Expiry and 21-Strike Band in Target / SL Calculator
        const expSelect = document.getElementById( "te-calc-expiry");
        if (expSelect && data.expiries) {
          const currentExp = expSelect.value;
          expSelect.innerHTML ="";
          data.expiries.forEach((exp) => {
            const opt = document.createElement( "option");
            const expId = exp.id || exp;
            opt.value = expId;
            opt.textContent = exp.label || exp;
            if (currentExp ? expId === currentExp : (expId === data.active_expiry)) {
              opt.selected = true;
            }
            expSelect.appendChild(opt);
          });
          expSelect.onchange = () =>window.recalculateTargetSL();
        }

        const strikeSelect = document.getElementById( "te-calc-strike");
        if (strikeSelect && data.nearby_strikes) {
          const currentStrike = parseFloat(strikeSelect.value);
          const atmStrike = data.atm_strike || Math.round(data.spot / 50) * 50;
          strikeSelect.innerHTML ="";
          data.nearby_strikes.forEach((sk) => {
            const opt = document.createElement( "option");
            opt.value = sk;
            opt.textContent = sk === atmStrike ? `₹${sk.toLocaleString( "en-IN")} (ATM)`: `₹${sk.toLocaleString( "en-IN")}`;
            if (currentStrike ? sk === currentStrike : (sk === atmStrike)) {
              opt.selected = true;
            }
            strikeSelect.appendChild(opt);
          });
          strikeSelect.onchange = () =>window.recalculateTargetSL();
        }

        // Initialize or update Spot Target inputs when empty, symbol changed, or out of range
        const tgtSpotInput = document.getElementById( "te-input-target-spot");
        const slSpotInput = document.getElementById( "te-input-sl-spot");
        const currentTgtVal = tgtSpotInput ? parseFloat(tgtSpotInput.value) : NaN;
        const currentSlVal = slSpotInput ? parseFloat(slSpotInput.value) : NaN;

        const isSensex = (state.symbol || "").toUpperCase() === "SENSEX";
        const isBnf = (state.symbol || "").toUpperCase() === "BANKNIFTY";
        const defTgtOffset = isSensex ? 250.0 : (isBnf ? 180.0 : 70.0);
        const defSlOffset = isSensex ? 150.0 : (isBnf ? 100.0 : 40.0);

        const bullTgt = (data.targets && data.targets.bull && data.targets.bull.target >0)
          ? data.targets.bull.target
          : (data.spot + defTgtOffset);
        const bullSl = (data.targets && data.targets.bull && data.targets.bull.stop >0)
          ? data.targets.bull.stop
          : (data.spot - defSlOffset);

        const symbolChanged = teCalcState.lastSymbol !== state.symbol;
        const tgtOutOfRange = !Number.isFinite(currentTgtVal) || Math.abs(currentTgtVal - data.spot) >(data.spot * 0.15);
        const slOutOfRange = !Number.isFinite(currentSlVal) || Math.abs(currentSlVal - data.spot) >(data.spot * 0.15);

        if (tgtSpotInput && (symbolChanged || tgtOutOfRange)) {
          tgtSpotInput.value = bullTgt.toFixed(1);
        }
        if (slSpotInput && (symbolChanged || slOutOfRange)) {
          slSpotInput.value = bullSl.toFixed(1);
        }
        teCalcState.lastSymbol = state.symbol;

        // Trigger initial calculation
        setTimeout(() => {
          if (window.recalculateTargetSL) window.recalculateTargetSL();
        }, 80);
      }
    } catch (e) {
      console.error( "Error loading target engine: ", e);
      showToast(e && e.message ? e.message : "Target Engine load failed", "");
    }
    });
  }

  // Target Engine Calculator State & Methods
  const teCalcState = {
    mode: "calc",
  };

  window.switchTEMode = function (mode) {
    teCalcState.mode = mode;
    const btnCalc = document.getElementById( "te-mode-calc");
    const btnSliders = document.getElementById( "te-mode-sliders");
    const panelCalc = document.getElementById( "te-calc-panel");
    const panelSliders = document.getElementById( "te-sliders-panel");
    if (btnCalc && btnSliders) {
      if (mode === "calc") {
        btnCalc.classList.add( "active");
        btnSliders.classList.remove( "active");
        if (panelCalc) panelCalc.style.display ="block";
        if (panelSliders) panelSliders.style.display ="none";
      } else {
        btnSliders.classList.add( "active");
        btnCalc.classList.remove( "active");
        if (panelCalc) panelCalc.style.display ="none";
        if (panelSliders) panelSliders.style.display ="block";
      }
    }
  };

  window.applyTEPreset = function (preset) {
    const tgtInput = document.getElementById( "te-input-target-spot");
    const slInput = document.getElementById( "te-input-sl-spot");
    if (!tgtInput || !slInput) return;

    const isSensex = (state.symbol || "").toUpperCase() === "SENSEX";
    const isBnf = (state.symbol || "").toUpperCase() === "BANKNIFTY";
    const defTgtOffset = isSensex ? 250.0 : (isBnf ? 180.0 : 70.0);
    const defSlOffset = isSensex ? 150.0 : (isBnf ? 100.0 : 40.0);

    // Target Engine SoT: use the TE payload spot only — do not borrow header WS LTP.
    const baseSpot = bookSpotFrom(state.teData, 0);
    if (!(baseSpot >0)) {
      if (typeof showToast === "function") showToast( "TE preset needs live spot — no index fallback fill");
      return;
    }
    const ceRadio = document.querySelector( 'input[name="te_calc_type"][value="CE"]');
    const peRadio = document.querySelector( 'input[name="te_calc_type"][value="PE"]');

    const targets = (state.teData && state.teData.targets) ? state.teData.targets : {};
    const bTgt = targets.bull ? targets.bull.target : baseSpot + defTgtOffset;
    const bSl = targets.bull && targets.bull.stop ? targets.bull.stop : baseSpot - defSlOffset;
    const bearTgt = targets.bear ? targets.bear.target : baseSpot - defTgtOffset;
    const bearSl = targets.bear && targets.bear.stop ? targets.bear.stop : baseSpot + defSlOffset;
    const basePin = targets.base ? targets.base.target : baseSpot;
    const baseSl = baseSpot - defSlOffset;

    // Toggle visual active button state in both panels
    [ "bull", "bear", "base", "reset"].forEach((p) => {
      const b1 = document.getElementById( `te-btn-preset-${p}`);
      const b2 = document.getElementById( `te-slider-preset-${p}`);
      if (b1) {
        if (p === preset) b1.classList.add( "active");
        else b1.classList.remove( "active");
      }
      if (b2) {
        if (p === preset) b2.classList.add( "active");
        else b2.classList.remove( "active");
      }
    });

    if (preset === "bull") {
      tgtInput.value = bTgt.toFixed(1);
      slInput.value = bSl.toFixed(1);
      if (ceRadio) ceRadio.checked = true;
    } else if (preset === "bear") {
      tgtInput.value = bearTgt.toFixed(1);
      slInput.value = bearSl.toFixed(1);
      if (peRadio) peRadio.checked = true;
    } else if (preset === "base") {
      const isCe = ceRadio && ceRadio.checked;
      if (isCe) {
        tgtInput.value = (basePin + (defTgtOffset * 0.7)).toFixed(1);
        slInput.value = baseSl.toFixed(1);
      } else {
        tgtInput.value = (basePin - (defTgtOffset * 0.7)).toFixed(1);
        slInput.value = (baseSpot + (defSlOffset * 0.7)).toFixed(1);
      }
    } else if (preset === "reset") {
      tgtInput.value = (baseSpot + defTgtOffset).toFixed(1);
      slInput.value = (baseSpot - defSlOffset).toFixed(1);
      if (ceRadio) ceRadio.checked = true;
      const hSlider = document.getElementById( "te-slider-holding-mins");
      if (hSlider) {
        hSlider.value ="60";
        const hVal = document.getElementById( "te-val-holding-mins");
        if (hVal) hVal.textContent ="60 mins";
      }
      const shockSel = document.getElementById( "te-select-iv-shock");
      if (shockSel) shockSel.selectedIndex = 0;

      // Reset strike to ATM
      const strikeSel = document.getElementById( "te-calc-strike");
      if (strikeSel && state.teData && state.teData.atm_strike) {
        strikeSel.value = state.teData.atm_strike;
      }
    }

    // Also synchronize Mode 2 Custom What-If Sliders
    const spotShift = document.getElementById( "slider-spot-shift");
    const ivShock = document.getElementById( "slider-iv-shock");
    const decayMins = document.getElementById( "slider-decay-mins");
    if (spotShift && ivShock && decayMins) {
      if (preset === "bull") {
        spotShift.value = String(Math.round(defTgtOffset));
        ivShock.value ="-0.5";
        decayMins.value ="30";
      } else if (preset === "bear") {
        spotShift.value = String(-Math.round(defTgtOffset));
        ivShock.value ="1.0";
        decayMins.value ="30";
      } else if (preset === "base") {
        spotShift.value ="0";
        ivShock.value ="-0.2";
        decayMins.value ="60";
      } else if (preset === "reset") {
        spotShift.value ="0";
        ivShock.value ="0.0";
        decayMins.value ="60";
      }
      spotShift.dispatchEvent(new Event( "input"));
    }

    window.recalculateTargetSL();
  };

  window.recalculateTargetSL = async function () {
    try {
      const strikeSel = document.getElementById( "te-calc-strike");
      const expSel = document.getElementById( "te-calc-expiry");
      const typeRadio = document.querySelector( 'input[name="te_calc_type"]:checked');
      const tgtInput = document.getElementById( "te-input-target-spot");
      const slInput = document.getElementById( "te-input-sl-spot");
      const hSlider = document.getElementById( "te-slider-holding-mins");
      const ivSelect = document.getElementById( "te-select-iv-shock");

      const isSensex = (state.symbol || "").toUpperCase() === "SENSEX";
      const isBnf = (state.symbol || "").toUpperCase() === "BANKNIFTY";
      const defTgtOffset = isSensex ? 250.0 : (isBnf ? 180.0 : 70.0);
      const defSlOffset = isSensex ? 150.0 : (isBnf ? 100.0 : 40.0);

      const customStrikeEl = document.getElementById( "te-calc-custom-strike");
      const customStrike = customStrikeEl && customStrikeEl.value !== ""? parseFloat(customStrikeEl.value) : NaN;
      const teSpot = bookSpotFrom(state.teData, 0);
      const strike = Number.isFinite(customStrike)
        ? customStrike
        : (strikeSel ? parseFloat(strikeSel.value) : teSpot);
      const expiry = expSel ? expSel.value : "current_week";
      const side = typeRadio ? typeRadio.value : "CE";
      const targetSpot = (tgtInput && Number.isFinite(parseFloat(tgtInput.value)))
        ? parseFloat(tgtInput.value)
        : (teSpot + defTgtOffset);
      const slSpot = (slInput && Number.isFinite(parseFloat(slInput.value)))
        ? parseFloat(slInput.value)
        : (teSpot - defSlOffset);
      const horizonMins = hSlider ? parseInt(hSlider.value) : 60;
      const ivShock = ivSelect ? ivSelect.value : "Auto (Regime-Conditioned)";

      const payload = {
        symbol: state.symbol,
        side: side,
        strike: strike,
        expiry: expiry,
        target_spot: targetSpot,
        sl_spot: slSpot,
        holding_minutes: horizonMins,
        iv_regime_shock: ivShock,
      };

      const res = await fetch( "/api/target-engine/reprice", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (data.error || !data.target || !data.stop_loss) {
        const why = data.message || data.error || "Repricer needs live premium and IV — no theo fill.";
        showToast(why, "");
        const sSub = document.getElementById( "te-strip-sub");
        if (sSub) sSub.textContent = why;
        return;
      }

      // 1. Update Contract Strip
      const sTitle = document.getElementById( "te-strip-title");
      if (sTitle) sTitle.textContent = data.contract || `${state.symbol} ${expiry} ${strike} ${side}`;
      const sSub = document.getElementById( "te-strip-sub");
      if (sSub) sSub.textContent =`(DTE: ${data.dte}d · Lot: ${data.lot_size} · Underlying Fut: ₹${Number(data.base_fut).toLocaleString( "en-IN", { minimumFractionDigits: 1 })})`;
      const sLtp = document.getElementById( "te-strip-ltp");
      if (sLtp) sLtp.textContent =`₹${data.entry_premium.toFixed(2)}`;
      const sTheo = document.getElementById( "te-strip-theo");
      if (sTheo) sTheo.textContent =`₹${data.p_theo_curr.toFixed(2)}`;
      const sIv = document.getElementById( "te-strip-iv");
      if (sIv) sIv.textContent =`${data.strike_iv_pct.toFixed(1)}%`;
      const sDelta = document.getElementById( "te-strip-delta");
      if (sDelta) sDelta.textContent =`${data.greeks.delta >= 0 ? "+": ""}${data.greeks.delta.toFixed(3)}`;
      const sTheta = document.getElementById( "te-strip-theta");
      if (sTheta) sTheta.textContent =`${data.greeks.theta.toFixed(2)}`;
      const sVega = document.getElementById( "te-strip-vega");
      if (sVega) sVega.textContent =`${data.greeks.vega >= 0 ? "+": ""}${data.greeks.vega.toFixed(2)}`;

      // Store contract telemetry for What-If Sliders
      state.teRepriceEntry = data.entry_premium;
      if (data.greeks) {
        state.teRepriceDelta = data.greeks.delta;
        state.teRepriceGamma = data.greeks.gamma;
        state.teRepriceTheta = data.greeks.theta;
        state.teRepriceVega = data.greeks.vega;
      }
      state.teRepriceContract = data.contract;
      if (window.updateWhatIfRepricer) window.updateWhatIfRepricer();

      // 2. Update 4 Real-Time Outcome Metric Cards
      const outTgtLtp = document.getElementById( "te-out-tgt-ltp");
      if (outTgtLtp) outTgtLtp.textContent =`₹${data.target.premium.toFixed(2)}`;
      const outTgtGain = document.getElementById( "te-out-tgt-gain");
      if (outTgtGain) outTgtGain.textContent =`${data.target.gain_pts >= 0 ? "+": ""}${data.target.gain_pts.toFixed(2)} pts (${data.target.gain_pct >= 0 ? "+": ""}${data.target.gain_pct.toFixed(1)}%)`;
      const outTgtSub = document.getElementById( "te-out-tgt-sub");
      if (outTgtSub) outTgtSub.textContent =`Target PnL / Lot: ${data.target.gain_inr >= 0 ? "+": ""}₹${Number(data.target.gain_inr).toLocaleString( "en-IN")} · P(Touch): ${data.target.p_touch}%`;

      const outSlLtp = document.getElementById( "te-out-sl-ltp");
      if (outSlLtp) outSlLtp.textContent =`₹${data.stop_loss.premium.toFixed(2)}`;
      const outSlLoss = document.getElementById( "te-out-sl-loss");
      if (outSlLoss) outSlLoss.textContent =`-${data.stop_loss.loss_pts.toFixed(2)} pts (-${data.stop_loss.loss_pct.toFixed(1)}%)`;
      const outSlSub = document.getElementById( "te-out-sl-sub");
      if (outSlSub) outSlSub.textContent =`Risk / Lot: -₹${Math.abs(Number(data.stop_loss.loss_inr)).toLocaleString( "en-IN")} · P(Touch SL): ${data.stop_loss.p_touch}%`;

      const outRrRatio = document.getElementById( "te-out-rr-ratio");
      if (outRrRatio) outRrRatio.textContent =`1 : ${Number(data.risk_reward.ratio).toFixed(2)}`;
      const outRrVerdict = document.getElementById( "te-out-rr-verdict");
      if (outRrVerdict) {
        outRrVerdict.textContent = data.risk_reward.verdict;
        outRrVerdict.style.color = data.risk_reward.ratio >= 1.8 ? "var(--go)": "var(--spark)";
      }
      const outRrSub = document.getElementById( "te-out-rr-sub");
      if (outRrSub) outRrSub.textContent =`Net Spread: ${data.risk_reward.net_spread_pts >= 0 ? "+": ""}${data.risk_reward.net_spread_pts.toFixed(1)} pts · Breakeven: ₹${Number(data.risk_reward.breakeven).toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`;

      const outEvVal = document.getElementById( "te-out-ev-val");
      if (outEvVal) {
        outEvVal.textContent =`${data.touch_weighted_ev.net_ev_inr >= 0 ? "+": ""}₹${Number(data.touch_weighted_ev.net_ev_inr).toLocaleString( "en-IN")}`;
        outEvVal.style.color = data.touch_weighted_ev.net_ev_inr >= 0 ? "var(--go)": "var(--stop)";
      }
      const outEvVerdict = document.getElementById( "te-out-ev-verdict");
      if (outEvVerdict) {
        outEvVerdict.textContent = data.touch_weighted_ev.expectancy;
        outEvVerdict.style.color = data.touch_weighted_ev.net_ev_inr >= 0 ? "var(--go)": "var(--stop)";
      }
      const outEvSub = document.getElementById( "te-out-ev-sub");
      if (outEvSub) outEvSub.textContent =`Target IV: ${data.target.iv_at_target.toFixed(1)}% (${data.target.d_iv_pts >= 0 ? "+": ""}${data.target.d_iv_pts.toFixed(1)} pts)`;

      // 3. Greek Attribution Breakdown Table
      const attrBody = document.getElementById( "te-greek-attr-body");
      if (attrBody && data.greek_attribution) {
        attrBody.innerHTML = data.greek_attribution.map((row) =>`
          <tr style="border-bottom:1px solid var(--line);font-family:var(--mono)">
            <td style="padding:6px;font-weight:700">${plainChrome(row.phase) || row.phase || ""}</td>
            <td style="padding:6px;color:var(--ink-mute)">${row.spot_move}</td>
            <td style="padding:6px;font-weight:700;color:${row.full_pnl.startsWith( '-') ? 'var(--stop)': 'var(--go)'}">${row.full_pnl}</td>
            <td style="padding:6px;color:var(--spark)">${row.delta_pnl}</td>
            <td style="padding:6px;color:var(--purple)">${row.gamma_pnl}</td>
            <td style="padding:6px;color:var(--warn)">${row.vega_pnl}</td>
            <td style="padding:6px;color:var(--stop)">${row.theta_bleed}</td>
            <td style="padding:6px;color:var(--ink-mute)">${row.residual}</td>
          </tr>
`).join( "");
      }
    } catch (e) {
      console.error( "Error recalculating Target / SL: ", e);
    }
  };

  window.updateSizerPreferences = function () {
    const cap = document.getElementById( "sizer-cap-select");
    const risk = document.querySelector( 'input[name="sizer_risk_radio"]:checked');
    if (cap) state.capital = parseFloat(cap.value);
    if (risk) state.riskPct = parseFloat(risk.value);
    loadRecommendations();
  };

  function renderGoDeskFeed(items) {
    const feed = document.getElementById( "go-desk-feed");
    if (!feed) return;
    const list = Array.isArray(items) ? items : [];
    if (!list.length) {
      feed.innerHTML =`<div class="go-muted">No GO items. Refresh after the book loads.</div>`;
      return;
    }
    // Capture open packs before wipe (refresh otherwise collapses them).
    const prevWhy = {};
    const prevMore = {};
    feed.querySelectorAll( "article.go-desk-card").forEach((art) => {
      const idx = art.getAttribute( "data-go-idx");
      if (idx == null) return;
      const why = art.querySelector( "details.go-why");
      const more = art.querySelector( "details.go-more");
      if (why) prevWhy[idx] = !!why.open;
      if (more) prevMore[idx] = !!more.open;
    });
    state.goDeskWhyOpen = Object.assign({}, state.goDeskWhyOpen || {}, prevWhy);
    state.goDeskMoreOpen = Object.assign({}, state.goDeskMoreOpen || {}, prevMore);
    feed.innerHTML = list.map((d, idx) => {
      const st = d.state || "HOLD";
      const cls = st === "FIRE"? "is-fire": (st === "SCOUT"? "is-scout": "");
      const contracts = d.contracts || [];
      const strikeLine = contracts.length
        ? contracts.map((L) =>
`${L.action || ""} ${L.opt_type || L.type || ""} ${L.strike}`
            + (L.expiry ? `(${L.expiry})`: "")
          ).join(" · ").replace(/\s+/g, " ").trim()
        : "—";
      const legsDetail = contracts.map((L) =>
`${L.action} ${L.opt_type} ${L.strike}${L.expiry ? "( "+ L.expiry +")": ""}${L.ltp != null ? "@₹"+ Number(L.ltp).toFixed(1) : ""}`
      ).join(" · ") || "—";
      const evidence = (d.evidence || []).slice(0, 6).map((e) => {
        const ok = e.pass ? `<span class="go-pass">PASS</span>`: `<span class="go-fail">FAIL</span>`;
        const val = typeof e.value === "object"? JSON.stringify(e.value) : String(e.value);
        return`<tr><td>${e.label || e.factor}</td><td>${val}</td><td>${e.threshold || ""}</td><td>${ok}</td></tr>`;
      }).join( "");
      const risk = d.risk || {};
      const tgt = d.targets || {};
      const inval = d.invalidation || {};
      const fmtPrem = (v) =>(v != null && Number(v) >0) ? ( "₹"+ Number(v).toFixed(1)) : null;
      const fmtSpot = (v) =>(v != null && Number(v) >0) ? ( "spot"+ Number(v).toFixed(0)) : null;
      const t1 = fmtPrem(tgt.t1) || fmtSpot(tgt.spot_t1) || "—";
      const t2 = fmtPrem(tgt.t2) || fmtSpot(tgt.spot_t2) || "—";
      const sl = fmtPrem(tgt.sl) || fmtSpot(tgt.spot_sl)
        || (inval.spot_level != null ? ( "spot"+ Number(inval.spot_level).toFixed(0)) : "—");
      const maxLoss = risk.max_loss_inr != null
        ? `₹${Number(risk.max_loss_inr).toLocaleString( "en-IN")}`
        : (risk.margin_est_inr != null ? `marg ₹${Number(risk.margin_est_inr).toLocaleString( "en-IN")}`: "—");
      const credit = risk.credit_or_debit == null ? "—"
        : (Number(risk.credit_or_debit) >= 0
          ? `+${Number(risk.credit_or_debit).toFixed(1)} cr`
          : `${Number(risk.credit_or_debit).toFixed(1)} db`);
      const beLo = risk.breakeven_low != null ? Number(risk.breakeven_low).toFixed(0) : null;
      const beHi = risk.breakeven_high != null ? Number(risk.breakeven_high).toFixed(0) : null;
      const beLine = (beLo || beHi) ? `${beLo || "—"} / ${beHi || "—"}`: "—";
      const maxProfit = risk.max_profit_inr != null
        ? `₹${Number(risk.max_profit_inr).toLocaleString( "en-IN")}`: "—";
      const ivRv = risk.iv_rv != null
        ? `${Number(risk.iv_rv) >= 0 ? "+": ""}${Number(risk.iv_rv).toFixed(1)}`: null;
      return`
        <article class="go-desk-card ${cls}"data-go-idx="${idx}">
          <div class="go-blotter">
            <div class="go-blotter-top">
              <span class="go-state-pill">${st} ${d.score != null ? Number(d.score).toFixed(0) : ""}</span>
              <span class="go-card-title">${d.mode || "—"}</span>
              <span class="go-enter-badge">${d.strategy_key || "GO"}</span>
              <div class="go-kv-row">
                <span class="go-kv"><i>Strike</i><b>${strikeLine}</b></span>
                <span class="go-kv"><i>Tgt</i><b>${t1}${t2 !== "—"? "/"+ t2 : ""}</b></span>
                <span class="go-kv"><i>SL</i><b>${sl}</b></span>
                <span class="go-kv"><i>Trail</i><b>${tgt.trail_rule || "—"}</b></span>
              </div>
              <div class="go-actions">
                ${String(st).toUpperCase() === "FIRE"? `
                <button type="button"class="btn btn-primary go-desk-stage"data-go-idx="${idx}">Stage</button>
                <button type="button"class="btn btn-secondary go-desk-skip"data-go-idx="${idx}">Skip</button>
`: ""}
              </div>
            </div>
            <div class="go-blotter-links">
              <details class="go-more"${state.goDeskMoreOpen && state.goDeskMoreOpen[String(idx)] ? "open": ""}>
                <summary>Details</summary>
                ${d.thesis ? `<div class="go-muted go-thesis-one">${d.thesis}</div>`: ""}
                <div class="go-legs-line">${legsDetail}</div>
                <div class="go-kv-row go-kv-wrap">
                  <span class="go-kv"><i>Enter</i><b>${d.enter_rule || "—"} · ${d.size_tier || "—"}</b></span>
                  <span class="go-kv"><i>Cr/Db</i><b>${credit}</b></span>
                  <span class="go-kv"><i>MaxL</i><b>${maxLoss}</b></span>
                  <span class="go-kv"><i>MaxP</i><b>${maxProfit}</b></span>
                  <span class="go-kv"><i>BE</i><b>${beLine}</b></span>
                  ${ivRv != null ? `<span class="go-kv"><i>IV−RV</i><b>${ivRv}</b></span>`: ""}
                </div>
              </details>
              <details class="go-why"${state.goDeskWhyOpen && state.goDeskWhyOpen[String(idx)] ? "open": ""}>
                <summary>Why</summary>
                <table><thead><tr><th>Factor</th><th>Value</th><th>Threshold</th><th>Result</th></tr></thead>
                <tbody>${evidence || "<tr><td colspan='4'>No evidence</td></tr>"}</tbody></table>
              </details>
            </div>
          </div>
        </article>`;
    }).join( "");
    state.goDeskItems = list;
    feed.querySelectorAll( ".go-desk-stage").forEach((btn) => {
      btn.addEventListener( "click", () => {
        const i = parseInt(btn.getAttribute( "data-go-idx") || "-1", 10);
        const d = state.goDeskItems && state.goDeskItems[i];
        if (!d) return;
        state.lastGoDecision = d;
        stageGoDecision();
      });
    });
    feed.querySelectorAll( ".go-desk-skip").forEach((btn) => {
      btn.addEventListener( "click", () => {
        const i = parseInt(btn.getAttribute( "data-go-idx") || "-1", 10);
        const d = state.goDeskItems && state.goDeskItems[i];
        if (!d) return;
        state.lastGoDecision = d;
        skipGoDecision();
      });
    });
    feed.querySelectorAll( "article.go-desk-card details.go-why").forEach((why) => {
      why.addEventListener( "toggle", () => {
        const art = why.closest( "article.go-desk-card");
        const idx = art && art.getAttribute( "data-go-idx");
        if (idx == null) return;
        if (!state.goDeskWhyOpen) state.goDeskWhyOpen = {};
        state.goDeskWhyOpen[idx] = !!why.open;
      });
    });
    feed.querySelectorAll( "article.go-desk-card details.go-more").forEach((more) => {
      more.addEventListener( "toggle", () => {
        const art = more.closest( "article.go-desk-card");
        const idx = art && art.getAttribute( "data-go-idx");
        if (idx == null) return;
        if (!state.goDeskMoreOpen) state.goDeskMoreOpen = {};
        state.goDeskMoreOpen[idx] = !!more.open;
      });
    });
  }

  async function loadGoDeskFeed() {
    const feed = document.getElementById( "go-desk-feed");
    if (!feed) return;
    return runSingleFlight( "goDeskFeed", async () => {
    const ctx = requestContext();
    try {
      const url =`/api/go/feed?symbol=${encodeURIComponent(ctx.symbol)}&window=${encodeURIComponent(ctx.window)}&mode=${encodeURIComponent(state.goMode || "directional")}&delta_pref=${encodeURIComponent(state.goDelta)}`;
      const res = await fetch(url);
      const data = await res.json().catch(() =>({}));
      if (isStaleRequest(ctx, data)) {
        markStaleReload("goDeskFeed");
        return;
      }
      if (!(await noteFetchResult( "GO Desk", res, data))) {
        feed.innerHTML =`<div class="go-muted">${data.detail || "GO Desk unavailable"}</div>`;
        return;
      }
      if (isStaleRequest(ctx, data)) {
        markStaleReload("goDeskFeed");
        return;
      }
      rememberSpotSot(data);
      renderGoDeskFeed(data.items || []);
      const effEl = document.getElementById( "go-desk-eff-strip");
      if (effEl) {
        const effSym = ctx.symbol;
        const effWin = ctx.window;
        Promise.all([
          fetch( `/api/go/efficiency?symbol=${encodeURIComponent(effSym)}`).then((r) =>r.json()),
          fetch( `/api/go/open?symbol=${encodeURIComponent(effSym)}&window=${encodeURIComponent(effWin)}`).then((r) =>r.json()).catch(() =>({ open: [] })),
        ]).then(([eff, openPayload]) => {
          if (isStaleRequest({ symbol: effSym, window: effWin }, null)) return;
          const c = eff.counts || {};
          const openN = eff.open_positions != null ? eff.open_positions : ((openPayload.open || []).length);
          const proc = eff.process || {};
          const sess = eff.session || {};
          const sp = sess.pnl || {};
          const parts = [
`Today ${sess.date || ""}`.trim(),
`FIRE ${sess.emit_fire ?? 0}`,
`staged ${(sess.counts || {}).STAGE ?? 0}`,
`skip ${(sess.counts || {}).SKIP ?? 0}`,
          ];
          if (sess.stage_rate_vs_fire_emit != null) parts.push( `stage/FIRE ${sess.stage_rate_vs_fire_emit}`);
          if (sp.net_pnl_inr != null) {
            const n = Number(sp.net_pnl_inr);
            const s =`₹${Math.abs(n).toLocaleString( "en-IN", { maximumFractionDigits: 0 })}`;
            parts.push( `net ${n < 0 ? "−": n >0 ? "+": ""}${s}`);
          }
          if (sp.win_rate != null) parts.push( `WR ${Math.round(sp.win_rate * 100)}%`);
          if (sp.stale_settled) {
            // Closed off a mark that trailed the close: not a live exit. Show the live-priced net.
            const x = Number(sp.net_pnl_ex_stale_inr);
            const xs =`₹${Math.abs(x).toLocaleString( "en-IN", { maximumFractionDigits: 0 })}`;
            parts.push( `${sp.stale_settled} on stale marks · live-priced net ${x < 0 ? "−": x >0 ? "+": ""}${xs}`);
          }
          if (sess.unrealized_pnl_inr != null) {
            const u = Number(sess.unrealized_pnl_inr);
            const s =`₹${Math.abs(u).toLocaleString( "en-IN", { maximumFractionDigits: 0 })}`;
            parts.push( `MTM ${u < 0 ? "−": u >0 ? "+": ""}${s}`);
          }
          if (sess.verdict) parts.push(sess.verdict.replace(/_/g, " "));
          parts.push( `open ${openN}`);
          if (eff.edge_ratio != null) parts.push( `all-time edge ${eff.edge_ratio}`);
          // Capture: realised / peak on winners; losses split into given-back vs never-green.
          const cap = sess.capture || {};
          if (cap.median_capture_ratio != null) parts.push( `capture ${cap.median_capture_ratio}`);
          if (cap.round_trips) parts.push( `given back ${cap.round_trips}`);
          if (cap.never_green) parts.push( `never green ${cap.never_green}`);
          if (proc.evidence_complete_pct != null) parts.push( `evidence ${proc.evidence_complete_pct}%`);
          const trailed = (openPayload.open || []).filter((o) =>o.trail_armed).length;
          if (trailed) parts.push( `trail armed ${trailed}`);
          effEl.textContent = parts.join(" · ");
        }).catch((err) =>notePrefCatch( "GO Desk", err));
      }
    } catch (e) {
      setFetchDegraded( "GO Desk", e.message || "network error");
      feed.innerHTML =`<div class="go-muted">GO Desk error — ${e.message || "unavailable"}</div>`;
    }
    });
  }

  // 26-Nov: show what the book has actually paid for, from RESOLVED setups only.
  // Tier is the last-saved label; the verdict line says when the tier is not predicting outcomes.
  function renderRecEvidence(ev) {
    const tr = ev && ev.trade_recs;
    if (!tr || !tr.resolved_n) {
      window._recEvidence = null;
      return;
    }
    window._recEvidence = tr;
    let strip = document.getElementById( "rec-evidence-strip");
    if (!strip) {
      strip = document.createElement( "div");
      strip.id ="rec-evidence-strip";
      const anchor = document.getElementById( "strategy-effectiveness-card");
      if (!anchor || !anchor.parentNode) return;
      anchor.parentNode.insertBefore(strip, anchor);
    }
    const minN = tr.min_n || 30;
    const cell = (label, b) => {
      if (!b) return`<span style="color:var(--ink-mute)">${label} —</span>`;
      const thin = b.n < minN;
      const col = thin ? "var(--ink-mute)": (b.win_rate >= 50 ? "var(--go)": "var(--stop)");
      return`<span>${label} <b style="color:${col}">${b.win_rate}%</b><span style="color:var(--ink-mute)">n=${b.n}${thin ? "(thin)": ""}</span></span>`;
    };
    const tierCells = [ "HIGH", "MEDIUM", "LOW"].map((t) =>cell(t, tr.by_tier && tr.by_tier[t])).join(" · ");
    const playCells = Object.entries(tr.by_play || {})
      .slice(0, 7)
      .map(([p, b]) =>cell(p, b))
      .join(" · ");
    const borderCol = tr.tier_inverted ? "rgba(239,68,68,.45)": "var(--line)";
    const verdictCol = tr.tier_inverted ? "var(--stop)": "var(--ink-mute)";
    strip.innerHTML =`
      <div style="background:var(--surface-2);border:1px solid ${borderCol};border-radius:8px;padding:10px 14px;margin-bottom:16px;font-size:0.76rem">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:6px;margin-bottom:6px">
          <span style="font-size:0.72rem;font-weight:750;text-transform:uppercase;color:var(--ink-mute)">Evidence · resolved setups only</span>
          <span style="font-family:var(--mono);color:var(--ink-mute)">${tr.resolved_n} resolved · win ${tr.win_rate ?? "—"}% (TGT before SL / invalidation)</span>
        </div>
        <div style="font-family:var(--mono);line-height:1.7">By conviction tier: ${tierCells}</div>
        <div style="font-family:var(--mono);line-height:1.7">By play: ${playCells || "—"}</div>
        <div style="margin-top:6px;color:${verdictCol}">${tr.verdict || ""} <span style="color:var(--ink-mute)">Tier is the last-saved label.</span></div>
      </div>`;
  }

  // Per-card chip: how this play and tier have actually performed on resolved setups.
  function evidenceChipsForIdea(idea) {
    const ev = window._recEvidence;
    if (!ev) return"";
    const pb = ev.by_play && ev.by_play[idea.play_badge];
    const tb = ev.by_tier && idea.conviction_tier && ev.by_tier[idea.conviction_tier];
    const chip = (text, bad, tip) =>
`<span title="${tip}"style="font-size:0.64rem;border:1px solid var(--line);color:${bad ? "var(--stop)": "var(--ink-mute)"};padding:1px 5px;border-radius:3px;font-family:var(--mono)">${text}</span>`;
    let html ="";
    if (pb) {
      html += chip( `play hist ${pb.win_rate}% · n=${pb.n}`, pb.n >= 30 && pb.win_rate < 40, "Historical win rate for this play, resolved setups only");
    }
    if (tb) {
      const inv = Boolean(ev.tier_inverted && idea.conviction_tier === "HIGH");
      html += chip( `${idea.conviction_tier} hist ${tb.win_rate}% · n=${tb.n}`, inv, "Historical win rate for this conviction tier, resolved setups only");
    }
    return html;
  }

  async function loadRecommendations() {
    if (_inflightPolls.recommendations) {
      markStaleReload("recommendations");
      return;
    }
    _inflightPolls.recommendations = true;
    _lastPollAt.recommendations = Date.now();
    try {
      loadGoDeskFeed();
      const ctx = requestContext();
      const res = await fetch( `/api/recommendations?symbol=${encodeURIComponent(ctx.symbol)}&window=${encodeURIComponent(ctx.window)}&capital=${state.capital}&risk=${state.riskPct}`);
      const data = await res.json().catch(() =>({}));
      if (!(await noteFetchResult( "Recommendations", res, data))) return;
      if (isStaleRequest(ctx, data)) {
        markStaleReload("recommendations");
        return;
      }
      rememberSpotSot(data);
      const lotEl = document.getElementById( "hud-lot-size");
      const lot = data.hud && data.hud.lot_size;
      if (lotEl && lot) lotEl.textContent =`${lot} Qty/lot`;

      // Check if off-market closed card needs to be shown
      let noticeContainer = document.getElementById( "rec-closed-notice-container");
      if (!noticeContainer) {
        noticeContainer = document.createElement( "div");
        noticeContainer.id ="rec-closed-notice-container";
        const targetSection = document.getElementById( "higher-ce-container")?.closest( "div[style*='margin-bottom:28px']");
        if (targetSection && targetSection.parentNode) {
          targetSection.parentNode.insertBefore(noticeContainer, targetSection);
        }
      }

      // Populate effectiveness metrics if present
      if (data.hud) {
        const riskInr = Number(data.hud.max_risk_budget || 0);
        const capInr = Number(data.hud.account_capital || 0);
        const budgetEl = document.getElementById( "hud-risk-budget");
        const sizerBudget = document.getElementById( "sizer-budget-val");
        const outlayEl = document.getElementById( "hud-outlay-cap");
        if (budgetEl) budgetEl.textContent =`₹${riskInr.toLocaleString( "en-IN")} / trade`;
        if (sizerBudget) sizerBudget.textContent =`₹${riskInr.toLocaleString( "en-IN")} / trade`;
        if (outlayEl) outlayEl.textContent =`₹${Math.round(capInr * 0.15).toLocaleString( "en-IN")}`;
      }
      if (data.effectiveness_summary) {
        const eff = data.effectiveness_summary;
        const totalTrackedEl = document.getElementById( "eff-total-tracked");
        const tgtRateEl = document.getElementById( "eff-tgt-rate");
        const slRateEl = document.getElementById( "eff-sl-rate");
        const invalRateEl = document.getElementById( "eff-inval-rate");
        const avgRrEl = document.getElementById( "eff-avg-rr");
        if (totalTrackedEl) totalTrackedEl.textContent =`${eff.total_tracked} setups`;
        if (tgtRateEl) tgtRateEl.textContent =`${eff.target_hit_rate}%`;
        if (slRateEl) slRateEl.textContent =`${eff.stop_loss_rate}%`;
        if (invalRateEl) invalRateEl.textContent =`${eff.spot_invalidation_rate}%`;
        if (avgRrEl) avgRrEl.textContent = eff.avg_realized_rr == null ? "—": `1 : ${eff.avg_realized_rr}`;
      }
      renderRecEvidence(data.evidence);

      if (data.is_market_closed) {
        const ow = data.opening_watch || state.openingWatch || null;
        const staged = ow && String(ow.status || "").toUpperCase() === "STAGED";
        if (noticeContainer) {
          if (staged) {
            noticeContainer.innerHTML =`
              <div style="background:var(--surface-2);border:1px dashed var(--warn);border-radius:12px;padding:18px 20px;margin-bottom:24px">
                <div style="font-size:0.72rem;font-weight:800;color:var(--warn);letter-spacing:0.05em;margin-bottom:6px">PRE-OPEN WATCH</div>
                <div style="font-size:0.95rem;font-weight:700;color:var(--ink);margin-bottom:4px">${plainChrome(ow.title) || ow.title || "Staged opening watch"}</div>
                <p style="font-size:0.84rem;color:var(--ink-mute);margin:0 0 8px;line-height:1.45">
                  ${plainChrome(ow.trigger) || ow.trigger || "Confirm after a post-09:15 hold/fail. Not a Trade Idea — no VWAP score yet."}
                </p>
                <p style="font-size:0.78rem;color:var(--ink-faint);margin:0">
                  Full trigger, invalidation, and structure live on the pre-market card. Ideas own the session only after 09:15.
                </p>
              </div>
`;
          } else {
            noticeContainer.innerHTML =`
              <div style="background:var(--surface-2);border:1px solid var(--line);border-radius:12px;padding:32px 24px;text-align:center;margin-bottom:24px">
                <div style="font-size:2rem;margin-bottom:10px"></div>
                <div style="font-size:1.1rem;font-weight:800;color:var(--ink);margin-bottom:6px">Session Closed · Off-Market Hours</div>
                <p style="font-size:0.84rem;color:var(--ink-mute);margin:0 auto;max-width:580px;line-height:1.5">
                  Broker API polling and NSE live feeds are paused after market hours.
                  Recommendations run during the F&O session (09:15 – 15:40 IST).
                </p>
              </div>
`;
          }
        }
        renderClusterList( "higher-ce-container", [], "CE", false);
        renderClusterList( "higher-pe-container", [], "PE", false);
        renderClusterList( "fallback-ce-container", [], "CE", false);
        renderClusterList( "fallback-pe-container", [], "PE", false);
        renderClusterList( "tactical-ce-container", [], "CE", false);
        renderClusterList( "tactical-pe-container", [], "PE", false);
        loadRecommendationHistory();
        loadSentinelRecommendations();
        return;
      }
      const hiCe = (data.higher_conviction && data.higher_conviction.ce_clusters) || [];
      const hiPe = (data.higher_conviction && data.higher_conviction.pe_clusters) || [];
      const loCe = (data.fallback_tier && data.fallback_tier.ce_clusters) || [];
      const loPe = (data.fallback_tier && data.fallback_tier.pe_clusters) || [];
      const tacCe = (data.tactical_tier && data.tactical_tier.ce_clusters) || [];
      const tacPe = (data.tactical_tier && data.tactical_tier.pe_clusters) || [];
      const noIdeas = !(hiCe.length || hiPe.length || loCe.length || loPe.length || tacCe.length || tacPe.length);
      const refuseMsg = (data.executive_summary || "").trim();
      const refuseBias = String(data.top_recommended_side || "").toUpperCase() === "NONE"
        || /missing|unavailable|not built|paused|awaiting/i.test(refuseMsg);
      if (noticeContainer) {
        if (noIdeas && refuseMsg && refuseBias) {
          noticeContainer.innerHTML =`
            <div style="background:var(--surface-2);border:1px solid var(--line);border-radius:12px;padding:20px 22px;margin-bottom:20px">
              <div style="font-size:0.78rem;font-weight:800;color:var(--spark);margin-bottom:4px;letter-spacing:0.04em">IDEAS WITHHELD</div>
              <p style="font-size:0.86rem;color:var(--ink);margin:0;line-height:1.45">${refuseMsg}</p>
            </div>`;
        } else {
          noticeContainer.innerHTML ="";
        }
      }

      // Render Higher Conviction: CE on Left, PE on Right
      renderClusterList( "higher-ce-container", data.higher_conviction ? data.higher_conviction.ce_clusters : [], "CE", false);
      renderClusterList( "higher-pe-container", data.higher_conviction ? data.higher_conviction.pe_clusters : [], "PE", false);

      // Render Secondary Conviction: CE on Left, PE on Right
      renderClusterList( "fallback-ce-container", data.fallback_tier ? data.fallback_tier.ce_clusters : [], "CE", data.ce_fallback_active);
      renderClusterList( "fallback-pe-container", data.fallback_tier ? data.fallback_tier.pe_clusters : [], "PE", data.pe_fallback_active);

      // Render Tactical Opportunities: CE on Left, PE on Right
      renderClusterList( "tactical-ce-container", data.tactical_tier ? data.tactical_tier.ce_clusters : [], "CE", data.ce_tactical_active);
      renderClusterList( "tactical-pe-container", data.tactical_tier ? data.tactical_tier.pe_clusters : [], "PE", data.pe_tactical_active);

      // Also render recommendation history table & Sentinel recommendations
      loadRecommendationHistory({ background: true });
      loadSentinelRecommendations();
    } catch (e) {
      setFetchDegraded( "Recommendations", e.message || "network error");
      console.error( "Error loading recommendations: ", e);
    } finally {
      _inflightPolls.recommendations = false;
      if (_pendingReload.recommendations) {
        _pendingReload.recommendations = false;
        queueMicrotask(() =>loadRecommendations());
      }
    }
  }

  // ---------------------------------------------------------------------------
  // Sentinel OrderFlow Signal-Based Recommendations
  // ---------------------------------------------------------------------------
  async function loadSentinelRecommendations() {
    const tbody = document.getElementById( "sentinel-rec-tbody");
    if (!tbody) return;
    if (_inflightPolls.sentinelRecs) return;
    _inflightPolls.sentinelRecs = true;

    const sessionSel = document.getElementById( "sentinel-rec-session-select");
    const sessionVal = sessionSel ? sessionSel.value : "today";

    const symSel = document.getElementById( "sentinel-rec-symbol-select");
    let sym = symSel ? symSel.value : "CURRENT";
    const usedCurrent = sym === "CURRENT";
    if (usedCurrent) sym = state.symbol || "NIFTY";
    const requestedSym = String(sym || "").toUpperCase();

    const statusSel = document.getElementById( "sentinel-rec-status-select");
    const statusVal = statusSel ? statusSel.value : "ALL";

    try {
      const url =`/api/recommendations/sentinel?symbol=${encodeURIComponent(requestedSym)}&session=${encodeURIComponent(sessionVal)}&status=${encodeURIComponent(statusVal)}&limit=100`;
      const res = await fetch(url);
      if (!res.ok) throw new Error( `HTTP ${res.status}`);
      const data = await res.json();
      // When filter is CURRENT, discard if the header index switched mid-flight.
      if (usedCurrent && requestedSym !== String(state.symbol || "").toUpperCase()) return;
      renderSentinelRecommendations(data);
    } catch (err) {
      console.warn( "Failed to load sentinel recommendations: ", err);
      if (tbody) {
        tbody.innerHTML =`<tr><td colspan="10"style="text-align:center;padding:24px;color:var(--stop)">Failed to load Sentinel recommendations. Click Refresh to retry.</td></tr>`;
      }
    } finally {
      _inflightPolls.sentinelRecs = false;
    }
  }
  window.loadSentinelRecommendations = loadSentinelRecommendations;

  // Checkbox is owned by the client after first hydrate. List polling must not
  // overwrite it (stale GETs / missing auto_paper were unchecking on every refresh).
  window._sentinelAutoPaper = (window._sentinelAutoPaper !== undefined)
    ? !!window._sentinelAutoPaper
    : true;
  window._sentinelAutoPaperHydrated = window._sentinelAutoPaperHydrated || false;

  function _applySentinelAutoPaperUI(enabled) {
    const on = !!enabled;
    window._sentinelAutoPaper = on;
    window._sentinelAutoPaperHydrated = true;
    const autoEl = document.getElementById( "sentinel-auto-paper-toggle");
    if (autoEl && autoEl.checked !== on) autoEl.checked = on;
    const paperBadge = document.getElementById( "sentinel-paper-mode-badge");
    if (paperBadge) {
      paperBadge.textContent = on ? "Paper: auto-open": "Paper: confirm";
      paperBadge.style.color = on ? "var(--go)": "var(--ink-mute)";
    }
  }

  window.toggleSentinelAutoPaper = async function (enabled) {
    const next = !!enabled;
    const prev = !!window._sentinelAutoPaper;
    // Keep the native checkbox state the user just clicked; only revert on API failure.
    _applySentinelAutoPaperUI(next);
    try {
      const res = await fetch( "/api/recommendations/sentinel/auto-paper", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ enabled: next }),
      });
      const data = await res.json().catch(() =>({}));
      if (!res.ok) throw new Error(data.error || data.detail || `HTTP ${res.status}`);
      _applySentinelAutoPaperUI(typeof data.auto_paper === "boolean"? data.auto_paper : next);
    } catch (err) {
      console.warn( "Failed to toggle auto-paper: ", err);
      _applySentinelAutoPaperUI(prev);
      const paperBadge = document.getElementById( "sentinel-paper-mode-badge");
      if (paperBadge) {
        paperBadge.textContent ="Paper: toggle failed — restart server? ";
        paperBadge.style.color ="var(--stop)";
      }
    }
  };

  window.confirmSentinelPaper = async function (recId) {
    if (!recId) return;
    try {
      const res = await fetch( `/api/recommendations/sentinel/${encodeURIComponent(recId)}/confirm-paper`, {
        method: "POST",
      });
      if (!res.ok) throw new Error( `HTTP ${res.status}`);
      loadSentinelRecommendations();
    } catch (err) {
      console.warn( "Failed to confirm paper trade: ", err);
    }
  };

  window._expandedSentinelRecs = window._expandedSentinelRecs || new Set();
  window.toggleSentinelRecExpand = function (recId) {
    if (!recId) return;
    if (window._expandedSentinelRecs.has(recId)) window._expandedSentinelRecs.delete(recId);
    else window._expandedSentinelRecs.add(recId);
    if (window._cachedSentinelRecData) renderSentinelRecommendations(window._cachedSentinelRecData);
  };

  function renderSentinelRecommendations(data) {
    const tbody = document.getElementById( "sentinel-rec-tbody");
    if (!tbody) return;

    window._cachedSentinelRecData = data;
    const recs = (data && data.recommendations) || [];
    const metrics = (data && data.metrics) || {};

    // Hydrate once from server; later polls must not fight the user's click.
    if (!window._sentinelAutoPaperHydrated && data && typeof data.auto_paper === "boolean") {
      _applySentinelAutoPaperUI(data.auto_paper);
    } else if (window._sentinelAutoPaperHydrated) {
      _applySentinelAutoPaperUI(window._sentinelAutoPaper);
    }
    const contractEl = document.getElementById( "sentinel-contract-strip");
    if (contractEl && metrics.contract) {
      const c = metrics.contract;
      contractEl.textContent =`Target = ${c.target} · Stop = ${c.stop} · Paper = ${c.paper}`;
    }
    // 26-Nov: live evidence (pre-cost option points) by symbol, so the book shows where it has paid.
    const sev = data && data.evidence;
    if (contractEl && sev && sev.resolved_n) {
      let line = document.getElementById( "sentinel-evidence-line");
      if (!line) {
        line = document.createElement( "div");
        line.id ="sentinel-evidence-line";
        line.style.cssText ="font-size:0.72rem;color:var(--ink-mute);font-family:var(--mono);margin-top:4px";
        contractEl.insertAdjacentElement( "afterend", line);
      }
      const fmt = (v) =>(v >= 0 ? "+": "") + v;
      const bySym = Object.entries(sev.by_symbol || {})
        .map(([s, b]) =>`${s} ${fmt(b.mean_pts)} pts (hit ${b.hit_rate}%, n=${b.n}${b.n < (sev.min_n || 30) ? ", thin": ""})`)
        .join(" · ");
      const replay = sev.excluded_untagged ? ` · ${sev.excluded_untagged} replay rows excluded`: "";
      line.textContent =`Live evidence: ${sev.resolved_n} closed · hit ${sev.hit_rate}% · mean ${fmt(sev.mean_pts)} pts pre-cost · ${bySym}${replay}`;
    }

    const badgeEl = document.getElementById( "sentinel-rec-count-badge");
    if (badgeEl) badgeEl.textContent =`${recs.length} Setups`;

    const setTxt = (id, txt) => {
      const el = document.getElementById(id);
      if (el) el.textContent = txt;
    };
    setTxt( "sentinel-kpi-total", metrics.total_trades !== undefined ? metrics.total_trades : "0");
    setTxt( "sentinel-kpi-active", metrics.active_trades !== undefined ? metrics.active_trades : "0");
    setTxt( "sentinel-kpi-winrate", metrics.resolved_trades >0 ? `${metrics.win_rate_pct}% (${metrics.target_hits}/${metrics.resolved_trades})`: "—");
    const slPct = metrics.resolved_trades >0 ? Math.round((metrics.sl_hits / metrics.resolved_trades) * 100) : 0;
    setTxt( "sentinel-kpi-slrate", metrics.resolved_trades >0 ? `${slPct}% (${metrics.sl_hits}/${metrics.resolved_trades})`: "—");

    const pnlEl = document.getElementById( "sentinel-kpi-pnl");
    if (pnlEl) {
      const pnl = metrics.realized_pnl_inr || 0;
      pnlEl.textContent =`₹${pnl >= 0 ? "+": ""}${Math.round(pnl).toLocaleString()}`;
      pnlEl.style.color = pnl >= 0 ? "var(--go)": "var(--stop)";
    }
    setTxt( "sentinel-kpi-rr", metrics.realized_rr ? `1 : ${metrics.realized_rr}`: "—");

    if (recs.length === 0) {
      tbody.innerHTML =`<tr><td colspan="10"style="text-align:center;padding:24px;color:var(--ink-mute)">No OrderFlow recommendations recorded for this session.</td></tr>`;
      return;
    }

    let html ="";
    recs.forEach((r) => {
      const dt = r.triggered_at || "";
      const trigDate = dt.substring(0, 10);
      const trigTime = dt.substring(11, 19) || dt;
      const isCall = (r.side || "").toUpperCase() === "CE";
      const biasCls = isCall
        ? "color:var(--go);background:rgba(34,197,94,.12);border:1px solid rgba(34,197,94,.3)"
        : "color:var(--stop);background:rgba(239,68,68,.12);border:1px solid rgba(239,68,68,.3)";

      const sigs = r.contributing_signals || [];
      const primarySig = sigs.length >0 ? sigs[0] : {};
      const latestSig = sigs.length >0 ? sigs[sigs.length - 1] : {};
      const sigType = r.latest_signal_type || latestSig.signal_type || primarySig.signal_type || (isCall ? "CONT_BULL": "CONT_BEAR");
      const activeCount = sigs.filter((s) =>s.status === "ACTIVE").length;
      const latestTime = (r.latest_signal_at || latestSig.triggered_at || "").substring(11, 19);
      const expanded = window._expandedSentinelRecs.has(r.rec_id);

      let stBadge ="";
      if (r.status === "ACTIVE") {
        stBadge =`<span style="display:inline-flex;align-items:center;gap:4px;background:rgba(107,140,255,.15);color:var(--spark);border:1px solid rgba(107,140,255,.35);padding:2px 8px;border-radius:10px;font-weight:750;font-size:0.70rem"><span class="pulse-dot"style="display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--spark)"></span> ACTIVE</span>`;
      } else if (r.status === "TARGET_HIT") {
        stBadge =`<span style="background:rgba(34,197,94,.15);color:var(--go);border:1px solid rgba(34,197,94,.35);padding:2px 8px;border-radius:10px;font-weight:750;font-size:0.70rem">TARGET HIT</span>`;
      } else if (r.status === "SPOT_INVAL" || r.status === "SL_HIT") {
        stBadge =`<span style="background:rgba(239,68,68,.15);color:var(--stop);border:1px solid rgba(239,68,68,.35);padding:2px 8px;border-radius:10px;font-weight:750;font-size:0.70rem">SPOT INVAL</span>`;
      } else {
        stBadge =`<span style="background:var(--surface-3);color:var(--ink-mute);padding:2px 6px;border-radius:4px;font-size:0.70rem">${r.status || "CLOSED"}</span>`;
      }

      const entryPx = Number(r.option_entry || 0);
      const currPx = Number(r.current_ltp || entryPx);
      const exitPx = r.exit_price ? Number(r.exit_price) : null;
      const dispPx = exitPx !== null ? exitPx : currPx;
      const pts = Number(r.pnl_pts !== undefined ? r.pnl_pts : dispPx - entryPx);
      const pct = Number(r.pnl_pct !== undefined ? r.pnl_pct : entryPx >0 ? (pts / entryPx) * 100 : 0);
      const pnlCol = pts >= 0 ? "var(--go)": "var(--stop)";
      const expiryTag = r.expiry || "";
      const dteTag = r.dte_days != null ? `DTE ${Number(r.dte_days).toFixed(1)}`: "";
      const ivTag = r.atm_iv != null ? `IV ${(Number(r.atm_iv) * 100).toFixed(1)}%`: "";

      const ptTag = r.paper_trade_id
        ? `<span style="font-family:var(--mono);font-size:0.68rem;color:var(--spark)"title="${r.paper_trade_id}">${r.paper_trade_id.substring(0, 13)}…</span>`
        : (r.status === "ACTIVE"
          ? `<button class="btn btn-secondary"style="font-size:0.66rem;padding:2px 6px"onclick="window.confirmSentinelPaper( '${r.rec_id}')">Confirm</button>`
          : `<span style="color:var(--ink-mute)">—</span>`);

      const stackDetail = expanded && sigs.length
        ? `<tr style="background:var(--surface-3)"><td colspan="10"style="padding:8px 12px;font-size:0.68rem;font-family:var(--mono);color:var(--ink-mute)">${
            sigs.map((s) =>`${s.triggered_at || ""} · ${s.signal_type || ""} · score ${s.score || "—"} · spot tgt ${s.spot_target || "—"} · inval ${s.spot_invalidation || "—"} · ${s.status || ""}`).join( "<br>")
          }</td></tr>`
        : "";

      html +=`
        <tr style="border-bottom:1px solid var(--line);vertical-align:middle">
          <td>
            <span style="font-family:var(--mono);font-weight:700;color:var(--ink)">${trigTime}</span><br>
            <span style="font-size:0.66rem;color:var(--ink-mute);font-family:var(--mono)">${trigDate}</span>
            ${latestTime && latestTime !== trigTime ? `<div style="font-size:0.64rem;color:var(--spark);font-family:var(--mono);margin-top:2px"title="Latest contributing signal trigger time">${latestTime}</div>`: ""}
          </td>
          <td>
            <span style="font-weight:750;color:var(--ink);display:block;font-size:0.72rem">${sigType}</span>
            <div style="display:flex;align-items:center;gap:4px;margin-top:2px">
              <span style="display:inline-block;padding:1px 5px;border-radius:3px;font-size:0.66rem;font-weight:750;${biasCls}">${isCall ? "LONG": "SHORT"}</span>
              ${sigs.length >1 ? `<button style="font-size:0.64rem;padding:1px 4px;border-radius:3px;background:rgba(107,140,255,.12);color:var(--spark);border:1px solid rgba(107,140,255,.3);cursor:pointer"onclick="window.toggleSentinelRecExpand( '${r.rec_id}')">${sigs.length} stacked</button>`: ""}
            </div>
          </td>
          <td>
            <b style="font-size:0.78rem">${r.symbol} ${Math.round(r.strike)} ${r.side}</b>
            ${expiryTag ? `<div style="font-size:0.64rem;color:var(--ink-mute);font-family:var(--mono)">${expiryTag}${dteTag ? " · "+ dteTag : ""}${ivTag ? " · "+ ivTag : ""}</div>`: ""}
          </td>
          <td>
            <span style="color:var(--ink)">Entry: ₹${Number(r.spot_entry || 0).toLocaleString(undefined, { minimumFractionDigits: 1, maximumFractionDigits: 1 })}</span><br>
            <span style="font-size:0.68rem;color:var(--ink-mute);font-family:var(--mono)">Inval: ₹${Number(r.spot_invalidation || 0).toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 0 })} | Tgt: ₹${Number(r.spot_target || 0).toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 0 })}</span>
          </td>
          <td>
            <b style="font-family:var(--mono)">₹${entryPx.toFixed(1)}</b>
          </td>
          <td>
            <span style="color:var(--go);font-family:var(--mono);font-weight:700">Tgt: ₹${Number(r.option_target || 0).toFixed(1)}</span><br>
            <span style="color:var(--ink-mute);font-family:var(--mono);font-size:0.68rem"title="Display only — stop is spot invalidation on 5m close">Opt SL*: ₹${Number(r.option_sl || 0).toFixed(1)}</span>
          </td>
          <td>
            <span style="font-family:var(--mono);font-weight:750">₹${dispPx.toFixed(1)}</span><br>
            <span style="font-family:var(--mono);font-size:0.68rem;font-weight:750;color:${pnlCol}">${pts >= 0 ? "+": ""}${pts.toFixed(1)} (${pct >= 0 ? "+": ""}${pct.toFixed(1)}%)</span>
          </td>
          <td>
            <span style="font-family:var(--mono);font-size:0.70rem">${sigs.length} sig (${activeCount} act)</span>
          </td>
          <td style="text-align:center">
            ${stBadge}
          </td>
          <td style="text-align:right">
            ${ptTag}
          </td>
        </tr>
        ${stackDetail}
`;
    });

    tbody.innerHTML = html;
  }

  // ---------------------------------------------------------------------------
  // Trade Recommendation History & Intraday Lifecycle Audit
  // ---------------------------------------------------------------------------
  window._expandedHistoryCards = window._expandedHistoryCards || new Set();
  window._currentRecHistoryTierFilter = window._currentRecHistoryTierFilter || "all";
  window._cachedRecHistoryData = null;

  async function loadRecommendationHistory(opts) {
    const tbody = document.getElementById( "rec-history-tbody");
    if (!tbody) return;
    if (_inflightPolls.recHistory) return;

    const sessionSel = document.getElementById( "rec-history-session-select");
    const sessionDate = sessionSel ? sessionSel.value : "today";

    const symSel = document.getElementById( "rec-history-symbol-select");
    let sym = symSel ? symSel.value : "CURRENT";
    const usedCurrent = sym === "CURRENT";
    if (usedCurrent) sym = state.symbol || "NIFTY";
    const requestedSym = String(sym || "").toUpperCase();

    const statusSel = document.getElementById( "rec-history-status-select");
    const statusVal = statusSel ? statusSel.value : "all";

    const tierVal = window._currentRecHistoryTierFilter || "all";
    const historyKey =`${requestedSym}|${sessionDate}|${tierVal}|${statusVal}`;
    const isBackground = Boolean(opts && opts.background === true);
    if (
      isBackground &&
      window._lastRecHistoryKey === historyKey &&
      window._cachedRecHistoryData &&
      Date.now() - (window._lastRecHistoryAt || 0) < 30000
    ) {
      return;
    }

    _inflightPolls.recHistory = true;
    try {
      const url =`/api/recommendations/history?symbol=${encodeURIComponent(requestedSym)}&session_date=${encodeURIComponent(sessionDate)}&tier=${encodeURIComponent(tierVal)}&status=${encodeURIComponent(statusVal)}&limit=150`;
      const res = await fetch(url);
      if (!res.ok) throw new Error( `HTTP ${res.status}`);
      const data = await res.json();
      if (usedCurrent && requestedSym !== String(state.symbol || "").toUpperCase()) return;
      window._cachedRecHistoryData = data;
      window._lastRecHistoryKey = historyKey;
      window._lastRecHistoryAt = Date.now();
      renderRecommendationHistory(data);
    } catch (err) {
      console.warn( "Failed to load recommendation history: ", err);
      if (tbody && (!window._cachedRecHistoryData || !window._cachedRecHistoryData.history)) {
        tbody.innerHTML =`<tr><td colspan="11"style="text-align:center;padding:24px;color:var(--stop)">Failed to load recommendation history. Click Refresh to retry.</td></tr>`;
      }
    } finally {
      _inflightPolls.recHistory = false;
    }
  }

  window.loadRecommendationHistory = loadRecommendationHistory;

  window.setRecHistoryTierFilter = function (tier) {
    window._currentRecHistoryTierFilter = tier || "all";
    document.querySelectorAll( ".rec-tier-filter-btn").forEach((btn) => {
      const bTier = btn.getAttribute( "data-tier");
      if (bTier === window._currentRecHistoryTierFilter) {
        btn.classList.remove( "btn-secondary");
        btn.classList.add( "btn-primary");
      } else {
        btn.classList.remove( "btn-primary");
        btn.classList.add( "btn-secondary");
      }
    });
    loadRecommendationHistory();
  };

  window.filterRecommendationHistory = function () {
    const searchInput = document.getElementById( "rec-history-search-input");
    const searchVal = searchInput ? searchInput.value.trim().toLowerCase() : "";

    const sessionSel = document.getElementById( "rec-history-session-select");
    const symSel = document.getElementById( "rec-history-symbol-select");
    const statusSel = document.getElementById( "rec-history-status-select");

    const currentSession = sessionSel ? sessionSel.value : "today";
    const currentSym = symSel ? symSel.value : "CURRENT";
    const currentStatus = statusSel ? statusSel.value : "all";

    if (
      !window._cachedRecHistoryData ||
      window._lastHistSession !== currentSession ||
      window._lastHistSym !== currentSym ||
      window._lastHistStatus !== currentStatus
    ) {
      window._lastHistSession = currentSession;
      window._lastHistSym = currentSym;
      window._lastHistStatus = currentStatus;
      loadRecommendationHistory();
      return;
    }

    renderRecommendationHistory(window._cachedRecHistoryData, searchVal);
  };

  window.toggleHistoryCardDetails = function (recId) {
    if (!window._expandedHistoryCards) window._expandedHistoryCards = new Set();
    const rowEl = document.getElementById( `rec-hist-expander-${recId}`);
    const parentRow = document.getElementById( `rec-hist-row-${recId}`);
    const toggleBtn = document.getElementById( `rec-hist-btn-${recId}`);
    const chevron = document.getElementById( `rec-hist-chevron-${recId}`);

    if (window._expandedHistoryCards.has(recId)) {
      window._expandedHistoryCards.delete(recId);
      if (rowEl) rowEl.style.display ="none";
      if (parentRow) parentRow.classList.remove( "is-expanded");
      if (toggleBtn) toggleBtn.innerHTML ="▼ View";
      if (chevron) chevron.textContent ="▼";
    } else {
      window._expandedHistoryCards.add(recId);
      if (rowEl) rowEl.style.display ="table-row";
      if (parentRow) parentRow.classList.add( "is-expanded");
      if (toggleBtn) toggleBtn.innerHTML ="▲ Hide";
      if (chevron) chevron.textContent ="▲";
    }
  };

  function renderRecommendationHistory(data, filterQuery ="") {
    const tbody = document.getElementById( "rec-history-tbody");
    if (!tbody || !data) return;

    const countBadge = document.getElementById( "rec-history-count-badge");
    if (countBadge) countBadge.textContent =`${data.total || 0} Records`;

    const allCount = document.getElementById( "rec-hist-all-count");
    const highCount = document.getElementById( "rec-hist-high-count");
    const secCount = document.getElementById( "rec-hist-sec-count");
    const tactCount = document.getElementById( "rec-hist-tact-count");
    if (allCount) allCount.textContent = data.summary ? data.summary.total : (data.total || 0);
    if (highCount) highCount.textContent = data.summary ? data.summary.high_count : 0;
    if (secCount) secCount.textContent = data.summary ? data.summary.sec_count : 0;
    if (tactCount) tactCount.textContent = data.summary ? data.summary.tact_count : 0;

    let items = Array.isArray(data.history) ? data.history : [];
    if (filterQuery) {
      const q = filterQuery.toLowerCase();
      items = items.filter((r) =>
        (r.symbol && r.symbol.toLowerCase().includes(q)) ||
        (r.option_symbol && r.option_symbol.toLowerCase().includes(q)) ||
        (r.play_badge && r.play_badge.toLowerCase().includes(q)) ||
        (r.strike && String(r.strike).includes(q)) ||
        (r.side && r.side.toLowerCase().includes(q)) ||
        (r.highest_tier && r.highest_tier.toLowerCase().includes(q)) ||
        (r.status && r.status.toLowerCase().includes(q))
      );
    }

    if (items.length === 0) {
      tbody.innerHTML =`<tr><td colspan="11"style="text-align:center;padding:28px;color:var(--ink-mute)">No recommendations found matching current criteria.</td></tr>`;
      return;
    }

    if (!window._expandedHistoryCards) window._expandedHistoryCards = new Set();

    let html ="";
    items.forEach((r) => {
      const isExpanded = window._expandedHistoryCards.has(r.rec_id);
      const isCall = String(r.side).toUpperCase() === "CE";
      const sideColor = isCall ? "var(--go)": "var(--stop)";
      const sideBg = isCall ? "rgba(34,197,94,0.14)": "rgba(239,68,68,0.14)";
      const sideBorder = isCall ? "rgba(34,197,94,0.35)": "rgba(239,68,68,0.35)";
      const sideLabel = isCall ? "CALL": "PUT";

      let peakBadgeClass ="tier-tactical";
      let peakBadgeLabel =`TACT (${r.highest_score})`;
      if (r.highest_tier === "HIGH") {
        peakBadgeClass ="tier-high";
        peakBadgeLabel =`HIGH (${r.highest_score})`;
      } else if (r.highest_tier === "MEDIUM") {
        peakBadgeClass ="tier-medium";
        peakBadgeLabel =`SEC (${r.highest_score})`;
      }

      let deltaHtml =`<span style="color:var(--ink-mute);font-size:0.68rem">― 0</span>`;
      if (r.score_delta_label) {
        deltaHtml =`<span style="color:${r.score_delta_color || "var(--ink-mute)"};font-size:0.68rem;font-weight:750">${plainChrome(r.score_delta_label) || r.score_delta_label}</span>`;
      } else if (r.score_delta < 0) {
        deltaHtml =`<span style="color:var(--stop);font-size:0.68rem;font-weight:750">▼ ${Math.abs(r.score_delta)} vs Peak</span>`;
      } else if (r.score_delta === 0) {
        deltaHtml =`<span style="color:var(--go);font-size:0.68rem;font-weight:750">At Peak</span>`;
      }

      let stateClass ="state-active";
      const st = String(r.status || "ACTIVE").toUpperCase();
      if (st.includes("TGT") || st.includes("TARGET")) stateClass ="state-target";
      else if (st.includes("SL") || st.includes("STOP")) stateClass ="state-stop";
      else if (st.includes("INVAL")) stateClass ="state-inval";
      else if (st.includes("STALE") || st.includes("EXPIRED")) stateClass ="state-stale";

      const isResolved = st !== "ACTIVE";
      const hasLiveLtp = Number(r.current_ltp) >0 && Number(r.current_ltp) !== Number(r.initial_ltp);
      const trigRaw = r.triggered_at ? String(r.triggered_at) : "";
      const trigTime = trigRaw.length >11 ? trigRaw.substring(11, 19) : (trigRaw || "—");
      const trigDate = trigRaw.length >= 10 ? trigRaw.substring(0, 10) : "";

      const lastRaw = r.last_appeared ? String(r.last_appeared) : (r.triggered_at ? String(r.triggered_at) : "");
      const lastTime = lastRaw.length >11 ? lastRaw.substring(11, 19) : (lastRaw || trigTime);
      const lastDate = lastRaw.length >= 10 ? lastRaw.substring(0, 10) : trigDate;

      const c = r.full_card || r;
      const ltp = Number(c.current_ltp || r.current_ltp || r.initial_ltp || 0).toFixed(1);
      const entryLtp = Number(c.entry_ltp || r.initial_ltp || ltp).toFixed(1);
      const t1 = Number(c.target_1 || r.target_1 || 0).toFixed(1);
      const t2 = Number(c.target_2 || r.target_2 || 0).toFixed(1);
      const sl = Number(c.stop_loss || r.stop_loss || 0).toFixed(1);
      const invalNum = Number(c.spot_invalidation || r.spot_invalidation || 0);

      const ltpColDisplay = (hasLiveLtp || isResolved)
        ? `<div>₹${entryLtp} → <b style="color:var(--ink)">₹${ltp}</b></div>`
        : `<div style="color:var(--ink-mute)">Entry: ₹${entryLtp}</div>`;

      let pnlColDisplay =`<span style="color:var(--ink-mute)">—</span>`;
      if (r.pnl_pts !== null && r.pnl_pts !== undefined && (hasLiveLtp || isResolved)) {
        const pnlPtsNum = Number(r.pnl_pts);
        const pnlColor = pnlPtsNum >= 0 ? "var(--go)": "var(--stop)";
        const pnlSign = pnlPtsNum >= 0 ? "+": "";
        pnlColDisplay =`
          <b style="color:${pnlColor}">${pnlSign}₹${pnlPtsNum.toFixed(1)}</b>
          <div style="font-size:0.68rem;color:${pnlColor}">(${pnlSign}${Number(r.pnl_pct || 0).toFixed(1)}%${isResolved ? "Realized": ""})</div>
`;
      }

      const defaultLots = 1;
      const defaultQty = c.lot_size || (String(r.symbol).includes("SENSEX") ? 20 : (String(r.symbol).includes("BANKNIFTY") ? 30 : 65));
      const pos = c.pos_size || {
        suggested_lots: defaultLots,
        total_quantity: defaultQty,
        capital_outlay_inr: Math.round(Number(ltp) * defaultQty),
        portfolio_pct: 1.5,
        max_risk_inr: Math.round(Math.max(1, (Number(ltp) - Number(sl))) * defaultQty),
        target_1_pnl_inr: Math.round(Math.max(1, (Number(t1) - Number(ltp))) * defaultQty),
        target_2_pnl_inr: Math.round(Math.max(1, (Number(t2) - Number(ltp))) * defaultQty),
        sizing_rationale: "Default 1.5% capital risk allocation",
      };

      let spreadBoxHtml ="";
      if (c.spread_alternative) {
        const sp = c.spread_alternative;
        const maxProfitPts = sp.max_profit != null ? sp.max_profit : (sp.max_profit_pts || 0);
        const maxLossPts = sp.max_loss != null ? sp.max_loss : (sp.max_loss_pts || 0);
        const maxProfitInr = sp.max_profit_inr != null ? sp.max_profit_inr : Math.round(maxProfitPts * pos.total_quantity);
        const maxLossInr = sp.max_loss_inr != null ? sp.max_loss_inr : Math.round(maxLossPts * pos.total_quantity);
        const beSpot = sp.breakeven_spot != null ? sp.breakeven_spot : (sp.breakeven || 0);
        const netDebit = sp.net_debit != null ? sp.net_debit : (sp.net_cost || 0);

        spreadBoxHtml =`
          <div style="background:rgba(107,140,255,0.06);border:1px solid rgba(107,140,255,0.25);border-radius:6px;padding:8px 12px;margin:8px 0;font-size:0.74rem">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
              <span style="font-weight:800;color:var(--spark)">Defined-Risk Spread: ${sp.spread_name || "Debit Vertical"}</span>
              <span style="font-family:var(--mono);color:var(--ink-mute)">Net Debit: ₹${Number(netDebit).toFixed(1)}</span>
            </div>
            <div style="display:flex;justify-content:space-between;font-family:var(--mono);color:var(--ink)">
              <span>Max Gain: <b style="color:var(--go)">+₹${Number(maxProfitInr).toLocaleString( "en-IN")} (+${Number(maxProfitPts).toFixed(1)} pts)</b></span>
              <span>Max Risk: <b style="color:var(--stop)">-₹${Number(maxLossInr).toLocaleString( "en-IN")} (-${Number(maxLossPts).toFixed(1)} pts)</b></span>
              <span>Breakeven: <b>₹${Number(beSpot).toLocaleString( "en-IN", { minimumFractionDigits: 1 })}</b></span>
            </div>
          </div>
`;
      }

      const entryTrigger = c.entry_trigger || r.entry_trigger || "Microstructure institutional orderflow alignment";
      const invalText = c.spot_invalidation_text || r.spot_invalidation_text || (invalNum >0 ? `Spot breaches invalidation strike ₹${invalNum.toLocaleString( "en-IN")}`: "Defined stop breach");
      const invalBuffer = Number(c.inval_buffer != null ? c.inval_buffer : 0);
      const invalBreached = Boolean(c.inval_breached || st === "INVALIDATED");
      const invalStatusHtml = invalBreached
        ? `<span style="font-size:0.7rem;font-weight:750;color:var(--stop)">INVALIDATED</span>`
        : `<span style="font-size:0.7rem;font-weight:750;color:var(--go)">Buffer Active (+${invalBuffer.toFixed(0)} pts)</span>`;

      const hasPt1 = c.p_touch_target_1 != null && Number(c.p_touch_target_1) >0;
      const hasPsl = c.p_touch_sl != null && Number(c.p_touch_sl) >0;
      const hasEv = c.net_ev_pts != null && Number(c.net_ev_pts) !== 0;
      const hasDelta = c.delta_approx != null && Number(c.delta_approx) !== 0;

      let probGreeksHtml ="";
      if (hasPt1 || hasPsl || hasEv || hasDelta) {
        const pT1Str = hasPt1 ? `${Math.round(Number(c.p_touch_target_1) * 100)}%`: "—";
        const pSlStr = hasPsl ? `${Math.round(Number(c.p_touch_sl) * 100)}%`: "—";
        const evNum = Number(c.net_ev_pts || 0);
        const evPtsStr = hasEv ? `${evNum >= 0 ? "+": ""}${evNum.toFixed(1)} pts`: "—";
        const evColor = evNum >= 0 ? "var(--go)": "var(--stop)";
        const deltaApproxStr = hasDelta ? `${Number(c.delta_approx) >= 0 ? "+": ""}${Number(c.delta_approx).toFixed(2)}`: "—";

        probGreeksHtml =`
          <div style="display:flex;justify-content:space-between;font-size:0.72rem;color:var(--ink-mute);font-family:var(--mono);background:var(--surface-3);padding:5px 8px;border-radius:4px;margin:6px 0">
            <span>P(T1): <b style="color:var(--go)">${pT1Str}</b> ·  P(SL): <b style="color:var(--stop)">${pSlStr}</b></span>
            <span>EV: <b style="color:${evColor}">${evPtsStr}</b> ·  Δ ~${deltaApproxStr}</span>
          </div>
`;
      }

      const rationaleText = plainChrome(c.rationale || r.rationale) || c.rationale || r.rationale || "Institutional gamma concentration setup.";
      const tags = Array.isArray(c.catalyst_tags) ? c.catalyst_tags : (Array.isArray(r.catalyst_tags) ? r.catalyst_tags : []);
      const tagsHtml = tags.map((t) =>`<span style="font-size:0.68rem;background:var(--surface-3);color:var(--ink-mute);padding:2px 7px;border-radius:4px;border:1px solid var(--line)">${plainChrome(t) || t}</span>`).join( "");

      let trajectoryHtml ="";
      const hist = (c.score_history && c.score_history.length >0) ? c.score_history : (r.score_history || []);
      if (Array.isArray(hist) && hist.length >1) {
        const histStr = hist.map((s) =>`<b>${s.score != null ? s.score : s}</b>`).join(" → ");
        trajectoryHtml =`
          <div style="font-size:0.68rem;color:var(--ink-mute);background:var(--surface-3);padding:4px 8px;border-radius:4px;margin-top:6px;display:flex;justify-content:space-between">
            <span>Score Trajectory: ${histStr}</span>
            <span style="color:var(--go);font-weight:750">● Momentum Trail</span>
          </div>
`;
      }

      const bmText = r.is_bookmarked ? "Pinned": "Pin";

      html +=`
        <tr id="rec-hist-row-${r.rec_id}"class="rec-history-row ${isExpanded ? "is-expanded": ""}"onclick="window.toggleHistoryCardDetails( '${r.rec_id}')"title="Click to view full card details">
          <td style="text-align:center">
            <span id="rec-hist-chevron-${r.rec_id}"style="color:var(--spark);font-size:0.76rem;font-weight:800">${isExpanded ? "▲": "▼"}</span>
          </td>
          <td style="font-family:var(--mono)"title="${trigRaw}">
            <div style="font-weight:600;color:var(--ink)">${trigTime}</div>
            ${trigDate ? `<div style="font-size:0.65rem;color:var(--ink-mute)">${trigDate}</div>`: ""}
          </td>
          <td style="font-family:var(--mono)"title="${lastRaw}">
            <div style="font-weight:600;color:var(--ink)">${lastTime}</div>
            ${lastDate ? `<div style="font-size:0.65rem;color:var(--ink-mute)">${lastDate}</div>`: ""}
          </td>
          <td>
            <div style="display:flex;align-items:center;gap:6px">
              <span style="background:${sideBg};color:${sideColor};border:1px solid ${sideBorder};padding:1px 5px;border-radius:3px;font-weight:800;font-size:0.68rem">${sideLabel}</span>
              <b style="font-size:0.82rem">${r.symbol} ${r.strike}</b>
            </div>
            <div style="font-size:0.68rem;color:var(--ink-mute);margin-top:2px">${plainChrome(r.play_badge) || "STRATEGY"}</div>
          </td>
          <td>
            <span class="rec-tier-badge ${peakBadgeClass}">${peakBadgeLabel}</span>
          </td>
          <td>
            <div style="font-family:var(--mono);font-weight:750;font-size:0.80rem">${r.current_score}/100</div>
            <div>${deltaHtml}</div>
          </td>
          <td>
            <span class="rec-state-pill ${stateClass}">${r.status_label || r.status}</span>
          </td>
          <td style="font-family:var(--mono)">
            ${ltpColDisplay}
          </td>
          <td style="font-family:var(--mono)">
            ${pnlColDisplay}
          </td>
          <td style="font-size:0.70rem;color:var(--ink-mute)">
            <div>T1: <b style="color:var(--go)">₹${t1}</b> ·  SL: <b style="color:var(--stop)">₹${sl}</b></div>
            ${invalNum >0 ? `<div style="color:var(--stop)">Inval: ₹${invalNum.toFixed(0)}</div>`: ""}
          </td>
          <td style="text-align:right"onclick="event.stopPropagation()">
            <div style="display:flex;gap:4px;justify-content:flex-end">
              <button class="btn btn-secondary"onclick="event.stopPropagation();window.toggleBookmark( '${r.rec_id}');this.textContent=this.textContent.includes('Pinned')? 'Pin': 'Pinned'"style="font-size:0.68rem;padding:2px 6px"title="Pin / Unpin setup">
                ${bmText}
              </button>
              <button id="rec-hist-btn-${r.rec_id}"class="btn btn-secondary"onclick="event.stopPropagation();window.toggleHistoryCardDetails( '${r.rec_id}')"style="font-size:0.68rem;padding:2px 6px">
                ${isExpanded ? "▲ Hide": "▼ View"}
              </button>
            </div>
          </td>
        </tr>

        <tr id="rec-hist-expander-${r.rec_id}"class="rec-history-expander-row"style="display:${isExpanded ? "table-row": "none"}">
          <td colspan="11">
            <div class="rec-history-full-card-wrapper">
              <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;flex-wrap:wrap;gap:6px">
                <div style="display:flex;align-items:center;gap:6px">
                  <span class="rec-tier-badge ${peakBadgeClass}">Peak: ${r.highest_tier_label || peakBadgeLabel}</span>
                  <span class="rec-state-pill ${stateClass}">${r.status_label || r.status}</span>
                  <span style="font-size:0.75rem;font-weight:750;color:var(--spark)">
                    Current Conviction: ${r.current_score}/100 (${deltaHtml})
                  </span>
                </div>
                <span style="font-size:0.74rem;color:var(--ink-mute)">Risk:Reward <b>${r.risk_reward_ratio || "1 : 2.5"}</b> ·  Triggered ${r.triggered_at}</span>
              </div>

              <div class="rec-ltp-block"style="margin-bottom:8px">
                <span class="rec-ltp-large"style="color:var(--ink);font-size:1.3rem">${(hasLiveLtp || isResolved) ? `₹${ltp}`: `Entry: ₹${entryLtp}`}</span>
                <span style="font-size:0.70rem;background:var(--surface-3);color:var(--ink-mute);padding:2px 6px;border-radius:4px;font-family:var(--mono)">Entry: ₹${entryLtp}</span>
                ${(r.pnl_pts !== null && r.pnl_pts !== undefined && (hasLiveLtp || isResolved)) ? `
                  <span style="font-size:0.72rem;font-weight:750;font-family:var(--mono);color:${Number(r.pnl_pts) >= 0 ? "var(--go)": "var(--stop)"}">
                    ${isResolved ? "Realized": "MTM"} PnL: ${Number(r.pnl_pts) >= 0 ? "+": ""}₹${Number(r.pnl_pts).toFixed(1)} (${Number(r.pnl_pts) >= 0 ? "+": ""}${Number(r.pnl_pct || 0).toFixed(1)}%)
                  </span>`: ""
        }
                <span style="font-size:0.70rem;background:rgba(34,197,94,.12);color:var(--go);padding:2px 6px;border-radius:4px;font-family:var(--mono)">T1: ₹${t1}</span>
                ${Number(t2) >0 ? `<span style="font-size:0.70rem;background:rgba(34,197,94,.12);color:var(--go);padding:2px 6px;border-radius:4px;font-family:var(--mono)">T2: ₹${t2}</span>`: ""}
                <span style="font-size:0.70rem;background:rgba(239,68,68,.12);color:var(--stop);padding:2px 6px;border-radius:4px;font-family:var(--mono)">SL: ₹${sl}</span>
              </div>

              <div style="background:var(--surface-3);border:1px solid var(--line);border-radius:6px;padding:7px 10px;margin:8px 0;font-size:0.74rem;display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px">
                <span><b>${pos.suggested_lots} Lots</b> (${pos.total_quantity} Qty) · Capital Outlay: <b>₹${Number(pos.capital_outlay_inr).toLocaleString( "en-IN")}</b> (${Number(pos.portfolio_pct).toFixed(1)}% Port)</span>
                <span style="color:var(--ink-mute)">${pos.sizing_rationale}</span>
              </div>

              <div style="background:rgba(0,0,0,0.22);border:1px solid var(--line);border-radius:6px;padding:8px 10px;margin:8px 0;font-size:0.76rem">
                <div><b>Microstructure Trigger:</b>${entryTrigger}</div>
                <div style="margin-top:6px;padding-top:6px;border-top:1px dashed var(--line);display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:4px">
                  <span style="color:var(--stop)"><b>Spot Invalidation:</b>₹${invalNum >0 ? invalNum.toLocaleString( "en-IN") : "—"} — ${invalText}${spotTargetBesideInval(c)}</span>
                  ${invalStatusHtml}
                </div>
              </div>

              <div class="rec-levels-grid"style="padding:8px 10px;margin:8px 0">
                <div class="rec-lvl-item">
                  <small>Spot Inval / SL</small>
                  <b style="color:var(--stop)">₹${invalNum >0 ? invalNum.toLocaleString( "en-IN") : sl}</b>
                  <span style="font-size:0.66rem;color:var(--stop)">Max Risk -₹${Number(pos.max_risk_inr).toLocaleString( "en-IN")}</span>
                </div>
                <div class="rec-lvl-item">
                  <small>Target 1</small>
                  <b style="color:var(--go)">₹${t1}</b>
                  <span style="font-size:0.66rem;color:var(--go)">+₹${Number(pos.target_1_pnl_inr).toLocaleString( "en-IN")}</span>
                </div>
                <div class="rec-lvl-item">
                  <small>Target 2</small>
                  <b style="color:var(--go)">₹${t2}</b>
                  <span style="font-size:0.66rem;color:var(--go)">+₹${Number(pos.target_2_pnl_inr).toLocaleString( "en-IN")}</span>
                </div>
                <div class="rec-lvl-item">
                  <small>Risk : Reward</small>
                  <b style="color:var(--spark)">${r.risk_reward_ratio || "1 : 2.5"}</b>
                  <span style="font-size:0.66rem;color:var(--ink-mute)">Quality ${r.current_score}/100</span>
                </div>
              </div>

              ${spreadBoxHtml}

              ${probGreeksHtml}

              <div style="font-size:0.76rem;color:var(--ink-mute);margin:6px 0">${rationaleText}</div>
              ${tags.length >0 ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin:6px 0">${tagsHtml}</div>`: ""}

              ${trajectoryHtml}

              <div style="display:flex;justify-content:space-between;align-items:center;margin-top:10px;padding-top:8px;border-top:1px dashed var(--line);gap:6px">
                <button class="btn btn-secondary"onclick="window.toggleHistoryCardDetails( '${r.rec_id}')"style="font-size:0.70rem;padding:4px 9px">
                  ▲ Collapse Card
                </button>
                ${r.status === "ACTIVE"? `
                  <button class="btn btn-primary"onclick="window.executePaperTrade( '${r.rec_id}', '${r.option_symbol || ""}', ${r.strike}, '${r.side}', ${Number(ltp)}, ${pos.suggested_lots})"style="font-size:0.70rem;padding:4px 12px">
                     Paper-Trade ${pos.suggested_lots} Lots (₹${Number(pos.capital_outlay_inr).toLocaleString( "en-IN")})
                  </button>
`: `
                  <span style="font-size:0.72rem;color:var(--ink-mute);background:var(--surface-3);padding:4px 10px;border-radius:4px;border:1px solid var(--line)">
                     Setup Resolved (${r.status_label || r.status})
                  </span>
`}
              </div>
            </div>
          </td>
        </tr>
`;
    });

    tbody.innerHTML = html;
  }

  // Active strategy indices per cluster
  const activeClusterStratIdx = {};

  function renderClusterList(containerId, clusters, side, isFallbackActive) {
    const container = document.getElementById(containerId);
    if (!container) return;
    container.innerHTML ="";

    if (!clusters || clusters.length === 0) {
      let emptyMsg;
      if (containerId.includes("tactical")) {
        emptyMsg = isFallbackActive
          ? `Tactical ${side} safety filter active — no qualified tactical setups.`
          : `No ${side} tactical opportunity clusters currently active (Score 65–75).`;
      } else if (containerId.includes("fallback")) {
        emptyMsg = isFallbackActive
          ? `Secondary ${side} safety filter active — no qualified secondary setups.`
          : `No ${side} candidate clusters currently active in fallback tier.`;
      } else {
        emptyMsg =`No ${side} candidate clusters currently active in this conviction tier.`;
      }
      container.innerHTML =`<div style="color:var(--ink-mute);font-size:0.8rem;padding:14px;background:var(--surface-2);border-radius:6px;border:1px dashed var(--line);text-align:center">${emptyMsg}</div>`;
      return;
    }

    clusters.forEach((cluster, cIdx) => {
      const clusterKey =`${containerId}-${cIdx}`;
      if (activeClusterStratIdx[clusterKey] === undefined) {
        activeClusterStratIdx[clusterKey] = 0;
      }

      const activeIdx = Math.min(activeClusterStratIdx[clusterKey], (cluster.ideas || []).length - 1);
      const activeIdea = (cluster.ideas && cluster.ideas[activeIdx]) ? cluster.ideas[activeIdx] : cluster.best_idea;
      const best = activeIdea;

      const card = document.createElement( "div");
      let cardClass ="rec-card";
      if (best.is_bookmarked) cardClass +="bookmarked";
      if (best.latch_state === "TARGET_HIT") cardClass +="event-tgt";
      if (best.latch_state === "INVALIDATED") cardClass +="event-sl";

      if (!window._expandedRecCards) window._expandedRecCards = new Set();
      const isExpanded = window._expandedRecCards.has(best.rec_id);
      if (isExpanded) cardClass +="is-expanded";
      card.className = cardClass;
      card.id =`rec-card-${best.rec_id}`;

      // 1. Confluence Banner & Multi-Strategy Switcher
      let confHeaderHtml ="";
      if (cluster.ideas && cluster.ideas.length >1) {
        const stratTagsHtml = cluster.ideas
          .map((idea, i) => {
            const isSel = i === activeIdx;
            const clr = isSel ? "var(--spark)": "var(--ink-mute)";
            const bg = isSel ? "rgba(107,140,255,0.2)": "var(--surface-3)";
            return`<button class="confluence-strat-tag"style="background:${bg};color:${clr};border:1px solid ${isSel ? "var(--spark)": "var(--line)"};padding:3px 8px;border-radius:4px;font-size:0.68rem;cursor:pointer"onclick="window.switchClusterStrategy( '${clusterKey}', ${i})">${plainChrome(idea.strategy_type || idea.play_badge) || idea.strategy_type || idea.play_badge || ""} (${idea.quality_score})</button>`;
          })
          .join( "");

        const stratTableRows = cluster.ideas
          .map((idea, i) => {
            const isSel = i === activeIdx;
            return`
              <tr style="${isSel ? "background:rgba(107,140,255,0.08);font-weight:700": ""}">
                <td>${plainChrome(idea.strategy_type || idea.play_badge) || idea.strategy_type || idea.play_badge || ""}</td>
                <td style="color:var(--spark)">${idea.quality_score}/100</td>
                <td style="color:var(--go)">₹${idea.target_1.toFixed(1)}</td>
                <td style="color:var(--stop)">₹${idea.stop_loss.toFixed(1)}</td>
                <td>${idea.risk_reward_ratio}</td>
                <td>₹${(idea.pos_size.max_risk_inr || 0).toLocaleString( "en-IN")}</td>
                <td style="color:var(--go)">+₹${(idea.pos_size.target_1_pnl_inr || 0).toLocaleString( "en-IN")}</td>
              </tr>
`;
          })
          .join( "");

        confHeaderHtml =`
          <div class="confluence-banner">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
              <span style="font-weight:800;color:var(--spark)">MULTI-STRATEGY CONFLUENCE (${cluster.ideas.length} Strategies)</span>
              <span style="font-size:0.68rem;background:rgba(107,140,255,.2);padding:2px 6px;border-radius:4px;font-weight:750">Unified Strike ₹${best.strike}</span>
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px">
              ${stratTagsHtml}
            </div>
            <!-- Comparative Strategy Matrix -->
            <table class="conf-matrix-table"style="width:100%;font-size:0.68rem;margin-bottom:4px;border-collapse:collapse">
              <thead>
                <tr style="color:var(--ink-mute);text-align:left;border-bottom:1px solid var(--line)">
                  <th>Strategy</th>
                  <th>Score</th>
                  <th>Tgt 1</th>
                  <th>SL</th>
                  <th>R:R</th>
                  <th>Risk ₹</th>
                  <th>Target EV ₹</th>
                </tr>
              </thead>
              <tbody>
                ${stratTableRows}
              </tbody>
            </table>
          </div>
`;
      } else if (cluster.is_confluence) {
        confHeaderHtml =`
          <div class="confluence-banner">
            <div>${plainChrome(cluster.confluence_badge) || cluster.confluence_badge || ""}</div>
            <span style="font-size:0.68rem;background:rgba(107,140,255,.2);padding:2px 6px;border-radius:4px;font-weight:750">${plainChrome(cluster.confluence_sub) || cluster.confluence_sub || ""}</span>
          </div>
`;
      }

      // State machine chip & badges
      const bmText = best.is_bookmarked ? "Pinned": "Pin Card";
      const bmBtnType = best.is_bookmarked ? "btn-primary": "btn-secondary";

      // Defined Risk Spread Alternative Box
      let spreadBoxHtml ="";
      if (best.spread_alternative) {
        const sp = best.spread_alternative;
        const maxProfitPts = sp.max_profit != null ? sp.max_profit : (sp.max_profit_pts || 0);
        const maxLossPts = sp.max_loss != null ? sp.max_loss : (sp.max_loss_pts || 0);
        const maxProfitInr = sp.max_profit_inr != null ? sp.max_profit_inr : Math.round(maxProfitPts * 25);
        const maxLossInr = sp.max_loss_inr != null ? sp.max_loss_inr : Math.round(maxLossPts * 25);
        const beSpot = sp.breakeven_spot != null ? sp.breakeven_spot : (sp.breakeven || 0);
        const netDebit = sp.net_debit != null ? sp.net_debit : (sp.net_cost || 0);

        spreadBoxHtml =`
          <div style="background:rgba(107,140,255,0.06);border:1px solid rgba(107,140,255,0.25);border-radius:6px;padding:8px 12px;margin:8px 0;font-size:0.74rem">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
              <span style="font-weight:800;color:var(--spark)">Defined-Risk Spread: ${sp.spread_name || "Debit Vertical"}</span>
              <span style="font-family:var(--mono);color:var(--ink-mute)">Net Debit: ₹${Number(netDebit).toFixed(1)}</span>
            </div>
            <div style="display:flex;justify-content:space-between;font-family:var(--mono);color:var(--ink)">
              <span>Max Gain: <b style="color:var(--go)">+₹${Number(maxProfitInr).toLocaleString( "en-IN")} (+${Number(maxProfitPts).toFixed(1)} pts)</b></span>
              <span>Max Risk: <b style="color:var(--stop)">-₹${Number(maxLossInr).toLocaleString( "en-IN")} (-${Number(maxLossPts).toFixed(1)} pts)</b></span>
              <span>Breakeven: <b>₹${Number(beSpot).toLocaleString( "en-IN", { minimumFractionDigits: 1 })}</b></span>
            </div>
          </div>
`;
      }

      // Trajectory Audit
      let trajectoryHtml ="";
      if (best.score_history && best.score_history.length >1) {
        const histStr = best.score_history.map((s) =>`<b>${s.score}</b>`).join(" → ");
        trajectoryHtml =`
          <div style="font-size:0.68rem;color:var(--ink-mute);background:var(--surface-2);padding:4px 8px;border-radius:4px;margin-top:6px;display:flex;justify-content:space-between">
            <span>Score Trajectory: ${histStr}</span>
            <span style="color:var(--go);font-weight:750">● Momentum Confirmed</span>
          </div>
`;
      }

      // State Machine Label & Lock Status
      let stateBadgeHtml ="";
      const stCode = (best.latch_state || "ACTIVE").toUpperCase();
      if (stCode === "ACTIVE" || stCode === "LATCHED") {
        stateBadgeHtml =`<span class="rec-state-tag"style="background:rgba(34,197,94,.15);color:var(--go);border:1px solid rgba(34,197,94,.4);padding:2px 8px;border-radius:4px;font-size:0.7rem;font-weight:800;display:inline-flex;align-items:center;gap:3px">LATCHED</span>`;
      } else if (stCode === "TARGET_HIT") {
        stateBadgeHtml =`<span class="rec-state-tag"style="background:rgba(34,197,94,.15);color:var(--go);border:1px solid rgba(34,197,94,.4);padding:2px 8px;border-radius:4px;font-size:0.7rem;font-weight:800;display:inline-flex;align-items:center;gap:3px">TARGET HIT</span>`;
      } else if (stCode === "INVALIDATED") {
        stateBadgeHtml =`<span class="rec-state-tag"style="background:rgba(239,68,68,.15);color:var(--stop);border:1px solid rgba(239,68,68,.4);padding:2px 8px;border-radius:4px;font-size:0.7rem;font-weight:800;display:inline-flex;align-items:center;gap:3px">INVALIDATED</span>`;
      } else if (stCode === "QUALIFIED") {
        stateBadgeHtml =`<span class="rec-state-tag"style="background:rgba(107,140,255,.15);color:var(--spark);border:1px solid rgba(107,140,255,.4);padding:2px 8px;border-radius:4px;font-size:0.7rem;font-weight:800;display:inline-flex;align-items:center;gap:3px">QUALIFIED</span>`;
      } else {
        stateBadgeHtml =`<span class="rec-state-tag"style="background:rgba(234,179,8,.15);color:var(--warn);border:1px solid rgba(234,179,8,.4);padding:2px 8px;border-radius:4px;font-size:0.7rem;font-weight:800;display:inline-flex;align-items:center;gap:3px">${stCode}</span>`;
      }

      const extraTagsHtml = (stCode === "ACTIVE" || stCode === "LATCHED")
        ? `<span style="font-size:0.68rem;background:rgba(34,197,94,.15);color:var(--go);padding:2px 7px;border-radius:4px;border:1px solid rgba(34,197,94,.3);font-weight:750">LATCHED</span>`
        : (stCode === "TARGET_HIT")
          ? `<span style="font-size:0.68rem;background:rgba(34,197,94,.15);color:var(--go);padding:2px 7px;border-radius:4px;border:1px solid rgba(34,197,94,.3);font-weight:750">TARGET HIT</span>`
          : (stCode === "INVALIDATED")
            ? `<span style="font-size:0.68rem;background:rgba(239,68,68,.15);color:var(--stop);padding:2px 7px;border-radius:4px;border:1px solid rgba(239,68,68,.3);font-weight:750">INVALIDATED</span>`
            : "";

      const sideColor = String(best.side).toUpperCase() === "CE"? "var(--go)": "var(--stop)";
      const ltpNum = Number(best.current_ltp || best.entry_ltp || 0);
      const t1Num = Number(best.target_1 || 0);
      const slNum = Number(best.stop_loss || 0);
      const invalNum = Number(best.spot_invalidation || 0);
      const tags = Array.isArray(best.catalyst_tags) ? best.catalyst_tags : [];
      const multiNote = (cluster.ideas && cluster.ideas.length >1)
        ? `<span style="font-size:0.64rem;background:rgba(107,140,255,.12);color:var(--spark);border:1px solid rgba(107,140,255,.3);padding:1px 5px;border-radius:3px;font-weight:750">${cluster.ideas.length} strats</span>`
        : "";
      const evidenceChips = evidenceChipsForIdea(best);

      card.innerHTML =`
        <!-- Mini Card (default) — same pattern as Cockpit watchlist -->
        <div class="cockpit-card-mini-header"onclick="window.toggleRecCardDetails( '${best.rec_id}')"title="Click to expand/collapse full strategy details">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <span class="rec-counter-chip"
                  data-latch-state="${best.latch_state}"
                  data-first-active="${best.first_active_ts}"
                  data-last-active="${best.last_active_ts}"
                  style="font-size:0.68rem;padding:2px 6px">
              ${plainChrome(best.active_label) || best.active_label || ""}
            </span>
            <b class="rec-symbol ${best.side.toLowerCase()}"style="color:${sideColor};font-size:0.88rem">${plainChrome(best.option_symbol) || best.option_symbol || ""}</b>
            <span style="font-size:0.68rem;background:var(--surface-3);color:var(--spark);padding:2px 6px;border-radius:4px;font-weight:750">${plainChrome(best.play_badge) || best.play_badge || "STRATEGY"}</span>
            ${multiNote}
            ${evidenceChips}
          </div>
          <div style="display:flex;align-items:center;gap:8px">
            <span style="font-size:0.74rem;color:var(--ink-mute)">Score: <b style="color:${best.conviction_color || "var(--spark)"}">${best.quality_score}/100</b></span>
            <span id="rec-card-chevron-${best.rec_id}"style="font-size:0.72rem;color:var(--spark);font-weight:700">${isExpanded ? "▲": "▼"}</span>
          </div>
        </div>

        <div class="cockpit-card-mini-strip"onclick="window.toggleRecCardDetails( '${best.rec_id}')"title="Click to view full card details">
          <span>LTP: <b id="rec-ltp-${best.rec_id}"style="color:var(--ink)">₹${ltpNum.toFixed(1)}</b></span>
          <span>T1: <b id="rec-t1-${best.rec_id}"style="color:var(--go)">₹${t1Num.toFixed(1)}</b></span>
          <span>SL: <b id="rec-sl-${best.rec_id}"style="color:var(--stop)">₹${slNum.toFixed(1)}</b></span>
          ${invalNum >0 ? `<span>Inval: <b style="color:var(--stop)">₹${invalNum.toFixed(0)}</b></span>`: ""}
          <span>R:R <b style="color:var(--spark)">${best.risk_reward_ratio}</b></span>
        </div>

        <div class="cockpit-card-mini-actions">
          <span id="rec-card-toggle-text-${best.rec_id}"onclick="window.toggleRecCardDetails( '${best.rec_id}')"style="font-size:0.72rem;font-weight:750;color:var(--spark);cursor:pointer;display:inline-flex;align-items:center;gap:4px">
            ${isExpanded ? "▲ Hide Full Details": "▼ View Full Card Details"}
          </span>
          <div style="display:flex;gap:6px">
            <button class="btn ${bmBtnType}"onclick="event.stopPropagation();window.toggleBookmark( '${best.rec_id}')"style="font-size:0.70rem;padding:3px 7px">${bmText}</button>
            <button class="btn btn-primary"onclick="event.stopPropagation();window.executePaperTrade( '${best.rec_id}', '${best.option_symbol}', ${best.strike}, '${best.side}', ${ltpNum}, ${best.pos_size.suggested_lots})"style="font-size:0.70rem;padding:3px 9px">Execute</button>
          </div>
        </div>

        <!-- Full Card Details (expanded on click) -->
        <div id="rec-card-full-${best.rec_id}"class="cockpit-card-full-body"style="display:${isExpanded ? "block": "none"}">
          ${confHeaderHtml}
          <div class="rec-header-row">
            <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              ${stateBadgeHtml}
              <span style="font-size:0.75rem;font-weight:750;color:${best.conviction_color}">
                Score ${best.quality_score}/100 (${best.conviction_label})
              </span>
            </div>
            <div>
              <span class="rec-badge-new">NEW CYCLE</span>
            </div>
          </div>

          <div class="rec-ltp-block">
            <span class="rec-ltp-large"style="color:var(--ink)">₹${ltpNum.toFixed(1)}</span>
            <span id="rec-live-badge-${best.rec_id}"style="font-size:0.72rem;background:var(--spark-bg);color:${best.is_ws_live ? "var(--spark)": "var(--ink-mute)"};padding:2px 6px;border-radius:4px;font-family:var(--mono);font-weight:700">${best.is_ws_live ? "WS 0ms": "MTM"}</span>
            <span style="font-size:0.72rem;background:var(--surface-2);color:var(--ink-mute);padding:2px 6px;border-radius:4px;font-family:var(--mono)">Entry: ₹${Number(best.entry_ltp || ltpNum).toFixed(1)}</span>
            <span id="rec-mtm-${best.rec_id}"style="font-size:0.72rem;font-weight:750;font-family:var(--mono);color:${best.pnl_pts >= 0 ? "var(--go)": "var(--stop)"}">
              MTM: ${best.pnl_pts >= 0 ? "+": ""}₹${Number(best.pnl_pts || 0).toFixed(1)} (${best.pnl_pct >= 0 ? "+": ""}${Number(best.pnl_pct || 0).toFixed(1)}%)
            </span>
            <span style="font-size:0.72rem;background:rgba(34,197,94,.1);color:var(--go);padding:2px 6px;border-radius:4px;font-family:var(--mono)">T1: ₹${t1Num.toFixed(1)}</span>
            <span style="font-size:0.72rem;background:rgba(239,68,68,.1);color:var(--stop);padding:2px 6px;border-radius:4px;font-family:var(--mono)">SL: ₹${slNum.toFixed(1)}</span>
          </div>

          <div style="background:var(--surface-2);border:1px solid var(--line);border-radius:6px;padding:7px 12px;margin:8px 0;font-size:0.75rem;display:flex;justify-content:space-between;flex-wrap:wrap;gap:4px">
            <span><b>${best.pos_size.suggested_lots} Lots</b> (${best.pos_size.total_quantity} Qty) · Outlay: <b>₹${best.pos_size.capital_outlay_inr.toLocaleString( "en-IN")}</b> (${best.pos_size.portfolio_pct.toFixed(1)}% Port)</span>
            <span style="color:var(--ink-mute)">${best.pos_size.sizing_rationale}</span>
          </div>

          <div style="background:rgba(0,0,0,0.25);border:1px solid var(--line);border-radius:6px;padding:9px 12px;margin:8px 0;font-size:0.78rem">
            <div><b>Trigger:</b>${best.entry_trigger}</div>
            <div style="margin-top:6px;padding-top:6px;border-top:1px dashed var(--line);display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:4px">
              <span style="color:var(--stop)"><b>Spot Invalidation:</b>₹${invalNum >0 ? invalNum.toLocaleString( "en-IN") : "—"} — ${best.spot_invalidation_text || ""}${spotTargetBesideInval(best)}</span>
              <span style="font-size:0.7rem;font-weight:750;color:${best.inval_breached ? "var(--stop)": "var(--go)"}">
                ${best.inval_breached ? `INVALIDATED (-${Math.abs(best.inval_buffer || 0).toFixed(0)} pts)`: `Active (+${Number(best.inval_buffer || 0).toFixed(0)} pts buffer)`}
              </span>
            </div>
          </div>

          <div class="rec-levels-grid">
            <div class="rec-lvl-item">
              <small>Spot Inval / SL</small>
              <b style="color:var(--stop)">₹${invalNum >0 ? invalNum.toLocaleString( "en-IN") : slNum.toFixed(1)}</b>
              <span style="font-size:0.68rem;color:var(--stop)">Max Risk -₹${best.pos_size.max_risk_inr.toLocaleString( "en-IN")}</span>
            </div>
            <div class="rec-lvl-item">
              <small>Target 1</small>
              <b id="rec-t1-grid-${best.rec_id}"style="color:var(--go)">₹${t1Num.toFixed(1)}</b>
              <span style="font-size:0.68rem;color:var(--go)">+₹${best.pos_size.target_1_pnl_inr.toLocaleString( "en-IN")}</span>
            </div>
            <div class="rec-lvl-item">
              <small>Target 2</small>
              <b id="rec-t2-grid-${best.rec_id}"style="color:var(--go)">₹${Number(best.target_2 || 0).toFixed(1)}</b>
              <span style="font-size:0.68rem;color:var(--go)">+₹${best.pos_size.target_2_pnl_inr.toLocaleString( "en-IN")}</span>
            </div>
            <div class="rec-lvl-item">
              <small>Risk : Reward</small>
              <b style="color:var(--spark)">${best.risk_reward_ratio}</b>
              <span style="font-size:0.68rem;color:var(--ink-mute)">Quality ${best.quality_score}/100</span>
            </div>
          </div>

          ${spreadBoxHtml}

          <div style="display:flex;justify-content:space-between;font-size:0.72rem;color:var(--ink-mute);font-family:var(--mono);background:var(--surface-2);padding:5px 10px;border-radius:4px;margin:6px 0">
            <span>P(T1): <b style="color:var(--go)">${(best.p_touch_target_1 != null && Number(best.p_touch_target_1) >0) ? Math.round(Number(best.p_touch_target_1) * 100) +"%": "—"}</b> ·  P(SL): <b style="color:var(--stop)">${(best.p_touch_sl != null && Number(best.p_touch_sl) >0) ? Math.round(Number(best.p_touch_sl) * 100) +"%": "—"}</b></span>
            <span>EV: <b style="color:${(best.net_ev_pts != null && Number(best.net_ev_pts) >= 0) ? "var(--go)": "var(--stop)"}">${best.net_ev_pts != null && Number.isFinite(Number(best.net_ev_pts)) ? ((Number(best.net_ev_pts) >= 0 ? "+": "") + Number(best.net_ev_pts).toFixed(1) +"pts") : "—"}</b> ·  Δ ~${best.delta_approx != null && Number.isFinite(Number(best.delta_approx)) ? Number(best.delta_approx).toFixed(2) : "—"}</span>
          </div>

          <div style="font-size:0.78rem;color:var(--ink-mute);margin:8px 0">${plainChrome(best.rationale) || best.rationale || ""}</div>
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin:8px 0">
            ${extraTagsHtml}
            ${tags.map((t) =>`<span style="font-size:0.68rem;background:var(--surface-3);color:var(--ink-mute);padding:2px 7px;border-radius:4px;border:1px solid var(--line)">${plainChrome(t) || t}</span>`).join( "")}
          </div>

          ${trajectoryHtml}

          <div class="rec-actions">
            <button class="btn btn-secondary"style="flex:1"onclick="window.toggleRecCardDetails( '${best.rec_id}')">▲ Collapse Card</button>
            <button class="btn ${bmBtnType}"style="flex:1"onclick="window.toggleBookmark( '${best.rec_id}')">${bmText}</button>
            <button class="btn btn-primary"style="flex:2"onclick="window.executePaperTrade( '${best.rec_id}', '${best.option_symbol}', ${best.strike}, '${best.side}', ${ltpNum}, ${best.pos_size.suggested_lots})">
               Paper-Trade ${best.pos_size.suggested_lots} Lots (₹${best.pos_size.capital_outlay_inr.toLocaleString( "en-IN")})
            </button>
          </div>
        </div>
`;
      container.appendChild(card);
    });
  }

  window.switchClusterStrategy = function (clusterKey, idx) {
    activeClusterStratIdx[clusterKey] = idx;
    loadRecommendations();
  };

  const sentinelState = {
    timeframe: "1m",
    profile: "Full",
    chartHeight: 520,
  };

  async function loadSentinelTape() {
    if (_inflightPolls.sentinelTape) {
      markStaleReload("sentinelTape");
      return;
    }
    _inflightPolls.sentinelTape = true;
    _lastPollAt.sentinelTape = Date.now();
    try {
      const ctx = requestContext();
      const requestedSym = ctx.symbol || "NIFTY";
      const res = await fetch( `/api/sentinel-tape?symbol=${encodeURIComponent(requestedSym)}&timeframe=${sentinelState.timeframe}&window=${encodeURIComponent(ctx.window)}`);
      const data = await res.json().catch(() =>({}));
      if (!(await noteFetchResult( "Sentinel", res, data))) return;
      if (isStaleRequest(ctx, data)) {
        markStaleReload("sentinelTape");
        return;
      }
      rememberSpotSot(data);
      state.sentinelData = data;
      const show = (v) =>(v == null || v === ""? "—": v);

      document.getElementById( "sentinel-kpi-regime").textContent = show(data.kpis.cvd_regime);
      document.getElementById( "sentinel-kpi-net-cvd").textContent = show(data.kpis.net_cvd);
      document.getElementById( "sentinel-kpi-buyer-ratio").textContent = show(data.kpis.buyer_ratio);
      document.getElementById( "sentinel-kpi-blocks").textContent = data.kpis.institutional_blocks == null
        ? "—"
        : `${data.kpis.institutional_blocks} bars`;
      document.getElementById( "sentinel-kpi-absorption").textContent = show(data.kpis.absorption_status);
      const deltaNote = document.getElementById( "sentinel-kpi-delta-note");
      if (deltaNote && data.kpis.delta_note) deltaNote.textContent = plainChrome(data.kpis.delta_note) || data.kpis.delta_note;

      // 4 Quick Summary KPIs & Regimes
      if (data.summary_kpis) {
        const sk = data.summary_kpis;
        const hasBook = sk.total_net_cvd != null && Number.isFinite(Number(sk.total_net_cvd));
        const netClr = !hasBook ? "var(--ink-mute)": (sk.total_net_cvd >= 0 ? "var(--go)": "var(--stop)");
        const regBadge = document.getElementById( "sentinel-10d-regime-badge");
        if (regBadge) {
          regBadge.textContent = !hasBook
            ? "No recorded sessions"
            : (sk.total_net_cvd >= 0 ? "INSTITUTIONAL ACCUMULATION": "INSTITUTIONAL DISTRIBUTION");
          regBadge.style.color = netClr;
          regBadge.style.background = !hasBook ? "transparent": (sk.total_net_cvd >= 0 ? "var(--go-bg)": "var(--stop-bg)");
        }
        const netBadge = document.getElementById( "sentinel-10d-net-badge");
        if (netBadge) {
          netBadge.textContent = !hasBook
            ? "—"
            : `${sk.total_net_cvd >= 0 ? "+": ""}${sk.total_net_cvd.toLocaleString( "en-IN")}`;
          netBadge.style.color = netClr;
        }
        const bRatio = document.getElementById( "sentinel-10d-buyer-ratio");
        if (bRatio) bRatio.textContent = sk.buy_pct == null ? "—": `${sk.buy_pct}%`;

        const dayCount = data.daily_suite ? data.daily_suite.length : 0;
        document.getElementById( "kpi-10d-net-cvd").textContent = !hasBook
          ? "—"
          : `${sk.total_net_cvd >= 0 ? "+": ""}${sk.total_net_cvd.toLocaleString( "en-IN")}`;
        document.getElementById( "kpi-10d-net-cvd").style.color = netClr;
        document.getElementById( "kpi-10d-avg-cvd").textContent = (!hasBook || !dayCount)
          ? "Avg Daily: —"
          : `Avg Daily: ${sk.total_net_cvd >= 0 ? "+": ""}${Math.round(sk.total_net_cvd / dayCount).toLocaleString( "en-IN")}`;

        document.getElementById( "kpi-10d-buy-vol").textContent = sk.tot_buy_vol == null ? "—": `${sk.tot_buy_vol.toLocaleString( "en-IN")}`;
        document.getElementById( "kpi-10d-buy-pct").textContent = sk.buy_pct == null ? "—": `${sk.buy_pct}% of recorded volume`;

        document.getElementById( "kpi-10d-sell-vol").textContent = sk.tot_sell_vol == null ? "—": `${sk.tot_sell_vol.toLocaleString( "en-IN")}`;
        document.getElementById( "kpi-10d-sell-pct").textContent = sk.buy_pct == null ? "—": `${(100 - sk.buy_pct).toFixed(1)}% of recorded volume`;

        document.getElementById( "kpi-10d-peaks").textContent = (!sk.peak_buy_day && !sk.peak_sell_day)
          ? "—"
          : `${sk.peak_buy_day || "—"} vs ${sk.peak_sell_day || "—"}`;
        const topBuy = document.getElementById( "kpi-10d-top-buy");
        if (topBuy) topBuy.textContent = sk.peak_buy_vol == null ? "Top Buy: —": `Top Buy: ${sk.peak_buy_vol.toLocaleString( "en-IN")}`;
      }

      // Mount or update TradingView Lightweight Chart
      const mount = document.getElementById( "sentinel-chart-mount");
      if (mount && window.LightweightCharts) {
        if (!state.sentinelChart) {
          mount.innerHTML ="";
          const isSentLight = resolveThemeAlias(state.theme) === "light";
          state.sentinelChart = window.LightweightCharts.createChart(mount, {
            width: mount.clientWidth || 850,
            height: sentinelState.chartHeight,
            layout: {
              background: { color: chartWell() },
              textColor: chartInk()
            },
            grid: {
              vertLines: { color: chartGrid() },
              horzLines: { color: chartGrid() }
            },
            crosshair: { mode: window.LightweightCharts.CrosshairMode.Normal },
            rightPriceScale: {
              borderColor: isSentLight ? "rgba(203, 213, 225, 0.8)": "rgba(51, 65, 85, 0.45)",
              autoScale: true,
              scaleMargins: { top: 0.08, bottom: 0.38 },
            },
            handleScale: {
              axisPressedMouseMove: { time: true, price: true },
              axisDoubleClickReset: { time: true, price: true },
              mouseWheel: true,
              pinch: true,
            },
            handleScroll: {
              mouseWheel: false, // Directly zoom candles with mouse wheel
              pressedMouseMove: true,
              horzTouchDrag: true,
              vertTouchDrag: true,
            },
            timeScale: {
              timeVisible: true,
              secondsVisible: false,
              borderColor: "rgba(51, 65, 85, 0.45)",
              barSpacing: 12,
              minBarSpacing: 3,
              rightOffset: 6,
            },
            localization: {
              timeFormatter: (ts) =>istChartStamp(ts) || String(ts),
            },
          });

          // 1. Candlestick Series with GEX Walls Autoscale Support
          state.candlestickSeries = state.sentinelChart.addCandlestickSeries({
            upColor: chartGo(),
            downColor: wallCallColor(),
            borderVisible: true,
            borderUpColor: chartGo(),
            borderDownColor: wallCallColor(),
            wickUpColor: chartGo(),
            wickDownColor: wallCallColor(),
            title: "Price",
            autoscaleInfoProvider: (original) => {
              const res = original();
              if (res !== null && res.priceRange) {
                let min = res.priceRange.minValue;
                let max = res.priceRange.maxValue;
                const range = Math.max(max - min, 20);
                const cw = state.sentinelCw || 0;
                const pw = state.sentinelPw || 0;
                if (cw >0 && cw >= min && cw <= max + range * 0.8) {
                  max = Math.max(max, cw + 10);
                }
                if (pw >0 && pw <= max && pw >= min - range * 0.8) {
                  min = Math.min(min, pw - 10);
                }
                return {
                  priceRange: { minValue: min, maxValue: max },
                  margins: res.margins,
                };
              }
              return res;
            },
          });

          // 2. Session VWAP & Envelopes
          state.vwapSeries = state.sentinelChart.addLineSeries({
            color: chartPurple(),
            lineWidth: 1.5,
            title: "VWAP",
          });
          state.up1Series = state.sentinelChart.addLineSeries({
            color: chartPurple(),
            lineWidth: 1,
            lineStyle: window.LightweightCharts.LineStyle ? window.LightweightCharts.LineStyle.Dashed : 2,
            title: "+1σ",
          });
          state.dn1Series = state.sentinelChart.addLineSeries({
            color: chartPurple(),
            lineWidth: 1,
            lineStyle: window.LightweightCharts.LineStyle ? window.LightweightCharts.LineStyle.Dashed : 2,
            title: "-1σ",
          });

          // 3. EMA 9 & EMA 21 Ribbon
          state.ema9Series = state.sentinelChart.addLineSeries({
            color: chartWarn(),
            lineWidth: 2,
            title: "EMA 9",
          });
          state.ema21Series = state.sentinelChart.addLineSeries({
            color: chartSpark(),
            lineWidth: 2,
            title: "EMA 21",
          });

          // 4. Volume Delta Histogram Subplot
          state.deltaSeries = state.sentinelChart.addHistogramSeries({
            priceFormat: { type: "volume"},
            priceScaleId: "delta_scale",
            title: "Δ Vol",
          });
          state.sentinelChart.priceScale( "delta_scale").applyOptions({
            scaleMargins: { top: 0.85, bottom: 0 },
          });

          // 5. Cumulative Volume Delta (CVD) Line Subplot
          state.cvdSeries = state.sentinelChart.addLineSeries({
            color: chartSpark(),
            lineWidth: 2,
            priceScaleId: "cvd_scale",
            title: "CVD",
          });
          state.sentinelChart.priceScale( "cvd_scale").applyOptions({
            scaleMargins: { top: 0.68, bottom: 0.02 },
          });

          // Top Crosshair Hover Subscriber
          state.sentinelChart.subscribeCrosshairMove((param) => {
            if (!param || !param.time || !param.seriesData) return;
            const c = param.seriesData.get(state.candlestickSeries);
            const v = param.seriesData.get(state.vwapSeries);
            const d = param.seriesData.get(state.deltaSeries);
            const cv = param.seriesData.get(state.cvdSeries);

            const shlTime = document.getElementById( "shl-time");
            const shlOhlc = document.getElementById( "shl-ohlc");
            const shlVwap = document.getElementById( "shl-vwap");
            const shlDelta = document.getElementById( "shl-delta");
            const shlCvd = document.getElementById( "shl-cvd");

            if (shlTime && param.time) {
              const ts = typeof param.time === "number"? param.time : param.time.timestamp;
              if (ts) {
                shlTime.textContent = istChartStamp(ts);
              }
            }
            if (shlOhlc && c) {
              shlOhlc.textContent =`O: ₹${c.open.toFixed(1)} H: ₹${c.high.toFixed(1)} L: ₹${c.low.toFixed(1)} C: ₹${c.close.toFixed(1)}`;
            }
            if (shlVwap && v) {
              shlVwap.textContent =`VWAP: ₹${v.value.toFixed(1)}`;
            }
            if (shlDelta && d) {
              shlDelta.textContent =`Δ: ${(d.value || 0).toLocaleString( "en-IN")}`;
            }
            if (shlCvd && cv) {
              shlCvd.textContent =`CVD: ${cv.value >= 0 ? "+": ""}${Math.round(cv.value).toLocaleString( "en-IN")}`;
            }
          });

          window.addEventListener( "resize", () => {
            if (state.sentinelChart && mount) {
              state.sentinelChart.applyOptions({ width: mount.clientWidth });
            }
          });

          initChartDragHandle();
        }

        setTimeout(() => {
          if (state.sentinelChart && mount) {
            state.sentinelChart.applyOptions({ width: mount.clientWidth || 850 });
          }
        }, 50);
      }

      function computeEMA(candles, period) {
        if (!candles || candles.length === 0) return [];
        const k = 2.0 / (period + 1.0);
        let ema = candles[0].close;
        const res = [];
        for (let i = 0; i < candles.length; i++) {
          const c = candles[i];
          ema = c.close * k + ema * (1.0 - k);
          res.push({ time: c.time, value: parseFloat(ema.toFixed(1)) });
        }
        return res;
      }

      if (state.candlestickSeries && data.bars && data.bars.length >0) {
        const cw = parseFloat(data.call_wall || 0);
        const pw = parseFloat(data.put_wall || 0);
        const flip = parseFloat(data.gamma_flip || 0);
        state.sentinelCw = cw;
        state.sentinelPw = pw;
        state.sentinelFlip = flip;

        const candleData = data.bars.map((b) =>({ time: b.time, open: b.open, high: b.high, low: b.low, close: b.close }));
        state.candlestickSeries.setData(candleData);
        if (candleData.length >0) {
          sentinelState.currentBar = { ...candleData[candleData.length - 1] };
        }

        // 1. VWAP & Envelopes
        if (state.vwapSeries) {
          state.vwapSeries.setData(data.bars.filter((b) =>b.vwap != null).map((b) =>({ time: b.time, value: b.vwap })));
        }
        if (state.up1Series) {
          state.up1Series.setData(data.bars.filter((b) =>b.up1 != null).map((b) =>({ time: b.time, value: b.up1 })));
        }
        if (state.dn1Series) {
          state.dn1Series.setData(data.bars.filter((b) =>b.dn1 != null).map((b) =>({ time: b.time, value: b.dn1 })));
        }

        // 2. EMA 9 & EMA 21 Ribbon
        const ema9Data = (data.ema9 && data.ema9.length) ? data.ema9 : computeEMA(candleData, 9);
        const ema21Data = (data.ema21 && data.ema21.length) ? data.ema21 : computeEMA(candleData, 21);
        if (state.ema9Series) state.ema9Series.setData(ema9Data);
        if (state.ema21Series) state.ema21Series.setData(ema21Data);

        // 3. Delta Histogram
        if (state.deltaSeries) {
          state.deltaSeries.setData(data.bars.map((b) =>({
            time: b.time,
            value: Math.abs(b.delta || 0),
            color: (b.delta || 0) >= 0 ? "rgba(34, 197, 94, 0.65)": "rgba(239, 68, 68, 0.65)",
          })));
        }

        // 4. Cumulative Volume Delta (CVD)
        if (state.cvdSeries) {
          state.cvdSeries.setData(data.bars.map((b) =>({ time: b.time, value: b.cvd || 0 })));
        }

        // 5. Call Wall & Put Wall Price Lines
        if (state.callWallLine) {
          try { state.candlestickSeries.removePriceLine(state.callWallLine); } catch (e) { }
          state.callWallLine = null;
        }
        if (state.putWallLine) {
          try { state.candlestickSeries.removePriceLine(state.putWallLine); } catch (e) { }
          state.putWallLine = null;
        }
        if (state.gammaFlipLine) {
          try { state.candlestickSeries.removePriceLine(state.gammaFlipLine); } catch (e) { }
          state.gammaFlipLine = null;
        }

        if (cw >0) {
          state.callWallLine = state.candlestickSeries.createPriceLine({
            price: cw,
            color: wallCallColor(),
            lineWidth: 2,
            lineStyle: window.LightweightCharts.LineStyle ? window.LightweightCharts.LineStyle.Dashed : 2,
            axisLabelVisible: true,
            title: `Call Wall ${Math.round(cw).toLocaleString( "en-IN")}`,
          });
          const lCw = document.getElementById( "legend-cw-val");
          if (lCw) lCw.textContent = Math.round(cw).toLocaleString( "en-IN");
        }
        if (pw >0) {
          state.putWallLine = state.candlestickSeries.createPriceLine({
            price: pw,
            color: wallPutColor(),
            lineWidth: 2,
            lineStyle: window.LightweightCharts.LineStyle ? window.LightweightCharts.LineStyle.Dashed : 2,
            axisLabelVisible: true,
            title: `Put Wall ${Math.round(pw).toLocaleString( "en-IN")}`,
          });
          const lPw = document.getElementById( "legend-pw-val");
          if (lPw) lPw.textContent = Math.round(pw).toLocaleString( "en-IN");
        }
        if (flip >0) {
          state.gammaFlipLine = state.candlestickSeries.createPriceLine({
            price: flip,
            color: chartWarn(),
            lineWidth: 1.5,
            lineStyle: window.LightweightCharts.LineStyle ? window.LightweightCharts.LineStyle.Dotted : 1,
            axisLabelVisible: true,
            title: `Gamma Flip ${Math.round(flip).toLocaleString( "en-IN")}`,
          });
          const lFlip = document.getElementById( "legend-flip-val");
          if (lFlip) lFlip.textContent = Math.round(flip).toLocaleString( "en-IN");
        }

        // 6. Signal Markers on Candles
        if (data.signals && data.signals.length) {
          const markers = [];
          data.signals.forEach((s, idx) => {
            const sigIdx = Math.max(0, candleData.length - 1 - (idx * 6));
            if (candleData[sigIdx]) {
              markers.push({
                time: candleData[sigIdx].time,
                position: s.category === "BEARISH"? "aboveBar": "belowBar",
                color: s.category === "BULLISH"? chartGo(): (s.category === "BEARISH"? wallCallColor(): chartWarn()),
                shape: s.category === "BEARISH"? "arrowDown": "arrowUp",
                text: `${s.type || s.category} (${s.score})`,
              });
            }
          });
          markers.sort((a, b) =>a.time - b.time);
          try { state.candlestickSeries.setMarkers(markers); } catch (e) { }
        }

        // Apply active profile visibility
        window.switchSentinelProfile(sentinelState.profile);

        // Initial Render: Fit most recent 65 candles at a legible size
        sentinelState.totalBars = candleData.length;
        if (!sentinelState.initialFitDone && candleData.length >0) {
          sentinelState.initialFitDone = true;
          const totalBars = candleData.length;
          const visibleBars = Math.min(totalBars, 65);
          state.sentinelChart.timeScale().setVisibleLogicalRange({
            from: Math.max(0, totalBars - visibleBars),
            to: totalBars + 5,
          });
        }
      }

      // Subtab 1: Render SVG 10-Day Closing CVD Bar Chart
      renderCvdBarChart(data.daily_suite);

      // Subtab 2: Render SVG Buyer vs Seller Volume Breakdown
      renderVolBreakdownChart(data.daily_suite);

      // Subtab 3: 10-Day Historical Daily Ledger
      const cvdBody = document.getElementById( "daily-cvd-suite-body");
      if (cvdBody && data.daily_suite) {
        cvdBody.innerHTML ="";
        data.daily_suite.forEach((d) => {
          const tr = document.createElement( "tr");
          tr.innerHTML =`
            <td><b>${d.date}</b><span style="font-size:0.68rem;color:var(--ink-faint)">(${d.trade_date})</span></td>
            <td style="color:var(--go);font-family:var(--mono)">${d.buyer_vol.toLocaleString( "en-IN")}</td>
            <td style="color:var(--stop);font-family:var(--mono)">${d.seller_vol.toLocaleString( "en-IN")}</td>
            <td style="color:${d.closing_cvd >= 0 ? "var(--go)": "var(--stop)"};font-weight:750;font-family:var(--mono)">${d.closing_cvd >= 0 ? "+": ""}${d.closing_cvd.toLocaleString( "en-IN")}</td>
            <td style="color:${d.delta_pct == null ? "var(--ink-mute)": (d.delta_pct >= 0 ? "var(--go)": "var(--stop)")};font-weight:750;font-family:var(--mono)">${d.delta_pct == null ? "—": `${d.delta_pct >= 0 ? "+": ""}${d.delta_pct}%`}</td>
`;
          cvdBody.appendChild(tr);
        });
      }

      // Render OrderFlow Signals Stream & Dispatch Sound Alerts
      state.sentinelSignals = data.signals || [];
      processSentinelSignals(data.signals, requestedSym);
      renderSentinelSignalsList( "ALL");

      // Live Block Tape Table
      const tapeBody = document.getElementById( "block-tape-body");
      if (tapeBody && data.block_tape) {
        tapeBody.innerHTML ="";
        data.block_tape.forEach((b) => {
          const tr = document.createElement( "tr");
          const delta = Number(b.delta);
          const deltaTxt = Number.isFinite(delta) ? `${delta >= 0 ? "+": ""}${delta.toLocaleString( "en-IN")}`: "—";
          tr.innerHTML =`
            <td>${b.time || "—"}</td>
            <td style="font-family:var(--mono)">${b.price == null ? "—": Number(b.price).toLocaleString( "en-IN")}</td>
            <td>${b.volume == null ? "—": Number(b.volume).toLocaleString( "en-IN")}</td>
            <td style="font-weight:750;color:${!Number.isFinite(delta) ? "var(--ink-mute)": (delta >= 0 ? "var(--go)": "var(--stop)")}">${deltaTxt}</td>
            <td><span style="font-size:0.65rem;background:var(--surface-3);padding:1px 5px;border-radius:3px">${b.tag || "—"}</span></td>
`;
          tapeBody.appendChild(tr);
        });
      }
    } catch (e) {
      setFetchDegraded( "Sentinel", e.message || "network error");
      console.error( "Error loading sentinel tape: ", e);
    } finally {
      _inflightPolls.sentinelTape = false;
      if (_pendingReload.sentinelTape) {
        _pendingReload.sentinelTape = false;
        queueMicrotask(() =>loadSentinelTape());
      }
    }
  }

  window.switchSentinelTimeframe = function (tf) {
    sentinelState.timeframe = tf;
    sentinelState.initialFitDone = false;
    const sel = document.getElementById( "sentinel-timeframe-select");
    if (sel) sel.value = tf;
    loadSentinelTape();
  };

  window.reseedSentinelFlow = async function (tf) {
    try {
      if (tf) {
        sentinelState.timeframe = tf;
        const sel = document.getElementById( "sentinel-timeframe-select");
        if (sel) sel.value = tf;
      }
      const targetTf = tf || sentinelState.timeframe || "1m";
      showToast( `Syncing the live ${targetTf} feed...`, "");
      const res = await fetch( "/api/sentinel-tape/reseed", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ symbol: state.symbol, timeframe: targetTf }),
      });
      const data = await res.json();
      showToast(data.message || "Flow reseeded successfully", "");
      loadSentinelTape();
    } catch (e) {
      console.error( "Error reseeding flow: ", e);
    }
  };

  /**
   * Force-sync genuine 1m candles from the Dhan broker feed.
   * Falls back to the EOD snapshot when the market is closed.
   */
  window.syncLiveSentinelFeed = async function () {
    try {
      showToast( "Syncing genuine candles from Dhan broker feed...", "");
      const res = await fetch( "/api/sentinel-tape/reseed", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ symbol: state.symbol, action: "sync_live"}),
      });
      const data = await res.json();
      if (data.status === "offline") {
        showToast(data.message || "Broker feed offline — no live data available", "");
      } else {
        showToast(data.message || "Broker feed synced", "");
      }
      loadSentinelTape();
    } catch (e) {
      console.error( "Error syncing live sentinel feed: ", e);
      showToast( "Sync error — check console", "");
    }
  };

  /**
   * Reload the last verified EOD session snapshot.
   */
  window.loadEODSentinelSnapshot = async function () {
    try {
      showToast( "Loading verified EOD session snapshot...", "");
      const res = await fetch( "/api/sentinel-tape/reseed", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ symbol: state.symbol, action: "load_eod"}),
      });
      const data = await res.json();
      if (data.status === "offline") {
        showToast(data.message || "No EOD snapshot available", "");
      } else {
        showToast(data.message || "EOD snapshot loaded", "");
      }
      loadSentinelTape();
    } catch (e) {
      console.error( "Error loading EOD sentinel snapshot: ", e);
      showToast( "Load error — check console", "");
    }
  };

  window.switchSentinelProfile = function (profile) {
    sentinelState.profile = profile;
    const profs = [ "Full", "Pure", "CVD", "Trend"];
    profs.forEach((p) => {
      const btn = document.getElementById( `btn-prof-${p.toLowerCase()}`);
      if (btn) {
        if (p.toLowerCase() === profile.toLowerCase()) {
          btn.className ="btn btn-primary";
        } else {
          btn.className ="btn btn-secondary";
        }
      }
    });

    const titleEl = document.getElementById( "sentinel-chart-title");
    const descMap = {
"Full": "Sentinel chart · Full OrderFlow",
"Pure": "Sentinel chart · Pure price",
"CVD": "Sentinel chart · CVD focus",
"Trend": "Sentinel chart · Trend follower",
    };
    if (titleEl) {
      titleEl.textContent = descMap[profile] || descMap[ "Full"];
    }

    if (!state.sentinelChart) return;

    if (profile === "Pure") {
      // Pure Price: ONLY candles + Call Wall + Put Wall. Clean uncluttered price action.
      if (state.candlestickSeries) state.candlestickSeries.applyOptions({ visible: true });
      if (state.vwapSeries) state.vwapSeries.applyOptions({ visible: false });
      if (state.up1Series) state.up1Series.applyOptions({ visible: false });
      if (state.dn1Series) state.dn1Series.applyOptions({ visible: false });
      if (state.ema9Series) state.ema9Series.applyOptions({ visible: false });
      if (state.ema21Series) state.ema21Series.applyOptions({ visible: false });
      if (state.cvdSeries) state.cvdSeries.applyOptions({ visible: false });
      if (state.deltaSeries) state.deltaSeries.applyOptions({ visible: false });
      state.sentinelChart.priceScale( "right").applyOptions({
        scaleMargins: { top: 0.1, bottom: 0.1 },
      });
    } else if (profile === "CVD") {
      // CVD Focus: Candles + VWAP + GEX Walls + Prominent CVD Subplot. No EMAs or Delta.
      if (state.candlestickSeries) state.candlestickSeries.applyOptions({ visible: true });
      if (state.vwapSeries) state.vwapSeries.applyOptions({ visible: true });
      if (state.up1Series) state.up1Series.applyOptions({ visible: false });
      if (state.dn1Series) state.dn1Series.applyOptions({ visible: false });
      if (state.ema9Series) state.ema9Series.applyOptions({ visible: false });
      if (state.ema21Series) state.ema21Series.applyOptions({ visible: false });
      if (state.cvdSeries) state.cvdSeries.applyOptions({ visible: true, lineWidth: 3 });
      if (state.deltaSeries) state.deltaSeries.applyOptions({ visible: false });
      state.sentinelChart.priceScale( "right").applyOptions({
        scaleMargins: { top: 0.08, bottom: 0.38 },
      });
      state.sentinelChart.priceScale( "cvd_scale").applyOptions({
        scaleMargins: { top: 0.65, bottom: 0.02 },
      });
    } else if (profile === "Trend") {
      // Trend Follower: Candles + EMA 9 & 21 Ribbon (Prominent) + VWAP & Envelopes + Delta Volume. No CVD.
      if (state.candlestickSeries) state.candlestickSeries.applyOptions({ visible: true });
      if (state.vwapSeries) state.vwapSeries.applyOptions({ visible: true });
      if (state.up1Series) state.up1Series.applyOptions({ visible: true });
      if (state.dn1Series) state.dn1Series.applyOptions({ visible: true });
      if (state.ema9Series) state.ema9Series.applyOptions({ visible: true, lineWidth: 2 });
      if (state.ema21Series) state.ema21Series.applyOptions({ visible: true, lineWidth: 2 });
      if (state.cvdSeries) state.cvdSeries.applyOptions({ visible: false });
      if (state.deltaSeries) state.deltaSeries.applyOptions({ visible: true });
      state.sentinelChart.priceScale( "right").applyOptions({
        scaleMargins: { top: 0.10, bottom: 0.25 },
      });
      state.sentinelChart.priceScale( "delta_scale").applyOptions({
        scaleMargins: { top: 0.80, bottom: 0 },
      });
    } else {
      // Full OrderFlow: Everything active (Candles, VWAP + Envelopes, EMA 9/21 Ribbon, CVD, Delta, GEX Walls)
      if (state.candlestickSeries) state.candlestickSeries.applyOptions({ visible: true });
      if (state.vwapSeries) state.vwapSeries.applyOptions({ visible: true });
      if (state.up1Series) state.up1Series.applyOptions({ visible: true });
      if (state.dn1Series) state.dn1Series.applyOptions({ visible: true });
      if (state.ema9Series) state.ema9Series.applyOptions({ visible: true, lineWidth: 1.5 });
      if (state.ema21Series) state.ema21Series.applyOptions({ visible: true, lineWidth: 1.5 });
      if (state.cvdSeries) state.cvdSeries.applyOptions({ visible: true, lineWidth: 2 });
      if (state.deltaSeries) state.deltaSeries.applyOptions({ visible: true });
      state.sentinelChart.priceScale( "right").applyOptions({
        scaleMargins: { top: 0.08, bottom: 0.38 },
      });
      state.sentinelChart.priceScale( "cvd_scale").applyOptions({
        scaleMargins: { top: 0.68, bottom: 0.02 },
      });
      state.sentinelChart.priceScale( "delta_scale").applyOptions({
        scaleMargins: { top: 0.86, bottom: 0 },
      });
    }
  };

  window.setChartHeight = function (h) {
    sentinelState.chartHeight = h;
    const mount = document.getElementById( "sentinel-chart-mount");
    if (mount) {
      mount.style.height =`${h}px`;
    }
    if (state.sentinelChart) {
      state.sentinelChart.applyOptions({ height: h });
    }
  };

  window.zoomSentinelBoth = function (factor) {
    if (!state.sentinelChart) return;
    const ts = state.sentinelChart.timeScale();
    const curSpacing = (ts.options && ts.options().barSpacing) || 9;
    ts.applyOptions({ barSpacing: Math.max(2, Math.min(60, curSpacing * factor)) });

    const ps = state.sentinelChart.priceScale( "right");
    const margins = (ps.options && ps.options().scaleMargins) || { top: 0.1, bottom: 0.35 };
    ps.applyOptions({
      autoScale: true,
      scaleMargins: {
        top: Math.max(0.02, Math.min(0.40, margins.top + (1 - factor) * 0.06)),
        bottom: Math.max(0.05, Math.min(0.65, margins.bottom + (1 - factor) * 0.06)),
      },
    });
  };

  window.resetSentinelPriceScale = function () {
    if (!state.sentinelChart) return;
    state.sentinelChart.priceScale( "right").applyOptions({
      autoScale: true,
      scaleMargins: { top: 0.08, bottom: 0.35 },
    });
  };

  window.fitSentinelTimeScale = function () {
    if (!state.sentinelChart) return;
    try {
      state.sentinelChart.priceScale( "right").applyOptions({ autoScale: true });
      const totalBars = sentinelState.totalBars || 65;
      const visibleBars = Math.min(totalBars, 65);
      state.sentinelChart.timeScale().setVisibleLogicalRange({
        from: Math.max(0, totalBars - visibleBars),
        to: totalBars + 5,
      });
    } catch (e) {
      state.sentinelChart.timeScale().fitContent();
    }
  };

  window.resetSentinelAxes = function () {
    if (!state.sentinelChart) return;
    state.sentinelChart.timeScale().applyOptions({ barSpacing: 12, rightOffset: 6 });
    window.fitSentinelTimeScale();
    window.resetSentinelPriceScale();
  };

  window.toggleSentinelFullscreen = function () {
    const el = document.getElementById( "sentinel-chart-mount");
    if (!el) return;
    if (!document.fullscreenElement) {
      if (el.requestFullscreen) el.requestFullscreen();
    } else {
      if (document.exitFullscreen) document.exitFullscreen();
    }
  };

  function initChartDragHandle() {
    const dragHandle = document.getElementById( "sentinel-chart-drag");
    const mount = document.getElementById( "sentinel-chart-mount");
    if (!dragHandle || !mount) return;

    let isDragging = false;
    let startY = 0;
    let startH = 0;

    dragHandle.addEventListener( "mousedown", (e) => {
      isDragging = true;
      startY = e.clientY;
      startH = mount.clientHeight;
      document.body.style.cursor ="ns-resize";
      e.preventDefault();
    });

    window.addEventListener( "mousemove", (e) => {
      if (!isDragging) return;
      const delta = e.clientY - startY;
      const newH = Math.max(320, Math.min(1000, startH + delta));
      window.setChartHeight(newH);
    });

    window.addEventListener( "mouseup", () => {
      if (isDragging) {
        isDragging = false;
        document.body.style.cursor ="";
      }
    });
  }

  window.openPopoutChart = function () {
    const tf = sentinelState.timeframe || "1m";
    const sym = state.symbol || "NIFTY";
    const prof = sentinelState.profile || "Full";
    const url =`/chart/sentinel?symbol=${encodeURIComponent(sym)}&timeframe=${encodeURIComponent(tf)}&profile=${encodeURIComponent(prof)}`;
    window.open(url, "_blank", "width=1320,height=840,menubar=no,toolbar=no,location=no,status=no,resizable=yes");
  };

  // -------------------------------------------------------------------------
  // Sentinel 10-Day CVD SVG Charts & Stream Renderers
  // -------------------------------------------------------------------------
  function renderCvdBarChart(dailyRecords) {
    const container = document.getElementById( "sentinel-cvd-barchart-container");
    if (!container || !dailyRecords || dailyRecords.length === 0) return;

    const width = container.clientWidth || 800;
    const height = 260;
    const padding = { top: 30, right: 30, bottom: 40, left: 60 };
    const chartW = width - padding.left - padding.right;
    const chartH = height - padding.top - padding.bottom;

    const maxAbsCvd = Math.max(...dailyRecords.map((r) =>Math.abs(r.closing_cvd)), 10000) * 1.25;
    const zeroY = padding.top + chartH / 2;
    const barWidth = Math.min(42, (chartW / dailyRecords.length) * 0.65);
    const stepX = chartW / dailyRecords.length;

    let barsHtml ="";
    dailyRecords.forEach((r, idx) => {
      const cx = padding.left + (idx + 0.5) * stepX;
      const cvd = r.closing_cvd;
      const isPos = cvd >= 0;
      const barH = (Math.abs(cvd) / maxAbsCvd) * (chartH / 2);
      const y = isPos ? zeroY - barH : zeroY;
      const clr = isPos ? "var(--go)": "var(--stop)";
      const lblY = isPos ? y - 8 : y + barH + 14;
      const valText =`${isPos ? "+": ""}${(cvd / 1000).toFixed(1)}K`;

      barsHtml +=`
        <rect x="${cx - barWidth / 2}"y="${y}"width="${barWidth}"height="${barH}"rx="3"fill="${clr}"opacity="0.85">
          <title>${r.trade_date}: ${valText}</title>
        </rect>
        <text x="${cx}"y="${lblY}"text-anchor="middle"font-size="11"font-weight="700"fill="${clr}"font-family="var(--mono)">${valText}</text>
        <text x="${cx}"y="${height - 12}"text-anchor="middle"font-size="11"fill="var(--ink-mute)">${r.date}</text>
`;
    });

    container.innerHTML =`
      <svg width="100%"height="${height}"viewBox="0 0 ${width} ${height}"style="overflow:visible">
        <!-- Zero Line -->
        <line x1="${padding.left}"y1="${zeroY}"x2="${width - padding.right}"y2="${zeroY}"stroke="var(--line-strong)"stroke-dasharray="4,4"/>
        <text x="${padding.left - 10}"y="${zeroY + 4}"text-anchor="end"font-size="10"fill="var(--ink-faint)"font-family="var(--mono)">0</text>
        ${barsHtml}
      </svg>
`;
  }

  function renderVolBreakdownChart(dailyRecords) {
    const container = document.getElementById( "sentinel-vol-breakdown-container");
    if (!container || !dailyRecords || dailyRecords.length === 0) return;

    const width = container.clientWidth || 800;
    const height = 260;
    const padding = { top: 30, right: 30, bottom: 40, left: 60 };
    const chartW = width - padding.left - padding.right;
    const chartH = height - padding.top - padding.bottom;

    const maxVol = Math.max(...dailyRecords.map((r) =>Math.max(r.buyer_vol, r.seller_vol)), 50000) * 1.2;
    const barWidth = Math.min(18, (chartW / dailyRecords.length) * 0.35);
    const stepX = chartW / dailyRecords.length;

    let barsHtml ="";
    dailyRecords.forEach((r, idx) => {
      const cx = padding.left + (idx + 0.5) * stepX;
      const bH = (r.buyer_vol / maxVol) * chartH;
      const sH = (r.seller_vol / maxVol) * chartH;
      const bY = padding.top + chartH - bH;
      const sY = padding.top + chartH - sH;

      barsHtml +=`
        <!-- Buyer Bar (Green) -->
        <rect x="${cx - barWidth - 2}"y="${bY}"width="${barWidth}"height="${bH}"rx="3"fill="var(--go)"opacity="0.85">
          <title>${r.trade_date} Buy: ${(r.buyer_vol / 1000).toFixed(0)}K</title>
        </rect>
        <!-- Seller Bar (Red) -->
        <rect x="${cx + 2}"y="${sY}"width="${barWidth}"height="${sH}"rx="3"fill="var(--stop)"opacity="0.85">
          <title>${r.trade_date} Sell: ${(r.seller_vol / 1000).toFixed(0)}K</title>
        </rect>
        <text x="${cx}"y="${height - 12}"text-anchor="middle"font-size="11"fill="var(--ink-mute)">${r.date}</text>
`;
    });

    container.innerHTML =`
      <div style="display:flex;justify-content:flex-end;gap:14px;margin-bottom:6px;font-size:0.74rem">
        <span style="display:flex;align-items:center;gap:5px"><span style="display:inline-block;width:10px;height:10px;background:var(--go);border-radius:2px"></span> Buyer Volume</span>
        <span style="display:flex;align-items:center;gap:5px"><span style="display:inline-block;width:10px;height:10px;background:var(--stop);border-radius:2px"></span> Seller Volume</span>
      </div>
      <svg width="100%"height="${height}"viewBox="0 0 ${width} ${height}"style="overflow:visible">
        <line x1="${padding.left}"y1="${padding.top + chartH}"x2="${width - padding.right}"y2="${padding.top + chartH}"stroke="var(--line)"/>
        ${barsHtml}
      </svg>
`;
  }

  function renderSentinelSignalsList(category) {
    const container = document.getElementById( "sentinel-signals-stream-container");
    if (!container || !state.sentinelSignals) return;

    let filtered = state.sentinelSignals;
    if (category === "HIGH_CONF") {
      filtered = filtered.filter((s) =>Number(s.score) >= 70);
    } else if (category === "ACTIVE") {
      filtered = filtered.filter((s) =>(s.status || (s.outcome && s.outcome.status) || "ACTIVE") === "ACTIVE");
    } else if (category === "INVALIDATED") {
      filtered = filtered.filter((s) =>(s.status || (s.outcome && s.outcome.status)) === "INVALIDATED");
    } else if (category === "TARGET_HIT") {
      filtered = filtered.filter((s) =>(s.status || (s.outcome && s.outcome.status)) === "TARGET_HIT");
    } else if (category === "BULL") {
      filtered = filtered.filter((s) =>s.category.toUpperCase().includes("BULL") || (s.bias && s.bias.toUpperCase() === "LONG"));
    } else if (category === "BEAR") {
      filtered = filtered.filter((s) =>s.category.toUpperCase().includes("BEAR") || (s.bias && s.bias.toUpperCase() === "SHORT"));
    } else if (category && category !== "ALL") {
      filtered = filtered.filter((s) =>s.category.toUpperCase().includes(category) || s.type.toUpperCase().includes(category));
    }

    container.innerHTML ="";
    if (filtered.length === 0) {
      container.innerHTML ='<div style="color:var(--ink-mute);font-size:0.8rem;padding:12px">No signals match filter.</div>';
      return;
    }

    filtered.forEach((s) => {
      const card = document.createElement( "div");
      const st = (s.status || (s.outcome ? s.outcome.status : null) || "ACTIVE").toUpperCase();

      let stClass ="signal-active";
      let stBadge =`<span class="rec-state-tag"style="background:rgba(16,185,129,.15);color:var(--go);border:1px solid rgba(16,185,129,.35);padding:1px 6px;border-radius:4px;font-size:0.65rem;font-weight:800;display:inline-flex;align-items:center;gap:3px">ACTIVE</span>`;
      let outcomeLabel =`<b style="color:var(--go)">In-Flight (5m Active)</b>`;

      if (st === "INVALIDATED") {
        stClass ="signal-invalidated";
        stBadge =`<span class="rec-state-tag"style="background:rgba(239,68,68,.15);color:var(--stop);border:1px solid rgba(239,68,68,.35);padding:1px 6px;border-radius:4px;font-size:0.65rem;font-weight:800;display:inline-flex;align-items:center;gap:3px">INVALIDATED</span>`;
        outcomeLabel =`<b style="color:var(--stop)">Inval (5m Close) -${s.outcome ? s.outcome.mae : 0} pts</b>`;
      } else if (st === "TARGET_HIT") {
        stClass ="signal-target-hit";
        stBadge =`<span class="rec-state-tag"style="background:rgba(14,165,233,.15);color:var(--spark);border:1px solid rgba(14,165,233,.35);padding:1px 6px;border-radius:4px;font-size:0.65rem;font-weight:800;display:inline-flex;align-items:center;gap:3px">TARGET HIT</span>`;
        outcomeLabel =`<b style="color:var(--spark)">Target Reached (+${s.outcome ? s.outcome.mfe : 0} pts)</b>`;
      }

      card.className =`signal-card ${stClass}`;
      const scoreClr = s.score >= 80 ? "var(--go)": s.score >= 65 ? "var(--spark)": "var(--warn)";
      const invalVal = Number(s.invalidation_level || 0);
      const invalText = invalVal >0 ? `₹${invalVal.toLocaleString( "en-IN")}`: "None";

      card.innerHTML =`
        <div style="display:flex;justify-content:space-between;align-items:center">
          <div style="display:flex;align-items:center;gap:6px">
            <span style="font-family:var(--mono);font-size:0.7rem;color:var(--ink-faint)">${s.time}</span>
            <b style="font-size:0.8rem;color:var(--spark)">${s.type}</b>
            <span style="font-size:0.65rem;background:var(--surface-3);padding:1px 6px;border-radius:3px">${s.category}</span>
            ${stBadge}
          </div>
          <span style="font-size:0.72rem;font-weight:800;color:${scoreClr}">${s.score}/100</span>
        </div>
        <div style="font-size:0.76rem;color:var(--ink);line-height:1.4">${plainChrome(s.insight_text) || s.insight_text || ""}</div>
        <div style="display:flex;justify-content:space-between;font-size:0.68rem;color:var(--ink-mute);font-family:var(--mono);border-top:1px dashed var(--line);padding-top:4px">
          <span>Delta: <b style="color:${s.delta >= 0 ? "var(--go)": "var(--stop)"}">${s.delta >= 0 ? "+": ""}${s.delta}</b></span>
          <span>RVOL: <b>${s.rvol_tod}x</b></span>
          <span>5m Inval: <b style="color:var(--stop)">${invalText}</b></span>
          ${sentinelTargetMarkup(s)}
          <span>${outcomeLabel}</span>
        </div>
`;
      container.appendChild(card);
    });
  }

  window.switchSentinelSubtab = function (subtab) {
    const tabs = [ "chart", "breakdown", "ledger"];
    tabs.forEach((t) => {
      const pane = document.getElementById( `subtab-content-${t}`);
      const btn = document.getElementById( `btn-subtab-${t === "chart"? "cvd-chart": t === "breakdown"? "vol-breakdown": "daily-ledger"}`);
      if (pane) pane.style.display = t === subtab ? "block": "none";
      if (btn) {
        if (t === subtab) btn.classList.add( "active");
        else btn.classList.remove( "active");
      }
    });
  };

  window.filterSentinelSignals = function (category) {
    const buttons = document.querySelectorAll( "#tab-sentinel .news-filters button");
    buttons.forEach((b) => {
      if (b.textContent.trim().toUpperCase() === category.toUpperCase()) {
        b.className ="btn btn-primary";
      } else {
        b.className ="btn btn-secondary";
      }
    });
    renderSentinelSignalsList(category);
  };

  // Signal Efficiency State & Controls
  const effState = {
    period: "daily",
    scope: "symbol",
    subtab: "timeline",
  };

  window.switchEffPeriod = function (val) {
    effState.period = val;
    const lbl = document.getElementById( "eff-timeline-period-label");
    if (lbl) lbl.textContent = val === "weekly"? "Weekly": "Daily";
    loadSignalEfficiency();
  };

  window.switchEffScope = function (val) {
    effState.scope = val;
    loadSignalEfficiency();
  };

  window.switchEffSubtab = function (subtab) {
    effState.subtab = subtab;
    const subtabs = [ "timeline", "breakdowns", "expectancy", "calib"];
    subtabs.forEach((st) => {
      const btn = document.getElementById( `btn-eff-tab-${st}`);
      const pane = document.getElementById( `eff-content-${st}`);
      if (btn) {
        if (st === subtab) btn.classList.add( "active");
        else btn.classList.remove( "active");
      }
      if (pane) {
        pane.style.display = st === subtab ? "block": "none";
      }
    });
  };

  async function loadSignalEfficiency() {
    try {
      const ctx = requestContext();
      const res = await fetch( `/api/signal-efficiency?symbol=${encodeURIComponent(ctx.symbol)}&period_type=${effState.period}&scope=${effState.scope}`);
      const data = await res.json().catch(() =>({}));
      if (!(await noteFetchResult( "Signal Efficiency", res, data))) return;
      if (isStaleRequest(ctx, data)) return;

      // Top 5-KPI Strip
      const kTotal = document.getElementById( "eff-kpi-total");
      if (kTotal) kTotal.textContent = data.kpis.total_signals;
      const kHit = document.getElementById( "eff-kpi-hit-rate");
      if (kHit) kHit.textContent = data.kpis.hit_rate;
      const kStop = document.getElementById( "eff-kpi-stop-rate");
      if (kStop) kStop.textContent = data.kpis.stop_rate;
      const kExc = document.getElementById( "eff-kpi-excursions");
      if (kExc) kExc.textContent = data.kpis.avg_excursions;
      const kEdge = document.getElementById( "eff-kpi-edge-ratio");
      if (kEdge) kEdge.textContent = data.kpis.edge_ratio;

      // Subtab 1: Timeline Table
      const tbBody = document.getElementById( "eff-timeline-body");
      if (tbBody && data.timeline) {
        tbBody.innerHTML ="";
        data.timeline.forEach((row) => {
          const tr = document.createElement( "tr");
          const hitClr = row.hit_rate_pct >= 70 ? "var(--go)": "var(--spark)";
          const edgeClr = row.edge_ratio >= 2.0 ? "var(--go)": (row.edge_ratio >= 1.5 ? "var(--spark)": "var(--warn)");
          tr.innerHTML =`
            <td style="font-weight:750;font-family:var(--mono)">${row.period}</td>
            <td>${row.total_signals}</td>
            <td style="color:var(--go);font-weight:700">${row.target_hits}</td>
            <td style="color:${hitClr};font-weight:750">${row.hit_rate_pct.toFixed(1)}%</td>
            <td style="color:var(--stop);font-weight:750">${row.stop_rate_pct.toFixed(1)}%</td>
            <td style="color:var(--go);font-family:var(--mono)">+${row.avg_mfe_pts.toFixed(1)}</td>
            <td style="color:var(--stop);font-family:var(--mono)">-${row.avg_mae_pts.toFixed(1)}</td>
            <td style="color:${edgeClr};font-weight:750;font-family:var(--mono)">${row.edge_ratio.toFixed(2)}×</td>
            <td style="color:${(row.avg_ret_5m || 0) >= 0 ? "var(--go)": "var(--stop)"};font-family:var(--mono)">${(row.avg_ret_5m || 0) >= 0 ? "+": ""}${(row.avg_ret_5m || 0).toFixed(1)}</td>
            <td style="color:${(row.avg_ret_15m || 0) >= 0 ? "var(--go)": "var(--stop)"};font-family:var(--mono)">${(row.avg_ret_15m || 0) >= 0 ? "+": ""}${(row.avg_ret_15m || 0).toFixed(1)}</td>
`;
          tbBody.appendChild(tr);
        });
      }

      // Subtab 2: Breakdowns (By Type & By Alignment)
      const typeBody = document.getElementById( "eff-by-type-body");
      if (typeBody && data.by_type) {
        typeBody.innerHTML ="";
        data.by_type.forEach((b) => {
          const tr = document.createElement( "tr");
          tr.innerHTML =`
            <td style="font-weight:750">${b.label}</td>
            <td>${b.total_signals}</td>
            <td style="color:var(--go);font-weight:750">${b.hit_rate_pct.toFixed(1)}%</td>
            <td style="color:var(--go)">+${b.avg_mfe_pts.toFixed(1)}</td>
            <td style="color:var(--stop)">-${b.avg_mae_pts.toFixed(1)}</td>
            <td style="font-weight:750;color:var(--spark)">${b.edge_ratio.toFixed(2)}×</td>
`;
          typeBody.appendChild(tr);
        });
      }

      const alignBody = document.getElementById( "eff-by-align-body");
      if (alignBody && data.by_alignment) {
        alignBody.innerHTML ="";
        data.by_alignment.forEach((b) => {
          const tr = document.createElement( "tr");
          tr.innerHTML =`
            <td style="font-weight:750">${b.label}</td>
            <td>${b.total_signals}</td>
            <td style="color:var(--go);font-weight:750">${b.hit_rate_pct.toFixed(1)}%</td>
            <td style="color:var(--go)">+${b.avg_mfe_pts.toFixed(1)}</td>
            <td style="color:var(--stop)">-${b.avg_mae_pts.toFixed(1)}</td>
            <td style="font-weight:750;color:var(--spark)">${b.edge_ratio.toFixed(2)}×</td>
`;
          alignBody.appendChild(tr);
        });
      }

      // Subtab 3: Return Expectancy Profile Bars
      const expBars = document.getElementById( "eff-expectancy-bars");
      if (expBars && data.expectancy_curve) {
        expBars.innerHTML ="";
        const maxVal = Math.max(...data.expectancy_curve.map((c) =>Math.abs(c.expected_return)), 25);
        data.expectancy_curve.forEach((c) => {
          const pct = Math.min(100, Math.round((Math.abs(c.expected_return) / maxVal) * 100));
          const isPos = c.expected_return >= 0;
          const barClr = isPos ? "var(--go)": "var(--stop)";
          const rowDiv = document.createElement( "div");
          rowDiv.style ="display:grid;grid-template-columns:80px 1fr 100px;align-items:center;gap:12px;font-size:0.76rem";
          rowDiv.innerHTML =`
            <div style="font-weight:750;color:var(--ink-mute);font-family:var(--mono)">${c.horizon}</div>
            <div style="background:var(--surface-3);border-radius:4px;height:20px;position:relative;overflow:hidden">
              <div style="background:${barClr};width:${pct}%;height:100%;border-radius:4px;transition:width 0.4s ease"></div>
            </div>
            <div style="font-weight:800;font-family:var(--mono);color:${barClr};text-align:right">${isPos ? "+": ""}${c.expected_return.toFixed(1)} pts</div>
`;
          expBars.appendChild(rowDiv);
        });
      }

      // Subtab 4: Model Calibration & Options Expectancy
      if (data.calibration) {
        const cal = data.calibration;
        const numOrDash = (v, fmt) =>(v == null || !Number.isFinite(Number(v)) ? "—": fmt(Number(v)));
        const cEmp = document.getElementById( "calib-kpi-empirical");
        if (cEmp) cEmp.textContent = numOrDash(cal.empirical_hit_rate, (n) =>`${n.toFixed(1)}%`);
        const cTheo = document.getElementById( "calib-kpi-theo");
        if (cTheo) cTheo.textContent = numOrDash(cal.theoretical_p_touch, (n) =>`${n.toFixed(1)}%`);
        const cAlpha = document.getElementById( "calib-kpi-alpha");
        if (cAlpha) cAlpha.textContent = numOrDash(cal.calibration_alpha, (n) =>`${n >= 0 ? "+": ""}${n.toFixed(1)}%`);
        const cAtm = document.getElementById( "calib-kpi-atm");
        if (cAtm) cAtm.textContent = numOrDash(cal.atm_strike, (n) =>`${n.toLocaleString( "en-IN")} CE`);
        const cEntry = document.getElementById( "calib-kpi-entry");
        if (cEntry) cEntry.textContent = numOrDash(cal.atm_call_entry, (n) =>`₹${n.toFixed(1)} Entry`);

        const calTypeBody = document.getElementById( "calib-by-type-body");
        if (calTypeBody && cal.by_type_calibration) {
          calTypeBody.innerHTML ="";
          cal.by_type_calibration.forEach((r) => {
            const tr = document.createElement( "tr");
            tr.innerHTML =`
              <td style="font-weight:750">${r.label}</td>
              <td>${r.count}</td>
              <td style="color:var(--go);font-weight:700">${r.empirical_hit}</td>
              <td style="color:var(--spark)">${r.theoretical_p}</td>
              <td style="color:var(--go);font-weight:750">${r.alpha}</td>
`;
            calTypeBody.appendChild(tr);
          });
        }

        const calAlignBody = document.getElementById( "calib-by-align-body");
        if (calAlignBody && cal.by_alignment_calibration) {
          calAlignBody.innerHTML ="";
          cal.by_alignment_calibration.forEach((r) => {
            const tr = document.createElement( "tr");
            tr.innerHTML =`
              <td style="font-weight:750">${r.label}</td>
              <td>${r.count}</td>
              <td style="color:var(--go);font-weight:700">${r.empirical_hit}</td>
              <td style="color:var(--spark)">${r.theoretical_p}</td>
              <td style="color:var(--go);font-weight:750">${r.alpha}</td>
`;
            calAlignBody.appendChild(tr);
          });
        }
      }
    } catch (e) {
      setFetchDegraded( "Signal Efficiency", e.message || "network error");
      console.error( "Error loading signal efficiency: ", e);
    }
  }

  // Market Intelligence Filter
  window.filterMarketNews = function (cat) {
    state.selectedNewsCat = cat || 'ALL';
    const pills = document.querySelectorAll( '#news-category-pills .news-cat-pill');
    pills.forEach(p => {
      if (p.getAttribute( 'data-cat') === state.selectedNewsCat) {
        p.classList.add( 'active');
      } else {
        p.classList.remove( 'active');
      }
    });
    renderMarketNewsList();
  };

  function _escapeHtml(s) {
    return String(s || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function _newsTitleHtml(title, url) {
    const t = _escapeHtml(plainChrome(title) || title);
    const u = String(url || "").trim();
    if (u.startsWith( "http://") || u.startsWith( "https://")) {
      return`<a href="${_escapeHtml(u)}"target="_blank"rel="noopener noreferrer">${t}</a>`;
    }
    return t;
  }

  function _chipRow(sectors, stocks) {
    const chips = [];
    (sectors || []).forEach((s) =>chips.push( `<span class="mi-digest-chip">${_escapeHtml(s)}</span>`));
    (stocks || []).forEach((s) =>chips.push( `<span class="mi-digest-chip">${_escapeHtml(s)}</span>`));
    if (!chips.length) return"";
    return`<div class="mi-digest-chips">${chips.join( "")}</div>`;
  }

  function renderPreOpenDigest(digest, sessionPhase) {
    const card = document.getElementById( "pre-open-digest-card");
    const statusEl = document.getElementById( "pre-open-digest-status");
    const riskEl = document.getElementById( "pre-open-digest-risk");
    const srcEl = document.getElementById( "pre-open-digest-source");
    const narrEl = document.getElementById( "pre-open-digest-narrative");
    if (!card || !statusEl || !narrEl) return;

    const d = digest || {};
    const phase = String(sessionPhase || "");
    const preOpen = (
      phase === "PRE_MARKET_SETUP" ||
      phase === "PRE_MARKET_ENTRY" ||
      phase === "PRE_MARKET_DISCOVERY"
    );
    card.classList.toggle( "is-live-preopen", preOpen && !d.sealed);
    card.classList.toggle( "is-sealed", Boolean(d.sealed));

    const win = d.window_label || "";
    const asOf = d.as_of_ist || "";
    if (d.sealed) {
      statusEl.textContent =`Morning brief (sealed ${asOf || "—"}) · ${win}`;
    } else if (preOpen) {
      statusEl.textContent =`Pre-open read · ${win}${asOf ? " · as of"+ asOf : ""}`;
    } else {
      statusEl.textContent = win ? `${win}${asOf ? " · as of"+ asOf : ""}`: "Overnight read";
    }

    if (riskEl) {
      const risk = String(d.catalyst_risk || "LOW");
      riskEl.className ="sentinel-chip"+ (
        risk === "HIGH_SHOCK"? "stop": (risk === "MODERATE"? "warn": "go")
      );
      riskEl.textContent = risk.replace(/_/g, " ");
    }

    if (srcEl) {
      const src = String(d.narrative_source || "heuristic").toLowerCase();
      const model = d.llm_model ? ` · ${d.llm_model}`: "";
      srcEl.textContent = src === "genai"? `GenAI${model}`: "Heuristic";
    }

    narrEl.textContent = plainChrome(d.narrative || d.one_liner) || "Overnight tape unavailable.";
  }

  function renderMarketNewsList() {
    const newsContainer = document.getElementById( "news-feed-container");
    if (!newsContainer) return;
    const headlines = state.intelHeadlines || [];
    const cat = state.selectedNewsCat || 'ALL';
    const filtered = (cat === 'ALL') ? headlines : headlines.filter(h =>h.category === cat);

    if (!filtered || filtered.length === 0) {
      newsContainer.innerHTML =`
        <div style="padding:24px 16px;text-align:center;color:var(--ink-mute);font-size:0.82rem">
          No headlines found in selected category. Tape is calm.
        </div>
`;
      return;
    }

    newsContainer.innerHTML = filtered.map(h => {
      const sentCls = h.sentiment === "BULLISH"? "bull": (h.sentiment === "BEARISH"? "bear": "neutral");
      const freshBadge = h.is_fresh ? '<span style="color:var(--spark);font-weight:700;margin-left:5px">Fresh</span>': '';
      const impactBadge = (h.impact && h.impact >0) ? `<span style="background:var(--surface-3);color:var(--ink-2);padding:1px 6px;border-radius:3px;font-size:0.66rem;font-weight:700">Impact ${h.impact}</span>`: '';
      const pubTime = h.pub_time_ist ? `${h.pub_time_ist} (${h.age_min || 0}m ago)`: '';
      const titleHtml = _newsTitleHtml(h.title, h.url);
      const chips = _chipRow(h.related_sectors, h.related_stocks);

      return`
        <div class="news-card">
          <div class="news-meta">
            <div style="display:flex;align-items:center;gap:6px">
              <span class="news-chip ${sentCls}">${plainChrome(h.sentiment) || h.sentiment || ""}</span>
              <span style="color:var(--ink-mute);font-family:var(--mono)">${pubTime}</span>
              ${freshBadge}
            </div>
            <div style="display:flex;align-items:center;gap:6px">
              <span style="font-size:0.68rem;color:var(--ink-mute)">${plainChrome(h.category) || h.category || ""}</span>
              ${impactBadge}
            </div>
          </div>
          <div class="news-title">${titleHtml}</div>
          ${chips}
        </div>
`;
    }).join( '');
  }

  async function loadMarketIntel() {
    try {
      const ctx = requestContext();
      const res = await fetch( `/api/market-intel?symbol=${encodeURIComponent(ctx.symbol)}&window=${encodeURIComponent(ctx.window)}`);
      const data = await res.json().catch(() =>({}));
      if (!(await noteFetchResult( "Market Intel", res, data))) return;
      if (isStaleRequest(ctx, data)) return;
      rememberSpotSot(data);

      // Macro Verdict & Narrative
      const verdictEl = document.getElementById( "intel-verdict");
      if (verdictEl && data.macro_verdict) verdictEl.textContent = plainChrome(data.macro_verdict) || data.macro_verdict;

      const narrEl = document.getElementById( "intel-narrative");
      if (narrEl && data.executive_narrative) narrEl.textContent = plainChrome(data.executive_narrative) || data.executive_narrative;

      // Risk Chip
      const riskEl = document.getElementById( "intel-risk-chip");
      if (riskEl) {
        riskEl.className =`sentinel-chip ${data.risk_chip_cls || 'go'}`;
        riskEl.textContent = plainChrome(data.risk_label) || "LOW EXOGENOUS RISK";
      }

      // 4-KPI Grid
      if (data.kpis) {
        if (data.kpis.sector_breadth) {
          const valEl = document.getElementById( "mi-kpi-breadth-val");
          const subEl = document.getElementById( "mi-kpi-breadth-sub");
          if (valEl) {
            valEl.textContent = plainChrome(data.kpis.sector_breadth.ratio_str) || data.kpis.sector_breadth.ratio_str;
            valEl.style.color = data.kpis.sector_breadth.color || 'var(--go)';
          }
          if (subEl) subEl.textContent = plainChrome(data.kpis.sector_breadth.sub) || data.kpis.sector_breadth.sub;
        }

        if (data.kpis.weighted_contrib) {
          const valEl = document.getElementById( "mi-kpi-contrib-val");
          const subEl = document.getElementById( "mi-kpi-contrib-sub");
          if (valEl) {
            valEl.textContent = plainChrome(data.kpis.weighted_contrib.val_str) || data.kpis.weighted_contrib.val_str;
            valEl.style.color = data.kpis.weighted_contrib.color || 'var(--go)';
          }
          if (subEl) subEl.textContent = plainChrome(data.kpis.weighted_contrib.sub) || data.kpis.weighted_contrib.sub;
        }

        if (data.kpis.news_sentiment) {
          const valEl = document.getElementById( "mi-kpi-sent-val");
          const subEl = document.getElementById( "mi-kpi-sent-sub");
          if (valEl) {
            valEl.textContent = plainChrome(data.kpis.news_sentiment.val_str) || data.kpis.news_sentiment.val_str;
            valEl.style.color = data.kpis.news_sentiment.color || 'var(--ink-mute)';
          }
          if (subEl) subEl.textContent = plainChrome(data.kpis.news_sentiment.sub) || data.kpis.news_sentiment.sub;
        }

        if (data.kpis.alignment_with_index) {
          const valEl = document.getElementById( "mi-kpi-align-val");
          const subEl = document.getElementById( "mi-kpi-align-sub");
          if (valEl) {
            valEl.textContent = plainChrome(data.kpis.alignment_with_index.val_str) || data.kpis.alignment_with_index.val_str;
            valEl.style.color = data.kpis.alignment_with_index.color || 'var(--spark)';
          }
          if (subEl) subEl.textContent = plainChrome(data.kpis.alignment_with_index.sub) || data.kpis.alignment_with_index.sub;
        }
      }

      // Actionable Trader Takeaways
      const takeawaysContainer = document.getElementById( "intel-takeaways-container");
      if (takeawaysContainer && Array.isArray(data.actionable_points)) {
        if (data.actionable_points.length === 0) {
          takeawaysContainer.innerHTML ='<div style="font-size:0.80rem;color:var(--ink-mute)">• Neutral session dynamics; standard mean-reversion trading rules apply.</div>';
        } else {
          takeawaysContainer.innerHTML = data.actionable_points.map(pt =>
`<div style="font-size:0.80rem;color:var(--ink-2);line-height:1.5">• ${plainChrome(pt) || pt}</div>`
          ).join( '');
        }
      }

      // Sector Performance Leaderboard
      const secContainer = document.getElementById( "sector-table-container");
      if (secContainer && Array.isArray(data.sectors)) {
        secContainer.innerHTML = data.sectors.map(s => {
          const pctVal = s.pct;
          let pctStr ="—";
          let barPct = 0.0;
          let valColor ="var(--ink-mute)";
          let isPos = true;

          if (pctVal !== null && pctVal !== undefined) {
            pctStr = (pctVal >= 0 ? "+": "") + pctVal.toFixed(2) +"%";
            valColor = pctVal >0 ? "var(--go)": (pctVal < 0 ? "var(--stop)": "var(--ink-mute)");
            isPos = pctVal >= 0;
            barPct = Math.min(50.0, Math.abs(pctVal) * 15.0);
          }

          const wtStr = (s.weight !== null && s.weight !== undefined) ? `~${Math.round(s.weight)}%`: "";
          const pxStr = s.last ? `₹${s.last.toLocaleString( 'en-IN', { maximumFractionDigits: 1 })}`: "";
          const barHtml = isPos
            ? `<div class="sector-bar-fill pos"style="width:${barPct.toFixed(1)}%"></div>`
            : `<div class="sector-bar-fill neg"style="width:${barPct.toFixed(1)}%"></div>`;

          return`
            <div class="sector-row">
              <div><b style="color:var(--ink)">${s.label}</b><span style="font-size:0.66rem;color:var(--ink-mute);margin-left:4px">${wtStr}</span></div>
              <div style="font-size:0.72rem;color:var(--ink-mute);font-family:var(--mono)">${pxStr}</div>
              <div class="sector-bar-track">${barHtml}</div>
              <div style="font-weight:700;color:${valColor};text-align:right;font-family:var(--mono)">${pctStr}</div>
            </div>
`;
        }).join( '');
      }

      // Broad Market Context
      const broadContainer = document.getElementById( "broad-market-container");
      if (broadContainer && Array.isArray(data.broad_indices)) {
        broadContainer.innerHTML = data.broad_indices.map(b => {
          const bPct = b.pct;
          const bStr = (bPct !== null && bPct !== undefined) ? ((bPct >= 0 ? "+": "") + bPct.toFixed(2) +"%") : "—";
          const bColor = (bPct >0) ? "var(--go)": ((bPct < 0) ? "var(--stop)": "var(--ink-mute)");
          const bPx = b.last ? `₹${b.last.toLocaleString( 'en-IN', { maximumFractionDigits: 1 })}`: "";

          return`
            <div class="sector-row"style="background:var(--ground)">
              <div><b style="color:var(--ink)">${b.label}</b></div>
              <div style="font-size:0.72rem;color:var(--ink-mute);font-family:var(--mono)">${bPx}</div>
              <div style="font-size:0.70rem;color:var(--ink-mute)">Benchmark</div>
              <div style="font-weight:700;color:${bColor};text-align:right;font-family:var(--mono)">${bStr}</div>
            </div>
`;
        }).join( '');
      }

      // Sector Source & Weights Metadata
      const srcEl = document.getElementById( "sector-source-label");
      if (srcEl && data.sector_source) srcEl.textContent =`Source: ${data.sector_source}`;
      const wtEl = document.getElementById( "sector-weights-label");
      if (wtEl && data.weights_as_of) wtEl.textContent =`Weights as of: ${formatValidStamp(data.weights_as_of)}`;

      // Nifty-50 Heavyweight Performance (separate board)
      const hwContainer = document.getElementById( "heavyweight-table-container");
      if (hwContainer) {
        const rows = Array.isArray(data.heavyweights) ? data.heavyweights : [];
        if (!rows.length) {
          hwContainer.innerHTML =`<div style="padding:12px;color:var(--ink-mute);font-size:0.78rem">Heavyweight tape unavailable (waiting on Dhan equity quotes or off-hours cache).</div>`;
        } else {
          hwContainer.innerHTML = rows.map(s => {
            const pctVal = s.pct;
            let pctStr ="—";
            let barPct = 0.0;
            let valColor ="var(--ink-mute)";
            let isPos = true;
            if (pctVal !== null && pctVal !== undefined) {
              pctStr = (pctVal >= 0 ? "+": "") + Number(pctVal).toFixed(2) +"%";
              valColor = pctVal >0 ? "var(--go)": (pctVal < 0 ? "var(--stop)": "var(--ink-mute)");
              isPos = pctVal >= 0;
              barPct = Math.min(50.0, Math.abs(pctVal) * 15.0);
            }
            const wtStr = (s.weight !== null && s.weight !== undefined) ? `~${Number(s.weight).toFixed(1)}%`: "";
            const pxStr = s.last ? `₹${Number(s.last).toLocaleString( 'en-IN', { maximumFractionDigits: 1 })}`: "";
            const barHtml = isPos
              ? `<div class="sector-bar-fill pos"style="width:${barPct.toFixed(1)}%"></div>`
              : `<div class="sector-bar-fill neg"style="width:${barPct.toFixed(1)}%"></div>`;
            const sym = s.symbol ? `<span style="font-size:0.62rem;color:var(--ink-mute);margin-left:4px;font-family:var(--mono)">${s.symbol}</span>`: "";
            return`
              <div class="sector-row">
                <div><b style="color:var(--ink)">${s.label || s.symbol || "—"}</b>${sym}<span style="font-size:0.66rem;color:var(--ink-mute);margin-left:4px">${wtStr}</span></div>
                <div style="font-size:0.72rem;color:var(--ink-mute);font-family:var(--mono)">${pxStr}</div>
                <div class="sector-bar-track">${barHtml}</div>
                <div style="font-weight:700;color:${valColor};text-align:right;font-family:var(--mono)">${pctStr}</div>
              </div>
`;
          }).join( '');
        }
      }
      const hwSrcEl = document.getElementById( "heavyweight-source-label");
      if (hwSrcEl) hwSrcEl.textContent =`Source: ${data.heavyweight_source || "—"}`;
      const hwWtEl = document.getElementById( "heavyweight-weights-label");
      if (hwWtEl && data.heavyweight_weights_as_of) {
        hwWtEl.textContent =`Weights as of: ${formatValidStamp(data.heavyweight_weights_as_of)}`;
      }

      // Company / corporate news for heavyweights only
      const coNewsEl = document.getElementById( "company-news-container");
      if (coNewsEl) {
        const coNews = Array.isArray(data.company_news) ? data.company_news : [];
        if (!coNews.length) {
          coNewsEl.innerHTML =`<div style="padding:16px;text-align:center;color:var(--ink-mute);font-size:0.78rem">No heavyweight-tagged headlines in the current tape.</div>`;
        } else {
          coNewsEl.innerHTML = coNews.map(h => {
            const sentCls = h.sentiment === "BULLISH"? "bull": (h.sentiment === "BEARISH"? "bear": "neutral");
            const freshBadge = h.is_fresh ? '<span style="color:var(--spark);font-weight:700;margin-left:5px">Fresh</span>': '';
            const impactBadge = (h.impact && h.impact >0) ? `<span style="background:var(--surface-3);color:var(--ink-2);padding:1px 6px;border-radius:3px;font-size:0.66rem;font-weight:700">Impact ${h.impact}</span>`: '';
            const pubTime = h.pub_time_ist ? `${h.pub_time_ist} (${h.age_min || 0}m ago)`: '';
            const titleHtml = _newsTitleHtml(h.title, h.url);
            const chips = _chipRow(h.related_sectors, h.matched_heavyweights || h.related_stocks);
            return`
              <div class="news-card">
                <div class="news-meta">
                  <div style="display:flex;align-items:center;gap:6px">
                    <span class="news-chip ${sentCls}">${plainChrome(h.sentiment) || h.sentiment || "NEUTRAL"}</span>
                    <span style="color:var(--ink-mute);font-family:var(--mono)">${pubTime}</span>
                    ${freshBadge}
                  </div>
                  <div style="display:flex;align-items:center;gap:6px">
                    <span style="font-size:0.68rem;color:var(--ink-mute)">${plainChrome(h.category) || h.category || ""}</span>
                    ${impactBadge}
                  </div>
                </div>
                <div class="news-title">${titleHtml}</div>
                ${chips}
              </div>
`;
          }).join( '');
        }
      }

      // Pre-Open Digest (overnight paragraph; articles stay in Real-Time News)
      renderPreOpenDigest(data.pre_open_digest, data.session_phase);

      // News Stream Headlines & Categories
      state.intelHeadlines = data.news_headlines || [];
      const catContainer = document.getElementById( "news-category-pills");
      if (catContainer && Array.isArray(data.news_categories)) {
        catContainer.innerHTML = data.news_categories.map(c => {
          const isActive = (state.selectedNewsCat || 'ALL') === c;
          return`<button class="news-cat-pill ${isActive ? 'active': ''}"data-cat="${c}"onclick="window.filterMarketNews( '${c}')">${plainChrome(c) || c}</button>`;
        }).join( '');
      }
      renderMarketNewsList();

    } catch (e) {
      setFetchDegraded( "Market Intel", e.message || "network error");
      console.error( "Error loading market intel: ", e);
    }
  }

  async function loadOptionsAnalytics() {
    try {
      const ctx = requestContext();
      refreshLiquidationMap(ctx.symbol);
      const res = await fetch( `/api/options-analytics?symbol=${encodeURIComponent(ctx.symbol)}&window=${encodeURIComponent(ctx.window)}`);
      const data = await res.json().catch(() =>({}));
      if (!(await noteFetchResult( "Options Analytics", res, data))) return;
      if (isStaleRequest(ctx, data)) return;
      rememberSpotSot(data);

      // Top 6-Card KPI Strip
      if (data.kpis) {
        if (data.kpis.atm_iv) {
          const el = document.getElementById( "noa-kpi-iv");
          if (el) el.textContent = data.kpis.atm_iv.val == null ? "—": data.kpis.atm_iv.val;
          const sub = document.getElementById( "noa-kpi-skew");
          if (sub) sub.textContent = plainChrome(data.kpis.atm_iv.sub) || data.kpis.atm_iv.sub;
        }
        if (data.kpis.pcr) {
          const el = document.getElementById( "noa-kpi-pcr");
          if (el) el.textContent = data.kpis.pcr.val == null ? "—": data.kpis.pcr.val;
          const sub = document.getElementById( "noa-kpi-pcr-regime");
          if (sub) {
            sub.textContent = plainChrome(data.kpis.pcr.sub) || data.kpis.pcr.sub;
            sub.style.color ="var(--ink-mute)";
          }
        }
        if (data.kpis.max_pain) {
          const el = document.getElementById( "noa-kpi-mp");
          if (el) el.textContent = data.kpis.max_pain.val == null ? "—": data.kpis.max_pain.val;
          const sub = document.getElementById( "noa-kpi-pin");
          if (sub) sub.textContent = plainChrome(data.kpis.max_pain.sub) || data.kpis.max_pain.sub;
        }
        if (data.kpis.iv_rank) {
          const el = document.getElementById( "noa-kpi-ivr");
          if (el) el.textContent = data.kpis.iv_rank.val == null ? "—": data.kpis.iv_rank.val;
          const sub = document.getElementById( "noa-kpi-ivr-sub");
          if (sub && data.kpis.iv_rank.sub) sub.textContent = plainChrome(data.kpis.iv_rank.sub) || data.kpis.iv_rank.sub;
        }
        if (data.kpis.india_vix) {
          const el = document.getElementById( "noa-kpi-vix");
          if (el) el.textContent = data.kpis.india_vix.val;
          const sub = document.getElementById( "noa-kpi-vix-sub");
          if (sub && data.kpis.india_vix.sub) sub.textContent = plainChrome(data.kpis.india_vix.sub) || data.kpis.india_vix.sub;
        }
        if (data.kpis.bias_gauge) {
          const el = document.getElementById( "noa-kpi-bias");
          if (el) {
            el.textContent = data.kpis.bias_gauge.val;
            el.style.color = parseFloat(data.kpis.bias_gauge.val) >= 0 ? "var(--go)": "var(--stop)";
          }
          const sub = document.getElementById( "noa-kpi-bias-sub");
          if (sub && data.kpis.bias_gauge.sub) sub.textContent = plainChrome(data.kpis.bias_gauge.sub) || data.kpis.bias_gauge.sub;
        }
      }

      if (data.expected_move) {
        const em = data.expected_move;
        document.getElementById( "exp-move-low").textContent = em.low == null ? "Lower 1σ: —": `Lower 1σ: ₹${em.low.toLocaleString( "en-IN")}`;
        document.getElementById( "exp-move-center").textContent = data.spot ? `Spot: ₹${Number(data.spot).toLocaleString( "en-IN")}`: "Spot: —";
        document.getElementById( "exp-move-high").textContent = em.high == null ? "Upper 1σ: —": `Upper 1σ: ₹${em.high.toLocaleString( "en-IN")}`;
        const straddleEl = document.getElementById( "exp-move-straddle");
        if (straddleEl) {
          const src = data.expected_move.straddle_source === "mid"? "(mid)": "";
          straddleEl.textContent = data.expected_move.straddle == null
            ? "ATM straddle: no paired quotes"
            : `ATM straddle${src}: ₹${data.expected_move.straddle}`;
        }
      }
      const biasBody = document.getElementById( "bias-rows-body");
      if (biasBody) {
        biasBody.innerHTML = (data.bias_rows || []).map((row) =>`
          <tr>
            <td>${row.key}</td>
            <td>${row.label}${row.detail ? `<div style="color:var(--ink-mute);font-size:0.72rem">${row.detail}</div>`: ""}</td>
            <td style="font-family:var(--mono)">${Number(row.contribution).toFixed(2)}</td>
          </tr>`).join( "") || '<tr><td colspan="3">No bias rows on this read.</td></tr>';
      }
      const oiHost = document.getElementById( "oi-bars");
      if (oiHost && data.buildup_matrix) {
        const maxOi = Math.max(1, ...data.buildup_matrix.map((b) =>Math.max(b.call_oi || 0, b.put_oi || 0)));
        oiHost.innerHTML = data.buildup_matrix.map((b) =>`
          <div style="display:grid;grid-template-columns:72px 1fr 1fr;gap:6px;align-items:center;margin-bottom:4px;font-size:0.72rem">
            <span style="font-family:var(--mono)">${Number(b.strike).toLocaleString( "en-IN")}</span>
            <div style="background:var(--surface-3);height:8px"><div style="width:${(b.call_oi / maxOi) * 100}%;height:8px;background:var(--stop)"></div></div>
            <div style="background:var(--surface-3);height:8px"><div style="width:${(b.put_oi / maxOi) * 100}%;height:8px;background:var(--go)"></div></div>
          </div>`).join( "") +'<div style="font-size:0.7rem;color:var(--ink-mute)">Left bar is call open interest. Right bar is put open interest.</div>';
      }

      const tbody = document.getElementById( "buildup-matrix-body");
      if (tbody && data.buildup_matrix) {
        tbody.innerHTML ="";
        data.buildup_matrix.forEach((b) => {
          const tr = document.createElement( "tr");
          tr.innerHTML =`
            <td style="font-weight:750">₹${b.strike.toLocaleString( "en-IN")}</td>
            <td>${b.call_oi.toLocaleString( "en-IN")}</td>
            <td style="font-family:var(--mono)">${b.call_doi >= 0 ? "+": ""}${b.call_doi.toLocaleString( "en-IN")}</td>
            <td>${b.put_oi.toLocaleString( "en-IN")}</td>
            <td style="font-family:var(--mono)">${b.put_doi >= 0 ? "+": ""}${b.put_doi.toLocaleString( "en-IN")}</td>
            <td style="font-weight:750">${b.pcr}</td>
`;
          tbody.appendChild(tr);
        });
      }

      // Populate Intraday Shift Events Log
      const shiftContainer = document.getElementById( "noa-shift-events-container");
      if (shiftContainer) {
        const events = data.location_alerts || data.shift_events || [];
        shiftContainer.innerHTML ="";
        if (!events.length) {
          shiftContainer.innerHTML ='<div style="color:var(--ink-mute);font-size:0.8rem">No strike cross or parity gap on this read.</div>';
        }
        events.forEach((ev) => {
          const item = document.createElement( "div");
          item.className ="shift-event-item";
          item.innerHTML =`
            <div style="display:flex;align-items:center;gap:8px">
              <span style="font-size:0.7rem;color:var(--ink-faint);font-family:var(--mono)">${ev.time || ""}</span>
              <span style="font-size:0.68rem;padding:2px 7px;border-radius:4px;background:var(--surface-3);font-weight:750;font-family:var(--mono)">${plainChrome(ev.badge) || ev.badge || ""}</span>
              <span style="font-size:0.76rem;color:var(--ink)">${plainChrome(ev.desc) || ev.desc || ""}</span>
            </div>
`;
          shiftContainer.appendChild(item);
        });
      }
      const parityBody = document.getElementById( "noa-parity-body");
      const parityBadge = document.getElementById( "noa-parity-badge");
      if (parityBody && data.parity_monitor) {
        const mon = data.parity_monitor;
        if (parityBadge) parityBadge.textContent = mon.summary || "Parity";
        const rows = mon.deviations || [];
        parityBody.innerHTML = rows.length ? rows.map((d) =>`
          <tr>
            <td>₹${Number(d.strike).toLocaleString( "en-IN")}</td>
            <td>${Number(d.call_ltp).toFixed(1)}</td>
            <td>${Number(d.put_ltp).toFixed(1)}</td>
            <td>${Number(d.discrepancy_pts).toFixed(1)} pts · ${Number(d.discrepancy_bps).toFixed(1)} bps</td>
          </tr>`).join( "") : '<tr><td colspan="4">No paired call and put quotes.</td></tr>';
      }

      // Populate IV Skew & Term Structure Panel
      if (data.skew_summary) {
        const sk = data.skew_summary;
        const d25El = document.getElementById( "noa-skew-25d");
        if (d25El) d25El.textContent = sk.skew_25d == null ? "—": `${sk.skew_25d >= 0 ? "+": ""}${Number(sk.skew_25d).toFixed(1)}%`;
        const atmIvEl = document.getElementById( "noa-skew-atm-iv");
        if (atmIvEl) atmIvEl.textContent = sk.near_atm_iv == null ? "—": `${Number(sk.near_atm_iv).toFixed(1)}%`;
        const termEl = document.getElementById( "noa-skew-term-spread");
        if (termEl) {
          if (sk.term_spread == null) {
            termEl.textContent ="—";
            termEl.style.color ="var(--ink-mute)";
          } else {
            termEl.textContent =`${sk.term_spread >= 0 ? "+": ""}${Number(sk.term_spread).toFixed(2)}%${sk.term_label ? `(${sk.term_label})`: ""}`;
            termEl.style.color = sk.term_spread >= 0 ? "var(--go)": "var(--stop)";
          }
        }
        const badgeEl = document.getElementById( "noa-skew-badge");
        if (badgeEl) badgeEl.textContent = plainChrome(sk.skew_label) || "—";
      }

      if (data.iv_skew_curve) {
        renderIVSkewCurve(data.iv_skew_curve);
      }

      renderPremiumBloat(data.premium_bloat);
    } catch (e) {
      setFetchDegraded( "Options Analytics", e.message || "network error");
      console.error( "Error loading options analytics: ", e);
    }
  }

  function renderPremiumBloat(pack) {
    const body = document.getElementById( "premium-bloat-body");
    const badge = document.getElementById( "premium-bloat-badge");
    const bucket = document.getElementById( "premium-bloat-bucket");
    const rawEl = document.getElementById( "premium-bloat-raw");
    const disc = document.getElementById( "premium-bloat-disclaimer");
    if (!body) return;
    if (!pack) {
      body.innerHTML ='<tr><td colspan="6"style="color:var(--ink-mute)">Premium richness unavailable on this read.</td></tr>';
      return;
    }
    if (disc && pack.disclaimer) disc.textContent = pack.disclaimer;
    if (badge) {
      badge.textContent = pack.research ? "RESEARCH": "LIVE";
      badge.style.color = pack.research ? "var(--ink-mute)": "var(--spark)";
    }
    if (bucket) {
      const dte = pack.dte_bucket || "—";
      const tod = pack.tod_bucket || "—";
      const gate = pack.snapshot_gate || pack.score_gate || "";
      bucket.textContent =`${dte} / ${tod}${gate && gate !== "PASS"? ` · ${gate}`: ""}`;
    }
    const levels = pack.levels || [];
    if (!levels.length) {
      body.innerHTML =`<tr><td colspan="6"style="color:var(--ink-mute)">${pack.error || pack.score_gate || "No levels on this read."}</td></tr>`;
    } else {
      body.innerHTML = levels.map((lv) => {
        const strike = lv.strike == null ? "—": `₹${Number(lv.strike).toLocaleString( "en-IN")}`;
        const score = lv.score == null ? "—": Number(lv.score).toFixed(0);
        const band = lv.band || "WITHHELD";
        let bandColor ="var(--ink-mute)";
        if (band === "BLOATED" || band === "RICH") bandColor ="var(--stop)";
        else if (band === "CHEAP" || band === "LEAN_CHEAP") bandColor ="var(--go)";
        else if (band === "FAIR") bandColor ="var(--ink)";
        return`<tr>
          <td style="font-weight:750">${lv.level || "—"}</td>
          <td style="font-family:var(--mono)">${strike}</td>
          <td style="font-family:var(--mono)">${score}</td>
          <td style="font-weight:750;color:${bandColor}">${band}</td>
          <td style="font-family:var(--mono)">${lv.history_depth == null ? "—": lv.history_depth}</td>
          <td style="font-size:0.72rem;color:var(--ink-mute)">${lv.gate || "—"}</td>
        </tr>`;
      }).join( "");
    }
    if (rawEl) {
      const r = pack.raw || {};
      const atmIv = r.atm_iv == null ? "—": `${(Number(r.atm_iv) * 100).toFixed(1)}%`;
      const straddle = r.atm_straddle_mid == null ? "—": Number(r.atm_straddle_mid).toFixed(1);
      const carry = r.carry_pts == null ? "—": Number(r.carry_pts).toFixed(1);
      const lot = r.lot_size == null ? "—": r.lot_size;
      rawEl.textContent =`ATM IV ${atmIv} · straddle ${straddle} · carry ${carry} · lot ${lot} · VRP ${r.vrp_gate || "—"}`;
    }
  }

  function renderIVSkewCurve(points) {
    const container = document.getElementById( "iv-skew-chart-container");
    if (!container) return;
    if (!points || points.length === 0) {
      container.textContent ="No chain IV for this window.";
      return;
    }

    const width = container.clientWidth || 800;
    const height = 220;
    const padding = { top: 25, right: 40, bottom: 35, left: 50 };
    const chartW = width - padding.left - padding.right;
    const chartH = height - padding.top - padding.bottom;

    const allIvs = points.flatMap((p) =>[p.call_iv, p.put_iv]);
    const minIv = Math.max(5, Math.floor(Math.min(...allIvs) - 1));
    const maxIv = Math.ceil(Math.max(...allIvs) + 1);
    const ivRange = maxIv - minIv || 1;

    const stepX = chartW / Math.max(1, points.length - 1);

    let callPath ="";
    let putPath ="";
    let dotsHtml ="";
    let labelsHtml ="";

    points.forEach((p, i) => {
      const cx = padding.left + i * stepX;
      const callY = padding.top + chartH - ((p.call_iv - minIv) / ivRange) * chartH;
      const putY = padding.top + chartH - ((p.put_iv - minIv) / ivRange) * chartH;

      callPath +=`${i === 0 ? "M": "L"} ${cx.toFixed(1)} ${callY.toFixed(1)}`;
      putPath +=`${i === 0 ? "M": "L"} ${cx.toFixed(1)} ${putY.toFixed(1)}`;

      if (p.is_atm) {
        dotsHtml +=`
          <line x1="${cx}"y1="${padding.top}"x2="${cx}"y2="${padding.top + chartH}"stroke="var(--line-strong)"stroke-dasharray="3,3"/>
          <text x="${cx}"y="${padding.top - 6}"text-anchor="middle"font-size="10"font-weight="800"fill="var(--ink)"font-family="var(--mono)">ATM</text>
`;
      }

      dotsHtml +=`
        <circle cx="${cx}"cy="${callY}"r="3"fill="var(--spark)"><title>CE IV: ${p.call_iv.toFixed(1)}%</title></circle>
        <circle cx="${cx}"cy="${putY}"r="3"fill="var(--warn)"><title>PE IV: ${p.put_iv.toFixed(1)}%</title></circle>
`;

      if (i % 2 === 0 || p.is_atm) {
        labelsHtml +=`<text x="${cx}"y="${height - 10}"text-anchor="middle"font-size="10"fill="var(--ink-mute)"font-family="var(--mono)">${p.strike}</text>`;
      }
    });

    container.innerHTML =`
      <svg width="100%"height="${height}"viewBox="0 0 ${width} ${height}"style="overflow:visible">
        <!-- Grid lines -->
        <line x1="${padding.left}"y1="${padding.top}"x2="${width - padding.right}"y2="${padding.top}"stroke="var(--line)"/>
        <line x1="${padding.left}"y1="${padding.top + chartH}"x2="${width - padding.right}"y2="${padding.top + chartH}"stroke="var(--line)"/>
        <text x="${padding.left - 8}"y="${padding.top + 4}"text-anchor="end"font-size="10"fill="var(--ink-faint)"font-family="var(--mono)">${maxIv}%</text>
        <text x="${padding.left - 8}"y="${padding.top + chartH + 4}"text-anchor="end"font-size="10"fill="var(--ink-faint)"font-family="var(--mono)">${minIv}%</text>
        
        <!-- Call IV Curve (Blue) -->
        <path d="${callPath}"fill="none"stroke="var(--spark)"stroke-width="2.5"stroke-linecap="round"/>
        <!-- Put IV Curve (Orange) -->
        <path d="${putPath}"fill="none"stroke="var(--warn)"stroke-width="2.5"stroke-linecap="round"/>
        
        ${dotsHtml}
        ${labelsHtml}
      </svg>
`;
  }

  async function loadJournal() {
    try {
      const ctx = requestContext();
      const res = await fetch( `/api/journal?symbol=${encodeURIComponent(ctx.symbol)}&window=${encodeURIComponent(ctx.window)}`);
      const data = await res.json().catch(() =>({}));
      if (!(await noteFetchResult( "Journal", res, data))) return;
      if (isStaleRequest(ctx, data)) return;
      rememberSpotSot(data);

      document.getElementById( "journal-total-mtm").textContent =`${data.total_unrealized_mtm >= 0 ? "+": ""}₹${data.total_unrealized_mtm.toLocaleString( "en-IN")}`;
      document.getElementById( "journal-total-mtm").style.color = data.total_unrealized_mtm >= 0 ? "var(--go)": "var(--stop)";

      const tbody = document.getElementById( "open-positions-body");
      if (tbody) {
        tbody.innerHTML ="";
        if (!data.open_positions || data.open_positions.length === 0) {
          tbody.innerHTML ='<tr><td colspan="9"style="text-align:center;padding:16px;color:var(--ink-mute)">No active open paper trades in ledger.</td></tr>';
        } else {
          data.open_positions.forEach((pos) => {
            const tr = document.createElement( "tr");
            tr.innerHTML =`
              <td style="font-family:var(--mono);font-size:0.75rem">${pos.trade_id.slice(-8)}</td>
              <td><b>${pos.symbol}</b></td>
              <td>${plainChrome(pos.strategy) || pos.strategy || ""}</td>
              <td>${pos.lot_size} Qty</td>
              <td style="font-size:0.75rem;color:var(--ink-mute)">${pos.entry_time.slice(11, 19)}</td>
              <td>₹${pos.entry_prem.toFixed(1)}</td>
              <td>₹${pos.current_prem.toFixed(1)}</td>
              <td style="color:${pos.unrealized_pnl >= 0 ? "var(--go)": "var(--stop)"};font-weight:750">
                ${pos.unrealized_pnl >= 0 ? "+": ""}₹${pos.unrealized_pnl.toLocaleString( "en-IN")}
              </td>
              <td>
                <button class="btn btn-danger"style="font-size:0.68rem;padding:3px 8px"onclick="window.beginClosePosition( '${pos.trade_id}', ${pos.current_prem})">Close</button>
              </td>
`;
            tbody.appendChild(tr);
          });
        }
      }
    } catch (e) {
      setFetchDegraded( "Journal", e.message || "network error");
      console.error( "Error loading journal: ", e);
    }
  }

  async function loadScorecard() {
    try {
      const ctx = requestContext();
      const res = await fetch( `/api/scorecard?symbol=${encodeURIComponent(ctx.symbol)}`);
      const data = await res.json().catch(() =>({}));
      if (!(await noteFetchResult( "Scorecard", res, data))) return;
      if (isStaleRequest(ctx, data)) return;

      document.getElementById( "scorecard-kpi-pnl").textContent = data.kpis.realized_pnl;
      document.getElementById( "scorecard-kpi-trades").textContent =`${data.kpis.total_trades} Trades`;
      document.getElementById( "scorecard-kpi-winrate").textContent = data.kpis.win_rate;
      document.getElementById( "scorecard-kpi-pf").textContent = data.kpis.profit_factor;
      document.getElementById( "scorecard-kpi-dd").textContent = data.kpis.max_drawdown;

      const fillBreakdown = (id, rows, key) => {
        const body = document.getElementById(id);
        if (!body) return;
        body.innerHTML = (rows || []).length
          ? rows.map((r) =>`<tr><td>${r[key]}</td><td>${r.trades}</td><td>${r.win_rate}</td><td>${r.net_pnl}</td></tr>`).join( "")
          : '<tr><td colspan="4">No closed trades.</td></tr>';
      };
      fillBreakdown( "scorecard-regime-body", data.regime_breakdown, "regime");
      fillBreakdown( "scorecard-strategy-body", data.strategy_breakdown, "strategy");
      const sentBody = document.getElementById( "scorecard-sentinel-body");
      if (sentBody) {
        const rows = data.sentinel_outcomes || [];
        sentBody.innerHTML = rows.length
          ? rows.map((o) =>`<tr><td>${o.signal_type}</td><td>${o.entry}</td><td>${o.mfe}</td><td>${o.mae}</td><td>${o.ret_5m}</td><td>${o.ret_15m}</td><td>${o.target_hit ? "Target": o.stopped_out ? "Stopped": "Open"}</td></tr>`).join( "")
          : '<tr><td colspan="7">No evaluated sentinel signals.</td></tr>';
      }

      // Render Cumulative Equity Curve SVG
      const eqContainer = document.getElementById( "equity-curve-container");
      if (eqContainer && data.equity_curve && data.equity_curve.length >0) {
        const pts = data.equity_curve;
        const vals = pts.map((p) =>p.cumulative);
        const minVal = Math.min(0, ...vals);
        const maxVal = Math.max(1000, ...vals);
        const range = maxVal - minVal || 1;
        const width = eqContainer.clientWidth || 700;
        const height = 240;

        const pathData = pts
          .map((p, i) => {
            const x = (i / Math.max(1, pts.length - 1)) * (width - 40) + 20;
            const y = height - 20 - ((p.cumulative - minVal) / range) * (height - 40);
            return`${i === 0 ? "M": "L"} ${x.toFixed(1)} ${y.toFixed(1)}`;
          })
          .join( "");

        eqContainer.innerHTML =`
          <svg width="100%"height="${height}"viewBox="0 0 ${width} ${height}"style="overflow:visible">
            <line x1="20"y1="${height - 20 - ((0 - minVal) / range) * (height - 40)}"x2="${width - 20}"y2="${height - 20 - ((0 - minVal) / range) * (height - 40)}"stroke="var(--line)"stroke-dasharray="4"/>
            <path d="${pathData}"fill="none"stroke="var(--go)"stroke-width="2.5"stroke-linecap="round"stroke-linejoin="round"/>
          </svg>
`;
      }

      // Closed Trades Table
      const tbody = document.getElementById( "closed-trades-body");
      if (tbody && data.closed_trades) {
        tbody.innerHTML ="";
        data.closed_trades.forEach((t) => {
          const tr = document.createElement( "tr");
          tr.innerHTML =`
            <td style="font-family:var(--mono);font-size:0.75rem">${t.trade_id.slice(-8)}</td>
            <td>${t.strategy}</td>
            <td style="font-size:0.75rem;color:var(--ink-mute)">${t.entry_time.slice(0, 16)}</td>
            <td style="font-size:0.75rem;color:var(--ink-mute)">${t.exit_time.slice(0, 16)}</td>
            <td style="font-weight:750;color:${t.realized_pnl >= 0 ? "var(--go)": "var(--stop)"}">
              ${t.realized_pnl >= 0 ? "+": ""}₹${t.realized_pnl.toLocaleString( "en-IN")}
            </td>
            <td><span style="font-size:0.7rem;background:var(--surface-3);padding:2px 6px;border-radius:4px">${t.exit_reason}</span></td>
`;
          tbody.appendChild(tr);
        });
      }
    } catch (e) {
      setFetchDegraded( "Scorecard", e.message || "network error");
      console.error( "Error loading scorecard: ", e);
    }
  }

  async function loadOps() {
    try {
      const ctx = requestContext();
      const res = await fetch( `/api/ops-calendar?symbol=${encodeURIComponent(ctx.symbol)}`);
      const data = await res.json().catch(() =>({}));
      if (!(await noteFetchResult( "Ops", res, data))) return;
      if (isStaleRequest(ctx, data)) return;

      document.getElementById( "ops-cb-state").textContent = data.circuit_breaker.state;
      document.getElementById( "ops-poller-rtt").textContent =`${data.resilience.adaptive_poller_rtt_ms} ms`;
      document.getElementById( "ops-cache-entries").textContent =`${data.resilience.cache_entries} Keys`;
      document.getElementById( "ops-wal-size").textContent =`${data.resilience.sqlite_wal_mb} MB`;

      // Session timeline track (11 regular windows, or Muhurat clock windows)
      const track = document.getElementById( "timeline-track-container");
      const titleEl = document.getElementById( "ops-timeline-title");
      if (titleEl && data.timeline_title) {
        titleEl.textContent = plainChrome(data.timeline_title) || data.timeline_title;
      }
      if (track && data.timeline_windows) {
        track.innerHTML ="";
        data.timeline_windows.forEach((w) => {
          const node = document.createElement( "div");
          node.className =`timeline-node ${w.status === "ACTIVE"? "active": ""}`;
          let badgeHtml ="";
          if (w.status === "ACTIVE") badgeHtml ='<span class="badge-active">● ACTIVE</span>';
          else if (w.status === "COMPLETED") badgeHtml ='<span class="badge-done">COMPLETED</span>';
          else if (w.status === "CLOSED") badgeHtml ='<span class="badge-upcoming">CLOSED</span>';
          else badgeHtml ='<span class="badge-upcoming">UPCOMING</span>';

          node.innerHTML =`
            <div style="font-family:var(--mono);font-size:0.8rem;color:var(--spark);font-weight:700">${w.range}</div>
            <div style="font-weight:600;font-size:0.82rem">${plainChrome(w.name) || w.name || ""}</div>
            <div>${badgeHtml}</div>
`;
          track.appendChild(node);
        });
      }
    } catch (e) {
      setFetchDegraded( "Ops", e.message || "network error");
      console.error( "Error loading ops: ", e);
    }
  }

  window.loadCommentary = loadCommentary;

  state.commentaryFilter ="ALL";
  state.commentaryData = null;
  state.sessionQaFaqs = null;
  state.sessionQaThread = [];
  state.sessionQaBusy = false;

  function _sessionQaEscape(s) {
    return String(s ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .split( '"').join( "&quot;");
  }

  function renderSessionQaThread() {
    const thread = document.getElementById( "session-qa-thread");
    const meta = document.getElementById( "session-qa-meta");
    if (!thread) return;
    const rows = state.sessionQaThread || [];
    if (!rows.length) {
      thread.innerHTML ='<div style="font-size:0.78rem;color:var(--ink-mute)">Pick an FAQ chip or type a question about this session.</div>';
      if (meta) meta.textContent ="";
      return;
    }
    thread.innerHTML = rows.map((r) => {
      if (r.role === "user") {
        return`<div style="align-self:flex-end;max-width:92%;background:var(--surface-2);border:1px solid var(--line);border-radius:8px;padding:8px 10px;font-size:0.82rem">${_sessionQaEscape(r.text)}</div>`;
      }
      const badge = r.source === "genai"? "GenAI": (r.source === "refuse"? "Refuse": "Heuristic");
      const badgeColor = r.source === "genai"? "var(--spark)": (r.source === "refuse"? "var(--stop)": "var(--ink-mute)");
      return`<div style="align-self:flex-start;max-width:96%;background:rgba(0,0,0,0.18);border:1px solid var(--line);border-radius:8px;padding:8px 10px">
        <div style="display:flex;gap:8px;align-items:center;margin-bottom:4px;font-size:0.68rem;color:var(--ink-mute)">
          <span style="font-weight:800;color:${badgeColor}">${badge}</span>
          ${r.faq_id ? `<span>FAQ · ${_sessionQaEscape(r.faq_id)}</span>`: ""}
          ${r.model ? `<span>${_sessionQaEscape(r.model)}</span>`: ""}
          ${r.context_as_of ? `<span>as-of ${_sessionQaEscape(r.context_as_of)}</span>`: ""}
        </div>
        <div style="font-size:0.82rem;line-height:1.5;color:var(--ink);white-space:pre-wrap">${_sessionQaEscape(r.text)}</div>
      </div>`;
    }).join( "");
    thread.scrollTop = thread.scrollHeight;
    const last = [...rows].reverse().find((r) =>r.role === "assistant");
    if (meta && last) {
      meta.textContent =`${last.source || ""}${last.context_as_of ? " · "+ last.context_as_of : ""}`;
    }
  }

  async function ensureSessionQaFaqs(force) {
    const host = document.getElementById( "session-qa-faqs");
    if (!host) return;
    if (force) state.sessionQaFaqs = null;
    if (!state.sessionQaFaqs) {
      try {
        const res = await fetch( `/api/session-qa/faqs?_=${Date.now()}`);
        const data = await res.json().catch(() =>({}));
        state.sessionQaFaqs = Array.isArray(data.faqs) ? data.faqs : [];
      } catch (e) {
        console.warn( "session-qa faqs: ", e);
        state.sessionQaFaqs = [];
      }
    }
    host.innerHTML = (state.sessionQaFaqs || []).map((f) => {
      const genai = f.genai
        ? '<span class="session-qa-chip-genai"title="LLM rephrases this answer">GenAI</span>'
        : "";
      return`<button type="button"class="btn btn-secondary session-qa-chip"data-faq-id="${_sessionQaEscape(f.id)}"
        style="font-size:0.7rem;padding:4px 9px;display:inline-flex;align-items:center;gap:6px">${_sessionQaEscape(f.label)}${genai}</button>`;
    }).join( "");
    host.querySelectorAll( ".session-qa-chip").forEach((btn) => {
      btn.addEventListener( "click", () => {
        const id = btn.getAttribute( "data-faq-id");
        const faq = (state.sessionQaFaqs || []).find((x) =>x.id === id);
        askSessionQa({ faq_id: id, question: faq ? faq.question : ""});
      });
    });
  }

  async function askSessionQa({ question, faq_id } = {}) {
    if (state.sessionQaBusy) return;
    const input = document.getElementById( "session-qa-input");
    const q = (question != null ? String(question) : (input ? input.value : "")).trim();
    if (!q && !faq_id) return;
    state.sessionQaBusy = true;
    const askBtn = document.getElementById( "session-qa-ask-btn");
    if (askBtn) askBtn.disabled = true;
    const displayQ = q || (faq_id ? `FAQ: ${faq_id}`: "…");
    state.sessionQaThread.push({ role: "user", text: displayQ });
    openSessionQaMore();
    renderSessionQaThread();
    if (input && question == null) input.value ="";
    try {
      const history = (state.sessionQaThread || [])
        .filter((r) =>r.role === "user" || r.role === "assistant")
        .slice(-6)
        .map((r) =>({ role: r.role, content: r.text }));
      // Drop the just-pushed user turn from history echo (API gets current question).
      if (history.length && history[history.length - 1].role === "user") history.pop();
      const res = await fetch( "/api/session-qa", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({
          symbol: (state.symbol || "NIFTY").toUpperCase(),
          question: q || undefined,
          faq_id: faq_id || undefined,
          history,
        }),
      });
      const data = await res.json().catch(() =>({}));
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
      if (state.sessionQaThread.length >24) {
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

  function clearSessionQa() {
    state.sessionQaThread = [];
    const input = document.getElementById( "session-qa-input");
    if (input) input.value ="";
    renderSessionQaThread();
  }

  function openSessionQaMore() {
    const more = document.getElementById( "session-qa-more");
    if (more) more.open = true;
  }

  window.askSessionQa = askSessionQa;
  window.clearSessionQa = clearSessionQa;

  async function loadCommentary() {
    try {
      const ctx = requestContext();
      const res = await fetch( `/api/session-commentary?symbol=${encodeURIComponent(ctx.symbol)}&window=${encodeURIComponent(ctx.window)}`);
      const data = await res.json().catch(() =>({}));
      if (!(await noteFetchResult( "Commentary", res, data))) return;
      if (isStaleRequest(ctx, data)) return;
      rememberSpotSot(data);
      state.commentaryData = data;

      const titleEl = document.getElementById( "commentary-phase-title");
      if (titleEl) {
        const dateTag = plainChrome(data.date_badge_text || data.session_date) || "Current Session";
        titleEl.innerHTML =`${plainChrome(data.phase) || data.phase || "Session"} Session Narrative <span style="font-size:0.75rem;font-weight:700;color:var(--spark);background:var(--spark-bg);border:1px solid rgba(107,140,255,.3);padding:2px 8px;border-radius:4px;vertical-align:middle;margin-left:8px">${dateTag}</span>`;
      }

      // 1. Render Pre-Market Tactical Baseline Card (Morning Anchor - whole day on commentary)
      const pmCard = document.getElementById( "comm-pre-market-card");
      if (pmCard && data.pre_market) {
        const pm = data.pre_market;

        let shocksTableHtml ="";
        // Rows are one per side (CE|PE) with prev_ltp / projected_open_ltp / shock_pct.
        // The old renderer read flat ce_price / pe_price / straddle_price fields that the
        // engine never writes, so every cell showed 0 or"-". Prefer the sealed top-level
        // fields, fall back to pm.shocks.
        const shk = pm.shocks || {};
        const shkRows = (Array.isArray(pm.projected_strikes) && pm.projected_strikes.length
          ? pm.projected_strikes
          : (Array.isArray(shk.projected_strikes) ? shk.projected_strikes : []));
        const stPrev = Number(pm.atm_straddle_prev ?? shk.atm_straddle_prev);
        const stProj = Number(pm.atm_straddle_projected ?? shk.atm_straddle_projected);
        const stPct = Number(pm.straddle_shock_pct ?? shk.straddle_shock_pct);
        const shocksOk = Number.isFinite(stPrev) && stPrev >0 && shkRows.length >0;
        if (shocksOk) {
          const fx = (v) =>(Number.isFinite(Number(v)) && Number(v) >0 ? `₹${Number(v).toFixed(1)}`: "—");
          const pctTxt = (v) => {
            const n = Number(v);
            if (!Number.isFinite(n)) return"—";
            return`${n >= 0 ? "+": ""}${n.toFixed(1)}%`;
          };
          const pctClr = (v) =>(Number(v) >= 0 ? "var(--go)": "var(--stop)");
          const byStrike = {};
          shkRows.forEach((s) => {
            const k = String(s.strike);
            byStrike[k] = byStrike[k] || { strike: Number(s.strike), atm: false };
            const side = String(s.side || "").toUpperCase();
            if (side === "CE" || side === "PE") {
              byStrike[k][side] = s;
              if (s.is_atm) byStrike[k].atm = true;
            }
          });
          const shockRows = Object.values(byStrike)
            .sort((a, b) =>a.strike - b.strike)
            .map((r) => {
              const ce = r.CE || {};
              const pe = r.PE || {};
              const ceProj = Number(ce.projected_open_ltp);
              const peProj = Number(pe.projected_open_ltp);
              const cePrev = Number(ce.prev_ltp);
              const pePrev = Number(pe.prev_ltp);
              const bothProj = Number.isFinite(ceProj) && Number.isFinite(peProj) ? ceProj + peProj : NaN;
              const bothPrev = Number.isFinite(cePrev) && Number.isFinite(pePrev) ? cePrev + pePrev : NaN;
              const rowPct = Number.isFinite(bothProj) && Number.isFinite(bothPrev) && bothPrev >0
                ? ((bothProj - bothPrev) / bothPrev) * 100 : NaN;
              const atmTag = r.atm ? '<span class="atm-star">ATM</span>': "";
              return`
            <tr style="border-bottom:1px solid var(--line);font-family:var(--mono)${r.atm ? ";background:var(--spark-bg)": ""}">
              <td style="padding:4px 6px;font-weight:700">${Number(r.strike).toLocaleString( "en-IN")}${atmTag}</td>
              <td style="padding:4px 6px;color:var(--ink-mute)">${fx(ce.prev_ltp)} <span style="color:var(--go)">${fx(ce.projected_open_ltp)}</span></td>
              <td style="padding:4px 6px;color:${pctClr(ce.shock_pct)}">${pctTxt(ce.shock_pct)}</td>
              <td style="padding:4px 6px;color:var(--ink-mute)">${fx(pe.prev_ltp)} <span style="color:var(--stop)">${fx(pe.projected_open_ltp)}</span></td>
              <td style="padding:4px 6px;color:${pctClr(pe.shock_pct)}">${pctTxt(pe.shock_pct)}</td>
              <td style="padding:4px 6px;color:var(--spark)">${fx(bothPrev)} ${fx(bothProj)} <span style="color:${pctClr(rowPct)}">(${pctTxt(rowPct)})</span></td>
            </tr>
`;
            }).join( "");
          const sealedTag = (pm.shocks_sealed || shk.shocks_sealed)
            ? '<span style="color:var(--ink-faint);font-size:0.62rem">sealed</span>': "";

          const isShockOpen = (window._commShockMatrixOpen !== undefined) ? window._commShockMatrixOpen : false;
          shocksTableHtml =`
            <details class="collapsible-matrix"ontoggle="window._commShockMatrixOpen = this.open"style="margin-top:10px;background:rgba(0,0,0,0.25);border:1px solid var(--line);border-radius:6px;padding:8px 12px"${isShockOpen ? "open": ""}>
              <summary style="cursor:pointer;list-style:none;display:flex;justify-content:space-between;align-items:center;user-select:none;outline:none">
                <div style="display:flex;align-items:center;gap:8px">
                  <span class="matrix-chevron"style="color:var(--spark);font-size:0.72rem;display:inline-block;transition:transform 0.2s">▼</span>
                  <span style="font-size:0.74rem;font-weight:800;color:var(--spark)">ATM Straddle &amp; 5-Strike Pre-Market Shock Matrix</span>
                  <span style="font-size:0.65rem;color:var(--ink-faint);background:var(--surface-2);padding:1px 6px;border-radius:4px;border:1px solid var(--line)">Collapse / Expand</span>
                </div>
                <span style="font-size:0.7rem;color:var(--ink-mute);font-family:var(--mono)">ATM Straddle: ₹${stPrev.toFixed(1)} <b style="color:var(--ink)">₹${(Number.isFinite(stProj) ? stProj : 0).toFixed(1)}</b> (<span style="color:${(Number.isFinite(stPct) ? stPct : 0) >= 0 ? "var(--go)": "var(--stop)"}">${(Number.isFinite(stPct) ? stPct : 0) >= 0 ? "+": ""}${(Number.isFinite(stPct) ? stPct : 0).toFixed(1)}%</span>)${sealedTag}</span>
              </summary>
              <div style="margin-top:8px;overflow-x:auto">
                <table style="width:100%;font-size:0.70rem;border-collapse:collapse;text-align:left">
                  <thead>
                    <tr style="color:var(--ink-mute);border-bottom:1px solid var(--line)">
                      <th style="padding:4px 6px">Strike</th>
                      <th style="padding:4px 6px">CE Theo</th>
                      <th style="padding:4px 6px">CE Shock</th>
                      <th style="padding:4px 6px">PE Theo</th>
                      <th style="padding:4px 6px">PE Shock</th>
                      <th style="padding:4px 6px">Straddle</th>
                    </tr>
                  </thead>
                  <tbody>${shockRows}</tbody>
                </table>
              </div>
            </details>
`;
        }

        const morning = Boolean(pm.is_morning_briefing) && !pm.is_discovered;
        const openLabel = morning
          ? (pm.snapshot_stale ? "Close withheld": (pm.snapshot_session_label ? `${pm.snapshot_session_label} close`: "Previous NSE close"))
          : "Discovered Open";
        // Premarket open: sealed discovery / prior close only — never header WS spot.
        const openPx = morning ? Number(pm.prev_close || 0) : Number(pm.discovered_spot || 0);
        const openTxt = openPx >0 ? `₹${openPx.toLocaleString( "en-IN", { minimumFractionDigits: 1 })}`: "—";
        const gapTxt = morning
          ? "No auction print yet"
          : `${(pm.gap_pts || 0) >= 0 ? "+": ""}${Number(pm.gap_pts || 0).toFixed(1)} pts (${(pm.gap_pct || 0) >= 0 ? "+": ""}${Number(pm.gap_pct || 0).toFixed(2)}%)`;
        const gapClr = morning ? "var(--ink-mute)": ((pm.gap_pts || 0) >= 0 ? "var(--go)": "var(--stop)");
        const oiShown = pm.oi_as_of_display || formatValidStamp(pm.oi_as_of);
        const stamp = morning
          ? (oiShown ? `OI ${oiShown}`: "OI time unavailable")
          : `${datedClock(pm.discovered_at || "09:07:30", pm.date)} Discovery`;
        const cardTitle = morning ? "Morning briefing · prior-session book": "Pre-Bell Tactical Baseline &amp; Opening Discovery";
        pmCard.innerHTML =`
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <div style="display:flex;align-items:center;gap:8px">
              <span style="font-size:1.15rem"></span>
              <b style="font-size:0.95rem;color:var(--warn)">${cardTitle}</b>
              <span style="font-size:0.7rem;color:var(--ink-mute);font-family:var(--mono)">${stamp}</span>
            </div>
            <span class="badge-active"style="background:var(--surface-2);color:var(--warn);border:1px solid var(--warn);font-size:0.72rem">${plainChrome(pm.regime_badge) || "PRE-BELL BASELINE"}</span>
          </div>
          <div class="pre-bell-grid">
            <div class="pre-bell-item">
              <small style="font-size:0.64rem;color:var(--ink-mute);text-transform:uppercase;font-weight:700;display:block">${openLabel}</small>
              <b style="font-size:1.05rem;font-family:var(--mono);color:var(--ink)">${openTxt}</b>
            </div>
            <div class="pre-bell-item">
              <small style="font-size:0.64rem;color:var(--ink-mute);text-transform:uppercase;font-weight:700;display:block">Opening Gap</small>
              <b style="font-size:1.05rem;font-family:var(--mono);color:${gapClr}">${gapTxt}</b>
            </div>
            <div class="pre-bell-item">
              <small style="font-size:0.64rem;color:var(--ink-mute);text-transform:uppercase;font-weight:700;display:block">Gamma strikes</small>
              <b style="font-size:1.0rem;font-family:var(--mono);color:var(--spark)">${pm.walls || "unavailable"}</b>
            </div>
            <div class="pre-bell-item">
              <small style="font-size:0.64rem;color:var(--ink-mute);text-transform:uppercase;font-weight:700;display:block">Favored Opening Play</small>
              <b style="font-size:0.92rem;color:var(--spark)">${pm.favored_play || "Map only"}</b>
            </div>
          </div>
          <div style="font-size:0.8rem;line-height:1.5;color:var(--ink);background:var(--surface-2);padding:8px 12px;border-radius:6px;border:1px solid var(--line);margin-top:8px">
            ${pm.regime_briefing || pm.briefing || "Prior-session gamma strikes. The open is a print on the book, not a fade."}
          </div>
          ${renderPreMarketPlaybookHtml(pm, !morning && Boolean(pm.is_discovered), {
          openAttr: window._pmPlaybookOpen ? "open": "",
          marginTop: "10px",
        })}
          ${renderOpeningWatchHtml(pm.opening_watch, { marginTop: "10px"})}
          ${shocksTableHtml}
`;
      }

      // 2. Render Chronological Story Cards
      renderCommentaryCards();

      // 3. Render Post-Market Settlement & Daily Close Scorecard
      const postCard = document.getElementById( "comm-post-market-card");
      if (postCard) {
        const post = data.post_market;
        const isSettled = post && (post.is_post_market || post.post_market_settled);
        if (isSettled) {
          postCard.style.display ="block";
          // Settlement print from the post-market seal only — never invent from tab/WS spot.
          const settleRaw = Number(post.settlement_spot);
          const hasSettle = Number.isFinite(settleRaw) && settleRaw >0;
          const settleTxt = hasSettle
            ? `₹${settleRaw.toLocaleString( "en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 2 })}`
            : "—";
          const dateTag = post.date ? ` · ${post.date}`: "";
          postCard.innerHTML =`
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
              <div style="display:flex;align-items:center;gap:8px">
                <span style="font-size:1.15rem"></span>
                <h3 style="font-size:1.05rem;font-weight:800;color:var(--purple)">Post-Market Settlement &amp; Daily Close Scorecard${dateTag}</h3>
              </div>
              <span class="badge-active"style="background:rgba(168,85,247,0.15);color:var(--purple);font-size:0.72rem">OFFICIAL CLOSE</span>
            </div>
            <div class="pre-bell-grid"style="margin-bottom:12px">
              <div class="pre-bell-item">
                <small style="font-size:0.64rem;color:var(--ink-mute);text-transform:uppercase;font-weight:700;display:block">Settlement Spot</small>
                <b style="font-size:1.1rem;font-family:var(--mono);color:var(--ink)">${settleTxt}</b>
              </div>
              <div class="pre-bell-item">
                <small style="font-size:0.64rem;color:var(--ink-mute);text-transform:uppercase;font-weight:700;display:block">Session Range (H / L)</small>
                <b style="font-size:1.0rem;font-family:var(--mono);color:var(--spark)">${post.day_range || "N/A"}</b>
              </div>
              <div class="pre-bell-item">
                <small style="font-size:0.64rem;color:var(--ink-mute);text-transform:uppercase;font-weight:700;display:block">Net Day Change</small>
                <b style="font-size:1.05rem;font-family:var(--mono);color:${(post.net_change_pts || 0) >= 0 ? "var(--go)": "var(--stop)"}">${(post.net_change_pts || 0) >= 0 ? "+": ""}${Number(post.net_change_pts || 0).toFixed(1)} pts (${(post.net_change_pct || 0) >= 0 ? "+": ""}${Number(post.net_change_pct || 0).toFixed(2)}%)</b>
              </div>
              <div class="pre-bell-item">
                <small style="font-size:0.64rem;color:var(--ink-mute);text-transform:uppercase;font-weight:700;display:block">Next Session Key Levels</small>
                <b style="font-size:0.88rem;color:var(--spark)">${post.next_key_levels || "Gamma strikes unavailable"}</b>
              </div>
            </div>
            <div style="font-size:0.82rem;line-height:1.6;color:var(--ink);background:var(--surface-2);padding:10px 14px;border-radius:6px;border:1px solid var(--line)">
              ${post.institutional_wrap || post.settle_note || post.status_text || "Session concluded. The official close is a settlement print."}
            </div>
`;
        } else {
          postCard.style.display ="none";
        }
      }
    } catch (e) {
      setFetchDegraded( "Commentary", e.message || "network error");
      console.error( "Error loading commentary: ", e);
    }
  }

  function renderCommentaryCards() {
    const container = document.getElementById( "commentary-stream-container");
    if (!container || !state.commentaryData) return;

    const allCards = state.commentaryData.cards || state.commentaryData.entries || [];
    let filtered = allCards;
    if (state.commentaryFilter === "BITES") {
      filtered = allCards.filter((c) =>(c.bites && c.bites.length >0) || c.bite != null);
    } else if (state.commentaryFilter === "PINNED") {
      filtered = allCards.filter((c) =>c.is_pinned || c.pinned_strike);
    }

    container.innerHTML ="";
    if (filtered.length === 0) {
      container.innerHTML ='<div style="color:var(--ink-mute);font-size:0.85rem;padding:16px;text-align:center">No commentary entries match filter.</div>';
      return;
    }

    filtered.forEach((c) => {
      const card = document.createElement( "div");
      const cardCls = c.card_class || (c.theme ? `comm-card-${c.theme}`: "comm-card-bullish");
      card.className =`comm-card ${cardCls}`;

      // Suggestion Bite HTML (supports both array'bites'and single'bite')
      const bites = c.bites && c.bites.length >0 ? c.bites : c.bite ? [c.bite] : [];
      let bitesHtml ="";
      if (bites.length >0) {
        bitesHtml = bites
          .map((b) => {
            const actionType = b.type || b.action || "WATCH";
            const pillCls = b.pill_class || `bite-${actionType.toLowerCase()}`;
            const biteText = b.text || "";
            const refLevel = b.ref_level ? `<span style="font-size:0.68rem;font-family:var(--mono);color:var(--spark)">Ref: ${b.ref_level}</span>`: "";
            const rationale = b.rationale ? `<div style="font-size:0.72rem;color:var(--ink-mute);margin-top:2px">${plainChrome(b.rationale) || b.rationale}</div>`: "";
            return`
              <div class="comm-bite-box">
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px">
                  <div style="display:flex;align-items:center;gap:6px">
                    <span class="comm-bite-pill ${pillCls}">${actionType}</span>
                    <b style="font-size:0.78rem;color:var(--ink)">${plainChrome(biteText) || biteText}</b>
                  </div>
                  ${refLevel}
                </div>
                ${rationale}
              </div>
`;
          })
          .join( "");
      }

      // Pinned Strike Tag
      let pinnedHtml ="";
      if (c.pinned_strike) {
        pinnedHtml =`<span style="font-size:0.68rem;background:var(--surface-2);color:var(--spark);padding:2px 8px;border-radius:4px;font-weight:750">PINNED: ${c.pinned_strike}</span>`;
      }

      const topicCls = c.topic_class || (c.topic_theme ? `topic-${c.topic_theme}`: "topic-vwap");
      const timeStr = c.time_str || c.time || "";
      const headline = plainChrome(c.headline || c.topic || "");
      const icon = "";
      const src = String(c.text_source || "heuristic").toLowerCase();
      const isGenai = src === "genai" || c.template_fallback === false;
      const model = c.llm_model ? ` · ${c.llm_model}`: "";
      const llmBadge =`<span class="session-read-llm-source${isGenai ? "is-genai": ""}"title="Story prose source">${isGenai ? `GenAI${model}`: "Heuristic"}</span>`;

      card.innerHTML =`
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <span class="comm-time-badge">${timeStr}</span>
            <span class="comm-topic-badge ${topicCls}">${icon}${plainChrome(c.topic || c.phase || "Structure")}</span>
            ${llmBadge}
          </div>
          <div>${pinnedHtml}</div>
        </div>
        <div style="font-size:0.95rem;font-weight:800;color:var(--ink);margin-bottom:4px">${headline}</div>
        <div style="font-size:0.82rem;color:var(--ink-mute);line-height:1.5">${plainChrome(c.body) || c.body || ""}</div>
        ${bitesHtml}
`;
      container.appendChild(card);
    });
  }

  window.filterCommentary = function (flt) {
    state.commentaryFilter = flt;
    const btns = [ "all", "bites", "pinned"];
    btns.forEach((b) => {
      const btn = document.getElementById( `comm-flt-${b}`);
      if (btn) {
        if (b.toUpperCase() === flt.toUpperCase()) btn.className ="btn btn-primary";
        else btn.className ="btn btn-secondary";
      }
    });
    renderCommentaryCards();
  };

  // -------------------------------------------------------------------------
  // User Actions (Execution, Bookmarking, Sliders)
  // -------------------------------------------------------------------------
  window.toggleBookmark = async function (recId) {
    try {
      const res = await fetch( "/api/recommendations/bookmark", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ rec_id: recId }),
      });
      const data = await res.json();
      playAudioTone(600, "sine", 0.15);
      showToast(data.is_bookmarked ? "Setup pinned to Cockpit tab": "Setup unpinned");
      loadRecommendations();
      loadCockpit();
    } catch (e) {
      console.error( "Error toggling bookmark: ", e);
    }
  };

  window.unpinCard = async function (recId) {
    await window.toggleBookmark(recId);
  };

  window.bookmarkCard = window.toggleBookmark;

  window.toggleCockpitCardDetails = function (recId) {
    if (!window._expandedCockpitCards) window._expandedCockpitCards = new Set();
    const fullEl = document.getElementById( `cockpit-card-full-${recId}`);
    const toggleTxt = document.getElementById( `cockpit-card-toggle-text-${recId}`);
    const cardEl = document.getElementById( `cockpit-card-${recId}`);
    const chevron = document.getElementById( `cockpit-card-chevron-${recId}`);

    if (window._expandedCockpitCards.has(recId)) {
      window._expandedCockpitCards.delete(recId);
      if (fullEl) fullEl.style.display ="none";
      if (toggleTxt) toggleTxt.innerHTML ="▼ View Full Card Details";
      if (chevron) chevron.textContent ="▼";
      if (cardEl) cardEl.classList.remove( "is-expanded");
    } else {
      window._expandedCockpitCards.add(recId);
      if (fullEl) fullEl.style.display ="block";
      if (toggleTxt) toggleTxt.innerHTML ="▲ Collapse Details";
      if (chevron) chevron.textContent ="▲";
      if (cardEl) cardEl.classList.add( "is-expanded");
    }
  };

  window.toggleRecCardDetails = function (recId) {
    if (!window._expandedRecCards) window._expandedRecCards = new Set();
    const fullEl = document.getElementById( `rec-card-full-${recId}`);
    const toggleTxt = document.getElementById( `rec-card-toggle-text-${recId}`);
    const cardEl = document.getElementById( `rec-card-${recId}`);
    const chevron = document.getElementById( `rec-card-chevron-${recId}`);

    if (window._expandedRecCards.has(recId)) {
      window._expandedRecCards.delete(recId);
      if (fullEl) fullEl.style.display ="none";
      if (toggleTxt) toggleTxt.innerHTML ="▼ View Full Card Details";
      if (chevron) chevron.textContent ="▼";
      if (cardEl) cardEl.classList.remove( "is-expanded");
    } else {
      window._expandedRecCards.add(recId);
      if (fullEl) fullEl.style.display ="block";
      if (toggleTxt) toggleTxt.innerHTML ="▲ Hide Full Details";
      if (chevron) chevron.textContent ="▲";
      if (cardEl) cardEl.classList.add( "is-expanded");
    }
  };

  window.executePaperTrade = async function (recId, optSymbol, strike, side, ltp, lots) {
    try {
      if (ltp == null || !(Number(ltp) >0) || strike == null || !(Number(strike) >0)) {
        showToast( "Live LTP and strike required — paper trade not staged.", "");
        return;
      }
      const res = await fetch( "/api/recommendations/execute", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({
          rec_id: recId,
          symbol: state.symbol,
          lots: lots,
          ltp: ltp,
          strike: strike,
          side: side,
          strategy_name: `${optSymbol}`,
          spot: state.spot,
        }),
      });
      const data = await res.json();
      if (!res.ok || data.status === "error") {
        showToast(data.message || data.detail || "Paper trade refused", "");
        return;
      }
      playSuccessChime();
      showToast(data.message || "Paper trade staged", "");

      // Switch to Journal tab automatically
      const journalTabBtn = document.querySelector( '[data-tab="tab-journal"]');
      if (journalTabBtn) journalTabBtn.click();
    } catch (e) {
      console.error( "Error executing trade: ", e);
      showToast( "Paper trade failed — see console", "");
    }
  };

  window.beginClosePosition = function (tradeId, currentPrem) {
    state.closingTradeId = tradeId;
    const panel = document.getElementById( "journal-close-panel");
    if (panel) panel.style.display ="block";
    const idEl = document.getElementById( "journal-close-id");
    if (idEl) idEl.textContent = tradeId.slice(-8);
    const prem = document.getElementById( "journal-close-prem");
    if (prem) prem.value = currentPrem;
  };

  window.closePosition = async function (tradeId, currentPrem, reason) {
    try {
      await fetch( "/api/journal/close-position", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({
          trade_id: tradeId,
          exit_premium: currentPrem,
          reason: reason || "MANUAL",
        }),
      });
      const panel = document.getElementById( "journal-close-panel");
      if (panel) panel.style.display ="none";
      playCautionChime();
      showToast( `Position ${tradeId.slice(-6)} closed`);
      loadJournal();
      loadScorecard();
    } catch (e) {
      console.error( "Error closing position: ", e);
    }
  };

  // -------------------------------------------------------------------------
  // Event Listeners & UI Binding
  // -------------------------------------------------------------------------
  function syncStickyHeaderPad() {
    const header = document.getElementById( "top-header");
    const viewport = document.getElementById( "main-viewport");
    if (!header || !viewport) return;
    viewport.style.setProperty(
      "--sticky-header-h",
      Math.ceil(header.getBoundingClientRect().height) + "px",
    );
  }

  function setupUIEventListeners() {
    // Tab switching
    window.switchTab = function (targetId) {
      const expiryJump = targetId === "tab-expiry";
      if (expiryJump) {
        targetId ="tab-cockpit";
        state.pendingExpiryScroll = true;
      }
      const parentFor = {
"tab-scorecard": "tab-journal",
"tab-reports": "tab-efficiency",
"tab-admin": "tab-ops",
      };
      const parentTab = parentFor[targetId] || targetId;
      const tabBtns = document.querySelectorAll( ".tab-btn");
      tabBtns.forEach((b) => {
        const id = b.getAttribute( "data-tab");
        if (id === targetId || id === parentTab) b.classList.add( "active");
        else b.classList.remove( "active");
      });
      document.querySelectorAll( ".tab-pane").forEach((p) =>p.classList.remove( "active"));
      const targetPane = document.getElementById(targetId);
      if (targetPane) targetPane.classList.add( "active");
      document.querySelectorAll( ".inner-switch [data-inner-tab]").forEach((btn) => {
        btn.classList.toggle( "active", btn.getAttribute( "data-inner-tab") === targetId);
      });

      state.activeTab = targetId;
      refreshActiveTab();
      const viewport = document.getElementById( "main-viewport");
      if (viewport && !expiryJump) viewport.scrollTop = 0;
      syncStickyHeaderPad();

      const hashName = expiryJump ? "expiry": targetId.replace( "tab-", "");
      if (window.history && window.history.replaceState) {
        window.history.replaceState(null, null, `#${hashName}`);
      }

      const sidebar = document.getElementById( "sidebar");
      if (sidebar) sidebar.classList.remove( "open");
      const menuBtn = document.getElementById( "btn-sidebar-menu");
      if (menuBtn) menuBtn.setAttribute( "aria-expanded", "false");

      if (targetId === "tab-cockpit") {
        setTimeout(() => {
          const mount = document.getElementById( "cockpit-gex-canvas-container");
          if (cockpitGexChart && mount) {
            cockpitGexChart.applyOptions({ width: mount.clientWidth || 850 });
          }
          if (expiryJump && _lastCockpitData) scrollExpiryModuleIfPending();
        }, 80);
      }

      if (targetId === "tab-analytics") {
        setTimeout(() => {
          if (state.lastLiquidation) paintLiquidationMap(state.lastLiquidation);
          else refreshLiquidationMap(state.symbol);
          if (state.lastStrikeLeaders) paintStrikeLeaders(state.lastStrikeLeaders);
        }, 80);
      }

      if (targetId === "tab-sentinel") {
        setTimeout(() => {
          const mount = document.getElementById( "sentinel-chart-mount");
          if (state.sentinelChart && mount) {
            state.sentinelChart.applyOptions({ width: mount.clientWidth || 850 });
          }
          try { if (state.obPayload) drawOrderbookHeatmap(); } catch (e) { }
          try { if (state.fpPayload) drawFootprint5m(); } catch (e) { }
          try { if (state.shmPayload) drawStrikeHeatmap(); } catch (e) { }
        }, 80);
      }

      if (window.WorkflowTab) {
        if (targetId === "tab-workflow") window.WorkflowTab.activate();
        else window.WorkflowTab.deactivate();
      }
    };

    const tvCard = document.getElementById( "cockpit-tv-card");
    if (tvCard && !tvCard.dataset.collapseWired) {
      tvCard.dataset.collapseWired ="1";
      tvCard.addEventListener( "toggle", () => {
        if (!tvCard.open) return;
        setTimeout(() => {
          const mount = document.getElementById( "cockpit-gex-canvas-container");
          if (cockpitGexChart && mount) {
            cockpitGexChart.applyOptions({
              width: mount.clientWidth || 850,
              height: mount.clientHeight || 520,
            });
          }
        }, 60);
      });
    }

    const tabBtns = document.querySelectorAll( ".tab-btn");
    tabBtns.forEach((btn) => {
      btn.addEventListener( "click", () => {
        const targetId = btn.getAttribute( "data-tab");
        window.switchTab(targetId);
      });
    });

    // Check URL hash on startup
    if (window.location.hash) {
      const hash = window.location.hash.replace( "#", "").trim();
      const tabMap = {
"cockpit": "tab-cockpit",
"expiry": "tab-expiry",
"target-engine": "tab-target-engine",
"target": "tab-target-engine",
"recommendations": "tab-recommendations",
"recom": "tab-recommendations",
"sentinel": "tab-sentinel",
"sentinel-tape": "tab-sentinel",
"signal-efficiency": "tab-efficiency",
"signal": "tab-efficiency",
"efficiency": "tab-efficiency",
"market-intelligence": "tab-market-intel",
"market-intel": "tab-market-intel",
"intel": "tab-market-intel",
"options-analytics": "tab-analytics",
"analytics": "tab-analytics",
"options": "tab-analytics",
"journal": "tab-journal",
"scorecard": "tab-scorecard",
"reports": "tab-reports",
"ops-calendar": "tab-ops",
"ops": "tab-ops",
"session-commentary": "tab-commentary",
"commentary": "tab-commentary",
"admin": "tab-admin",
"admin-data": "tab-admin",
"workflow": "tab-workflow",
"workflow-engine": "tab-workflow",
      };
      const initialTab = tabMap[hash] || (document.getElementById( `tab-${hash}`) ? `tab-${hash}`: null);
      if (initialTab) {
        window.switchTab(initialTab);
      }
    }

    // Symbol select
    const symSelect = document.getElementById( "index-select");
    if (symSelect) {
      symSelect.addEventListener( "change", async (e) => {
        state.symbol = (e.target.value || "NIFTY").toUpperCase();
        if (window.WorkflowTab && typeof window.WorkflowTab.setSymbol === "function") {
          window.WorkflowTab.setSymbol(state.symbol);
        }
        cockpitChartState.symbol = state.symbol;
        cockpitChartState.currentBar = null;
        state.lastCockpitDash = null;
        state.headerExecRich = false;
        state.tapeLatch = null;
        state.lastTapePaintSig = null;
        // Don't carry coil/rev audio or spot-spike EMA across indices
        if (!state.blastPreviewActive) stopGammaBlastAudio();
        state.blastLastSpot = null;
        state.blastSpotSpikeEma = 0;

        // Clear forming bar HUD immediately so previous index values don't linger
        const chlOhlc = document.getElementById( "chl-ohlc");
        if (chlOhlc) chlOhlc.textContent ="O: -- H: -- L: -- C: --";
        const chlSym = document.getElementById( "chl-sym");
        if (chlSym) chlSym.textContent = state.symbol;

        invalidateGoOpenCache();
        if (state.ws && state.ws.readyState === WebSocket.OPEN) {
          try {
            state.ws.send(JSON.stringify({
              action: "subscribe",
              symbol: state.symbol,
              window: state.window || "current_week",
              ob_instrument: state.obInstrument || "FUT",
              fp_instrument: state.fpInstrument || "FUT",
              fp_bin_pts: _fpActiveBinPts(),
            }));
          } catch (err) { }
        }
        if (typeof renderCockpitChart === "function") {
          renderCockpitChart(state.symbol, cockpitChartState.timeframe, cockpitChartState.engine);
        }
        await fetch( "/api/select-index", {
          method: "POST",
          headers: { "Content-Type": "application/json"},
          body: JSON.stringify({ symbol: state.symbol, window: state.window }),
        });
        clearPendingSentinelSounds();
        clearGoDeskRefreshSchedule();
        if (state.goRefresh) state.goRefresh.lastSignalEventId = null;
        // Force a silent reseed for the newly selected index so history never floods.
        if (state.sentinelInitialized) delete state.sentinelInitialized[state.symbol];
        if (state.seenSentinelSignals) delete state.seenSentinelSignals[state.symbol];
        showToast( `Index switched to ${state.symbol}`);
        refreshAll();
        pollSentinelSignals();
      });
    }

    // Window select
    const winSelect = document.getElementById( "window-select");
    if (winSelect) {
      winSelect.addEventListener( "change", async (e) => {
        state.window = e.target.value;
        invalidateGoOpenCache();
        if (state.ws && state.ws.readyState === WebSocket.OPEN) {
          try {
            state.ws.send(JSON.stringify({
              action: "subscribe",
              symbol: state.symbol,
              window: state.window || "current_week",
              ob_instrument: state.obInstrument || "FUT",
              fp_instrument: state.fpInstrument || "FUT",
              fp_bin_pts: _fpActiveBinPts(),
            }));
          } catch (err) { }
        }
        await fetch( "/api/select-index", {
          method: "POST",
          headers: { "Content-Type": "application/json"},
          body: JSON.stringify({ symbol: state.symbol, window: state.window }),
        });
        showToast( `Calculation window updated`);
        refreshAll();
      });
    }

    // Sizing HUD sliders
    const capSlider = document.getElementById( "sizer-cap-slider");
    const capVal = document.getElementById( "sizer-cap-val");
    if (capSlider && capVal) {
      capSlider.addEventListener( "input", (e) => {
        state.capital = parseFloat(e.target.value);
        capVal.textContent =`₹${state.capital.toLocaleString( "en-IN")}`;
        updateBudgetDisplay();
        loadRecommendations();
      });
    }

    const riskSlider = document.getElementById( "sizer-risk-slider");
    const riskVal = document.getElementById( "sizer-risk-val");
    if (riskSlider && riskVal) {
      riskSlider.addEventListener( "input", (e) => {
        state.riskPct = parseFloat(e.target.value);
        riskVal.textContent =`${state.riskPct.toFixed(2)}%`;
        updateBudgetDisplay();
        loadRecommendations();
      });
    }

    function updateBudgetDisplay() {
      const budgetEl = document.getElementById( "sizer-budget-val");
      if (budgetEl) {
        const budget = (state.capital * (state.riskPct / 100.0)).toFixed(0);
        budgetEl.textContent =`₹${parseInt(budget).toLocaleString( "en-IN")} / trade`;
      }
    }

    // What-If Repricer sliders
    const spotShift = document.getElementById( "slider-spot-shift");
    const ivShock = document.getElementById( "slider-iv-shock");
    const decayMins = document.getElementById( "slider-decay-mins");
    if (spotShift && ivShock && decayMins) {
      const updateRepricer = () => {
        const sShift = parseFloat(spotShift.value);
        const ivS = parseFloat(ivShock.value);
        const dM = parseFloat(decayMins.value);

        document.getElementById( "val-spot-shift").textContent =`${sShift >= 0 ? "+": ""}${sShift} pts`;
        document.getElementById( "val-iv-shock").textContent =`${ivS >= 0 ? "+": ""}${ivS.toFixed(1)}%`;
        document.getElementById( "val-decay-mins").textContent =`${dM} mins`;

        // Black-76 Greek repricing — refuse invented LTP/greeks when telemetry missing
        const baseLtp = (state.teRepriceEntry && state.teRepriceEntry >0) ? state.teRepriceEntry : null;
        const delta = (state.teRepriceDelta != null) ? state.teRepriceDelta : null;
        const gamma = (state.teRepriceGamma != null) ? state.teRepriceGamma : null;
        const vega = (state.teRepriceVega != null) ? state.teRepriceVega : null;
        const theta = (state.teRepriceTheta != null) ? state.teRepriceTheta : null;
        const ltpEl = document.getElementById( "repriced-sample-ltp");
        const pnlEl = document.getElementById( "repriced-sample-pnl");
        if (!(baseLtp >0) || delta == null || gamma == null || vega == null || theta == null) {
          if (ltpEl) ltpEl.textContent ="—";
          if (pnlEl) {
            pnlEl.textContent ="—";
            pnlEl.style.color ="var(--ink-mute)";
          }
          return;
        }

        const deltaPnL = sShift * delta + 0.5 * gamma * sShift * sShift;
        const vegaPnL = ivS * vega;
        const thetaPnL = (theta / 375.0) * dM;
        const repriced = Math.max(0.5, baseLtp + deltaPnL + vegaPnL + thetaPnL);
        const diff = repriced - baseLtp;
        const pct = baseLtp >0 ? (diff / baseLtp) * 100.0 : 0.0;

        if (ltpEl) ltpEl.textContent =`₹${repriced.toFixed(2)}`;
        if (pnlEl) {
          pnlEl.textContent =`${diff >= 0 ? "+": ""}₹${diff.toFixed(2)} · ${diff >= 0 ? "+": ""}${pct.toFixed(1)}%`;
          pnlEl.style.color = diff >= 0 ? "var(--go)": "var(--stop)";
        }
      };

      window.updateWhatIfRepricer = updateRepricer;
      spotShift.addEventListener( "input", updateRepricer);
      ivShock.addEventListener( "input", updateRepricer);
      decayMins.addEventListener( "input", updateRepricer);
    }

    async function waitForDhanSync() {
      const deadline = Date.now() + 180000;
      let last = {};
      while (Date.now() < deadline) {
        const res = await fetch( "/api/ops/sync-status");
        last = await res.json();
        if (!last.running) return last;
        await new Promise((resolve) =>setTimeout(resolve, 1500));
      }
      return Object.assign({}, last, { last_error: last.last_error || "Sync is still running"});
    }

    function finishDhanSync(done) {
      refreshAll();
      if (state.activeTab !== "tab-cockpit") loadCockpit();
      if (done && done.last_error) {
        showToast(done.last_error, "");
        return;
      }
      const stamp = done && done.refreshed_at_display;
      showToast(stamp ? `Data refreshed ${stamp}`: "Dhan sync finished", "");
    }

    async function runDhanSync() {
      const res = await fetch( "/api/ops/resync-snapshot", {
        method: "POST",
        headers: { "Content-Type": "application/json"},
        body: JSON.stringify({ symbol: state.symbol, window: state.window }),
      });
      const started = await res.json();
      if (started.status === "skipped") {
        showToast(started.reason === "no_token"? "No valid Dhan token": "Sync skipped", "");
        return;
      }
      const done = await waitForDhanSync();
      finishDhanSync(done);
    }

    // Manual Dhan sync. The server pulls the chain, then the app recomputes the book.
    const btnSync = document.getElementById( "btn-force-refresh");
    if (btnSync) {
      btnSync.addEventListener( "click", async () => {
        if (btnSync.disabled) return;
        btnSync.disabled = true;
        showToast( "Syncing from Dhan…");
        try {
          await runDhanSync();
        } catch (e) {
          showToast( "Dhan sync failed", "");
        } finally {
          btnSync.disabled = false;
        }
      });
    }

    // Save Dhan Token. A new token starts the same sync.
    const btnSaveToken = document.getElementById( "btn-save-token");
    if (btnSaveToken) {
      btnSaveToken.addEventListener( "click", async () => {
        const tokenInput = document.getElementById( "dhan-token-input");
        const tok = tokenInput ? tokenInput.value.trim() : "";
        if (!tok) {
          showToast( "Please enter a valid Dhan Access Token", "");
          return;
        }
        if (btnSaveToken.disabled) return;
        btnSaveToken.disabled = true;
        try {
          const res = await fetch( "/api/save-dhan-token", {
            method: "POST",
            headers: { "Content-Type": "application/json"},
            body: JSON.stringify({ token: tok }),
          });
          const data = await res.json();
          if (!res.ok) {
            showToast(data.detail || "Failed to save token", "");
            return;
          }
          showToast(data.message, "");
          if (tokenInput) tokenInput.value ="";
          const sync = data.sync || {};
          if (sync.status === "started" || sync.status === "already_running") {
            finishDhanSync(await waitForDhanSync());
          } else {
            loadStatus();
          }
        } catch (e) {
          showToast( "Failed to save token", "");
        } finally {
          btnSaveToken.disabled = false;
        }
      });
    }

    const autoRenewToggle = document.getElementById( "dhan-auto-renew-toggle");
    if (autoRenewToggle) {
      autoRenewToggle.addEventListener( "change", async () => {
        const want = autoRenewToggle.checked;
        autoRenewToggle.disabled = true;
        try {
          const res = await fetch( "/api/dhan-token/auto-renew", {
            method: "POST",
            headers: { "Content-Type": "application/json"},
            body: JSON.stringify({ enabled: want }),
          });
          const data = await res.json();
          if (!res.ok) throw new Error(data.detail || "Failed to update auto-renew");
          autoRenewToggle.checked = !!data.enabled;
          paintAutoRenew(data);
          showToast(data.message, "");
        } catch (e) {
          autoRenewToggle.checked = !want;
          showToast(e.message || "Failed to update auto-renew", "");
        } finally {
          autoRenewToggle.disabled = false;
        }
      });
    }

    const btnSidebarAudio = document.getElementById( "sidebar-audio-toggle");
    if (btnSidebarAudio) {
      btnSidebarAudio.addEventListener( "click", () =>window.toggleAudio());
    }

    // Theme Mode Toggle (Header & Sidebar buttons, plus Ctrl+Shift+D shortcut)
    const btnTheme = document.getElementById( "btn-theme-toggle");
    if (btnTheme) {
      btnTheme.addEventListener( "click", () => {
        toggleTheme();
      });
    }

    const btnSidebarTheme = document.getElementById( "btn-sidebar-theme-toggle");
    if (btnSidebarTheme) {
      btnSidebarTheme.addEventListener( "click", () => {
        toggleTheme();
      });
    }

    // Global keyboard shortcut: Ctrl+Shift+D or Cmd+Shift+D to toggle theme
    document.addEventListener( "keydown", (e) => {
      if ((e.ctrlKey || e.metaKey) && e.shiftKey && (e.key === "D" || e.key === "d")) {
        e.preventDefault();
        toggleTheme();
      }
    });

    // Voice broadcast
    const btnVoice = document.getElementById( "btn-play-voice");
    if (btnVoice) {
      btnVoice.addEventListener( "click", () => {
        if (!state.speechSynth) {
          showToast( "Speech synthesis is not supported on this browser.", "");
          return;
        }
        const headline = document.querySelector( "#commentary-stream-container div:first-child div:nth-child(2)");
        const textToSpeak = headline ? headline.textContent : "Call-gamma concentration at 24,500";
        const utterance = new SpeechSynthesisUtterance(textToSpeak);
        const speedSel = document.getElementById( "voice-speed-select");
        if (speedSel) utterance.rate = parseFloat(speedSel.value);
        state.speechSynth.speak(utterance);
        showToast( "Broadcasting commentary audio...", "");
      });
    }

    // Session Desk Ask (lives on cockpit, under KPI cards)
    const btnSessionQa = document.getElementById( "session-qa-ask-btn");
    if (btnSessionQa) {
      btnSessionQa.addEventListener( "click", () =>askSessionQa());
    }
    const sessionQaInput = document.getElementById( "session-qa-input");
    if (sessionQaInput) {
      sessionQaInput.addEventListener( "keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          askSessionQa();
        }
      });
    }
    const btnSessionQaClear = document.getElementById( "session-qa-clear-btn");
    if (btnSessionQaClear) {
      btnSessionQaClear.addEventListener( "click", () =>clearSessionQa());
    }
    ensureSessionQaFaqs(true);
    renderSessionQaThread();

    // Manual Trade Logging
    const btnManual = document.getElementById( "btn-manual-submit");
    if (btnManual) {
      btnManual.addEventListener( "click", async () => {
        const sym = document.getElementById( "manual-sym").value;
        const strat = document.getElementById( "manual-strat").value;
        const lots = parseInt(document.getElementById( "manual-lots").value);
        const prem = parseFloat(document.getElementById( "manual-prem").value);

        const idxLots = sym === "SENSEX"? 20 : (sym === "BANKNIFTY"? 30 : 65);
        await fetch( "/api/journal/manual-trade", {
          method: "POST",
          headers: { "Content-Type": "application/json"},
          body: JSON.stringify({
            symbol: sym,
            strategy_name: strat,
            lot_size: lots * idxLots,
            entry_net_premium: prem,
            entry_spot: state.spot,
          }),
        });
        playSuccessChime();
        showToast( `Manual paper trade logged: ${strat}`, "");
        loadJournal();
      });
    }

    // Reset CB & Clear Cache
    const btnResetCb = document.getElementById( "btn-ops-reset-cb");
    if (btnResetCb) {
      btnResetCb.addEventListener( "click", async () => {
        await fetch( "/api/ops/reset-circuit-breaker", { method: "POST"});
        showToast( "Circuit breaker reset to CLOSED");
        loadOps();
      });
    }

    const btnClearCache = document.getElementById( "btn-ops-clear-cache");
    if (btnClearCache) {
      btnClearCache.addEventListener( "click", async () => {
        await fetch( "/api/ops/clear-cache", { method: "POST"});
        showToast( "LKGS memory cache cleared");
        loadOps();
      });
    }
  }

  async function loadReports() {
    const status = document.getElementById( "reports-status");
    const list = document.getElementById( "reports-list");
    if (!status || !list) return;
    status.textContent ="Loading…";
    list.replaceChildren();
    try {
      const res = await fetch( "/api/reports");
      if (!res.ok) throw new Error(String(res.status));
      const data = await res.json();
      const items = Array.isArray(data.reports) ? data.reports : [];
      if (!items.length) {
        status.textContent ="No session report has been written yet.";
        return;
      }
      status.textContent = items.length === 1 ? "1 report": `${items.length} reports`;
      items.forEach((item) => {
        const link = document.createElement( "a");
        link.href = item.href;
        link.target ="_blank";
        link.rel ="noopener";
        link.className ="repricer-card";
        link.style.display ="block";
        link.style.marginBottom ="10px";
        link.style.textDecoration ="none";
        link.style.color ="inherit";
        const title = document.createElement( "b");
        title.textContent = item.date || "Report";
        const detail = document.createElement( "div");
        detail.style.color ="var(--ink-mute)";
        detail.style.marginTop ="4px";
        detail.textContent = item.summary || "";
        link.append(title, detail);
        list.appendChild(link);
      });
    } catch (e) {
      status.textContent ="Report index did not load.";
    }
  }

  function refreshActiveTab() {
    switch (state.activeTab) {
      case"tab-cockpit":
        ensureSessionQaFaqs();
        renderSessionQaThread();
        loadCockpit();
        break;
      case"tab-expiry":
        loadCockpit();
        break;
      case"tab-target-engine":
        loadTargetEngine();
        break;
      case"tab-recommendations":
        loadRecommendations();
        loadCockpit();
        break;
      case"tab-sentinel":
        loadSentinelTape();
        refreshCockpitSurfaceMaps(state.symbol);
        break;
      case"tab-efficiency":
        loadGoScorecard();
        loadSignalEfficiency();
        break;
      case"tab-market-intel":
        loadMarketIntel();
        break;
      case"tab-analytics":
        loadOptionsAnalytics();
        loadCockpit();
        break;
      case"tab-journal":
        loadJournal();
        break;
      case"tab-scorecard":
        loadScorecard();
        break;
      case"tab-reports":
        loadReports();
        break;
      case"tab-ops":
        loadOps();
        break;
      case"tab-commentary":
        loadCommentary();
        break;
      case"tab-admin":
        if (window.loadAdmin) window.loadAdmin();
        break;
    }
  }

  function refreshAll() {
    loadStatus();
    refreshActiveTab();
  }

  function clock12(hour, minute, second) {
    const h = Number(hour);
    const mer = h >= 12 ? "PM": "AM";
    let h12 = h % 12;
    if (h12 === 0) h12 = 12;
    return String(h12).padStart(2, "0") + ":" + minute + (second ? ":" + second : "") + " " + mer;
  }

  function withMeridianIst(text) {
    return String(text || "").replace(
      /(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2})(?!\s*(?:AM|PM))(?:\s*IST)?|(?<![\d:])(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\s*(?:AM|PM))(?:\s*IST)?\b/g,
      function (_, h1, m1, h2, m2, h, m, s) {
        if (h1 !== undefined) {
          const left = clock12(h1, m1);
          const right = clock12(h2, m2);
          const same = left.slice(-2) === right.slice(-2);
          if (same) return left.replace(/ (AM|PM)$/, "") + "–" + right + " IST";
          return left + "–" + right + " IST";
        }
        return clock12(h, m, s) + " IST";
      }
    );
  }

  function marketOpenFrom(data) {
    if (data && typeof data.is_market_open === "boolean") return data.is_market_open;
    return Boolean(state.isMarketOpen);
  }

  function headerCountdown(data) {
    if (data && data.next_phase_countdown) return data.next_phase_countdown;
    if (data && data.session_schedule && data.session_schedule.exec_phase_countdown) {
      return data.session_schedule.exec_phase_countdown;
    }
    if (!marketOpenFrom(data)) return getClientReopenCountdown();
    return"Live Regular Session (to 15:30 IST)";
  }

  function headerExecFromBook(data) {
    if (data.exec_session_status) {
      // Live: WS owns the LTP print. Rewrite book exec text so the strip matches
      // #spot-price-display instead of a poll-age spot embedded in exec_session_status.
      const wsDriving = state.ws && state.ws.readyState === 1 && marketOpenFrom(data);
      if (wsDriving && Number(state.spot) >0) {
        const liveTxt =`₹${Number(state.spot).toLocaleString( "en-IN", { minimumFractionDigits: 1, maximumFractionDigits: 1 })}`;
        return String(data.exec_session_status).replace(/Spot ₹[\d,]+\.?\d*/g, `Spot ${liveTxt}`);
      }
      return data.exec_session_status;
    }
    const wsDriving = state.ws && state.ws.readyState === 1 && marketOpenFrom(data);
    const spotNum = Number(wsDriving && Number(state.spot) >0 ? state.spot : data.spot);
    const spotTxt = Number.isFinite(spotNum) && spotNum >0 ? `₹${spotNum.toLocaleString( "en-IN")}`: "";
    const reg = data.kpis && data.kpis.regime && data.kpis.regime.val ? data.kpis.regime.val : "";
    if (!marketOpenFrom(data)) {
      return [ `Snapshot Locked at ${spotTxt}`.replace(/\s+$/, ""), reg ? `${reg} Mode`: ""].filter(Boolean).join(" · ");
    }
    return [reg ? `${reg} Mode`: "", spotTxt ? `Spot ${spotTxt}`: ""].filter(Boolean).join(" · ");
  }

  function paintHeaderSession(execText, countdownText, rich, marketOpen) {
    const execStatusEl = document.getElementById( "cockpit-exec-status");
    const cdEl = document.getElementById( "cockpit-phase-countdown");
    if (execStatusEl && execText && (rich || !state.headerExecRich)) {
      execStatusEl.textContent = conciseExecStatus(execText);
      execStatusEl.title = execText;
      execStatusEl.style.color = marketOpen ? "var(--go)": "var(--ink-mute)";
      if (rich) state.headerExecRich = true;
    }
    if (cdEl && countdownText) {
      cdEl.textContent = concisePhaseCountdown(countdownText);
      cdEl.title = countdownText;
      cdEl.style.color = marketOpen ? "var(--go)": "var(--ink-mute)";
    }
    const sessionCard = document.getElementById( "header-session-card");
    if (sessionCard) {
      const phaseEl = document.getElementById( "session-phase-badge");
      const phaseLabel = phaseEl ? phaseEl.textContent : "";
      sessionCard.title = [phaseLabel, execStatusEl && execStatusEl.title, cdEl && cdEl.title].filter(Boolean).join( "\n");
    }
  }

  function conciseExecStatus(text) {
    const shortened = String(text || "")
      .replace(/^Snapshot Locked at\s+/i, "Locked ")
      .replace(/\s+Mode\b/g, "")
      .replace(/\s+/g, " ")
      .trim();
    return withMeridianIst(shortened);
  }

  function concisePhaseCountdown(text) {
    const shortened = String(text || "")
      .replace(/\bTomorrow \(([^)]+)\)/g, "$1")
      .replace(/\bToday \(([^)]+)\)/g, "Today")
      .replace(/^Live Regular Session \(to\s+([^)]+)\)/i, "to $1")
      .replace(/\s+/g, " ")
      .trim();
    return withMeridianIst(shortened);
  }

  function getClientReopenCountdown() {
    const now = new Date();
    // Convert to IST offset UTC+5.5
    const utc = now.getTime() + (now.getTimezoneOffset() * 60000);
    const istDate = new Date(utc + (3600000 * 5.5));
    const day = istDate.getDay(); // 0 = Sun, 1 = Mon, ..., 5 = Fri, 6 = Sat
    const hours = istDate.getHours();
    const mins = istDate.getMinutes();
    const tMin = hours * 60 + mins;

    let targetDayName ="Tomorrow";
    if (day === 5 && tMin >= 15 * 60 + 40) {
      targetDayName ="Mon";
    } else if (day === 6) {
      targetDayName ="Mon";
    } else if (day === 0) {
      targetDayName ="Tomorrow (Mon)";
    } else if (day === 1 && tMin < 9 * 60 + 15) {
      targetDayName ="Today (Mon)";
    } else {
      const dayNames = [ "Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
      const nextDayName = dayNames[(day + 1) % 7];
      targetDayName =`Tomorrow (${nextDayName})`;
    }
    return`Reopens ${targetDayName} 09:15 IST`;
  }

  // -------------------------------------------------------------------------
  // Initialization
  // -------------------------------------------------------------------------
  function startCockpit() {
    setupUIEventListeners();
    // Environment visual badge
    if (window.location.port === "8650" || window.location.search.includes("dev=true")) {
      const sbVersion = document.getElementById( "sidebar-version");
      if (sbVersion) {
        sbVersion.innerHTML =`GEX desk · v5.3 <span style="background:var(--warn-bg);color:var(--warn);padding:1px 4px;border-radius:3px;font-size:0.6rem;font-weight:700;border:1px solid var(--line)">DEV</span>`;
      }
    }
    const symSelect = document.getElementById( "index-select");
    if (symSelect && symSelect.value) {
      state.symbol = symSelect.value.toUpperCase();
    }
    cockpitChartState.symbol = state.symbol;
    fetch( "/api/select-index", {
      method: "POST",
      headers: { "Content-Type": "application/json"},
      body: JSON.stringify({ symbol: state.symbol, window: state.window }),
    }).catch((err) =>notePrefCatch( "select-index", err));
    initWebSocket();
    const pollPinAlerts = async () => {
      return runSingleFlight( "pinAlerts", async () => {
        try {
          const res = await fetch( "/api/recommendations/alerts");
          const data = await res.json();
          const alerts = data.alerts || [];
          if (!alerts.length) return;
          alerts.forEach((a) => {
            showToast( `${plainChrome(a.event_type) || a.event_type}: ${plainChrome(a.message) || a.message || a.rec_id}`);
            if (state.soundEnabled) playCautionChime();
          });
          await fetch( "/api/recommendations/alerts/ack", {
            method: "POST",
            headers: { "Content-Type": "application/json"},
            body: JSON.stringify({ event_ids: alerts.map((a) =>a.event_id) }),
          });
        } catch (e) { }
      });
    };
    pollPinAlerts();
    setInterval(() => {
      if (!shouldSkipAlertPoll( "pinAlerts", 120000)) pollPinAlerts();
    }, 20000);
    const closeBtn = document.getElementById( "journal-close-confirm");
    if (closeBtn) {
      closeBtn.addEventListener( "click", () => {
        if (!state.closingTradeId) return;
        const prem = parseFloat(document.getElementById( "journal-close-prem").value);
        const reason = document.getElementById( "journal-close-reason").value;
        window.closePosition(state.closingTradeId, prem, reason);
      });
    }
    updateAudioUI();
    syncStickyHeaderPad();
    window.addEventListener( "resize", syncStickyHeaderPad);
    const stickyHeader = document.getElementById( "top-header");
    if (stickyHeader && window.ResizeObserver) {
      new ResizeObserver(syncStickyHeaderPad).observe(stickyHeader);
    }

    // Apply initialized theme state
    applyTheme(state.theme, false);

    if (window.refreshAdminChrome) {
      window.refreshAdminChrome();
      setInterval(() => {
        if (isLiveOrPreBellSession() || Date.now() - (_lastPollAt.adminChrome || 0) >= 60000) {
          _lastPollAt.adminChrome = Date.now();
          window.refreshAdminChrome();
        }
      }, 30000);
    }

    // Mount Cockpit TradingView chart immediately
    renderCockpitChart(state.symbol, cockpitChartState.timeframe, cockpitChartState.engine);
    bindStrikeLeadersTabs();
    refreshAll();
    setInterval(() => {
      if (!shouldSkipStatusPoll()) loadStatus();
    }, 5000);
    setInterval(() => {
      if ((state.activeTab === "tab-cockpit" || state.activeTab === "tab-expiry" || state.activeTab === "tab-analytics" || state.activeTab === "tab-recommendations") && !shouldSkipVisualPoll("cockpit", 60000)) {
        loadCockpit();
      }
    }, 20000);
    setInterval(() => {
      if (state.activeTab === "tab-sentinel" && !shouldSkipVisualPoll("sentinelTape", 60000)) {
        loadSentinelTape();
        refreshCockpitSurfaceMaps(state.symbol);
      }
    }, 10000);
    setInterval(() => {
      if (state.activeTab === "tab-recommendations" && !shouldSkipVisualPoll("recommendations", 60000)) {
        loadRecommendations();
      }
    }, 8000);
    setInterval(() => {
      if (!shouldSkipAlertPoll( "sentinelSignals", 120000)) pollSentinelSignals();
    }, 8000);
    pollSentinelSignals();
    // Cross-index wall-chase watches — notify + twin temple bell regardless of selected index
    ensureNotificationPermission();
    setInterval(() => {
      if (!shouldSkipAlertPoll( "wallChaseWatch", 120000)) pollWallChaseWatch();
    }, 12000);
    pollWallChaseWatch();
    document.addEventListener( "visibilitychange", () => {
      if (!document.hidden) {
        if (_pendingWsTick) flushPendingLiveTick();
        refreshAll();
      }
    });
    setInterval(() => {
      if (!isClientPreBellWindow()) syncCockpitPreBellCard(false);
    }, 1000);
  }

  if (document.readyState === "loading") {
    document.addEventListener( "DOMContentLoaded", startCockpit);
  } else {
    startCockpit();
  }
})();
