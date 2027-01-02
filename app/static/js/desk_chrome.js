/**
 * Desk chrome: hamburger, command palette, Desk widgets.
 * Does not wrap switchTab. No fetches. Corrupt layout cannot blank Desk.
 */
(function () {
  "use strict";

  const LAYOUT_KEY = "cubera_desk_layout_v2";
  const FLOW_LAYOUT_KEY = "cubera_flow_layout";
  const FLOW_WIDGETS = [
    { id: "ob", el: "#orderbook-heatmap-card", label: "Orderbook", hide: true, size: true, shown: true, span: 6 },
    { id: "fp", el: "#footprint-5m-card", label: "Footprint", hide: true, size: true, shown: true, span: 6 },
    { id: "ofi", el: "#orderflow-insights-card", label: "OrderFlow levels", hide: true, size: false, shown: true, span: 6 },
    { id: "shm", el: "#strike-heatmap-card", label: "Strike heatmap", hide: true, size: true, shown: true, span: 6 },
  ];
  const WIDGETS = [
    { id: "alert", el: "#cockpit-alert-tape", label: "Alert tape", hide: true, shown: true, span: 5 },
    { id: "go", el: "#go-firing-lane", label: "Decisive GO", hide: true, shown: true, span: 7 },
    { id: "wallpath", el: "#wall-expiry-spark", label: "Wall path", hide: true, shown: true, span: 12 },
    { id: "session", el: "#session-desk", label: "Session map", hide: true, shown: true, span: 12 },
    { id: "expiry", el: "#tab-expiry", label: "Expiry desk", hide: true, shown: true, span: 12 },
    { id: "structural", el: "#structural-map-card", label: "Structural map", hide: true, shown: true, span: 12 },
    { id: "chart", el: "#cockpit-tv-card", label: "GEX canvas", hide: true, size: true, shown: true, span: 12 },
    { id: "confluence", el: "#direction-confluence", label: "Confluence", hide: true, shown: true, span: 4 },
    { id: "path", el: "#card-choppiness", label: "How price moved", hide: true, shown: false, span: 6 },
    { id: "flowjump", el: "#cockpit-orderflow-tape", label: "Flow jump", hide: true, shown: false, span: 6 },
    { id: "sr", el: "#strike-sr-card", label: "Strike S/R", hide: true, shown: true, span: 8 },
    { id: "jump", el: "#desk-rec-jump", label: "Setups jump", hide: true, shown: true, span: 12 },
    { id: "ask", el: "#session-qa-panel", label: "Ask", hide: true, shown: false, span: 6 },
    { id: "voice", el: "#cockpit-comm-mini", label: "Commentary", hide: true, shown: false, span: 6 },
    { id: "mtm", el: "#cockpit-mtm-card", label: "MTM", hide: true, shown: false, span: 6 },
  ];

  const TITLES = {
    "tab-cockpit": { useIndex: true, first: "", serif: "desk" },
    "tab-workflow": { useIndex: false, first: "Workflow", serif: "engine" },
    "tab-recommendations": { useIndex: false, first: "GO", serif: "desk" },
    "tab-sentinel": { useIndex: false, first: "Order", serif: "tape" },
    "tab-target-engine": { useIndex: false, first: "Target", serif: "engine" },
    "tab-analytics": { useIndex: false, first: "Chain", serif: "book" },
    "tab-market-intel": { useIndex: false, first: "Market", serif: "intel" },
    "tab-commentary": { useIndex: false, first: "Session", serif: "voice" },
    "tab-journal": { useIndex: false, first: "Paper", serif: "book" },
    "tab-scorecard": { useIndex: false, first: "Paper", serif: "book" },
    "tab-efficiency": { useIndex: false, first: "Signal", serif: "review" },
    "tab-reports": { useIndex: false, first: "Signal", serif: "review" },
    "tab-ops": { useIndex: false, first: "System", serif: "desk" },
    "tab-admin": { useIndex: false, first: "System", serif: "desk" },
  };

  const EYE = {
    "tab-cockpit": "01 · Desk · book first · short_call_short_put",
    "tab-workflow": "01B · Workflow · 4-gate decision support · you confirm",
    "tab-recommendations": "02 · GO Desk · paper only · you confirm",
    "tab-sentinel": "03 · Flow · microstructure",
    "tab-target-engine": "04 · Targets · horizon and path, not a GO",
    "tab-analytics": "05 · Chain · options analytics",
    "tab-market-intel": "06 · Intel · macro and sectors",
    "tab-commentary": "07 · Voice · session narrative",
    "tab-journal": "08 · Book · paper journal",
    "tab-scorecard": "08 · Book · scorecard",
    "tab-efficiency": "09 · Review · efficiency and reports",
    "tab-reports": "09 · Review · reports",
    "tab-ops": "10 · System · ops and admin",
    "tab-admin": "10 · System · admin",
  };

  function widgetNode(spec) {
    return document.querySelector(spec.el);
  }

  const MIN_SPAN = 3;
  const MIN_HEIGHT = 72;

  function clampSpan(n) {
    const v = Number(n);
    if (!Number.isFinite(v)) return 6;
    return Math.max(MIN_SPAN, Math.min(12, Math.round(v)));
  }

  function hostMetrics(node) {
    const host = node.parentElement;
    const hostW = host ? host.getBoundingClientRect().width : node.getBoundingClientRect().width;
    const gap = host ? (parseFloat(getComputedStyle(host).columnGap || getComputedStyle(host).gap) || 0) : 8;
    const col = (hostW - gap * 11) / 12;
    return { host, hostW, gap, col };
  }

  function spanWidth(span, metrics) {
    const n = clampSpan(span);
    return n * metrics.col + Math.max(0, n - 1) * metrics.gap;
  }

  function snapSpanFromWidth(width, metrics) {
    const unit = metrics.col + metrics.gap;
    if (!(unit > 0)) return 6;
    return clampSpan((width + metrics.gap) / unit);
  }

  function orderFromHost(host, readFn) {
    const next = readFn();
    const seen = [...host.children]
      .map((el) => el.getAttribute && el.getAttribute("data-desk-widget"))
      .filter(Boolean);
    next.order = seen.concat(next.order.filter((id) => !seen.includes(id)));
    return next;
  }

  function nearestWidget(host, x, y, skip) {
    let best = null;
    let bestDist = Infinity;
    [...host.children].forEach((el) => {
      if (el === skip || el.hidden || el.classList.contains("desk-widget-placeholder")) return;
      if (!el.getAttribute("data-desk-widget")) return;
      const r = el.getBoundingClientRect();
      if (r.width < 2 || r.height < 2) return;
      const cx = Math.min(Math.max(x, r.left), r.right);
      const cy = Math.min(Math.max(y, r.top), r.bottom);
      const dist = Math.hypot(x - cx, y - cy);
      if (dist < bestDist) {
        bestDist = dist;
        best = el;
      }
    });
    return best;
  }

  function placePlaceholder(ph, target, node) {
    if (!ph || !target || !node || !target.parentElement) return;
    const after = !!(node.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_FOLLOWING);
    const host = target.parentElement;
    if (after) {
      if (ph !== target.nextSibling) host.insertBefore(ph, target.nextSibling);
    } else if (ph !== target) {
      host.insertBefore(ph, target);
    }
  }

  function autoScrollBoard(ev) {
    const scroller = document.getElementById("main-viewport");
    if (!scroller) return;
    const r = scroller.getBoundingClientRect();
    if (ev.clientY < r.top + 48) scroller.scrollTop -= 22;
    else if (ev.clientY > r.bottom - 48) scroller.scrollTop += 22;
  }

  function clearWidgetInline(node) {
    node.style.width = "";
    node.style.maxWidth = "";
    node.style.justifySelf = "";
    node.style.position = "";
    node.style.left = "";
    node.style.top = "";
    node.style.zIndex = "";
    node.style.pointerEvents = "";
  }

  function defaultSpanMap(list) {
    const span = {};
    list.forEach((w) => { span[w.id] = w.span || 6; });
    return span;
  }

  function defaultHeightMap(list) {
    const height = {};
    list.forEach((w) => { if (w.height) height[w.id] = w.height; });
    return height;
  }

  function defaultLayout() {
    return {
      order: WIDGETS.map((w) => w.id),
      hidden: WIDGETS.filter((w) => !w.shown).map((w) => w.id),
      size: { chart: "m" },
      span: defaultSpanMap(WIDGETS),
      height: defaultHeightMap(WIDGETS),
    };
  }

  function readLayout() {
    try {
      const raw = localStorage.getItem(LAYOUT_KEY);
      if (!raw) return defaultLayout();
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") return defaultLayout();
      const ids = new Set(WIDGETS.map((w) => w.id));
      let order = Array.isArray(parsed.order) ? parsed.order.filter((id) => ids.has(id)) : [];
      if (!parsed.span || typeof parsed.span !== "object" || order.indexOf("alert") < 0 || order.indexOf("session") < 0) {
        return defaultLayout();
      }
      WIDGETS.forEach((w) => {
        if (!order.includes(w.id)) order.push(w.id);
      });
      const hidden = Array.isArray(parsed.hidden) ? parsed.hidden.filter((id) => ids.has(id)) : defaultLayout().hidden;
      const size = parsed.size && typeof parsed.size === "object" ? parsed.size : { chart: "m" };
      const span = Object.assign(defaultSpanMap(WIDGETS), parsed.span && typeof parsed.span === "object" ? parsed.span : {});
      const height = Object.assign(defaultHeightMap(WIDGETS), parsed.height && typeof parsed.height === "object" ? parsed.height : {});
      Object.keys(span).forEach((id) => { span[id] = clampSpan(span[id]); });
      return { order, hidden, size, span, height };
    } catch (e) {
      try { localStorage.removeItem(LAYOUT_KEY); } catch (err) { }
      return defaultLayout();
    }
  }

  function saveLayout(layout) {
    try { localStorage.setItem(LAYOUT_KEY, JSON.stringify(layout)); } catch (e) { }
  }

  function assembleDeskBoard() {
    const host = document.getElementById("desk-widgets");
    if (!host) return;
    WIDGETS.forEach((spec) => {
      const node = widgetNode(spec);
      if (node) host.appendChild(node);
    });
    const row = document.getElementById("desk-alert-go-row");
    if (row && !row.children.length) row.hidden = true;
    const store = document.getElementById("desk-widget-store");
    if (store && !store.children.length) store.hidden = true;
  }

  function applyBox(node, spec, layout) {
    const span = clampSpan((layout.span && layout.span[spec.id]) || spec.span || 6);
    node.style.setProperty("--span", String(span));
    node.dataset.span = String(span);
    const h = layout.height && layout.height[spec.id];
    clearWidgetInline(node);
    node.classList.remove("dragging", "resizing", "drop-target");
    if (h) {
      node.style.height = Math.max(MIN_HEIGHT, Math.round(h)) + "px";
      node.style.overflow = "auto";
    } else {
      node.style.height = "";
      node.style.overflow = "";
    }
  }

  function applyLayout(layout) {
    const host = document.getElementById("desk-widgets");
    if (!host) return;
    layout.order.forEach((id) => {
      const spec = WIDGETS.find((w) => w.id === id);
      const node = spec && widgetNode(spec);
      if (node) host.appendChild(node);
    });
    WIDGETS.forEach((spec) => {
      const node = widgetNode(spec);
      if (!node) return;
      node.classList.add("desk-widget");
      node.setAttribute("data-desk-widget", spec.id);
      node.hidden = layout.hidden.includes(spec.id);
      if (spec.size) {
        node.classList.remove("size-s", "size-m", "size-l");
        const sz = layout.size[spec.id] || "m";
        node.classList.add("size-" + sz);
      }
      applyBox(node, spec, layout);
    });
    renderTray(layout);
  }

  function renderTray(layout) {
    const tray = document.getElementById("desk-widget-tray");
    if (!tray) return;
    tray.innerHTML = "";
    WIDGETS.filter((w) => w.hide).forEach((spec) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip";
      btn.textContent = spec.label;
      const on = !layout.hidden.includes(spec.id);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
      btn.addEventListener("click", () => {
        const next = readLayout();
        if (next.hidden.includes(spec.id)) next.hidden = next.hidden.filter((id) => id !== spec.id);
        else next.hidden.push(spec.id);
        saveLayout(next);
        applyLayout(next);
      });
      tray.appendChild(btn);
    });
  }

  function bindResize(node, spec, readFn, saveFn, applyFn) {
    if (node.querySelector(":scope > .desk-resize")) return;
    const handle = document.createElement("button");
    handle.type = "button";
    handle.className = "desk-resize";
    handle.title = "Drag to resize";
    handle.setAttribute("aria-label", "Resize " + spec.label);
    handle.setAttribute("draggable", "false");
    handle.addEventListener("dragstart", (e) => e.preventDefault());
    node.appendChild(handle);
    handle.addEventListener("pointerdown", (e) => {
      e.preventDefault();
      e.stopPropagation();
      const startX = e.clientX;
      const startY = e.clientY;
      const startW = node.getBoundingClientRect().width;
      const startH = node.getBoundingClientRect().height;
      const metrics = hostMetrics(node);
      const minW = spanWidth(MIN_SPAN, metrics);
      let lastH = startH;
      node.classList.add("resizing");
      document.body.classList.add("desk-widget-resizing");
      try { handle.setPointerCapture(e.pointerId); } catch (err) { }
      const move = (ev) => {
        ev.preventDefault();
        const nextW = Math.max(minW, Math.min(metrics.hostW, startW + (ev.clientX - startX)));
        lastH = Math.max(MIN_HEIGHT, Math.round(startH + (ev.clientY - startY)));
        node.style.width = Math.round(nextW) + "px";
        node.style.maxWidth = Math.round(metrics.hostW) + "px";
        node.style.justifySelf = "start";
        node.style.height = lastH + "px";
        node.style.overflow = "auto";
        node.style.zIndex = "6";
        if (spec.id === "chart" && window.setCockpitChartHeight) {
          window.setCockpitChartHeight(Math.max(220, lastH - 80));
        }
      };
      const up = () => {
        try { handle.releasePointerCapture(e.pointerId); } catch (err) { }
        document.removeEventListener("pointermove", move);
        document.removeEventListener("pointerup", up);
        document.removeEventListener("pointercancel", up);
        node.classList.remove("resizing");
        document.body.classList.remove("desk-widget-resizing");
        const next = readFn();
        next.span = next.span || {};
        next.height = next.height || {};
        next.span[spec.id] = snapSpanFromWidth(node.getBoundingClientRect().width, metrics);
        next.height[spec.id] = lastH;
        saveFn(next);
        applyFn(next);
      };
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", up);
      document.addEventListener("pointercancel", up);
    });
  }

  function bindPointerMove(node, spec, readFn, saveFn, applyFn) {
    const head = node.querySelector(":scope > .desk-widget-head");
    if (!head || head.dataset.pointerMove === "1") return;
    head.dataset.pointerMove = "1";
    head.setAttribute("draggable", "false");
    head.addEventListener("dragstart", (e) => e.preventDefault());
    head.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      if (e.target.closest("button:not(.desk-drag)")) return;
      e.preventDefault();
      const startX = e.clientX;
      const startY = e.clientY;
      let moved = false;
      let ph = null;
      let startLeft = 0;
      let startTop = 0;
      let startW = 0;
      let startH = 0;
      try { head.setPointerCapture(e.pointerId); } catch (err) { }
      const clearMarks = (host) => {
        if (!host) return;
        host.querySelectorAll(".drop-target").forEach((el) => el.classList.remove("drop-target"));
      };
      const move = (ev) => {
        if (!moved && Math.hypot(ev.clientX - startX, ev.clientY - startY) < 4) return;
        const host = (ph && ph.parentElement) || node.parentElement;
        if (!host) return;
        if (!moved) {
          moved = true;
          const rect = node.getBoundingClientRect();
          startLeft = rect.left;
          startTop = rect.top;
          startW = rect.width;
          startH = rect.height;
          ph = document.createElement("div");
          ph.className = "desk-widget-placeholder";
          ph.style.setProperty("--span", node.dataset.span || "6");
          ph.style.height = Math.round(startH) + "px";
          host.insertBefore(ph, node);
          node.classList.add("dragging");
          node.style.position = "fixed";
          node.style.left = Math.round(startLeft) + "px";
          node.style.top = Math.round(startTop) + "px";
          node.style.width = Math.round(startW) + "px";
          node.style.height = Math.round(startH) + "px";
          node.style.zIndex = "40";
          node.style.pointerEvents = "none";
          document.body.classList.add("desk-widget-dragging");
        }
        node.style.left = Math.round(startLeft + (ev.clientX - startX)) + "px";
        node.style.top = Math.round(startTop + (ev.clientY - startY)) + "px";
        autoScrollBoard(ev);
        const over = document.elementFromPoint(ev.clientX, ev.clientY);
        let target = over && over.closest("[data-desk-widget]");
        if (!target || target === node || target.parentElement !== host) {
          target = nearestWidget(host, ev.clientX, ev.clientY, node);
        }
        clearMarks(host);
        if (target && target !== node) {
          target.classList.add("drop-target");
          placePlaceholder(ph, target, node);
        }
      };
      const up = () => {
        try { head.releasePointerCapture(e.pointerId); } catch (err) { }
        document.removeEventListener("pointermove", move);
        document.removeEventListener("pointerup", up);
        document.removeEventListener("pointercancel", up);
        document.body.classList.remove("desk-widget-dragging");
        const host = (ph && ph.parentElement) || node.parentElement;
        clearMarks(host);
        node.classList.remove("dragging");
        clearWidgetInline(node);
        if (!moved || !ph || !host) return;
        host.insertBefore(node, ph);
        ph.remove();
        const next = orderFromHost(host, readFn);
        saveFn(next);
        applyFn(next);
      };
      document.addEventListener("pointermove", move);
      document.addEventListener("pointerup", up);
      document.addEventListener("pointercancel", up);
    });
  }

  function ensureTools(layout) {
    assembleDeskBoard();
    WIDGETS.forEach((spec) => {
      const node = widgetNode(spec);
      if (!node || node.querySelector(":scope > .desk-widget-head")) return;
      node.removeAttribute("draggable");
      const head = document.createElement("div");
      head.className = "desk-widget-head wtools";
      const drag = document.createElement("button");
      drag.type = "button";
      drag.className = "desk-drag";
      drag.textContent = "Move";
      drag.title = "Drag to move";
      drag.setAttribute("aria-label", "Move " + spec.label);
      drag.setAttribute("draggable", "false");
      head.appendChild(drag);
      head.title = "Drag to move";
      if (spec.size) {
        ["s", "m", "l"].forEach((sz) => {
          const b = document.createElement("button");
          b.type = "button";
          b.textContent = sz.toUpperCase();
          b.addEventListener("click", (e) => {
            e.preventDefault();
            e.stopPropagation();
            const next = readLayout();
            next.size[spec.id] = sz;
            next.height[spec.id] = sz === "s" ? 360 : sz === "l" ? 680 : 520;
            saveLayout(next);
            applyLayout(next);
            if (window.setCockpitChartHeight) {
              window.setCockpitChartHeight(sz === "s" ? 280 : sz === "l" ? 580 : 440);
            }
          });
          head.appendChild(b);
        });
      }
      if (spec.hide) {
        const hide = document.createElement("button");
        hide.type = "button";
        hide.textContent = "Hide";
        hide.addEventListener("click", (e) => {
          e.preventDefault();
          e.stopPropagation();
          const next = readLayout();
          if (!next.hidden.includes(spec.id)) next.hidden.push(spec.id);
          saveLayout(next);
          applyLayout(next);
        });
        head.appendChild(hide);
      }
      if (node.tagName === "DETAILS") {
        const summary = node.querySelector(":scope > summary");
        if (summary && summary.nextSibling) node.insertBefore(head, summary.nextSibling);
        else node.appendChild(head);
      } else {
        node.insertBefore(head, node.firstChild);
      }
      bindPointerMove(node, spec, readLayout, saveLayout, applyLayout);
      bindResize(node, spec, readLayout, saveLayout, applyLayout);
    });
    applyLayout(layout);
  }

  function restoreLayout() {
    try { localStorage.removeItem(LAYOUT_KEY); } catch (e) { }
    const layout = defaultLayout();
    applyLayout(layout);
    return layout;
  }

  function defaultFlowLayout() {
    return {
      order: FLOW_WIDGETS.map((w) => w.id),
      hidden: [],
      size: { ob: "m", fp: "m", shm: "m" },
      span: defaultSpanMap(FLOW_WIDGETS),
      height: {},
    };
  }

  function readFlowLayout() {
    try {
      const raw = localStorage.getItem(FLOW_LAYOUT_KEY);
      if (!raw) return defaultFlowLayout();
      const parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== "object") return defaultFlowLayout();
      const ids = new Set(FLOW_WIDGETS.map((w) => w.id));
      const order = Array.isArray(parsed.order) ? parsed.order.filter((id) => ids.has(id)) : [];
      FLOW_WIDGETS.forEach((w) => {
        if (!order.includes(w.id)) order.push(w.id);
      });
      const hidden = Array.isArray(parsed.hidden) ? parsed.hidden.filter((id) => ids.has(id)) : [];
      const size = parsed.size && typeof parsed.size === "object" ? parsed.size : defaultFlowLayout().size;
      const span = Object.assign(defaultSpanMap(FLOW_WIDGETS), parsed.span && typeof parsed.span === "object" ? parsed.span : {});
      const height = parsed.height && typeof parsed.height === "object" ? parsed.height : {};
      Object.keys(span).forEach((id) => { span[id] = clampSpan(span[id]); });
      return { order, hidden, size, span, height };
    } catch (e) {
      try { localStorage.removeItem(FLOW_LAYOUT_KEY); } catch (err) { }
      return defaultFlowLayout();
    }
  }

  function saveFlowLayout(layout) {
    try { localStorage.setItem(FLOW_LAYOUT_KEY, JSON.stringify(layout)); } catch (e) { }
  }

  function applyFlowLayout(layout) {
    const host = document.getElementById("cockpit-depth-row");
    if (!host) return;
    layout.order.forEach((id) => {
      const spec = FLOW_WIDGETS.find((w) => w.id === id);
      const node = spec && document.querySelector(spec.el);
      if (node) host.appendChild(node);
    });
    FLOW_WIDGETS.forEach((spec) => {
      const node = document.querySelector(spec.el);
      if (!node) return;
      node.classList.add("desk-widget");
      node.setAttribute("data-desk-widget", spec.id);
      node.classList.remove("size-s", "size-m", "size-l");
      if (spec.size) node.classList.add("size-" + (layout.size[spec.id] || "m"));
      node.hidden = layout.hidden.includes(spec.id);
      applyBox(node, spec, layout);
    });
    renderFlowTray(layout);
  }

  function renderFlowTray(layout) {
    const tray = document.getElementById("flow-widget-tray");
    if (!tray) return;
    tray.innerHTML = "";
    FLOW_WIDGETS.forEach((spec) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "chip";
      btn.textContent = spec.label;
      const on = !layout.hidden.includes(spec.id);
      btn.setAttribute("aria-pressed", on ? "true" : "false");
      btn.addEventListener("click", () => {
        const next = readFlowLayout();
        if (next.hidden.includes(spec.id)) next.hidden = next.hidden.filter((id) => id !== spec.id);
        else next.hidden.push(spec.id);
        saveFlowLayout(next);
        applyFlowLayout(next);
      });
      tray.appendChild(btn);
    });
  }

  function ensureFlowTools() {
    const layout = readFlowLayout();
    FLOW_WIDGETS.forEach((spec) => {
      const node = document.querySelector(spec.el);
      if (!node || node.querySelector(":scope > .desk-widget-head")) return;
      node.removeAttribute("draggable");
      const head = document.createElement("div");
      head.className = "desk-widget-head wtools";
      const drag = document.createElement("button");
      drag.type = "button";
      drag.className = "desk-drag";
      drag.textContent = "Move";
      drag.title = "Drag to move";
      drag.setAttribute("aria-label", "Move " + spec.label);
      drag.setAttribute("draggable", "false");
      head.appendChild(drag);
      head.title = "Drag to move";
      if (spec.size) {
        ["s", "m", "l"].forEach((sz) => {
          const b = document.createElement("button");
          b.type = "button";
          b.textContent = sz.toUpperCase();
          b.addEventListener("click", (e) => {
            e.preventDefault();
            e.stopPropagation();
            const next = readFlowLayout();
            next.size[spec.id] = sz;
            saveFlowLayout(next);
            applyFlowLayout(next);
          });
          head.appendChild(b);
        });
      }
      const hide = document.createElement("button");
      hide.type = "button";
      hide.textContent = "Hide";
      hide.addEventListener("click", (e) => {
        e.preventDefault();
        e.stopPropagation();
        const next = readFlowLayout();
        if (!next.hidden.includes(spec.id)) next.hidden.push(spec.id);
        saveFlowLayout(next);
        applyFlowLayout(next);
      });
      head.appendChild(hide);
      node.insertBefore(head, node.firstChild);
      bindPointerMove(node, spec, readFlowLayout, saveFlowLayout, applyFlowLayout);
      bindResize(node, spec, readFlowLayout, saveFlowLayout, applyFlowLayout);
    });
    applyFlowLayout(layout);
  }

  function closePalette() {
    const pal = document.getElementById("desk-palette");
    const back = document.getElementById("desk-palette-backdrop");
    if (pal) pal.hidden = true;
    if (back) back.hidden = true;
  }

  function openPalette() {
    const pal = document.getElementById("desk-palette");
    const back = document.getElementById("desk-palette-backdrop");
    const input = document.getElementById("desk-palette-input");
    if (!pal) return;
    pal.hidden = false;
    if (back) back.hidden = false;
    if (input) {
      input.value = "";
      filterPalette("");
      input.focus();
    }
  }

  function paletteActions() {
    return [
      { label: "Desk", run: () => window.switchTab("tab-cockpit") },
      { label: "Workflow", run: () => window.switchTab("tab-workflow") },
      { label: "GO Desk", run: () => window.switchTab("tab-recommendations") },
      { label: "Flow", run: () => window.switchTab("tab-sentinel") },
      { label: "Targets", run: () => window.switchTab("tab-target-engine") },
      { label: "Chain", run: () => window.switchTab("tab-analytics") },
      { label: "Intel", run: () => window.switchTab("tab-market-intel") },
      { label: "Voice", run: () => window.switchTab("tab-commentary") },
      { label: "Book · Journal", run: () => window.switchTab("tab-journal") },
      { label: "Book · Scorecard", run: () => window.switchTab("tab-scorecard") },
      { label: "Review · Efficiency", run: () => window.switchTab("tab-efficiency") },
      { label: "Review · Reports", run: () => window.switchTab("tab-reports") },
      { label: "System · Ops", run: () => window.switchTab("tab-ops") },
      { label: "System · Admin", run: () => window.switchTab("tab-admin") },
      { label: "Index · NIFTY", run: () => setIndex("NIFTY") },
      { label: "Index · BANKNIFTY", run: () => setIndex("BANKNIFTY") },
      { label: "Index · SENSEX", run: () => setIndex("SENSEX") },
      { label: "Theme · Paper / Ink", run: () => window.toggleTheme && window.toggleTheme() },
      { label: "Audio toggle", run: () => document.getElementById("sidebar-audio-toggle")?.click() },
      { label: "Open Lite", run: () => { window.location.href = "/lite"; } },
      { label: "Restore default layout", run: () => { restoreLayout(); try { localStorage.removeItem(FLOW_LAYOUT_KEY); } catch (e) { } ensureFlowTools(); } },
    ];
  }

  function setIndex(sym) {
    const sel = document.getElementById("index-select");
    if (!sel) return;
    sel.value = sym;
    sel.dispatchEvent(new Event("change"));
  }

  function filterPalette(q) {
    const list = document.getElementById("desk-palette-list");
    if (!list) return;
    const needle = String(q || "").trim().toLowerCase();
    list.innerHTML = "";
    paletteActions()
      .filter((a) => !needle || a.label.toLowerCase().includes(needle))
      .forEach((a, idx) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.textContent = a.label;
        btn.setAttribute("aria-selected", idx === 0 ? "true" : "false");
        btn.addEventListener("click", () => {
          closePalette();
          a.run();
        });
        list.appendChild(btn);
      });
  }

  function ensurePalette() {
    if (document.getElementById("desk-palette")) return;
    const back = document.createElement("div");
    back.id = "desk-palette-backdrop";
    back.hidden = true;
    back.addEventListener("click", closePalette);
    const pal = document.createElement("div");
    pal.id = "desk-palette";
    pal.hidden = true;
    pal.setAttribute("role", "dialog");
    pal.setAttribute("aria-label", "Command palette");
    pal.innerHTML = '<input id="desk-palette-input" type="search" placeholder="Jump to a desk view" autocomplete="off"><div id="desk-palette-list"></div>';
    document.body.appendChild(back);
    document.body.appendChild(pal);
    pal.querySelector("#desk-palette-input").addEventListener("input", (e) => filterPalette(e.target.value));
  }

  function bindMenu() {
    const btn = document.getElementById("btn-sidebar-menu");
    const sidebar = document.getElementById("sidebar");
    if (!btn || !sidebar) return;
    btn.addEventListener("click", () => {
      const open = !sidebar.classList.contains("open");
      sidebar.classList.toggle("open", open);
      btn.setAttribute("aria-expanded", open ? "true" : "false");
    });
  }

  function syncHeader() {
    const active = document.querySelector(".tab-pane.active");
    const id = active ? active.id : "tab-cockpit";
    const eye = document.getElementById("desk-eyebrow");
    const word = document.getElementById("header-view-word");
    const idx = document.getElementById("header-index-label");
    const spec = TITLES[id] || TITLES["tab-cockpit"];
    if (eye) eye.textContent = EYE[id] || EYE["tab-cockpit"];
    if (word) word.textContent = spec.serif;
    if (idx) {
      idx.textContent = spec.useIndex ? (idx.dataset.indexLabel || idx.textContent || "NIFTY 50") : spec.first;
    }
  }

  function bindHeaderSync() {
    document.querySelectorAll(".tab-btn, [data-inner-tab]").forEach((btn) => {
      btn.addEventListener("click", () => setTimeout(syncHeader, 0));
    });
    window.addEventListener("hashchange", () => setTimeout(syncHeader, 0));
    syncHeader();
  }

  function typingTarget(el) {
    if (!el) return false;
    const tag = (el.tagName || "").toLowerCase();
    return tag === "input" || tag === "textarea" || tag === "select" || el.isContentEditable;
  }

  function boot() {
    const layout = readLayout();
    ensureTools(layout);
    ensureFlowTools();
    ensurePalette();
    bindMenu();
    bindHeaderSync();
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") {
        closePalette();
        return;
      }
      if ((e.metaKey || e.ctrlKey) && (e.key === "k" || e.key === "K")) {
        if (typingTarget(e.target) && e.target.id !== "desk-palette-input") return;
        e.preventDefault();
        const pal = document.getElementById("desk-palette");
        if (pal && !pal.hidden) closePalette();
        else openPalette();
      }
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})();
