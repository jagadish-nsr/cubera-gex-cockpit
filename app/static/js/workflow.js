/* Isolated client controller for #tab-workflow (lazy-loaded on tab activation). */
(function () {
  "use strict";

  const WF_PHASES = [
    ["PRE_MARKET", "Pre-Mkt <09:00"],
    ["PRE_OPEN_AUCTION", "Pre-Open 09:00-15"],
    ["OPEN_AND_IB", "Open/IB 09:15-10:15"],
    ["ACTIVE_AUCTION", "Active 10:15-14:00"],
    ["AFTERNOON_CHARM_AND_CLOSE", "Charm 14:00-15:30"],
    ["CLOSING_SESSION", "Closing 15:30-40"],
    ["POST_MARKET", "Post-Mkt"],
  ];

  const st = {
    active: false,
    symbol: "NIFTY",
    subview: "overview",
    data: null,
    outcomes: null,
    notifications: [],
    sevFilter: "ALL",
    catFilter: "ALL",
    expandedKey: null,
    es: null,
    sseStatus: "SSE Live",
    reqSeq: 0,
    sizingSeq: 0,
    postErr: null,
    seenSeqs: new Set(),
    pollTimer: null,
    sizing: null,
    calc: { maxDd: 100000, stopPts: 22, instrument: "FUT", delta: 0.5 },
  };

  const esc = (v) =>
    String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  const fmt = (n, d = 1) => {
    if (n === null || n === undefined || n === "") return "—";
    const num = Number(n);
    return Number.isFinite(num)
      ? num.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d })
      : "—";
  };

  const isFutStale = (d) => {
    if (!d || !d.has_valid_futures) return true;
    const lim = Number(d.futures_stale_limit_sec) || (d.symbol === "SENSEX" ? 60 : 20);
    const hard = Math.max(3 * lim, 60);
    if (d.futures_depth_age_sec !== null && d.futures_depth_age_sec !== undefined) {
      return Number(d.futures_depth_age_sec) > lim || Number(d.futures_feed_age_sec || 0) > hard;
    }
    return Number(d.futures_feed_age_sec || 0) > lim;
  };

  const sevCls = (s) => {
    if (s === "CRITICAL") return "err";
    if (s === "WARNING") return "warn";
    if (s === "SIGNAL") return "ok";
    if (s === "ACTIONABLE") return "info";
    return "";
  };

  function connectSSE() {
    disconnectSSE();
    if (!st.active) return;
    try {
      const url = `/api/workflow/stream?symbol=${encodeURIComponent(st.symbol)}`;
      const es = new EventSource(url);
      es.onmessage = (ev) => {
        try {
          const item = JSON.parse(ev.data);
          const idKey = item.event_id || `${item.seq}:${item.dedupe_key}`;
          if (st.seenSeqs.has(idKey)) return;
          st.seenSeqs.add(idKey);
          if (st.seenSeqs.size > 500) {
            const first = st.seenSeqs.values().next().value;
            st.seenSeqs.delete(first);
          }
          st.notifications.unshift(item);
          if (st.notifications.length > 200) st.notifications.length = 200;
          renderNotifications();
        } catch (_) {}
      };
      es.onerror = () => {
        st.sseStatus = "Reconnecting…";
        const dot = document.getElementById("wf-sse-status");
        if (dot) dot.textContent = st.sseStatus;
      };
      es.onopen = () => {
        st.sseStatus = "SSE Live";
        const dot = document.getElementById("wf-sse-status");
        if (dot) dot.textContent = st.sseStatus;
      };
      st.es = es;
    } catch (_) {}
  }

  function disconnectSSE() {
    if (st.es) {
      try { st.es.close(); } catch (_) {}
      st.es = null;
    }
  }

  async function loadAll(isPoll = false) {
    const seq = ++st.reqSeq;
    const reqSym = st.symbol;
    try {
      const [sr, nr, or] = await Promise.all([
        fetch(`/api/workflow/state?symbol=${encodeURIComponent(reqSym)}`),
        fetch(`/api/workflow/notifications?symbol=${encodeURIComponent(reqSym)}&limit=100`),
        fetch(`/api/workflow/outcomes?symbol=${encodeURIComponent(reqSym)}&limit=50`),
      ]);
      // Ignore stale responses after a rapid symbol switch
      if (seq !== st.reqSeq || reqSym !== st.symbol) return;
      if (sr.ok) st.data = await sr.json();
      if (or.ok) st.outcomes = await or.json();
      if (nr.ok) {
        const nj = await nr.json();
        st.notifications = nj.events || [];
        st.seenSeqs = new Set(st.notifications.map((x) => x.event_id || `${x.seq}:${x.dedupe_key}`));
      }
      // On background poll, skip full DOM wipe while user is editing an input inside the tab
      const activeEl = document.activeElement;
      const editingInput = isPoll && activeEl && document.getElementById("wf-root")?.contains(activeEl) &&
        ["INPUT", "SELECT", "TEXTAREA"].includes(activeEl.tagName);
      if (editingInput) {
        renderNotifications();
      } else {
        render();
      }
    } catch (err) {
      if (seq !== st.reqSeq) return;
      const mount = document.getElementById("wf-root");
      if (mount) {
        mount.innerHTML = `<div class="wf-card wf-badge err">Failed to load workflow state: ${esc(err.message)}</div>`;
      }
    }
  }

  async function computeSizing() {
    if (!st.data || !st.data.has_valid_futures) {
      st.sizing = null;
      st.postErr = !st.data || !st.data.has_valid_futures ? "Futures price unavailable — Spot is NOT substituted for sizing." : null;
      renderSubview();
      return;
    }
    const entry = Number(st.data.futures_price);
    if (!Number.isFinite(entry) || entry <= 0) {
      st.sizing = null;
      renderSubview();
      return;
    }
    const sSeq = ++st.sizingSeq;
    const reqSym = st.symbol;
    const stop = Math.max(1, entry - Number(st.calc.stopPts || 20));
    const q = new URLSearchParams({
      symbol: reqSym,
      entry: String(entry),
      stop: String(stop),
      instrument: st.calc.instrument,
      delta: String(st.calc.instrument === "OPT" ? st.calc.delta : 1.0),
      max_dd: String(st.calc.maxDd),
    });
    const r = await fetch(`/api/workflow/sizing?${q.toString()}`);
    if (sSeq !== st.sizingSeq || reqSym !== st.symbol) return;
    if (r.ok) {
      st.postErr = null;
      st.sizing = await r.json();
    } else {
      st.postErr = `Sizing error (HTTP ${r.status})`;
    }
    renderSubview();
  }

  function renderGates(d) {
    const g = d.gates || {};
    const optStale = d.options && d.options.is_stale;
    const futBad = isFutStale(d);
    const mapCls = futBad ? "err" : g.map && g.map.startsWith("AT_") ? "ok" : "";
    const wxCls = optStale
      ? "warn"
      : g.weather_label === "CALL_HEAVY_CALM"
      ? "ok"
      : g.weather_label === "PUT_HEAVY_EXPAND"
      ? "err"
      : "warn";
    const trCls = g.trigger === "THE_CATCH" || g.trigger === "THE_STALL" ? "ok" : futBad ? "err" : "";
    const rkCls = g.mc_drift || g.exit === "LOUD_ROOM_EXIT" ? "err" : "ok";

    return `
      <div class="wf-gates">
        <div class="wf-gate-card">
          <div class="wf-gate-head"><span>Gate 1 · MAP (Location)</span><span class="wf-badge ${mapCls}">${esc(g.map || "WAIT")}</span></div>
          <div class="wf-gate-val">${futBad ? "Futures Missing/Stale" : d.profile && d.profile.day_type ? esc(d.profile.day_type) : "Level Check"}</div>
          <div class="wf-gate-sub">${futBad ? "Spot NOT substituted. Order flow halted." : "Basis-translated Spot walls + PD Value Area."}</div>
        </div>
        <div class="wf-gate-card">
          <div class="wf-gate-head"><span>Gate 2 · WEATHER (Book)</span><span class="wf-badge ${wxCls}">${esc(g.weather_label || "DEGRADED")}</span></div>
          <div class="wf-gate-val wf-mono">Score: ${g.weather_score >= 0 ? "+" : ""}${g.weather_score ?? 0}</div>
          <div class="wf-gate-sub">${d.options && d.options.expected_daily_move ? `ExpMove ±${fmt(d.options.expected_daily_move, 1)} · 1 IV Unit ${fmt(d.options.iv_unit, 1)}` : "short_call_short_put · hedging unmeasured"}</div>
        </div>
        <div class="wf-gate-card">
          <div class="wf-gate-head"><span>Gate 3 · TRIGGER (Flow)</span><span class="wf-badge ${trCls}">${esc(g.trigger || "WAIT")}</span></div>
          <div class="wf-gate-val">${d.latest_footprint ? `Δ ${fmt(d.latest_footprint.bar_delta, 0)}` : "Awaiting 5m Bar"}</div>
          <div class="wf-gate-sub">${d.flow && d.flow.oi_cvd_quadrant ? esc(d.flow.oi_cvd_quadrant) : "Closed 5m Futures footprint only."}</div>
        </div>
        <div class="wf-gate-card">
          <div class="wf-gate-head"><span>Gate 4 · RISK (Survival)</span><span class="wf-badge ${rkCls}">${esc(g.exit || "HOLD")}</span></div>
          <div class="wf-gate-val wf-mono">₹${fmt(g.risk_budget, 0)} · ${g.trades_today ?? 0}/${g.max_trades ?? 2}</div>
          <div class="wf-gate-sub">${g.mc_drift ? "CRITICAL: MC lower cone breached." : "Fixed 1/5 Max DD · Human confirms."}</div>
        </div>
      </div>`;
  }

  function renderOverview(d) {
    const r = d.radar;
    const o = d.options || {};
    const plans = d.flight_plans || [];
    return `
      <div class="wf-card">
        <div class="wf-topbar" style="margin-bottom:8px">
          <div>
            <div class="wf-title">3-Layer Staircase Radar (One-Time Framing)</div>
            <div class="wf-sub">Completed bars only · Strict close beyond prior extreme</div>
          </div>
          <span class="wf-badge ${r ? (r.verdict === "STORM" ? "err" : r.verdict === "CLEAR_SKY" ? "ok" : "warn") : ""}">
            ${r ? `${esc(r.verdict)} · ${r.size_multiplier}×` : "AWAITING MTF BARS"}
          </span>
        </div>
        <div class="wf-grid-3">
          <div class="wf-kv"><div class="wf-kv-lbl">Monthly (Current)</div><div class="wf-kv-val wf-mono">${r ? esc(r.monthly.regime) : "—"}</div></div>
          <div class="wf-kv"><div class="wf-kv-lbl">Weekly (Tide)</div><div class="wf-kv-val wf-mono">${r ? esc(r.weekly.regime) : "—"}</div></div>
          <div class="wf-kv"><div class="wf-kv-lbl">Daily (Wave)</div><div class="wf-kv-val wf-mono">${r ? esc(r.daily.regime) : "—"}</div></div>
        </div>
      </div>

      <div class="wf-grid-2">
        <div class="wf-card">
          <div class="wf-title" style="margin-bottom:8px">Options Book × Charm × Vanna</div>
          <div class="wf-grid-2">
            <div class="wf-kv"><div class="wf-kv-lbl">GEX × Charm</div><div class="wf-kv-val">${esc(o.charm_quadrant || "—")}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Vanna × IV</div><div class="wf-kv-val">${esc(o.vanna_quadrant || "—")}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">ATM IV / Δ Open</div><div class="wf-kv-val wf-mono">${o.atm_iv != null ? `${fmt(o.atm_iv, 1)}%` : "—"} / ${o.iv_change_since_open != null ? `${o.iv_change_since_open >= 0 ? "+" : ""}${fmt(o.iv_change_since_open, 1)}` : "—"}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Rule of 16 / 1 IV Unit</div><div class="wf-kv-val wf-mono">${o.expected_daily_move ? `±${fmt(o.expected_daily_move, 1)} / ${fmt(o.iv_unit, 1)}` : "—"}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Front / Back IV · 25d Skew</div><div class="wf-kv-val wf-mono">${o.front_iv != null ? fmt(o.front_iv, 1) : "—"} / ${o.back_iv != null ? fmt(o.back_iv, 1) : "—"} · ${o.put_call_skew != null ? `${o.put_call_skew >= 0 ? "+" : ""}${fmt(o.put_call_skew, 1)}` : "—"}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">0DTE GEX / All−0DTE</div><div class="wf-kv-val wf-mono">${o.gex_0dte != null ? fmt(o.gex_0dte / 1e7, 1) : "—"} / ${o.all_minus_0dte_gex != null ? fmt(o.all_minus_0dte_gex / 1e7, 1) : "—"} Cr</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Net Opt Prem Flow / Gap</div><div class="wf-kv-val wf-mono">${o.net_premium_flow != null ? `${o.net_premium_flow >= 0 ? "+" : ""}${fmt(o.net_premium_flow / 1e5, 1)}L` : "—"} / ${d.profile && d.profile.overnight_gap_pct != null ? `${d.profile.overnight_gap_pct >= 0 ? "+" : ""}${fmt(d.profile.overnight_gap_pct, 2)}%` : "—"}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Archetype / 2P Accept</div><div class="wf-kv-val wf-mono">${esc((d.profile && d.profile.archetype_poc) || "—")} · ${d.profile && d.profile.two_period_accept_above ? "ABOVE" : d.profile && d.profile.two_period_accept_below ? "BELOW" : "IN"}</div></div>
          </div>
        </div>
        <div class="wf-card">
          <div class="wf-title" style="margin-bottom:8px">Honesty &amp; Sign Rules</div>
          <div class="wf-sub" style="line-height:1.5">
            <div>Convention: <span class="wf-mono">short_call_short_put</span> (call mag − put mag).</div>
            <div>POSITIVE = call-heavy · NEGATIVE = put-heavy.</div>
            <div>NSE hedging is unmeasured &amp; OI lags. No auto-execution.</div>
            <div>Lot: <span class="wf-mono">${d.lot_size}</span> · Freeze: <span class="wf-mono">${d.freeze_qty}</span> · ${d.has_weekly ? "Weekly + Monthly" : "Monthly Only"}</div>
          </div>
        </div>
      </div>

      <div class="wf-card">
        <div class="wf-topbar" style="margin-bottom:6px">
          <div class="wf-title">Pre-Bell Flight Plans (Human-Confirmed)</div>
          <button id="wf-fp-toggle" class="wf-btn">+ Add Plan</button>
        </div>
        <div id="wf-fp-form" style="display:none;margin-bottom:10px;padding:8px;border:1px solid var(--line);border-radius:8px;background:var(--surface-2)">
          <div class="wf-grid-3" style="margin-bottom:6px">
            <select id="wf-fp-dir" class="wf-select"><option value="BULLISH">BULLISH</option><option value="BEARISH">BEARISH</option></select>
            <input id="wf-fp-lvl" class="wf-input" placeholder="Level name (e.g. PD VAL)" />
            <input id="wf-fp-px" class="wf-input wf-mono" type="number" step="0.5" placeholder="Trigger price" />
          </div>
          <div style="display:flex;gap:6px;flex-wrap:wrap">
            <input id="wf-fp-tgt" class="wf-input wf-mono" type="number" step="0.5" placeholder="Target (optional)" style="flex:1;min-width:120px" />
            <input id="wf-fp-conf" class="wf-input" placeholder="Required confirmation" value="Catch/Stall + 5m close" style="flex:2;min-width:160px" />
            <button id="wf-fp-save" class="wf-btn active">Save Plan</button>
          </div>
        </div>
        <div class="wf-table-wrap">
          <table class="wf-table">
            <thead><tr><th>Plan</th><th>Trigger (Fut)</th><th>Confirmation</th><th>Target</th><th>Invalidation</th><th>Status</th></tr></thead>
            <tbody>
              ${plans.length ? plans.map((p) => `
                <tr>
                  <td class="wf-mono"><strong>${esc(p.plan_id)}</strong> · ${esc(p.direction)}</td>
                  <td class="wf-mono">${esc(p.trigger_level_name)} (${fmt(p.trigger_price, 1)})</td>
                  <td class="wf-sub">${esc(p.required_confirmation)}</td>
                  <td class="wf-mono">${fmt(p.target_price, 1)}</td>
                  <td class="wf-sub">${esc(p.invalidation)}</td>
                  <td><span class="wf-badge info">${esc(p.status)}</span></td>
                </tr>`).join("") : `<tr><td colspan="6" class="wf-sub">No flight plans yet for this session. Wait for pre-market snapshot or register one via API.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>`;
  }

  function renderAuction(d) {
    const p = d.profile || {};
    const o = d.options || {};
    const futPx = d.futures_price;
    const rows = [
      ["Call Wall (#1, Spot→Fut)", o.call_wall_fut, "err"],
      ["PD VAH", p.pd_vah, "info"],
      ["IB60 High", p.ib60_high, ""],
      ["Developing VAH", p.dev_vah, ""],
      ["VWAP", d.flow && d.flow.vwap, "info"],
      ["PD POC", p.pd_poc, "ok"],
      ["TPO POC (30m)", p.tpo_poc, "ok"],
      ["Developing VAL", p.dev_val, ""],
      ["IB60 Low", p.ib60_low, ""],
      ["Gamma Flip (Spot→Fut)", o.gamma_flip_fut, "warn"],
      ["PD VAL", p.pd_val, "info"],
      ["Put Wall (#1, Spot→Fut)", o.put_wall_fut, "ok"],
    ].filter((x) => x[1] != null).sort((a, b) => Number(b[1]) - Number(a[1]));

    return `
      <div class="wf-card">
        <div class="wf-topbar" style="margin-bottom:8px">
          <div>
            <div class="wf-title">Basis-Translated Futures Ladder</div>
            <div class="wf-sub">Spot ${fmt(d.spot_price, 1)} · Fut ${fmt(futPx, 1)} · Basis ${d.basis != null ? `${d.basis >= 0 ? "+" : ""}${fmt(d.basis, 1)}` : "N/A"}</div>
          </div>
          <span class="wf-badge info">Day Type: ${esc(p.day_type || "PENDING")}</span>
        </div>
        <div style="display:flex;flex-direction:column;gap:5px">
          ${rows.length ? rows.map(([nm, px, cls]) => {
            const dist = futPx != null ? Number(px) - Number(futPx) : null;
            return `<div class="wf-level-row">
              <span><span class="wf-badge ${cls}">${esc(nm)}</span></span>
              <span class="wf-mono"><strong>${fmt(px, 1)}</strong> ${dist != null ? `<span style="color:var(--ink-mute);margin-left:8px">${dist >= 0 ? "+" : ""}${fmt(dist, 0)}</span>` : ""}</span>
            </div>`;
          }).join("") : `<div class="wf-sub">Levels populate once live Futures + Option Chain snapshots arrive.</div>`}
        </div>
      </div>
      <div class="wf-card wf-sub">
        IB15: <span class="wf-mono">${fmt(p.ib15_low, 1)} – ${fmt(p.ib15_high, 1)}</span> ·
        PDH/PDL: <span class="wf-mono">${fmt(p.pd_high, 1)} / ${fmt(p.pd_low, 1)}</span> ·
        EQH/EQL: <span class="wf-mono">${esc((p.equal_highs || []).join(", ") || "—")} / ${esc((p.equal_lows || []).join(", ") || "—")}</span> ·
        Tails H/L: <span class="wf-mono">${p.has_tail_high ? "YES" : "NO"} / ${p.has_tail_low ? "YES" : "NO"}</span>
        (15:00–15:30 single prints excluded) ·
        Poor H/L (targets only): <span class="wf-mono">${esc((p.poor_highs || []).join(", ") || "—")} / ${esc((p.poor_lows || []).join(", ") || "—")}</span>
      </div>`;
  }

  function renderOrderFlow(d) {
    const fp = d.latest_footprint;
    const fl = d.flow || {};
    const walls = d.heatmap_events || [];
    const sensexWarn = d.depth_tier === "5L_MBP" || d.depth_tier === "THIN";
    return `
      <div class="wf-grid-2">
        <div class="wf-card">
          <div class="wf-topbar" style="margin-bottom:8px">
            <div class="wf-title">Last Closed 5m Futures Footprint</div>
            <span class="wf-badge ${fp ? "ok" : "warn"}">${fp ? "CLOSED" : "WAITING"}</span>
          </div>
          ${fp ? `
          <div class="wf-grid-2">
            <div class="wf-kv"><div class="wf-kv-lbl">O / H / L / C</div><div class="wf-kv-val wf-mono">${fmt(fp.open, 1)} / ${fmt(fp.high, 1)} / ${fmt(fp.low, 1)} / ${fmt(fp.close, 1)}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Volume / Delta</div><div class="wf-kv-val wf-mono">${fmt(fp.total_volume, 0)} / ${fp.bar_delta >= 0 ? "+" : ""}${fmt(fp.bar_delta, 0)}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Candle POC</div><div class="wf-kv-val wf-mono">${fmt(fp.candle_poc, 1)}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Stacked Imb (B / S)</div><div class="wf-kv-val wf-mono">${fp.stacked_buy_imbalances} / ${fp.stacked_sell_imbalances}</div></div>
          </div>` : `<div class="wf-sub">No closed 5m Futures footprint bar for today yet (reads <code>app/footprint.py</code>).</div>`}
        </div>
        <div class="wf-card">
          <div class="wf-topbar" style="margin-bottom:8px">
            <div class="wf-title">Synthetic MBP Walls &amp; Depth Tier</div>
            <span class="wf-badge ${sensexWarn ? "warn" : "info"}">${esc(d.depth_tier || "—")}</span>
          </div>
          ${sensexWarn ? `<div class="wf-badge warn" style="margin-bottom:8px;white-space:normal">${esc(d.depth_tier)} (${fmt(d.depth_slice_count || 0, 0)} slices) — pulled-wall alerts downgraded to low confidence.</div>` : ""}
          ${walls.length ? walls.map((w) => `<div class="wf-level-row wf-mono"><span>${esc(w.side)} ${fmt(w.price, 1)}</span><span class="wf-badge ${w.status === "PULLED" ? "warn" : "ok"}">${esc(w.status)}</span></div>`).join("") : `<div class="wf-sub">No active synthetic iceberg or pulled-wall events.</div>`}
        </div>
      </div>
      <div class="wf-card">
        <div class="wf-title" style="margin-bottom:6px">CVD / OI Matrix &amp; Pitfall Guardrails</div>
        <div class="wf-grid-3">
          <div class="wf-kv"><div class="wf-kv-lbl">CVD</div><div class="wf-kv-val wf-mono">${fmt(fl.cvd_current, 0)}</div></div>
          <div class="wf-kv"><div class="wf-kv-lbl">OI + CVD Quadrant</div><div class="wf-kv-val">${esc(fl.oi_cvd_quadrant || "Awaiting OI delta")}</div></div>
          <div class="wf-kv"><div class="wf-kv-lbl">Last 8-Punch Pattern</div><div class="wf-kv-val wf-mono">${esc(fl.last_deep_trade_pattern || "—")}</div></div>
        </div>
        <div class="wf-sub" style="margin-top:8px">Active pitfalls: ${esc((fl.pitfall_flags || []).join(", ") || "None")}</div>
      </div>`;
  }

  function renderRisk(d) {
    const trades = d.active_trades || [];
    const s = st.sizing;
    return `
      <div class="wf-grid-2">
        <div class="wf-card">
          <div class="wf-topbar" style="margin-bottom:8px">
            <div class="wf-title">Active Trades — Exit Monitor (4 Qs)</div>
            <button id="wf-tr-toggle" class="wf-btn">+ Register Trade</button>
          </div>
          <div id="wf-tr-form" style="display:none;margin-bottom:8px;padding:8px;border:1px solid var(--line);border-radius:8px;background:var(--surface-2)">
            <div class="wf-grid-3" style="margin-bottom:6px">
              <input id="wf-tr-id" class="wf-input wf-mono" placeholder="ID (e.g. T1)" />
              <select id="wf-tr-side" class="wf-select"><option value="LONG">LONG</option><option value="SHORT">SHORT</option></select>
              <input id="wf-tr-lots" class="wf-input wf-mono" type="number" min="1" value="1" placeholder="Lots" />
            </div>
            <div style="display:flex;gap:6px;flex-wrap:wrap">
              <input id="wf-tr-entry" class="wf-input wf-mono" type="number" step="0.5" placeholder="Entry price" style="flex:1;min-width:100px" />
              <input id="wf-tr-stop" class="wf-input wf-mono" type="number" step="0.5" placeholder="Stop price" style="flex:1;min-width:100px" />
              <button id="wf-tr-save" class="wf-btn active">Save Trade</button>
            </div>
          </div>
          ${trades.length ? trades.map((t) => `
            <div class="wf-level-row" style="margin-bottom:6px">
              <span class="wf-mono"><strong>${esc(t.trade_id)}</strong> ${esc(t.side)} @ ${fmt(t.entry_price, 1)} (${t.lots}L)</span>
              <span style="display:flex;align-items:center;gap:6px">
                <span class="wf-badge ${t.last_exit_verdict === "LOUD_ROOM_EXIT" ? "err" : "ok"}">${esc(t.last_exit_verdict)}</span>
                <button class="wf-btn wf-tr-close" data-tid="${esc(t.trade_id)}" style="padding:2px 7px">Close</button>
              </span>
            </div>`).join("") : `<div class="wf-sub">No open trades registered. Register a trade to enable Smoke Break / Loud Room / Options Headwind monitoring.</div>`}
        </div>
        <div class="wf-card">
          <div class="wf-topbar" style="margin-bottom:8px">
            <div class="wf-title">1/5 DD Sizing &amp; Freeze-Split</div>
            <span class="wf-sub wf-mono">Lot ${d.lot_size} · Freeze ${d.freeze_qty}</span>
          </div>
          <div class="wf-grid-3" style="margin-bottom:8px">
            <label class="wf-sub">Max DD (₹)<br><input id="wf-dd" class="wf-input wf-mono" style="width:100%" type="number" value="${st.calc.maxDd}"></label>
            <label class="wf-sub">Stop (pts)<br><input id="wf-stop" class="wf-input wf-mono" style="width:100%" type="number" value="${st.calc.stopPts}"></label>
            <label class="wf-sub">Inst<br><select id="wf-inst" class="wf-select" style="width:100%"><option value="FUT" ${st.calc.instrument === "FUT" ? "selected" : ""}>FUT</option><option value="OPT" ${st.calc.instrument === "OPT" ? "selected" : ""}>OPT</option></select></label>
          </div>
          ${st.calc.instrument === "OPT" ? `<div style="margin-bottom:8px"><label class="wf-sub">Option Delta (0.1–1.0)<br><input id="wf-delta" class="wf-input wf-mono" style="width:100%" type="number" step="0.05" min="0.1" max="1.0" value="${st.calc.delta}"></label></div>` : ""}
          <button id="wf-calc-btn" class="wf-btn active" style="margin-bottom:8px">Calculate via /api/workflow/sizing</button>
          ${s ? `<div class="wf-grid-2">
            <div class="wf-kv"><div class="wf-kv-lbl">Budget (1/5 DD)</div><div class="wf-kv-val wf-mono">₹${fmt(s.risk_budget, 0)}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Lots / Qty</div><div class="wf-kv-val wf-mono">${s.recommended_lots}L (${fmt(s.total_qty, 0)})</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Freeze Tranches</div><div class="wf-kv-val wf-mono">${esc((s.freeze_tranches || []).join(" + ") || "0")}</div></div>
            <div class="wf-kv"><div class="wf-kv-lbl">Est. Cost</div><div class="wf-kv-val wf-mono">₹${fmt(s.est_roundtrip_cost, 0)}</div></div>
          </div>` : ""}
        </div>
      </div>
      <div class="wf-card">
        <div class="wf-topbar" style="margin-bottom:6px">
          <div class="wf-title">Monte Carlo R-Unit Equity Cone</div>
          <span class="wf-badge ${d.gates && d.gates.mc_drift ? "err" : "ok"}">${(d.closed_trade_r_results || []).length} closed trades</span>
        </div>
        <div class="wf-mc-box"><canvas id="wf-mc-canvas" style="width:100%;height:100%;display:block"></canvas></div>
      </div>
      ${renderOutcomesPanel()}`;
  }

  function renderOutcomesPanel() {
    const out = st.outcomes || {};
    const sum = out.summary || {};
    const rows = out.outcomes || [];
    const hBadge = (lbl, h) => {
      const s = sum[h] || {};
      const wr = s.win_rate != null ? `${Math.round(Number(s.win_rate) * 100)}%` : "—";
      const avg = s.avg_pts != null ? `${Number(s.avg_pts) >= 0 ? "+" : ""}${fmt(s.avg_pts, 1)}` : "—";
      const cls = s.n > 0 ? (Number(s.avg_pts) > 0 ? "ok" : "err") : "";
      return `<div class="wf-kv"><div class="wf-kv-lbl">${esc(lbl)} (n=${s.n ?? 0})</div><div class="wf-kv-val wf-mono"><span class="wf-badge ${cls}">${wr} · ${avg}</span></div></div>`;
    };
    return `
      <div class="wf-card">
        <div class="wf-topbar" style="margin-bottom:8px">
          <div class="wf-title">Signal Outcomes (Forward Pts, Live Tracker)</div>
          <span class="wf-badge wf-mono">${out.count ?? 0} signals</span>
        </div>
        <div class="wf-grid-2" style="grid-template-columns:repeat(4,minmax(0,1fr));margin-bottom:8px">
          ${hBadge("+5m", "5m")}
          ${hBadge("+15m", "15m")}
          ${hBadge("+30m", "30m")}
          ${hBadge("EOD", "eod")}
        </div>
        <div class="wf-table-wrap">
          <table class="wf-table">
            <thead><tr><th>Time (IST)</th><th>Signal</th><th>Dir</th><th>Entry</th><th>+5m</th><th>+15m</th><th>+30m</th><th>EOD</th><th>MFE / MAE</th></tr></thead>
            <tbody>
              ${rows.length ? rows.slice(0, 15).map((r) => `
                <tr>
                  <td class="wf-mono">${esc(String(r.signal_ts || "").slice(5, 16).replace("T", " "))}</td>
                  <td class="wf-mono">${esc(r.dedupe_key)}</td>
                  <td><span class="wf-badge ${r.direction === "LONG" ? "ok" : "err"}">${esc(r.direction)}</span></td>
                  <td class="wf-mono">${fmt(r.entry_price, 1)}</td>
                  <td class="wf-mono">${fmt(r.ret_5m, 1)}</td>
                  <td class="wf-mono">${fmt(r.ret_15m, 1)}</td>
                  <td class="wf-mono">${fmt(r.ret_30m, 1)}</td>
                  <td class="wf-mono">${fmt(r.ret_eod, 1)}</td>
                  <td class="wf-mono">${fmt(r.mfe_pts, 1)} / ${fmt(r.mae_pts, 1)}</td>
                </tr>`).join("") : `<tr><td colspan="9" class="wf-sub">No recorded SIGNAL events for ${esc(st.symbol)} yet.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>`;
  }

  function drawMCCone() {
    const canvas = document.getElementById("wf-mc-canvas");
    if (!canvas || !st.data) return;
    const rect = canvas.parentElement.getBoundingClientRect();
    const dpr = window.devicePixelRatio || 1;
    const w = Math.max(260, Math.floor(rect.width));
    const h = 190;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    const ctx = canvas.getContext("2d");
    ctx.scale(dpr, dpr);

    const cs = getComputedStyle(document.documentElement);
    const muted = cs.getPropertyValue("--ink-mute").trim() || "#94a3b8";
    const line = cs.getPropertyValue("--line").trim() || "rgba(56,189,248,0.2)";
    const spark = cs.getPropertyValue("--spark").trim() || "#38bdf8";
    const go = cs.getPropertyValue("--go").trim() || "#22c55e";
    const stop = cs.getPropertyValue("--stop").trim() || "#ef4444";

    const rs = st.data.closed_trade_r_results || [];
    const equity = [0];
    rs.forEach((r) => equity.push(equity[equity.length - 1] + Number(r)));
    const n = Math.max(20, equity.length + 5);
    const pad = { l: 38, r: 14, t: 12, b: 22 };
    const pw = w - pad.l - pad.r;
    const ph = h - pad.t - pad.b;
    const floorR = Number((st.data.gates && st.data.gates.mc_p5_dd_r) || 8.0);
    const minY = Math.min(-10, -floorR - 2);
    const maxY = Math.max(16, ...equity, 4);
    const x = (i) => pad.l + (i / n) * pw;
    const y = (v) => pad.t + (1 - (v - minY) / (maxY - minY)) * ph;

    ctx.clearRect(0, 0, w, h);
    ctx.font = "11px Menlo, monospace";
    ctx.strokeStyle = line;
    ctx.fillStyle = muted;
    [Math.round(-floorR), 0, Math.round(maxY / 2), Math.round(maxY)].forEach((v) => {
      ctx.beginPath(); ctx.moveTo(pad.l, y(v)); ctx.lineTo(w - pad.r, y(v)); ctx.stroke();
      ctx.fillText(`${v}R`, 4, y(v) + 4);
    });
    // Live Monte Carlo p5 drawdown floor (-floorR from peak or 0)
    ctx.beginPath(); ctx.setLineDash([4, 4]); ctx.strokeStyle = stop;
    ctx.moveTo(pad.l, y(-floorR)); ctx.lineTo(w - pad.r, y(-floorR)); ctx.stroke(); ctx.setLineDash([]);
    // Live equity curve
    ctx.beginPath(); ctx.strokeStyle = go; ctx.lineWidth = 2;
    equity.forEach((v, i) => (i === 0 ? ctx.moveTo(x(i), y(v)) : ctx.lineTo(x(i), y(v))));
    ctx.stroke();
    const mcMode = (st.data.gates && st.data.gates.mc_mode) || "THRESHOLD";
    ctx.fillStyle = muted;
    ctx.fillText(`Floor: -${floorR.toFixed(1)}R (${mcMode})`, pad.l + 6, y(-floorR) - 5);
  }

  function renderSubview() {
    const mount = document.getElementById("wf-subview");
    if (!mount || !st.data) return;
    if (st.subview === "overview") {
      mount.innerHTML = renderOverview(st.data);
      const tgl = document.getElementById("wf-fp-toggle");
      const frm = document.getElementById("wf-fp-form");
      if (tgl && frm) tgl.onclick = () => { frm.style.display = frm.style.display === "none" ? "block" : "none"; };
      const sv = document.getElementById("wf-fp-save");
      if (sv) sv.onclick = async () => {
        const px = Number(document.getElementById("wf-fp-px").value);
        const lvl = document.getElementById("wf-fp-lvl").value.trim();
        if (!lvl || !(px > 0)) return;
        const tgtRaw = document.getElementById("wf-fp-tgt").value;
        const r = await fetch("/api/workflow/flight-plans", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            symbol: st.symbol,
            direction: document.getElementById("wf-fp-dir").value,
            trigger_level_name: lvl,
            trigger_price: px,
            target_price: tgtRaw ? Number(tgtRaw) : null,
            required_confirmation: document.getElementById("wf-fp-conf").value.trim() || "5m close",
          }),
        });
        if (!r.ok) { st.postErr = `Save plan failed (HTTP ${r.status})`; render(); return; }
        st.postErr = null;
        loadAll();
      };
    } else if (st.subview === "auction") mount.innerHTML = renderAuction(st.data);
    else if (st.subview === "orderflow") mount.innerHTML = renderOrderFlow(st.data);
    else {
      mount.innerHTML = renderRisk(st.data);
      const tt = document.getElementById("wf-tr-toggle");
      const tf = document.getElementById("wf-tr-form");
      if (tt && tf) tt.onclick = () => { tf.style.display = tf.style.display === "none" ? "block" : "none"; };
      const ts = document.getElementById("wf-tr-save");
      if (ts) ts.onclick = async () => {
        const tid = document.getElementById("wf-tr-id").value.trim();
        const entry = Number(document.getElementById("wf-tr-entry").value);
        const stop = Number(document.getElementById("wf-tr-stop").value);
        if (!tid || !(entry > 0) || !(stop > 0)) return;
        const r = await fetch("/api/workflow/trades", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            symbol: st.symbol, trade_id: tid,
            side: document.getElementById("wf-tr-side").value,
            lots: Math.max(1, Number(document.getElementById("wf-tr-lots").value) || 1),
            entry_price: entry, stop_price: stop,
          }),
        });
        if (!r.ok) { st.postErr = `Save trade failed (HTTP ${r.status})`; render(); return; }
        st.postErr = null;
        loadAll();
      };
      mount.querySelectorAll(".wf-tr-close").forEach((b) => {
        b.onclick = async () => {
          const val = window.prompt(`Close ${b.dataset.tid} — enter net R result (e.g. 1.5 or -1.0):`, "0");
          if (val === null) return;
          const rNum = Number(val);
          if (!Number.isFinite(rNum)) return;
          const r = await fetch(`/api/workflow/trades/${encodeURIComponent(b.dataset.tid)}/close`, {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ symbol: st.symbol, r_result: rNum }),
          });
          if (!r.ok) { st.postErr = `Close trade failed (HTTP ${r.status})`; render(); return; }
          st.postErr = null;
          loadAll();
        };
      });
      const btn = document.getElementById("wf-calc-btn");
      if (btn) {
        btn.onclick = () => {
          st.calc.maxDd = Number(document.getElementById("wf-dd").value) || 100000;
          st.calc.stopPts = Number(document.getElementById("wf-stop").value) || 20;
          st.calc.instrument = document.getElementById("wf-inst").value || "FUT";
          const dEl = document.getElementById("wf-delta");
          if (dEl) st.calc.delta = Math.max(0.1, Math.min(1.0, Number(dEl.value) || 0.5));
          computeSizing();
        };
      }
      setTimeout(drawMCCone, 0);
    }
  }

  function renderNotifications() {
    const list = document.getElementById("wf-notif-list");
    const cnt = document.getElementById("wf-notif-count");
    if (!list) return;
    const items = st.notifications.filter(
      (n) => (st.sevFilter === "ALL" || n.severity === st.sevFilter) && (st.catFilter === "ALL" || n.category === st.catFilter)
    );
    if (cnt) cnt.textContent = String(items.length);
    if (!items.length) {
      list.innerHTML = `<div class="wf-sub" style="text-align:center;padding:18px 0">No notifications yet.</div>`;
      return;
    }
    list.innerHTML = items.map((n) => {
      const key = n.event_id || n.dedupe_key;
      const open = st.expandedKey === key;
      const ts = String(n.timestamp || "").slice(11, 19);
      return `<div class="wf-notif" data-key="${esc(key)}">
        <div class="wf-gate-head">
          <span><span class="wf-badge ${sevCls(n.severity)}">${esc(n.severity)}</span> <span class="wf-badge wf-mono">${esc(n.category)}</span></span>
          <span class="wf-mono">${esc(ts)}</span>
        </div>
        <div class="wf-notif-title">${esc(n.title)}</div>
        <div class="wf-notif-msg">${esc(n.message)}</div>
        ${open ? `<div class="wf-sub wf-mono" style="border-top:1px solid var(--line);padding-top:5px;margin-top:4px">
          <div>dedupe: ${esc(n.dedupe_key)}</div>
          ${n.kb_source ? `<div>KB: <a href="https://www.youtube.com/watch?v=${esc(n.kb_source)}" target="_blank" rel="noopener" style="color:var(--spark)">youtube:${esc(n.kb_source)}</a></div>` : ""}
        </div>` : ""}
      </div>`;
    }).join("");
    list.querySelectorAll("[data-key]").forEach((el) => {
      el.onclick = () => {
        st.expandedKey = st.expandedKey === el.dataset.key ? null : el.dataset.key;
        renderNotifications();
      };
    });
  }

  function render() {
    const root = document.getElementById("wf-root");
    if (!root || !st.data) return;
    const d = st.data;
    const futCls = isFutStale(d) ? "err" : "ok";
    const depthCls = d.depth_tier === "20L_MBP" ? "info" : "warn";
    const errBanner = st.postErr ? `<div class="wf-card wf-badge err" style="white-space:normal">${esc(st.postErr)}</div>` : "";

    root.innerHTML = `
      <div class="wf-card">
        <div class="wf-topbar">
          <div class="wf-sym-group">
            <span class="wf-badge info wf-mono" style="font-size:12px"><strong>${esc(d.symbol)}</strong> · ${esc(d.label || d.symbol)}</span>
            <span class="wf-badge">Lot ${d.lot_size} · ${d.has_weekly ? "Weekly" : "Monthly"}</span>
            <span class="wf-badge info wf-mono">${esc(d.sign_model)}</span>
            <span class="wf-badge warn">No Auto-Exec</span>
          </div>
          <div class="wf-badges">
            <span class="wf-badge ${futCls} wf-mono">${d.has_valid_futures ? `FUT ${d.basis >= 0 ? "+" : ""}${fmt(d.basis, 1)} · ${fmt(d.futures_feed_age_sec, 1)}s` : "FUT UNAVAILABLE"}</span>
            <span class="wf-badge ${depthCls} wf-mono">DEPTH: ${esc(d.depth_tier)}${d.depth_slice_count ? ` (${fmt(d.depth_slice_count, 0)})` : ""}</span>
            <button id="wf-refresh-btn" class="wf-btn">Refresh</button>
          </div>
        </div>
        <div class="wf-phase-ribbon">
          <div style="display:flex;flex-wrap:wrap;gap:5px">
            ${WF_PHASES.map(([id, lbl]) => `<span class="wf-badge ${d.phase === id ? "info" : ""}">${esc(lbl)}</span>`).join("")}
          </div>
          <span class="wf-sub">${esc(d.disclaimer)}</span>
        </div>
      </div>

      ${errBanner}
      ${renderGates(d)}

      <div class="wf-split">
        <div class="wf-main">
          <div class="wf-card wf-subtabs" style="padding:6px">
            ${[
              ["overview", "Overview · Radar & Plans"],
              ["auction", "Auction & Levels"],
              ["orderflow", "Order Flow & 3 Judges"],
              ["risk", "Exit Monitor & Risk"],
            ].map(([id, lbl]) => `<button class="wf-btn wf-sub-btn ${st.subview === id ? "active" : ""}" data-sub="${id}">${esc(lbl)}</button>`).join("")}
          </div>
          <div id="wf-subview"></div>
        </div>
        <aside class="wf-rail">
          <div class="wf-rail-head">
            <div class="wf-topbar">
              <div class="wf-title">Notification Log <span id="wf-notif-count" class="wf-badge wf-mono">0</span></div>
              <span id="wf-sse-status" class="wf-badge ${st.sseStatus === "SSE Live" ? "ok" : "warn"}">${esc(st.sseStatus)}</span>
            </div>
            <div class="wf-filters">
              <select id="wf-sev-filter" class="wf-select" style="flex:1">
                <option value="ALL">All Severities</option>
                ${["CRITICAL", "WARNING", "SIGNAL", "ACTIONABLE", "INFO"].map((s) => `<option value="${s}" ${st.sevFilter === s ? "selected" : ""}>${s}</option>`).join("")}
              </select>
              <select id="wf-cat-filter" class="wf-select" style="flex:1">
                <option value="ALL">All Categories</option>
                ${["RADAR", "REGIME", "LEVEL", "SETUP", "PITFALL", "EXIT", "RISK", "HEALTH", "SESSION"].map((c) => `<option value="${c}" ${st.catFilter === c ? "selected" : ""}>${c}</option>`).join("")}
              </select>
            </div>
          </div>
          <div id="wf-notif-list" class="wf-notif-list"></div>
        </aside>
      </div>`;

    root.querySelectorAll(".wf-sub-btn").forEach((b) => {
      b.onclick = () => { st.subview = b.dataset.sub; render(); };
    });
    const rbtn = document.getElementById("wf-refresh-btn");
    if (rbtn) rbtn.onclick = () => loadAll();
    const sf = document.getElementById("wf-sev-filter");
    const cf = document.getElementById("wf-cat-filter");
    if (sf) sf.onchange = () => { st.sevFilter = sf.value; renderNotifications(); };
    if (cf) cf.onchange = () => { st.catFilter = cf.value; renderNotifications(); };

    renderSubview();
    renderNotifications();
  }

  function _syncSymbolFromSidebar() {
    const sel = document.getElementById("index-select");
    const v = sel && sel.value ? sel.value.toUpperCase().trim() : "";
    if (v && ["NIFTY", "BANKNIFTY", "SENSEX"].includes(v)) st.symbol = v;
  }

  window.WorkflowTab = {
    activate() {
      st.active = true;
      _syncSymbolFromSidebar();
      st.sizing = null;
      loadAll();
      connectSSE();
      if (!st.pollTimer) st.pollTimer = setInterval(() => { if (st.active) loadAll(true); }, 15000);
    },
    deactivate() {
      st.active = false;
      disconnectSSE();
      if (st.pollTimer) { clearInterval(st.pollTimer); st.pollTimer = null; }
    },
    setSymbol(sym) {
      const next = String(sym || "").toUpperCase().replace("-FUT", "").trim();
      if (!["NIFTY", "BANKNIFTY", "SENSEX"].includes(next) || next === st.symbol) return;
      st.symbol = next;
      st.data = null;
      st.outcomes = null;
      st.notifications = [];
      st.seenSeqs = new Set();
      st.sizing = null;
      st.postErr = null;
      if (st.active) {
        connectSSE();
        loadAll();
      }
    },
  };

  // Defensive bootstrap when page opens directly on #workflow
  const _bootIfHash = () => {
    const pane = document.getElementById("tab-workflow");
    if ((window.location.hash === "#workflow" || window.location.hash === "#workflow-engine" || (pane && pane.classList.contains("active"))) && !st.active) {
      window.WorkflowTab.activate();
    }
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", _bootIfHash);
  else setTimeout(_bootIfHash, 0);
})();
