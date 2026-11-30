/**
 * Admin tab: Continuous Improvement panel. Talks to /api/admin/ci/*.
 *
 * Everything from the API is rendered with textContent (evidence and logs can hold arbitrary
 * text from prod). Approving shows the exact plan and its hash; the server refuses a stale hash.
 * Changes are refused by the prod server, so this panel is only live on the dev cockpit.
 */
(function () {
  "use strict";

  const API = "/api/admin/ci";
  let view = "backlog";
  let providersCache = null;

  function el(tag, attrs) {
    const node = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      if (k === "class") node.className = attrs[k];
      else if (k === "style") node.style.cssText = attrs[k];
      else if (k.indexOf("on") === 0) node.addEventListener(k.slice(2), attrs[k]);
      else node.setAttribute(k, attrs[k]);
    });
    const add = function (c) {
      if (c == null || c === false) return;
      if (Array.isArray(c)) { c.forEach(add); return; }
      node.appendChild(typeof c === "string" || typeof c === "number" ? document.createTextNode(String(c)) : c);
    };
    for (let i = 2; i < arguments.length; i++) add(arguments[i]);
    return node;
  }

  function clear(node) { while (node && node.firstChild) node.removeChild(node.firstChild); }
  function $(id) { return document.getElementById(id); }
  function active() { const p = $("tab-admin"); return Boolean(p && p.classList.contains("active")); }

  async function call(path, method, body) {
    const res = await fetch(API + path, {
      method: method || "GET",
      headers: body ? { "Content-Type": "application/json" } : {},
      body: body ? JSON.stringify(body) : undefined,
    });
    let data = null;
    try { data = await res.json(); } catch (e) { data = null; }
    if (!res.ok) {
      const err = new Error((data && data.detail) || ("HTTP " + res.status));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  function operator() {
    let name = window.localStorage.getItem("ci_operator") || "";
    if (!name) {
      name = (window.prompt("Your name (recorded on every decision you make here):") || "").trim();
      if (name) window.localStorage.setItem("ci_operator", name);
    }
    return name;
  }

  function note(msg, bad) {
    const n = $("ci-note");
    if (!n) return;
    n.textContent = msg;
    n.style.color = bad ? "var(--stop)" : "var(--ink-mute)";
  }

  function sev(s) {
    const color = { P0: "var(--stop)", P1: "var(--stop)", P2: "var(--warn, #d9a400)", P3: "var(--ink-mute)" }[s];
    return el("b", { style: "color:" + (color || "inherit") }, s);
  }

  function table(head, rows) {
    return el("table", { class: "admin-table" },
      el("thead", {}, el("tr", {}, head.map(function (h) { return el("th", {}, h); }))),
      el("tbody", {}, rows));
  }

  function cell(v) { return el("td", {}, v == null || v === "" ? "—" : v); }

  // ---------------------------------------------------------------- header, banner, overview

  async function paintOverview() {
    const o = await call("/overview");
    const st = $("ci-state");
    if (st) {
      const c = o.control || {};
      st.textContent = c.paused ? "PAUSED by " + c.by + " since " + String(c.since || "").slice(0, 16) : "running";
      st.style.color = c.paused ? "var(--stop)" : "var(--go)";
    }
    const pause = $("ci-pause");
    if (pause) pause.textContent = (o.control || {}).paused ? "Resume agent" : "Pause agent";
    const b = o.backlog || {};
    const sum = $("ci-summary");
    if (sum) {
      sum.textContent = "needs plan " + (b.needs_plan || 0) + " · awaiting your approval " + (b.needs_approval || 0)
        + " · ready to promote " + (b.ready_for_promote || 0) + " · unacked alerts " + (o.inbox_unacked || 0);
    }
    const ban = $("ci-banner");
    if (ban) {
      clear(ban);
      (o.banner || []).forEach(function (a) {
        ban.appendChild(el("div", { style: "padding:6px 8px;margin:4px 0;border:1px solid var(--stop);border-radius:6px" },
          sev(a.severity), " ", el("b", {}, a.title), " ", el("span", { style: "color:var(--ink-mute)" }, a.body),
          " ", el("button", { class: "btn btn-secondary", style: "margin-left:8px", onclick: function () { ack(a.notif_id); } }, "Ack")));
      });
      if (o.banner_count > (o.banner || []).length) ban.appendChild(el("div", {}, "+" + (o.banner_count - o.banner.length) + " more in Notifications"));
    }
  }

  async function ack(id) {
    const name = operator();
    if (!name) return;
    try { await call("/notifications/" + id + "/ack", "POST", { operator: name }); } catch (e) { note(e.message, true); }
    refresh();
  }

  async function togglePause() {
    const name = operator();
    if (!name) return;
    try {
      const o = await call("/overview");
      if ((o.control || {}).paused) await call("/resume", "POST", { operator: name });
      else {
        const reason = window.prompt("Reason for pausing the planner and fixer (the monitor keeps running):") || "";
        await call("/pause", "POST", { operator: name, reason: reason });
      }
      note("");
    } catch (e) { note(e.message, true); }
    refresh();
  }

  // ---------------------------------------------------------------- backlog

  async function showBacklog(body) {
    const d = await call("/backlog");
    const rows = d.items.map(function (it) {
      return el("tr", { style: "cursor:pointer", onclick: function () { openItem(it.id); } },
        cell(it.id), el("td", {}, sev(it.severity)), cell(it.status), cell(it.workflow), cell(it.title),
        cell("x" + it.occurrence_count), cell(it.last_seen));
    });
    body.appendChild(rows.length
      ? table(["ID", "Sev", "Status", "Workflow", "Title", "Seen", "Last"], rows)
      : el("p", { style: "color:var(--ink-mute)" }, "The backlog is empty."));
  }

  function field(label, value) {
    return el("div", { style: "margin:6px 0" }, el("small", { style: "color:var(--ink-mute)" }, label),
      el("div", { style: "white-space:pre-wrap;font-family:var(--mono);font-size:0.74rem" }, value == null || value === "" ? "—" : value));
  }

  async function openItem(id) {
    const host = $("ci-detail");
    clear(host);
    let it;
    try { it = await call("/backlog/" + encodeURIComponent(id)); } catch (e) { note(e.message, true); return; }
    const wrap = el("div", { class: "ci-detail" });
    wrap.appendChild(el("h4", { class: "admin-obs-h" }, it.id + " · " + it.status + " · " + it.title));
    wrap.appendChild(field("Workflow / category / seen", it.workflow + " / " + it.category + " / x" + it.occurrence_count
      + " (" + it.first_seen + " to " + it.last_seen + ")"));
    if (it.plan_hash) {
      wrap.appendChild(field("Root cause", it.root_cause));
      wrap.appendChild(field("Fix plan", it.fix_plan));
      wrap.appendChild(field("Test plan", it.test_plan));
      wrap.appendChild(field("Target files (max diff " + it.max_diff_lines + " lines)", (it.target_files || []).join("\n")));
      wrap.appendChild(field("Success metric", JSON.stringify(it.success_metric)));
      wrap.appendChild(field("plan_hash (planner " + it.planner_provider + "/" + it.planner_model + ")", it.plan_hash));
    }
    if (it.approved_by) wrap.appendChild(field("Approved", it.approved_by + " at " + it.approved_at + " for " + it.fixer_provider + "/" + it.fixer_model));
    if (it.fix_branch) wrap.appendChild(field("Fix branch", it.fix_branch + "\n" + (it.diff_summary || "")));
    if (it.apply) wrap.appendChild(field("Last apply", it.apply.running ? "running..." : JSON.stringify(it.apply.outcome, null, 2)));
    wrap.appendChild(field("Evidence", it.evidence.map(function (e) { return e.session_date + "  " + JSON.stringify(e.evidence); }).join("\n")));
    wrap.appendChild(field("History", it.transitions.map(function (t) {
      return t.at + "  " + t.from_status + " -> " + t.to_status + "  (" + t.actor_name + ") " + (t.note || "");
    }).join("\n")));
    wrap.appendChild(actions(it));
    host.appendChild(wrap);
    host.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }

  function btn(label, fn, primary) {
    return el("button", { class: "btn " + (primary ? "btn-primary" : "btn-secondary"), style: "margin-right:6px", onclick: fn }, label);
  }

  function actions(it) {
    const bar = el("div", { style: "margin-top:10px" });
    const decide = function (action, extra, ask) {
      return async function () {
        const name = operator();
        if (!name) return;
        if (ask && !window.confirm(ask)) return;
        try {
          await call("/backlog/" + it.id + "/decision/" + action, "POST", Object.assign({ operator: name }, extra || {}));
          note(it.id + ": " + action + " recorded for " + name);
        } catch (e) { note(e.message, true); }
        refresh();
        openItem(it.id);
      };
    };
    const s = it.status;
    const inlineNote = el("span", { style: "margin-left:8px;font-size:0.76rem;color:var(--ink-mute)" }, "");
    if (s === "PROPOSED" || s === "FIX_FAILED" || s === "NOT_EFFECTIVE" || s === "REGRESSION" || s === "PLANNED") {
      const label = s === "PLANNED" ? "Re-plan" : "Draft plan";
      const planBtn = btn(label, async function () {
        if (planBtn.disabled) return;
        planBtn.disabled = true;
        planBtn.textContent = "Drafting plan…";
        const msg = "Drafting plan for " + it.id + " (this takes ~30-90s with Cursor, longer with Ollama)…";
        inlineNote.style.color = "var(--ink-mute)";
        inlineNote.textContent = msg;
        note(msg);
        try {
          const r = await call("/backlog/" + it.id + "/plan", "POST", {});
          const done = r.ok ? "Plan stored via " + r.provider + "/" + r.model : "Planner failed: " + r.error;
          inlineNote.style.color = r.ok ? "var(--go)" : "var(--stop)";
          inlineNote.textContent = done;
          note(done, !r.ok);
        } catch (e) {
          inlineNote.style.color = "var(--stop)";
          inlineNote.textContent = e.message;
          note(e.message, true);
        } finally {
          planBtn.disabled = false;
          planBtn.textContent = label;
        }
        refresh();
        openItem(it.id);
      });
      bar.appendChild(planBtn);
    }
    if (s === "PLANNED" && it.approvable) bar.appendChild(btn("Review and approve…", function () { approveDialog(it); }, true));
    if (s === "APPROVED") {
      bar.appendChild(btn("Apply the approved fix", async function () {
        if (!window.confirm("Create worktree ci-fix/" + it.id + " and run " + it.fixer_provider + "/" + it.fixer_model + "? Nothing reaches prod.")) return;
        try {
          const r = await call("/backlog/" + it.id + "/apply", "POST", { plan_hash: it.plan_hash });
          if (r.running) note("Fix is running; this page updates when it finishes.");
          else note((r.outcome.ok ? "OK: " : "Not applied: ") + r.outcome.message, !r.outcome.ok);
        } catch (e) { note(e.message, true); }
        refresh();
        openItem(it.id);
      }, true));
      bar.appendChild(btn("Withdraw approval", decide("withdraw", {}, "Withdraw this approval?")));
    }
    if (s === "APPLYING") bar.appendChild(btn("Verify", async function () {
      try { await call("/backlog/" + it.id + "/apply", "POST", { plan_hash: it.plan_hash, verify: true }); note("Verify started"); } catch (e) { note(e.message, true); }
      refresh();
    }));
    if (s === "READY_FOR_PROMOTE") {
      bar.appendChild(el("p", { style: "color:var(--ink-mute)" }, "Review the branch, merge it into dev, then run scripts/promote.sh yourself. This panel never promotes."));
      bar.appendChild(btn("Record: I promoted it", function () {
        const tag = (window.prompt("Release tag you promoted (for example v5.3.177):") || "").trim();
        if (tag) decide("promoted", { tag: tag })();
      }, true));
    }
    if (s === "PROPOSED" || s === "PLANNED") {
      bar.appendChild(btn("Defer", decide("defer", { note: "deferred from Admin" })));
      bar.appendChild(btn("Reject", decide("reject", { note: "rejected from Admin" }, "Reject this item?")));
    }
    if (s === "DEFERRED" || s === "REJECTED") bar.appendChild(btn("Reopen", decide("reopen", {})));
    if (s === "FIX_FAILED" || s === "READY_FOR_PROMOTE") bar.appendChild(btn("Clean up worktree", async function () {
      try { const r = await call("/backlog/" + it.id + "/cleanup", "POST", {}); note(r.message); } catch (e) { note(e.message, true); }
    }));
    bar.appendChild(inlineNote);
    return bar;
  }

  async function approveDialog(it) {
    if (!providersCache) { try { providersCache = await call("/providers"); } catch (e) { providersCache = { roles: {} }; } }
    const fx = (providersCache.roles || {}).fixer || {};
    const prov = el("input", { class: "form-control", value: fx.provider || "manual" });
    const model = el("input", { class: "form-control", value: fx.model || "" });
    const read = el("input", { type: "checkbox" });
    const go = el("button", { class: "btn btn-primary", disabled: "disabled" }, "Approve this exact plan");
    read.addEventListener("change", function () { if (read.checked) go.removeAttribute("disabled"); else go.setAttribute("disabled", "disabled"); });
    const close = function () { const m = $("ci-modal"); if (m) m.remove(); };
    go.addEventListener("click", async function () {
      const name = operator();
      if (!name) return;
      try {
        await call("/backlog/" + it.id + "/decision/approve", "POST",
          { operator: name, plan_hash: it.plan_hash, fixer_provider: prov.value.trim(), fixer_model: model.value.trim() });
        note(it.id + " approved by " + name + ". Apply it when ready.");
        close();
        refresh();
        openItem(it.id);
      } catch (e) { note(e.message, true); }
    });
    const box = el("div", { class: "ci-modal-box" },
      el("h3", {}, "Approve " + it.id),
      field("Title", it.title), field("Fix plan", it.fix_plan), field("Test plan", it.test_plan),
      field("Target files (the fix may touch only these; max " + it.max_diff_lines + " diff lines)", (it.target_files || []).join("\n")),
      field("plan_hash (the server refuses if the plan changed)", it.plan_hash),
      el("div", { style: "margin:6px 0" }, el("small", {}, "Fixer provider / model (bound to this approval; no fallback)"), prov, model),
      el("label", {}, read, " I read this plan. Approving lets the fixer edit the dev worktree only; promotion stays mine."),
      el("div", { style: "margin-top:10px" }, go, btn("Cancel", close)));
    close();
    document.body.appendChild(el("div", { id: "ci-modal", class: "ci-modal" }, box));
  }

  // ---------------------------------------------------------------- evaluations

  async function showEvals(body) {
    const d = await call("/evals");
    const rows = d.evals.map(function (e) {
      return el("tr", { style: "cursor:pointer", onclick: function () { openEval(e.session_date); } },
        cell(e.session_date), cell(e.overall), cell(JSON.stringify(e.counts)), cell(e.prod_tag), cell(e.report_path));
    });
    body.appendChild(el("div", { style: "margin-bottom:8px" },
      btn("Evaluate a date (dry run)", function () { runEval(true); }), btn("Evaluate and store", function () { runEval(false); })));
    body.appendChild(rows.length ? table(["Session", "Overall", "Counts", "Prod tag", "Report"], rows)
      : el("p", { style: "color:var(--ink-mute)" }, "No evaluations stored yet."));
  }

  async function runEval(dry) {
    const day = (window.prompt("Session date (YYYY-MM-DD):") || "").trim();
    if (!day) return;
    try {
      const r = await call("/evals/run", "POST", { session_date: day, dry_run: dry });
      note(day + ": " + r.overall + ", " + r.findings + " finding(s)" + (dry ? " (dry run, nothing stored)" : ""));
    } catch (e) { note(e.message, true); }
    refresh();
  }

  async function openEval(day) {
    const host = $("ci-detail");
    clear(host);
    try {
      const d = await call("/evals/" + day);
      host.appendChild(el("h4", { class: "admin-obs-h" }, "Evaluation " + day));
      host.appendChild(table(["Workflow", "Verdict", "Notes", "Findings"], d.workflows.map(function (w) {
        return el("tr", {}, cell(w.workflow), cell(w.verdict), cell((w.notes || []).join(" | ")),
          cell((w.findings || []).map(function (f) { return f.title; }).join(" | ")));
      })));
    } catch (e) { note(e.message, true); }
  }

  // ---------------------------------------------------------------- weekly

  async function showWeekly(body) {
    const d = await call("/weekly");
    body.appendChild(el("div", { style: "margin-bottom:8px" }, btn("Generate last full week", async function () {
      note("Generating (the narrative may call the narrator model)...");
      try { const r = await call("/weekly/run", "POST", {}); note("Draft " + r.week + " built (" + r.source + " narrative)"); } catch (e) { note(e.message, true); }
      refresh();
    })));
    const rows = d.reports.map(function (r) {
      return el("tr", { style: "cursor:pointer", onclick: function () { openWeek(r.week); } },
        cell(r.week), cell(r.status), cell(r.reviewed_by), cell(r.narrative_source), cell(r.generated_at));
    });
    body.appendChild(rows.length ? table(["Week", "Status", "Reviewed by", "Narrative", "Generated"], rows)
      : el("p", { style: "color:var(--ink-mute)" }, "No weekly postmortems yet."));
  }

  async function openWeek(week) {
    const host = $("ci-detail");
    clear(host);
    try {
      const r = await call("/weekly/" + week);
      host.appendChild(el("h4", { class: "admin-obs-h" }, "Postmortem " + week + " · " + r.status));
      host.appendChild(field("Narrative (" + r.narrative_source + ")", r.narrative));
      const f = r.facts || {};
      host.appendChild(field("Reliability", JSON.stringify(f.reliability, null, 2)));
      host.appendChild(field("Not measured", JSON.stringify(f.not_measured || [], null, 2)));
      if (r.status !== "REVIEWED") {
        host.appendChild(btn("Mark reviewed (activates complete lessons)", async function () {
          const name = operator();
          if (!name) return;
          try { const x = await call("/weekly/" + week + "/review", "POST", { operator: name }); note("Reviewed; " + (x.lessons_activated || []).length + " lesson(s) activated"); } catch (e) { note(e.message, true); }
          refresh();
          openWeek(week);
        }, true));
      }
    } catch (e) { note(e.message, true); }
  }

  // ---------------------------------------------------------------- notifications

  async function showNotifications(body) {
    const d = await call("/notifications");
    body.appendChild(el("div", { style: "margin-bottom:8px" }, btn("Send test alert", async function () {
      try { await call("/notifications/test", "POST", {}); note("Test alert sent through every channel"); } catch (e) { note(e.message, true); }
      refresh();
    })));
    const rows = d.notifications.map(function (n) {
      return el("tr", {}, cell(n.created_at), el("td", {}, sev(n.severity)), cell(n.title), cell(n.body),
        el("td", {}, n.acked_at ? "acked by " + n.acked_by : (n.suppressed_reason ? "held: " + n.suppressed_reason
          : btn("Ack", function () { ack(n.notif_id); }))));
    });
    body.appendChild(rows.length ? table(["At", "Sev", "Title", "Body", "State"], rows)
      : el("p", { style: "color:var(--ink-mute)" }, "The inbox is empty."));
  }

  // ---------------------------------------------------------------- ops excellence and providers

  async function showOps(body) {
    const o = await call("/ops-excellence");
    const sc = o.scorecard || {};
    if (sc.pillars) {
      body.appendChild(table(["Pillar", "Status", "Detail"], Object.keys(sc.pillars).map(function (k) {
        return el("tr", {}, cell(k), cell(sc.pillars[k].status), cell(sc.pillars[k].detail));
      })));
    }
    ["backups", "disk", "drills", "dora", "agent_quality", "missing_runbooks"].forEach(function (k) {
      body.appendChild(field(k, JSON.stringify(o[k], null, 2)));
    });
  }

  async function showProviders(body) {
    providersCache = null;
    const d = await call("/providers?healthcheck=true");
    body.appendChild(field("allow_remote", String(d.allow_remote)));
    body.appendChild(table(["Role", "Provider / model", "Fallback", "Cap/week", "Health"], Object.keys(d.roles).map(function (r) {
      const x = d.roles[r];
      return el("tr", {}, cell(r), cell(x.provider + "/" + x.model), cell((x.fallback || []).join(", ")), cell(x.max_calls_per_week || "none"),
        cell(Object.keys(x.health || {}).map(function (n) { return n + ": " + (x.health[n].ok ? "OK" : "UNAVAILABLE") + " (" + x.health[n].detail + ")"; }).join("\n")));
    })));
  }

  const VIEWS = {
    backlog: showBacklog, evals: showEvals, weekly: showWeekly, notifications: showNotifications,
    ops: showOps, providers: showProviders,
  };

  async function paintView() {
    const body = $("ci-body");
    if (!body) return;
    const next = el("div", {});
    try { await VIEWS[view](next); } catch (e) { next.appendChild(el("p", { style: "color:var(--stop)" }, e.message)); }
    clear(body);
    body.appendChild(next);
  }

  function refresh() {
    if (!$("ci-panel")) return;
    paintOverview().catch(function (e) { note("Overview: " + e.message, true); });
    paintView();
  }

  function bind() {
    const tabs = $("ci-tabs");
    if (!tabs || tabs._bound) return;
    tabs._bound = true;
    tabs.querySelectorAll("button").forEach(function (b) {
      b.addEventListener("click", function () {
        view = b.getAttribute("data-view");
        tabs.querySelectorAll("button").forEach(function (x) { x.classList.toggle("is-active", x === b); });
        clear($("ci-detail"));
        paintView();
      });
    });
    const pause = $("ci-pause");
    if (pause) pause.addEventListener("click", togglePause);
    refresh();
    window.setInterval(function () { if (active() && !document.hidden) paintOverview().catch(function () {}); }, 30000);
    const tabBtn = $("tab-btn-admin");
    if (tabBtn) tabBtn.addEventListener("click", function () { window.setTimeout(refresh, 50); });
  }

  window.refreshCI = refresh;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind);
  else bind();
})();
