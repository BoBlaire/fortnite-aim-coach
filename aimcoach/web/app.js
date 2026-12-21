/* Aim Coach dashboard. Plain JS + uPlot, served by aimcoach/server.py.
   Helpers, chart and router follow the Roblox CCU tracker's dashboard. */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const sleep = ms => new Promise(r => setTimeout(r, ms));
const FULL = 32767;

const fmt = {
  pct: (x, d = 1) => x == null ? "–" : Number(x).toFixed(d) + "%",
  hz: x => x == null ? "–" : Math.round(x).toLocaleString("en-US"),
  dt: ts => ts ? new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "–",
  date: ts => ts ? new Date(ts * 1000).toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" }) : "–",
  ago(ts) {
    if (!ts) return "never";
    const s = Date.now() / 1000 - ts;
    if (s < 45) return "just now";
    if (s < 3600) return Math.round(s / 60) + " min ago";
    if (s < 172800) return (s / 3600).toFixed(s < 36000 ? 1 : 0) + " h ago";
    return Math.round(s / 86400) + " days ago";
  },
  ids: d => d && d.vid != null ? `VID ${d.vid.toString(16).toUpperCase().padStart(4, "0")} · PID ${d.pid.toString(16).toUpperCase().padStart(4, "0")}` : "ids unknown",
};
const cap = s => s ? s[0].toUpperCase() + s.slice(1) : "";

const ICON = {
  info: '<svg viewBox="0 0 20 20"><circle cx="10" cy="10" r="7.5"/><path d="M10 9v5"/><circle cx="10" cy="6.4" r=".5"/></svg>',
  warn: '<svg viewBox="0 0 20 20"><path d="M10 3l7.5 13h-15z"/><path d="M10 8.5v3.5"/><circle cx="10" cy="14.2" r=".5"/></svg>',
  crit: '<svg viewBox="0 0 20 20"><circle cx="10" cy="10" r="7.5"/><path d="M7.5 7.5l5 5M12.5 7.5l-5 5"/></svg>',
  play: '<svg viewBox="0 0 20 20"><path d="M7 5l8 5-8 5z"/></svg>',
  stop: '<svg viewBox="0 0 20 20"><rect x="6" y="6" width="8" height="8" rx="1.5"/></svg>',
  pulse: '<svg viewBox="0 0 20 20"><path d="M2 10h4l2-5 4 10 2-5h4"/></svg>',
};

const S = { charts: [], current: null, status: null, live: null, trail: { l: [], r: [] }, zoom: 1,
  job: null, jobShown: null, jobWatching: false, viewGen: 0 };

// ---------------------------------------------------------------- network
async function api(path) {
  const r = await fetch("/api/" + path, { cache: "no-store" });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(body.error || r.statusText);
  return body;
}
async function post(path, body = {}) {
  const r = await fetch("/api/" + path, { method: "POST", headers: { "X-Aim": "1", "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const out = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(out.error || r.statusText);
  return out;
}

// ---------------------------------------------------------------- toasts, tooltip, callouts
function toast(html, ms = 4200) {
  const t = document.createElement("div");
  t.className = "toast";
  t.innerHTML = html;
  $("#toasts").appendChild(t);
  setTimeout(() => { t.classList.add("out"); setTimeout(() => t.remove(), 250); }, ms);
}
function showTip(html, x, y) {
  const t = $("#tooltip");
  t.innerHTML = html;
  t.classList.add("show");
  const w = t.offsetWidth, h = t.offsetHeight;
  let left = x + 16, top = y - h / 2;
  if (left + w > innerWidth - 8) left = x - w - 16;
  t.style.left = left + "px";
  t.style.top = Math.max(8, Math.min(innerHeight - h - 8, top)) + "px";
}
function hideTip() { $("#tooltip").classList.remove("show"); }
const callout = (kind, html) => `<div class="callout ${kind}">${ICON[kind] || ICON.info}<div>${html}</div></div>`;
const tipRow = (color, label, value) =>
  `<div class="tt-row"><span class="tt-k"><span class="key-line" style="background:${color}"></span>${label}</span><b>${value}</b></div>`;

// ---------------------------------------------------------------- chart (uPlot)
function chart(el, cfg) {
  const font = '12px "Segoe UI", system-ui, sans-serif';
  const ink3 = css("--ink-3");
  const few = (cfg.data[0] || []).length < 30;
  const opts = {
    width: el.clientWidth || 640, height: cfg.height || 260, padding: [14, 8, 0, 4],
    legend: { show: false },
    cursor: { y: false, drag: { x: false, y: false, setScale: false },
      points: { size: 9, width: 2, fill: () => css("--panel"), stroke: (u, i) => u.series[i].stroke() } },
    scales: { x: { time: cfg.xTime !== false, ...(cfg.xRange ? { range: cfg.xRange } : {}) },
      y: { range: cfg.yRange || ((u, min, max) => [0, Math.max(1, max * 1.2)]) },
      ...(cfg.y2 ? { y2: { range: cfg.y2.range || ((u, min, max) => [0, Math.max(1, max * 1.2)]) } } : {}) },
    axes: [
      { stroke: ink3, font, grid: { show: false }, ticks: { stroke: css("--axis"), width: 1, size: 5 }, space: 70,
        ...(cfg.xFmt ? { values: (u, v) => v.map(cfg.xFmt) } : {}) },
      { stroke: ink3, font, size: 52, gap: 8, grid: { stroke: css("--grid"), width: 1 }, ticks: { show: false },
        values: (u, v) => v.map(cfg.yFmt || (x => x)) },
      ...(cfg.y2 ? [{ scale: "y2", side: 1, stroke: ink3, font, size: 52, gap: 8, grid: { show: false }, ticks: { show: false },
        values: (u, v) => v.map(cfg.y2.fmt || (x => x)) }] : []),
    ],
    series: [{}, ...cfg.series.map(s => ({ label: s.label, stroke: s.color, width: s.width || 2, dash: s.dash, scale: s.scale || "y",
      points: { show: few, size: 7, fill: s.color }, spanGaps: true }))],
    hooks: { setCursor: [u => {
      const i = u.cursor.idx;
      if (i == null || u.cursor.left == null || u.cursor.left < 0) return hideTip();
      const r = u.over.getBoundingClientRect();
      showTip(`<div class="tt-time">${cfg.tipHead ? cfg.tipHead(u, i) : fmt.dt(u.data[0][i])}</div>${cfg.tip(u, i)}`, r.left + u.valToPos(u.data[0][i], "x"), r.top + u.cursor.top);
    }] },
  };
  const u = new uPlot(opts, cfg.data, el);
  u.over.addEventListener("mouseleave", hideTip);
  const ro = new ResizeObserver(() => { const w = el.clientWidth; if (w && Math.abs(w - u.width) > 1) u.setSize({ width: w, height: opts.height }); });
  ro.observe(el);
  const entry = { u, ro };
  S.charts.push(entry);
  return entry;
}
function dropCharts(list) {
  for (const ch of list) { ch.ro.disconnect(); ch.u.destroy(); }
  S.charts = S.charts.filter(ch => !list.includes(ch));
  list.length = 0;
}

// ---------------------------------------------------------------- canvas drawing
function fitCanvas(c) {
  const dpr = devicePixelRatio || 1, w = c.clientWidth, h = c.clientHeight;
  if (c.width !== Math.round(w * dpr) || c.height !== Math.round(h * dpr)) { c.width = Math.round(w * dpr); c.height = Math.round(h * dpr); }
  const g = c.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  return [g, w, h];
}
/* One stick: outer circle = full deflection (or 1/zoom of it), dashed ring = deadzone,
   trail = the last ~0.4 s, dot = now. XInput's +y is up, the canvas's is down. */
function drawStick(c, x, y, trail, dzPct, color, zoom) {
  const [g, w, h] = fitCanvas(c);
  const R = Math.min(w, h) / 2 - 6, cx = w / 2, cy = h / 2;
  const P = v => (v / FULL) * zoom * R;
  g.clearRect(0, 0, w, h);
  g.fillStyle = css("--well");
  g.beginPath(); g.arc(cx, cy, R, 0, Math.PI * 2); g.fill();
  g.strokeStyle = css("--line-2"); g.lineWidth = 1;
  for (const f of [0.25, 0.5, 0.75]) { g.beginPath(); g.arc(cx, cy, R * f, 0, Math.PI * 2); g.stroke(); }
  g.beginPath(); g.moveTo(cx - R, cy); g.lineTo(cx + R, cy); g.moveTo(cx, cy - R); g.lineTo(cx, cy + R); g.stroke();
  if (dzPct) {
    const r = Math.min(R, (dzPct / 100) * zoom * R);
    g.save(); g.setLineDash([4, 4]); g.strokeStyle = css("--warn"); g.lineWidth = 1.5;
    g.beginPath(); g.arc(cx, cy, r, 0, Math.PI * 2); g.stroke(); g.restore();
  }
  g.save(); g.beginPath(); g.arc(cx, cy, R, 0, Math.PI * 2); g.clip();
  if (trail.length > 1) {
    g.lineCap = "round"; g.lineJoin = "round";
    for (let i = 1; i < trail.length; i++) {
      g.strokeStyle = color; g.globalAlpha = 0.08 + 0.6 * (i / trail.length); g.lineWidth = 2.5;
      g.beginPath(); g.moveTo(cx + P(trail[i - 1][0]), cy - P(trail[i - 1][1])); g.lineTo(cx + P(trail[i][0]), cy - P(trail[i][1])); g.stroke();
    }
    g.globalAlpha = 1;
  }
  if (x != null) {
    const px = cx + P(x), py = cy - P(y);
    g.fillStyle = color; g.beginPath(); g.arc(px, py, 7, 0, Math.PI * 2); g.fill();
    g.strokeStyle = css("--panel"); g.lineWidth = 2; g.stroke();
  }
  g.restore();
  g.strokeStyle = css("--line-2"); g.lineWidth = 1.5; g.beginPath(); g.arc(cx, cy, R, 0, Math.PI * 2); g.stroke();
  if (zoom > 1) { g.fillStyle = css("--ink-3"); g.font = '11px "Segoe UI", system-ui'; g.fillText(`edge = ${(100 / zoom).toFixed(0)}%`, 8, h - 8); }
}
/* Deadzone result: every resting position as a dot, the deadzone to start from as a dashed ring. */
function drawScatter(c, pts, recPct, color) {
  const [g, w, h] = fitCanvas(c);
  const span = Math.max(recPct * 1.25, 3);              // % shown from the centre to the edge
  const R = Math.min(w, h) / 2 - 4, cx = w / 2, cy = h / 2, k = R / span;
  g.clearRect(0, 0, w, h);
  g.fillStyle = css("--well"); g.beginPath(); g.arc(cx, cy, R, 0, Math.PI * 2); g.fill();
  g.strokeStyle = css("--line-2"); g.lineWidth = 1;
  g.beginPath(); g.moveTo(cx - R, cy); g.lineTo(cx + R, cy); g.moveTo(cx, cy - R); g.lineTo(cx, cy + R); g.stroke();
  g.save(); g.setLineDash([4, 4]); g.strokeStyle = css("--warn"); g.lineWidth = 1.5;
  g.beginPath(); g.arc(cx, cy, recPct * k, 0, Math.PI * 2); g.stroke(); g.restore();
  g.fillStyle = color; g.globalAlpha = 0.7;
  for (const [x, y] of pts || []) { g.beginPath(); g.arc(cx + x * k, cy - y * k, 2.2, 0, Math.PI * 2); g.fill(); }
  g.globalAlpha = 1;
  g.fillStyle = css("--ink-3"); g.font = '11px "Segoe UI", system-ui';
  g.fillText(`edge = ${span.toFixed(1)}%`, 6, h - 6);
}

// ---------------------------------------------------------------- live stream
function connectLive() {
  const es = new EventSource("/api/live");
  es.addEventListener("state", ev => {
    const f = JSON.parse(ev.data);
    S.live = f;
    const now = performance.now();
    for (const [k, xk, yk] of [["l", "lx", "ly"], ["r", "rx", "ry"]]) {
      const t = S.trail[k];
      t.push([f[xk], f[yk], now]);
      while (t.length && now - t[0][2] > 400) t.shift();
    }
  });
  es.addEventListener("status", ev => {
    S.status = JSON.parse(ev.data);
    renderPad();
    if (S.current && S.current.onStatus) S.current.onStatus(S.status);
  });
  es.onerror = () => { S.status = { state: "offline", message: "Lost the app. Is it still running?" }; renderPad(); };
}
function renderPad() {
  const s = S.status || {};
  const dot = $("#pad-dot"), d = s.device;
  dot.className = "dot " + (s.state === "connected" ? "on" : s.state === "disconnected" || s.state === "none" ? "warn" : "off");
  $("#pad-text").textContent = s.state === "connected" ? (d.display || d.name) : s.state === "offline" ? "App not running" : "No controller";
  $("#pad-sub").textContent = s.state === "connected"
    ? [cap(d.connection), d.battery ? `battery ${d.battery}` : "", s.rate ? `${fmt.hz(s.rate.median_hz)} Hz` : ""].filter(Boolean).join(" · ")
    : (s.message || "");
}

// ---------------------------------------------------------------- jobs
// The running test lives in S.job, not in a view: a view redrawn during a test (theme
// switch, device change) picks it up again on mount, and only the current view is told.
const FINISHED = ["done", "error", "cancelled"];
const jobRunning = kind => !!(S.job && (!kind || S.job.kind === kind) && !FINISHED.includes(S.job.phase));
async function watchJob() {
  if (S.jobWatching) return;
  S.jobWatching = true;
  let fails = 0;
  try {
    for (;;) {
      let j;
      try { j = (await api("job")).job; fails = 0; }
      catch (e) {
        if (++fails < 25) { await sleep(200); continue; }   // about 5 s without an answer
        j = S.job && { ...S.job, phase: "error", message: `Lost contact with the app (${e.message}). Is it still running?` };
      }
      S.job = j;
      if (S.current && S.current.onJob) S.current.onJob(j);
      if (!j || FINISHED.includes(j.phase)) return;
      await sleep(120);
    }
  } finally { S.jobWatching = false; }
}
async function startJob(kind, body = {}) {
  let r;
  try { r = await post("job/" + kind, body); } catch (e) { toast(`Couldn't start: ${esc(e.message)}`, 7000); return; }
  if (!r.ok) { toast(esc(r.message)); return; }
  S.job = r.job;
  if (S.current && S.current.onJob) S.current.onJob(S.job);
  watchJob();
}
async function cancelJob() {
  try { await post("job/cancel"); } catch (e) { toast(`Couldn't cancel: ${esc(e.message)}`, 7000); }
}
// The view that shows a finished test's result first marks it shown, so it appears once.
function takeResult(j) {
  if (!j || !FINISHED.includes(j.phase) || S.jobShown === j.id) return false;
  S.jobShown = j.id;
  return true;
}
function countRing(remaining, total, label, rec) {
  const r = 78, C = 2 * Math.PI * r, f = total ? Math.max(0, Math.min(1, remaining / total)) : 0;
  return `<svg class="count-ring${rec ? " rec" : ""}" viewBox="0 0 180 180"><circle class="bg" cx="90" cy="90" r="${r}"/>
    <circle class="fg" cx="90" cy="90" r="${r}" stroke-dasharray="${C}" stroke-dashoffset="${C * (1 - f)}"/>
    <text x="90" y="98" text-anchor="middle">${Math.ceil(remaining)}</text><text class="sub" x="90" y="124" text-anchor="middle">${esc(label)}</text></svg>`;
}

// Logger timing: the 99th-percentile and worst gap between reads, stalls and possibly skipped reports.
function loggerFoot(t) {
  const bad = [t.stalls ? `${t.stalls} stall${t.stalls > 1 ? "s" : ""}` : "", t.skipped ? `${t.skipped} possibly skipped` : ""].filter(Boolean);
  const gaps = t.p99_gap_ms != null ? `gaps: 99% under ${t.p99_gap_ms.toFixed(1)} ms, worst ${t.worst_gap_ms.toFixed(1)} ms` : `longest gap ${t.worst_gap_ms.toFixed(1)} ms`;
  return gaps + (bad.length ? ` · <span class="warn-ink">${bad.join(", ")}</span>` : "");
}

// ---------------------------------------------------------------- devices view
async function viewDevices(root) {
  setCrumbs(`<h1>Devices</h1><span class="sub">The controller the coach reads, live</span>`);
  const [st, devs] = await Promise.all([api("status"), api("devices")]);
  const dz = st.latest_deadzone;
  root.innerHTML = `<div class="page">
    <div class="hero four" id="dev-hero"></div>
    <div id="dev-note"></div>
    <div id="dev-slots"></div>
    <section class="panel">
      <div class="panel-head"><h2>Live sticks</h2>
        <div class="seg" id="zoom"><button data-z="1">Full</button><button data-z="5">5×</button><button data-z="20">20×</button></div></div>
      <div class="sticks">
        <div class="stick"><div class="stick-title"><span class="key-band" style="background:var(--s-left)"></span>Left stick</div><canvas id="cv-l"></canvas><div class="readout" id="ro-l"></div></div>
        <div class="stick"><div class="stick-title"><span class="key-band" style="background:var(--s-right)"></span>Right stick</div><canvas id="cv-r"></canvas><div class="readout" id="ro-r"></div></div>
        <div class="side-inputs">
          <div><div class="stick-title" style="margin-bottom:8px">Triggers</div>
            <div class="trig"><span>LT</span><div class="bar"><i id="tr-l"></i></div><span class="v" id="tv-l">0</span></div>
            <div class="trig" style="margin-top:6px"><span>RT</span><div class="bar"><i id="tr-r"></i></div><span class="v" id="tv-r">0</span></div></div>
          <div><div class="stick-title" style="margin-bottom:8px">Buttons</div><div class="pad-buttons" id="btns"></div></div>
          <div class="small muted">Values are raw, before any deadzone. ${dz ? `The dashed ring is the deadzone to start from, from your last test (${dz.left_rec}% / ${dz.right_rec}%).` : "Run the deadzone test to see your deadzone ring here."}</div>
        </div>
      </div>
    </section>
    <div class="two" style="margin-top:18px">
      <section class="panel"><div class="panel-head"><h2>Report rate test</h2><span class="hint">How often the pad sends new values</span></div><div id="rate-box"></div></section>
      <section class="panel"><div class="panel-head"><h2>Controllers seen</h2><span class="hint">One entry per model (vendor and product id): two identical pads share one entry and one drift history</span></div><div id="dev-list"></div></section>
    </div></div>`;
  // The router moves these nodes out of root into the view, so keep a handle on the page itself.
  const page = root.firstElementChild;

  const BTN = ["a", "b", "x", "y", "lb", "rb", "view", "menu", "ls", "rs", "up", "down", "left", "right"];
  $("#btns", page).innerHTML = BTN.map(b => `<span data-b="${b}">${b}</span>`).join("");

  const hero = s => {
    // "rate" comes with every status update (null while the sticks rest); live_rate only with the first load.
    const on = s.state === "connected", d = on ? s.device : null, rate = on ? ("rate" in s ? s.rate : s.live_rate) : null, stats = on ? (s.stats || {}) : {};
    const last = d && (devs.devices.find(x => x.id === d.device_id) || {}).last_rate;
    const gone = !on && s.device ? `Last seen: ${esc(s.device.display || s.device.name)}` : "";
    $("#dev-hero", page).innerHTML = `
      <div class="stat"><div class="stat-label">Controller</div><div class="stat-value md">${d ? esc(d.display || d.name) : "Not connected"}</div>
        <div class="stat-foot">${d ? `${fmt.ids(d)} · slot ${d.slot + 1}` : gone}</div></div>
      <div class="stat"><div class="stat-label">Connection</div><div class="stat-value md">${d ? cap(d.connection) : "–"}</div>
        <div class="stat-foot">${d && d.battery ? `Battery ${esc(d.battery)}` : d && d.connection === "wired" ? "USB" : ""}</div></div>
      <div class="stat"><div class="stat-label">Report rate</div><div class="stat-value">${rate ? (rate.at_least ? "≥" : "") + fmt.hz(rate.median_hz) : "–"}<span class="stat-unit">Hz</span></div>
        <div class="stat-foot">${rate ? "live, while a stick is pushed" : "push a stick to measure"}${last ? ` · test: ${last.at_least ? "≥" : ""}${fmt.hz(last.median_hz)} Hz` : ""}</div></div>
      <div class="stat"><div class="stat-label">Logger</div><div class="stat-value">${stats.poll_hz ? fmt.hz(stats.poll_hz) : "–"}<span class="stat-unit">reads/s</span></div>
        <div class="stat-foot">${stats.poll_hz ? loggerFoot(stats) : ""}</div></div>`;
    const note = s.state === "connected" ? (s.device.connection === "wireless" && rate && rate.median_hz < 200
      ? callout("info", `<b>Wireless: about ${fmt.hz(rate.median_hz)} reports a second.</b> That's enough to score aim, but a USB cable gives the analysis more detail if you want it.`) : "")
      : callout("warn", `<b>${esc(s.message || "No controller.")}</b>`);
    $("#dev-note", page).innerHTML = note ? `<div style="margin-bottom:18px">${note}</div>` : "";
    slotsBox(s);
  };
  // Every pad XInput sees. Steam Input, ViGEm and DS4Windows present virtual pads as an
  // Xbox 360 controller, so the app may otherwise read a copy that has passed through them.
  const slotsBox = s => {
    const slots = s.slots || [], cur = s.state === "connected" && s.device ? s.device.slot : null;
    const box = $("#dev-slots", page);
    if (slots.length < 2 && !s.pinned && !(slots[0] && slots[0].maybe_virtual)) { box.innerHTML = ""; box.dataset.html = ""; return; }
    const html = `<section class="panel" style="margin-bottom:18px"><div class="panel-head"><h2>Controller slots</h2>
        <span class="hint">${s.pinned ? `Pinned to slot ${s.slot_mode} until the app restarts. To keep it, set controller.slot in config.toml.` : "Auto: the first pad that isn't possibly virtual"}</span></div>
      <table class="plain"><tr><th>Slot</th><th>Controller</th><th></th></tr>
      ${slots.map(p => `<tr><td>${p.slot + 1}</td><td>${esc(p.name)} <span class="small muted">· ${fmt.ids(p)}</span>
          ${p.maybe_virtual ? `<div class="small warn-ink">May be virtual (Steam Input, DS4Windows or similar use these ids). Values from a virtual pad have already been through its own deadzone.</div>` : ""}</td>
        <td class="n">${p.slot === cur ? `<b>Reading this one</b>` : `<button class="btn btn-ghost" data-slot="${p.slot + 1}">Use this one</button>`}</td></tr>`).join("")}</table>
      ${s.pinned ? `<button class="btn btn-ghost" data-slot="auto" style="margin-top:10px">Back to auto</button>` : ""}</section>`;
    if (box.dataset.html !== html) { box.innerHTML = html; box.dataset.html = html; }  // redraw only on change, so clicks land
  };
  $("#dev-slots", page).onclick = async ev => {
    const b = ev.target.closest("[data-slot]");
    if (!b) return;
    const v = b.dataset.slot;
    try {
      const r = await post("slot", { slot: v === "auto" ? "auto" : +v });
      toast(r.ok ? (v === "auto" ? "Back to auto." : `Reading slot ${v}.`) : esc(r.message || "Couldn't change the slot."));
    } catch (e) { toast(`Couldn't change the slot: ${esc(e.message)}`, 7000); }
  };
  hero(st);

  // Milestone 5: each pad's own history (report rate and drift), so pads don't mix.
  const history = d => {
    const rates = (d.rates || []).slice(0, 4).map(r => `${fmt.dt(r.created_at)}: ${r.at_least ? "≥" : ""}${fmt.hz(r.median_hz)} Hz`).join(" · ");
    const drift = (d.drift || []).slice(0, 4).map(t => `${fmt.dt(t.created_at)}: drift L ${t.left_peak == null ? "–" : t.left_peak.toFixed(1)}% / R ${t.right_peak == null ? "–" : t.right_peak.toFixed(1)}% → ${t.left_rec ?? "–"}% / ${t.right_rec ?? "–"}%`).join(" · ");
    return `<div class="small" style="margin-top:6px"><span class="muted">Report rate:</span> ${rates || "no test yet"}</div>
      <div class="small" style="margin-top:2px"><span class="muted">Deadzone tests:</span> ${drift || "no test yet"}</div>`;
  };
  const listHtml = () => devs.devices.length ? `<table class="plain"><tr><th>Controller</th><th>Last seen</th><th class="n">Tests</th></tr>
    ${devs.devices.map(d => `<tr><td><div class="inline-edit"><input data-id="${d.id}" value="${esc(d.label || "")}" placeholder="${esc(d.name)}" maxlength="60"><button class="btn btn-ghost" data-save="${d.id}">Save</button></div>
      <div class="small muted" style="margin-top:3px">${esc(d.name)} · ${fmt.ids(d)}</div>${history(d)}</td><td>${fmt.ago(d.last_seen)}</td><td class="n">${d.tests}</td></tr>`).join("")}</table>`
    : `<div class="empty"><b>No controllers yet</b>Connect one and it shows up here.</div>`;
  $("#dev-list", page).innerHTML = listHtml();
  $("#dev-list", page).onclick = async ev => {
    const b = ev.target.closest("[data-save]");
    if (!b) return;
    const id = b.dataset.save, v = $(`input[data-id="${id}"]`, page).value;
    try { await post(`device/${id}/label`, { label: v }); toast("Name saved."); }
    catch (e) { toast(`Couldn't save the name: ${esc(e.message)}`, 7000); }
  };

  const rateIdle = () => {
    const d = st.device, hist = d ? (devs.devices.find(x => x.id === d.device_id) || {}).rates || [] : [];
    $("#rate-box", page).innerHTML = `<p class="muted small" style="margin:0 0 12px">Press Start, then move both sticks in fast circles for ${st.config.rate_test.duration_s} seconds. The pad only sends new values when something moves, so the sticks have to keep moving.</p>
      <button class="btn btn-primary" id="rate-go">${ICON.pulse}Measure report rate</button>
      ${hist.length ? `<table class="plain" style="margin-top:14px"><tr><th>When</th><th>Connection</th><th class="n">Rate</th><th class="n">Fastest</th></tr>
        ${hist.slice(0, 6).map(r => `<tr><td>${fmt.dt(r.created_at)}</td><td>${cap(r.connection)}</td><td class="n">${r.at_least ? "≥" : ""}${fmt.hz(r.median_hz)} Hz</td><td class="n">${fmt.hz(r.fast_hz)} Hz</td></tr>`).join("")}</table>` : ""}`;
    $("#rate-go", page).onclick = () => startJob("rate");
  };
  const onRateJob = async j => {
    if (!j || j.kind !== "rate") return;
    const box = $("#rate-box", page);
    if (!FINISHED.includes(j.phase)) {
      if (j.phase !== "letgo" && j.phase !== "moving") return;
      box.innerHTML = `<div class="runner" style="grid-template-columns:150px 1fr;min-height:0">${countRing(j.remaining_s || 0, j.phase === "moving" ? st.config.rate_test.duration_s : 2, j.phase === "moving" ? "moving" : "get ready", j.phase === "moving")}
        <div><h3>${j.phase === "moving" ? "Keep moving both sticks" : "Get ready"}</h3><p>${esc(j.message)}</p><button class="btn btn-ghost" id="rate-x">Cancel</button></div></div>`;
      $("#rate-x", page).onclick = cancelJob;
      return;
    }
    if (takeResult(j)) {
      if (j.phase === "done") {
        const r = j.result;
        toast(`<b>Report rate: ${r.at_least ? "≥" : ""}${fmt.hz(r.median_hz)} Hz</b>${r.at_least ? " (at least: the logger can't see faster)" : ""}`);
        try { Object.assign(devs, await api("devices")); } catch (e) { /* the table just stays as it was */ }
      } else if (j.phase === "error") toast(esc(j.message), 7000);
    }
    if (S.current && S.current.onJob === onRateJob) rateIdle();
  };
  rateIdle();

  // Live drawing at the screen's refresh rate.
  let raf = 0;
  const cvL = $("#cv-l", page), cvR = $("#cv-r", page);
  const setZoom = z => { S.zoom = z; $$("#zoom button", page).forEach(b => b.classList.toggle("on", +b.dataset.z === z)); };
  setZoom(S.zoom);
  $("#zoom", page).onclick = ev => { const b = ev.target.closest("[data-z]"); if (b) setZoom(+b.dataset.z); };
  const ro = (x, y) => {
    const m = Math.hypot(x, y) / FULL * 100;
    return `<div>x<b>${String(x).padStart(6)}</b></div><div>y<b>${String(y).padStart(6)}</b></div><div>tilt<b>${m.toFixed(1)}%</b></div>`;
  };
  const frame = () => {
    raf = requestAnimationFrame(frame);
    const f = S.live;
    const now = performance.now();
    for (const k of ["l", "r"]) { const t = S.trail[k]; while (t.length && now - t[0][2] > 400) t.shift(); }
    drawStick(cvL, f && f.lx, f && f.ly, S.trail.l, dz && dz.left_rec, css("--s-left"), S.zoom);
    drawStick(cvR, f && f.rx, f && f.ry, S.trail.r, dz && dz.right_rec, css("--s-right"), S.zoom);
    if (!f) return;
    $("#ro-l", page).innerHTML = ro(f.lx, f.ly);
    $("#ro-r", page).innerHTML = ro(f.rx, f.ry);
    $("#tr-l", page).style.width = (f.lt / 255 * 100) + "%"; $("#tv-l", page).textContent = f.lt;
    $("#tr-r", page).style.width = (f.rt / 255 * 100) + "%"; $("#tv-r", page).textContent = f.rt;
    $$("#btns span", page).forEach(s => s.classList.toggle("on", f.b.includes(s.dataset.b)));
  };
  return {
    mounted() { frame(); if (S.job && S.job.kind === "rate") onRateJob(S.job); },
    cleanup() { cancelAnimationFrame(raf); },
    onJob: onRateJob,
    onStatus(s) {
      const prevId = st.device && st.device.device_id;
      Object.assign(st, { state: s.state, message: s.message, device: s.device, stats: s.stats, rate: s.rate,
        slots: s.slots, slot_mode: s.slot_mode, pinned: s.pinned });
      hero(st);
      if (s.device && s.device.device_id !== prevId) route(true);
    },
  };
}

// ---------------------------------------------------------------- deadzone view
async function viewDeadzone(root, arg) {
  const gen = S.viewGen, alive = () => S.viewGen === gen;   // route() counts views
  setCrumbs(`<h1>Deadzone test</h1><span class="sub">Where your sticks stop when nobody touches them</span>`);
  const st = await api("status");
  const c = st.config.deadzone;
  const devId = st.device ? st.device.device_id : null;
  root.innerHTML = `<div class="page">
    <section class="panel"><div id="dz-run"></div><div id="dz-result"></div></section>
    <section class="panel"><div class="panel-head"><h2>Drift history</h2>
      <select class="select" id="dz-dev"></select></div>
      <div class="legend" style="margin-bottom:8px"><span><span class="key-line" style="background:var(--s-left)"></span>Left stick, resting peak</span>
        <span><span class="key-line" style="background:var(--s-right)"></span>Right stick</span></div>
      <div class="chart" id="dz-chart"></div><div id="dz-table" style="margin-top:14px"></div></section></div>`;
  const page = root.firstElementChild;

  const idle = () => {
    $("#dz-run", page).innerHTML = `<div class="runner">
      <svg class="count-ring" viewBox="0 0 180 180"><circle class="bg" cx="90" cy="90" r="78"/><circle cx="90" cy="90" r="22" style="stroke:var(--warn);stroke-width:2;stroke-dasharray:4 4"/><circle cx="90" cy="90" r="5" style="fill:var(--s-left);stroke:none"/></svg>
      <div><h3>Find the lowest safe deadzone</h3>
        <ol class="steps">${c.flicks ? `<li>Press Start and hold the controller. For ${c.flick_s} s, push each stick all the way to the edge and let it snap back, about ${c.flicks} times each.</li>
          <li>Then put it down on a flat surface and don't touch it for ${c.countdown_s + c.duration_s} s (${c.countdown_s} s to let go, ${c.duration_s} s recording).</li>`
          : `<li>Press Start, then put the controller down on a flat surface.</li>
          <li>Don't touch it for ${c.countdown_s + c.duration_s} seconds (${c.countdown_s} s to let go, ${c.duration_s} s recording).</li>`}
          <li>Each stick gets the lowest whole % above the larger of its resting peak and ${c.flicks ? "where it stopped after a flick" : "nothing else"}, plus ${c.margin_pct}%, never below ${c.start_pct}%. It's a starting point for Fortnite's slider: check it in game.</li></ol>
        ${st.state === "connected" ? `<button class="btn btn-primary" id="dz-go">${ICON.play}Start deadzone test</button>`
          : callout("warn", `<b>${esc(st.message || "No controller connected.")}</b>`)}</div></div>`;
    const b = $("#dz-go", page); if (b) b.onclick = () => { $("#dz-result", page).innerHTML = ""; startJob("deadzone"); };
  };
  const onJob = j => {
    if (!j || j.kind !== "deadzone") return;
    if (!FINISHED.includes(j.phase)) {
      const P = {
        flicking: [c.flick_s, "flick", true, "Flick each stick and let go"],
        letgo: [c.countdown_s, "let go", false, "Put the controller down"],
        recording: [c.duration_s, "recording", true, "Recording. Don't touch the controller."],
      }[j.phase];
      if (!P) return;
      $("#dz-run", page).innerHTML = `<div class="runner">${countRing(j.remaining_s || 0, P[0], P[1], P[2])}
        <div><h3>${P[3]}</h3><p>${esc(j.message)}</p>
        <button class="btn btn-ghost" id="dz-x">${ICON.stop}Cancel</button></div></div>`;
      $("#dz-x", page).onclick = cancelJob;
      return;
    }
    idle();
    if (!takeResult(j)) return;
    if (j.phase === "done") { showResult(j.result); loadHistory(); }
    else $("#dz-result", page).innerHTML = `<div class="callouts">${callout(j.phase === "error" ? "crit" : "info", esc(j.message))}</div>`;
  };
  const card = (name, s, pts, color) => `<div class="res-card"><div>
      <h4><span class="key-band" style="background:${color}"></span>${name} stick</h4>
      <div class="res-big">${s.recommended_pct}%<small>deadzone to start from</small></div>
      <dl><dt>Resting peak</dt><dd>${fmt.pct(s.peak_pct, 2)}</dd>
        <dt>After flicks</dt><dd>${s.release_count ? `up to ${fmt.pct(s.release_max_pct, 2)} (${s.release_count} releases)` : (s.release_count === 0 ? "no clean releases" : "not measured")}</dd>
        <dt>Rests at (x, y)</dt><dd>${fmt.pct(s.offset_x_pct, 2)}, ${fmt.pct(s.offset_y_pct, 2)}</dd>
        <dt>Wobble (RMS)</dt><dd>${fmt.pct(s.noise_pct, 3)}</dd>
        <dt>Verdict</dt><dd>${s.drift ? `<span class="warn-ink">${s.basis === "release" ? "Stops off centre" : "Drifts"}</span>` : '<span class="ok-ink">No drift</span>'}</dd></dl></div>
      <canvas data-stick="${name.toLowerCase()}" title="Every resting position; dashed ring = the deadzone to start from"></canvas></div>`;
  const showResult = r => {
    const warn = r.warnings.map(w => callout(r.status === "moved" ? "warn" : "info", esc(w))).join("");
    const head = r.status === "ok"
      ? callout("info", `<b>Saved for ${esc(r.device)}.</b> ${r.reports.toLocaleString()} reports in ${r.duration_s} s.`) + (r.note ? callout("info", esc(r.note)) : "")
        + (r.timing && r.timing.seconds ? callout("info", `Logger during the test: ${loggerFoot(r.timing)}${r.timing.skipped ? ". Skipped reports may be normal for your pad: compare with a run where nothing else was running." : ""}`) : "")
      : callout("warn", "<b>Not saved: the controller wasn't resting.</b>");
    $("#dz-result", page).innerHTML = `<div class="callouts">${head}${warn}</div>
      ${r.status === "ok" ? `<div class="result-grid">${card("Left", r.left, r.points.left, css("--s-left"))}${card("Right", r.right, r.points.right, css("--s-right"))}</div>` : ""}`;
    if (r.status === "ok") {
      drawScatter($('canvas[data-stick="left"]', page), r.points.left, r.left.recommended_pct, css("--s-left"));
      drawScatter($('canvas[data-stick="right"]', page), r.points.right, r.right.recommended_pct, css("--s-right"));
    }
  };

  const devs = (await api("devices")).devices;
  const sel = $("#dz-dev", page);
  sel.innerHTML = devs.length ? devs.map(d => `<option value="${d.id}" ${d.id === devId ? "selected" : ""}>${esc(d.display)}</option>`).join("") : "<option>No controllers yet</option>";
  sel.onchange = () => loadHistory();
  const myCharts = [];
  const loadHistory = async () => {
    const id = sel.value;
    let tests = [];
    try { tests = id && !isNaN(+id) ? (await api("deadzone?device=" + id)).tests : []; }
    catch (e) { if (alive()) $("#dz-chart", page).innerHTML = `<div class="chart-empty" style="height:120px">Couldn't load the history: ${esc(e.message)}</div>`; return; }
    if (!alive()) return;   // this view was replaced while loading: leave the new one's chart alone
    dropCharts(myCharts);
    const el = $("#dz-chart", page);
    el.innerHTML = "";
    if (!tests.length) {
      el.innerHTML = `<div class="chart-empty" style="height:120px">No tests yet for this controller.</div>`;
      $("#dz-table", page).innerHTML = "";
      return;
    }
    const asc = [...tests].reverse();
    myCharts.push(chart(el, {
      height: 240,
      data: [asc.map(t => t.created_at), asc.map(t => t.left_peak), asc.map(t => t.right_peak)],
      series: [{ label: "Left", color: css("--s-left") }, { label: "Right", color: css("--s-right") }],
      yFmt: v => v + "%",
      tip: (u, i) => tipRow(css("--s-left"), "Left", `${fmt.pct(asc[i].left_peak, 2)} → ${asc[i].left_rec}%`)
        + tipRow(css("--s-right"), "Right", `${fmt.pct(asc[i].right_peak, 2)} → ${asc[i].right_rec}%`),
    }));
    $("#dz-table", page).innerHTML = `<table class="plain"><tr><th>When</th><th class="n">Left peak</th><th class="n">Left deadzone</th><th class="n">Right peak</th><th class="n">Right deadzone</th><th class="n">Reports</th></tr>
      ${tests.slice(0, 12).map(t => `<tr class="click" data-t="${t.id}"><td>${fmt.dt(t.created_at)}</td><td class="n">${fmt.pct(t.left_peak, 2)}</td><td class="n"><b>${t.left_rec}%</b></td>
        <td class="n">${fmt.pct(t.right_peak, 2)}</td><td class="n"><b>${t.right_rec}%</b></td><td class="n">${t.reports.toLocaleString()}</td></tr>`).join("")}</table>`;
    $("#dz-table", page).onclick = ev => {
      const tr = ev.target.closest("[data-t]");
      if (!tr) return;
      const t = tests.find(x => x.id === +tr.dataset.t);
      const L = { ...t.details.left }, R = { ...t.details.right };
      showResult({ status: t.status, device: t.device, reports: t.reports, duration_s: t.duration_s, left: L, right: R,
        points: t.details.points || {}, warnings: t.details.warnings || [], note: t.details.note, timing: t.details.timing });
      $("#view").scrollTo({ top: 0, behavior: "smooth" });
    };
  };
  idle();
  return {
    mounted() { loadHistory(); if (S.job && S.job.kind === "deadzone") onJob(S.job); },
    onJob,
    onStatus(s) {
      const was = st.state;
      Object.assign(st, { state: s.state, message: s.message, device: s.device });
      if (was !== s.state && !jobRunning("deadzone")) idle();
    },
  };
}

// ---------------------------------------------------------------- sessions view (Milestone 2)
const mmss = s => s == null ? "–" : `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
const STATUS_TEXT = { ok: "Clean", warnings: "Warnings", incomplete: "Incomplete" };
const STOPPED_TEXT = { time: "ran the full time", hotkey: "stopped with the hotkey", dashboard: "stopped from the dashboard",
  controller: "stopped: controller disconnected", capture: "stopped: screen capture failed" };

async function viewSessions(root, arg) {
  if (arg) return viewSession(root, +arg);
  const gen = S.viewGen, alive = () => S.viewGen === gen;
  setCrumbs(`<h1>Sessions</h1><span class="sub">Controller and screen, recorded together</span>`);
  const data = await api("sessions");
  const keys = data.hotkeys;
  root.innerHTML = `<div class="page">
    <section class="panel"><div id="ses-run"></div></section>
    <section class="panel"><div class="panel-head"><h2>Recorded sessions</h2>
      <span class="hint">Raw frames of the newest ${data.keep_recordings} stay on disk until you check their analysis; scores, stills and timings stay for all.</span></div>
      <div id="ses-list"></div></section></div>`;
  const page = root.firstElementChild;
  const inp = data.inputs;
  const profs = (await api("profiles")).profiles;
  const profOpts = `<option value="">No profile</option>` + profs.map(p => `<option value="${p.id}" ${p.id === inp.profile_id ? "selected" : ""}>${esc(p.name)} (v${p.latest.version})</option>`).join("");

  const idle = () => {
    const blocked = !data.capture.ok ? callout("warn", `<b>Screen capture isn't available.</b> ${esc(data.capture.message)}`)
      : S.status && S.status.state !== "connected" ? callout("warn", `<b>${esc((S.status && S.status.message) || "No controller connected.")}</b>`) : "";
    $("#ses-run", page).innerHTML = `<div class="runner">
      <svg class="count-ring" viewBox="0 0 180 180"><circle class="bg" cx="90" cy="90" r="78"/><rect x="58" y="62" width="64" height="56" rx="8" style="fill:none;stroke:var(--ink-3);stroke-width:3"/><circle cx="90" cy="90" r="11" style="fill:var(--crit);stroke:none"/></svg>
      <div style="flex:1"><h3>Record a session</h3>
        <div class="form-row">
          <label class="field">Map / island code<input id="ses-map" maxlength="80" value="${esc(inp.map)}" placeholder="e.g. 2653-4796-4758"></label>
          <label class="field">Game version or date<input id="ses-ver" maxlength="40" value="${esc(inp.game_version)}" placeholder="e.g. v33.10"></label>
          <label class="field">Profile<select id="ses-prof" class="select">${profOpts}</select></label>
          <label class="field">Length (s)<input id="ses-len" class="short" type="number" min="10" max="3600" step="10" value="${Math.round(inp.length_s)}"></label>
          <button class="btn btn-primary" id="ses-go" ${data.capture.ok ? "" : "disabled"}>${ICON.play}Start session</button>
        </div>
        <ol class="steps">
          <li>Put Fortnite in <b>Windowed Fullscreen</b> on the main monitor and load into your aim map.</li>
          <li>Press Start here, or <span class="kbd">${esc(keys.start)}</span> in the game. ${data.countdown_s ? `${data.countdown_s} short beeps, then a higher beep: recording.` : "A beep: recording."}</li>
          <li>Play. One long beep means it's done; <span class="kbd">${esc(keys.stop)}</span> stops early and keeps it.</li>
          <li>Nothing about your aim is shown until the session ends. Feedback is never shown during play.</li></ol>
        ${blocked}</div></div>`;
    const go = $("#ses-go", page);
    if (go) go.onclick = () => {
      const len = +$("#ses-len", page).value;
      if (!(len >= 10 && len <= 3600)) { toast("The length must be 10 to 3600 seconds."); return; }
      const pv = $("#ses-prof", page).value;
      startJob("session", { map: $("#ses-map", page).value, game_version: $("#ses-ver", page).value, length_s: len, profile_id: pv ? +pv : null });
    };
  };
  const onJob = j => {
    if (!j || j.kind !== "session") return;
    if (!FINISHED.includes(j.phase)) {
      const len = (j.params && j.params.length_s) || inp.length_s;
      const P = {
        starting: [0, "", false, "Starting"], preparing: [0, "", false, "Getting the screen recorder ready"],
        countdown: [data.countdown_s, "get ready", false, "Switch to the game"],
        recording: [len, "left", true, "Recording"], saving: [0, "", false, "Saving the session"],
        analysing: [0, "", false, "Finding the targets"],
      }[j.phase] || [0, "", false, j.phase];
      const remaining = j.remaining_s || 0;
      $("#ses-run", page).innerHTML = `<div class="runner">${countRing(remaining, P[0], P[1], P[2])}
        <div><h3>${P[3]}${j.phase === "recording" ? ` · ${mmss(remaining)} left` : ""}</h3>
        <p>${j.phase === "recording" ? "Nothing is shown here until the session ends." : esc(j.message)}</p>
        ${j.phase === "analysing" ? `<p class="small muted">The session is saved. You can play on; the results are ready in about a minute.</p>` : ""}
        ${["countdown", "recording"].includes(j.phase) ? `<button class="btn btn-ghost" id="ses-stop">${ICON.stop}Stop and keep it</button>
          <button class="btn btn-danger" id="ses-x">Discard</button>` : ""}</div></div>`;
      const st = $("#ses-stop", page); if (st) st.onclick = async () => { try { await post("session/stop"); } catch (e) { toast(`Couldn't stop: ${esc(e.message)}`, 7000); } };
      const x = $("#ses-x", page); if (x) x.onclick = cancelJob;
      return;
    }
    idle();
    if (!takeResult(j)) return;
    if (j.phase === "done") { location.hash = `#/sessions/${j.result.id}`; return; }
    $("#ses-run", page).insertAdjacentHTML("beforeend", `<div class="callouts">${callout(j.phase === "error" ? "crit" : "info", esc(j.message))}</div>`);
  };
  const list = () => {
    const rows = data.sessions;
    $("#ses-list", page).innerHTML = rows.length ? `<table class="plain"><tr><th>When</th><th>Map</th><th class="n">Length</th>
      <th class="n">Frames/s</th><th class="n">Missed</th><th class="n">Gaps &gt; 25 ms</th><th class="n">Reports/s</th><th>Profile</th><th class="n">Score</th><th>Targets</th><th>Status</th></tr>
      ${rows.map(r => `<tr class="click" data-s="${r.id}"><td>${fmt.dt(r.created_at)}</td><td>${esc(r.map || "–")}${r.game_version ? ` <span class="small muted">· ${esc(r.game_version)}</span>` : ""}</td>
        <td class="n">${mmss(r.length_s)}</td><td class="n">${r.capture_fps == null ? "–" : r.capture_fps.toFixed(1)}</td><td class="n">${r.missed_frames ?? "–"}</td>
        <td class="n">${r.big_gaps ?? "–"}</td><td class="n">${fmt.hz(r.report_hz)}</td>
        <td>${profLabel(r.profile, r.profile_version)}</td>
        <td class="n"><b>${r.score == null ? "–" : Math.round(r.score) + "%"}</b></td>
        <td>${targetsCell(r)}</td>
        <td><span class="chip ${r.status}">${STATUS_TEXT[r.status] || esc(r.status)}</span>${r.recording ? "" : ` <span class="small muted">stills only</span>`}</td></tr>`).join("")}</table>`
      : `<div class="chart-empty" style="height:110px">No sessions yet.</div>`;
    $("#ses-list", page).onclick = ev => { const tr = ev.target.closest("[data-s]"); if (tr) location.hash = `#/sessions/${tr.dataset.s}`; };
  };
  idle();
  list();
  let lastState = S.status && S.status.state;
  return {
    mounted() { if (S.job && S.job.kind === "session") onJob(S.job); },
    onJob,
    onStatus(s) {
      const was = lastState;
      lastState = s.state;
      if (was !== s.state && !jobRunning("session") && alive()) idle();   // controller came or went
    },
  };
}

async function viewSession(root, id) {
  const s = (await api("session?id=" + id)).session;
  const d = s.details, cap = d.capture || {}, ctl = d.controller || {}, a = s.analysis;
  setCrumbs(`<h1>Session</h1><span class="sub">${fmt.dt(s.created_at)} · ${esc(s.map || "no map name")}</span>`);
  const exp = cap.expected_fps || 165;
  const fpsOk = s.capture_fps != null && s.capture_fps >= 0.8 * exp;
  root.innerHTML = `<div class="page">
    <a class="back" href="#/sessions">← All sessions</a>
    <section class="panel" style="margin-top:10px">
      <div class="hero four">
        <div class="stat"><div class="stat-label">Screen</div><div class="stat-value">${s.capture_fps == null ? "–" : s.capture_fps.toFixed(1)}<span class="stat-unit">frames/s</span></div>
          <div class="stat-foot">${(s.frames || 0).toLocaleString()} frames · expected about ${exp} · <span class="${fpsOk ? "ok-ink" : "warn-ink"}">${fpsOk ? "good" : "low"}</span></div></div>
        <div class="stat"><div class="stat-label">Missed / long gaps</div><div class="stat-value">${s.missed_frames ?? "–"}<span class="stat-unit">/ ${s.big_gaps ?? "–"}</span></div>
          <div class="stat-foot">longest gap ${cap.gap_ms && cap.gap_ms.max != null ? cap.gap_ms.max + " ms" : "–"} · 99% under ${cap.gap_ms && cap.gap_ms.p99 != null ? cap.gap_ms.p99 + " ms" : "–"}</div></div>
        <div class="stat"><div class="stat-label">Controller</div><div class="stat-value">${fmt.hz(s.report_hz)}<span class="stat-unit">reports/s</span></div>
          <div class="stat-foot">${(s.reports || 0).toLocaleString()} reports · ${ctl.timing && ctl.timing.worst_gap_ms != null ? loggerFoot(ctl.timing) : ""}</div></div>
        <div class="stat"><div class="stat-label">Length</div><div class="stat-value md">${mmss(s.length_s)}</div>
          <div class="stat-foot">${STOPPED_TEXT[s.stopped_by] || esc(s.stopped_by || "")}</div></div>
      </div>
      <div class="callouts">
        ${(d.warnings || []).map(w => callout(s.status === "incomplete" ? "warn" : "info", esc(w))).join("")
          || callout("info", "<b>Clean recording:</b> no missed frames, no long gaps, no controller problems.")}
        ${callout("info", `Screen and controller share one clock (${esc(d.clock || "QueryPerformanceCounter")}): frames reached the recorder ${cap.age_ms && cap.age_ms.median != null ? `about ${cap.age_ms.median} ms` : "–"} after Windows showed them${cap.cpu_pct != null ? `; the recorder used ${cap.cpu_pct}% of one CPU core` : ""}. ${esc(d.device || "")}${s.game_version ? ` · game ${esc(s.game_version)}` : ""}`)}
      </div>
    </section>
    <section class="panel" id="se-about"></section>
    ${s.score ? `<section class="panel" id="se-aimpanel"></section>` : ""}
    <section class="panel"><div class="panel-head"><h2>Timeline</h2><span class="hint">Both on the shared clock. Gaps above ${cap.big_gap_ms || 25} ms are the ones counted above.</span></div>
      <div class="legend" style="margin-bottom:6px"><span><span class="key-line" style="background:var(--warn)"></span>Longest gap between frames (ms)</span></div>
      <div class="chart" id="se-gap"></div>
      <div class="legend" style="margin:14px 0 6px"><span><span class="key-line" style="background:var(--s-left)"></span>Left stick tilt (%)</span>
        <span><span class="key-line" style="background:var(--s-right)"></span>Right stick tilt (%)</span></div>
      <div class="chart" id="se-stick"></div>
      ${a ? `<div class="legend" style="margin:14px 0 6px"><span><span class="key-line" style="background:var(--s-right)"></span>Right stick tilt (%)</span>
        <span><span class="key-line" style="background:var(--warn)"></span>Crosshair to target, horizontal (target widths)</span></div>
      <div class="chart" id="se-combo"></div>` : ""}
      ${a ? `<div class="legend" style="margin:14px 0 6px"><span><span class="key-line" style="background:var(--s-left)"></span>Target right (+) / left (−) of the crosshair (px)</span>
        <span><span class="key-line" style="background:var(--warn)"></span>below (+) / above (−) (px)</span></div>
      <div class="chart" id="se-aim"></div>` : ""}</section>
    <section class="panel" id="se-targets"></section>
    <section class="panel"><div class="panel-head"><h2>Stills</h2><span class="hint">${s.crop_px}×${s.crop_px} px from the middle of the screen; kept after the raw frames are deleted.</span></div>
      ${s.stills.length ? `<div class="stills">${s.stills.map(p => `<figure><img loading="lazy" alt="Frame at ${mmss(p.at_s)}" src="/api/session/${s.id}/still/${p.name}"><figcaption>${mmss(p.at_s)}</figcaption></figure>`).join("")}</div>`
        : `<div class="chart-empty" style="height:80px">No stills.</div>`}</section>
    <section class="panel"><div class="panel-head"><h2>Files</h2></div>
      <p class="small muted">${s.recording ? `The raw frames are on disk in data/sessions/${esc(s.folder)}. They're deleted when you save the check above with nothing marked wrong, or when newer sessions push them out.` : "The raw frames are deleted; the stills, the timings and the target positions are kept."}</p>
      ${s.recording ? `<button class="btn btn-ghost" id="se-delrec">Delete the raw frames</button>` : ""}
      <button class="btn btn-danger" id="se-del">Delete this session</button></section></div>`;
  const page = root.firstElementChild;
  const tl = s.timeline, x = tl.t.map(t => s.created_at + t);
  chart($("#se-gap", page), { height: 170, data: [x, tl.gap_ms], series: [{ label: "Gap", color: css("--warn"), width: 1.5 }],
    yFmt: v => v + " ms", tip: (u, i) => tipRow(css("--warn"), "Longest gap", tl.gap_ms[i] == null ? "no frame" : tl.gap_ms[i] + " ms") + `<div class="small muted">${mmss(tl.t[i])} in</div>` });
  chart($("#se-stick", page), { height: 170, data: [x, tl.left, tl.right], yRange: () => [0, 100],
    series: [{ label: "Left", color: css("--s-left"), width: 1.5 }, { label: "Right", color: css("--s-right"), width: 1.5 }],
    yFmt: v => v + "%", tip: (u, i) => tipRow(css("--s-left"), "Left", tl.left[i] + "%") + tipRow(css("--s-right"), "Right", tl.right[i] + "%") + `<div class="small muted">${mmss(tl.t[i])} in</div>` });
  if (a) {
    const o = a.offsets, ox = o.t.map(t => s.created_at + t);
    chart($("#se-aim", page), { height: 170, data: [ox, o.dx, o.dy], yRange: (u, min, max) => { const m = Math.max(40, Math.abs(min), Math.abs(max)) * 1.1; return [-m, m]; },
      series: [{ label: "Right/left", color: css("--s-left"), width: 1.5 }, { label: "Below/above", color: css("--warn"), width: 1.5 }],
      yFmt: v => v + " px", tip: (u, i) => (o.dx[i] == null ? `<div class="small muted">no target in view</div>` :
        tipRow(css("--s-left"), "Right (+) / left (−)", o.dx[i] + " px") + tipRow(css("--warn"), "Below (+) / above (−)", o.dy[i] + " px")) + `<div class="small muted">${mmss(o.t[i])} in</div>` });
  }
  const act = async (path, done, body) => {
    try { const r = await post(path, body); if (r.ok) done(r); else toast(esc(r.message || r.error || "Couldn't do that.")); }
    catch (e) { toast(esc(e.message), 7000); }
  };
  targetsPanel($("#se-targets", page), s, act);
  if (s.score) aimPanel($("#se-aimpanel", page), s.score, s.profile);
  aboutPanel($("#se-about", page), s);
  if (a) {
    const o = a.offsets, ox = o.t.map(t => s.created_at + t);
    const tilt = o.t.map(t => { const k = Math.min(tl.t.length - 1, Math.max(0, Math.round(t / (tl.t[1] - tl.t[0] || 1)))); return tl.right[k]; });
    chart($("#se-combo", page), { height: 200, data: [ox, tilt, o.dist_w], yRange: () => [0, 100], yFmt: v => v + "%",
      y2: { range: (u, min, max) => [0, Math.max(2, max * 1.1)], fmt: v => v + "×" },
      series: [{ label: "Right stick", color: css("--s-right"), width: 1.2 }, { label: "Distance", color: css("--warn"), width: 1.5, scale: "y2" }],
      tip: (u, i) => tipRow(css("--s-right"), "Right stick", tilt[i] == null ? "–" : tilt[i] + "%") + tipRow(css("--warn"), "To target", o.dist_w[i] == null ? "no target in view" : o.dist_w[i] + " widths") + `<div class="small muted">${mmss(o.t[i])} in</div>` });
  }
  const dr = $("#se-delrec", page);
  if (dr) dr.onclick = () => { if (confirm("Delete this session's raw frames? The stills and timings stay.")) act(`session/${s.id}/delete-recording`, () => route(true)); };
  $("#se-del", page).onclick = () => { if (confirm("Delete this session completely? This can't be undone.")) act(`session/${s.id}/delete`, () => { location.hash = "#/sessions"; }); };
  const onJob = j => {
    if (!j || !((j.kind === "analyse" && j.params && j.params.id === s.id) || (j.kind === "session" && j.phase === "analysing"))) return;
    const box = $("#se-targets", page);
    if (!FINISHED.includes(j.phase)) {
      box.innerHTML = `<div class="panel-head"><h2>Targets</h2></div><p>${esc(j.message || "Starting the analysis.")}</p>`;
      return;
    }
    if (!takeResult(j)) return;
    if (j.phase === "done") route(true);
    else box.insertAdjacentHTML("beforeend", `<div class="callouts">${callout(j.phase === "error" ? "crit" : "info", esc(j.message))}</div>`);
  };
  return { mounted() { if (S.job) onJob(S.job); }, onJob };
}

// Milestone 4: the session's score and aim metrics, each with what it means.
// Milestone 5: what the session was: map, game version and profile, editable afterwards.
async function aboutPanel(box, s) {
  const pdata = await api("profiles"), profs = pdata.profiles;
  const label = Object.fromEntries(pdata.fields.map(f => [f.key, f]));
  const opts = `<option value="">No profile</option>` + profs.map(p => p.versions.map(v =>
    `<option value="${v.id}" ${v.id === s.profile_version_id ? "selected" : ""}>${esc(p.name)} v${v.version}${v.version === p.latest.version ? " (latest)" : ""}</option>`).join("")).join("");
  const set = s.profile ? s.profile.settings : null;
  box.innerHTML = `<div class="panel-head"><h2>About this session</h2><span class="hint">Changing the profile re-scores the session (some metrics use its settings)</span></div>
    <div class="form-row"><label class="field">Map / island code<input id="ab-map" maxlength="80" value="${esc(s.map || "")}"></label>
      <label class="field">Game version or date<input id="ab-ver" maxlength="40" value="${esc(s.game_version || "")}"></label>
      <label class="field">Profile<select id="ab-prof" class="select">${opts}</select></label>
      <button class="btn btn-ghost" id="ab-save">Save</button></div>
    ${set ? `<p class="small muted">${esc(s.profile.name)} v${s.profile.version}: ${Object.entries(set).filter(([k]) => k !== "extra").map(([k, v]) => `${esc(label[k] ? label[k].label : k)} ${esc(String(v))}${label[k] ? label[k].unit : ""}`).join(" · ")}${(set.extra || []).map(e => ` · ${esc(e.name)} ${esc(String(e.value))}`).join("")}</p>` : ""}`;
  $("#ab-save", box).onclick = async () => {
    const pv = $("#ab-prof", box).value;
    try { await post(`session/${s.id}/meta`, { map: $("#ab-map", box).value, game_version: $("#ab-ver", box).value, profile_version_id: pv ? +pv : null }); toast("Saved."); route(true); }
    catch (e) { toast(esc(e.message), 7000); }
  };
}

function aimPanel(box, m, prof) {
  const r = m.refinds || {}, st = m.stick || {}, tp = r.throughput;
  const num = (v, unit = "", d = 0) => v == null ? "–" : `${(+v).toFixed(d)}${unit}`;
  const height = h => h == null ? "–" : h < 0.15 ? "head" : h < 0.35 ? "chest" : h < 0.6 ? "belt" : "legs";
  const bias = b => b == null || Math.abs(b) < 0.1 ? "no lean to either side" : b > 0 ? `leans left of the target (${b.toFixed(2)})` : `leans right of the target (${(-b).toFixed(2)})`;
  const row = (label, value, note) => `<tr><td>${label}</td><td class="n"><b>${value}</b></td><td class="small muted">${note}</td></tr>`;
  box.innerHTML = `<div class="panel-head"><h2>Your aim</h2><span class="hint">Metrics v${m.version} · from the target positions and the controller</span></div>
    <div class="hero four">
      <div class="stat"><div class="stat-label">Score</div><div class="stat-value">${num(m.score, "", 1)}<span class="stat-unit">% on target</span></div>
        <div class="stat-foot">time the crosshair was on a target, over the whole session</div></div>
      <div class="stat"><div class="stat-label">While a target was in view</div><div class="stat-value">${num(m.on_in_view, "", 1)}<span class="stat-unit">%</span></div>
        <div class="stat-foot">a target was in view ${num(m.in_view, "%", 1)} of the session</div></div>
      <div class="stat"><div class="stat-label">Re-finding a target</div><div class="stat-value">${num(r.first_on_ms)}<span class="stat-unit">ms</span></div>
        <div class="stat-foot">to first touch (median of ${r.touched ?? 0}) · settled in ${num(r.settle_ms, " ms")}</div></div>
      <div class="stat"><div class="stat-label">Typical miss</div><div class="stat-value">${num(m.miss_widths, "", 2)}<span class="stat-unit">widths</span></div>
        <div class="stat-foot">from the target's centre, in its own widths · ${bias(m.bias)}</div></div>
    </div>
    <table class="plain">
      ${row("Aimed in", `${num(m.aimed && m.aimed.on_in_view, "%", 1)}`, `on target while in view, over ${num(m.aimed && m.aimed.seconds, " s", 0)} aimed in (${num(m.aimed_share, "%", 0)} of the session)`)}
      ${m.hip && m.hip.seconds >= 3 ? row("Hip-fire", num(m.hip.on_in_view, "%", 1), `on target while in view, over ${num(m.hip.seconds, " s", 0)}`) : ""}
      ${row("First half / second half", `${num(m.halves && m.halves[0], "%")} / ${num(m.halves && m.halves[1], "%")}`, "on target in each half: a big drop can mean tiring or a break in play")}
      ${row("Where on the body", `${height(m.aim_height)} (${num(m.aim_height, "", 2)})`, `0 = top of the target, 1 = its feet, while the crosshair is on it horizontally${m.above_head ? ` · above the head ${num(m.above_head, "%", 1)} of that time` : ""}`)}
      ${row("Passing through the target", `${num(m.crossings_per_min, "", 0)} / min`, "from one side to the other within 250 ms: overshooting a moving target")}
      ${row("Re-finds", `${r.count ?? 0}`, `targets that came into view off the crosshair; ${r.touched ?? 0} touched within 1.5 s, ${r.settled ?? 0} settled (on for 150 ms)`)}
      ${row("Overshoot on re-finds", num(r.overshoot_pct, "%", 0), "passed to the other side after the first touch, before settling")}
      ${row("Corrections per re-find", num(r.corrections, "", 1), "turns in the error's direction before settling (median)")}
      ${row("Path", num(r.path, "×", 2), "how far the error travelled compared with the straight distance (1× = straight)")}
      ${row("Throughput", tp ? `≈ ${tp.bits_per_s} bits/s` : "–", tp ? `approximate, from ${tp.n} settled re-finds; thumbstick studies report about 1.5–2.4` : "needs 10 or more settled re-finds")}
      ${row("Right stick", `${num(st.tilt_in_view, "%")} tilt`, `median while a target was in view · full tilt ${num(st.full_tilt_pct, "%", 1)} of that time · ${num(st.reversals_per_s, "", 2)} left/right reversals a second`)}
      ${row("Average / worst miss", `${num(m.miss_mean, "", 2)} / ${num(m.miss_p95, "", 2)}`, "target widths, while in view; worst = the 95th percentile (the single worst frame is noise)")}
      ${row("Jitter", num(m.jitter_pct, "%", 1), "how much the error wobbles around its own 100 ms average near the target, as % of a target width: shakiness")}
      ${row("Undershoot on re-finds", num(r.undershoot_pct, "%", 0), "the approach stalled short of the target, then nudged forward")}
      ${m.settings ? row("In the Tweak Zone", m.settings.in_tweak_zone_pct == null ? "–" : `${m.settings.in_tweak_zone_pct}%`, `of right-stick movement at or under the Tweak Zone (${m.settings.tweak_zone ?? "?"}%), from ${esc(prof ? prof.name + " v" + prof.version : "the profile")}; approximate, Fortnite's exact shape isn't published`)
        + row("Under the dead zone", m.settings.under_deadzone_pct == null ? "–" : `${m.settings.under_deadzone_pct}%`, `of right-stick movement at or under the game's right dead zone (${m.settings.deadzone ?? "?"}%): input the game ignores`)
        : row("Tweak Zone use", "–", "pick this session's profile above to see how much of your stick movement falls in the Tweak Zone and under the dead zone")}
    </table>
    ${(r.list || []).length ? `<h3 class="section-title">Re-finds</h3>
      <p class="small muted">Each time a target came into view off the crosshair (the spec's flick list). Widths are the target's own width.</p>
      <div style="max-height:320px;overflow:auto"><table class="plain"><tr><th>At</th><th class="n">From</th><th class="n">First touch</th><th class="n">Settled</th><th>Overshoot</th><th>Undershoot</th><th class="n">Corrections</th><th class="n">Path</th></tr>
      ${r.list.map(i => `<tr><td>${mmss(i.t_s)}</td><td class="n">${num(i.start_widths, "", 1)}</td><td class="n">${i.first_on_ms == null ? "–" : i.first_on_ms + " ms"}</td>
        <td class="n">${i.settle_ms == null ? "–" : i.settle_ms + " ms"}</td><td>${i.overshoot ? "yes" : ""}</td><td>${i.undershoot ? "yes" : ""}</td>
        <td class="n">${i.corrections}</td><td class="n">${i.path == null ? "–" : i.path + "×"}</td></tr>`).join("")}</table></div>` : ""}
    <p class="small muted" style="margin-top:10px">On target means the crosshair (the middle of the recorded square) is inside the target's box. The box is the detector's,
      so the numbers compare sessions on the same map and settings; they aren't an exact hitbox. Definitions and sources: DETAILS.md, "Your aim".</p>`;
}

// The list's "Targets" cell: how much of the session had the target placed, and the check.
function targetsCell(r) {
  if (r.seen_pct == null) return `<span class="small muted">${r.recording ? "not analysed" : "–"}</span>`;
  const found = (r.seen_pct + (r.filled_pct || 0)).toFixed(0) + "%";
  const chk = r.checked_at == null ? `<span class="chip warnings">check</span>`
    : r.check_wrong ? `<span class="chip incomplete">${r.check_total - r.check_wrong}/${r.check_total}</span>`
    : `<span class="chip ok">${r.check_total}/${r.check_total}</span>`;
  return `${found} ${chk}`;
}

// Milestone 3 on a session's page: where the target was found, the owner's check, the turn rate.
function targetsPanel(box, s, act) {
  const a = s.analysis;
  if (!a) {
    box.innerHTML = `<div class="panel-head"><h2>Targets</h2></div>
      <p class="small muted">${s.recording ? "This session hasn't been analysed yet." : "Recorded before the analysis existed, and its raw frames are gone."}</p>
      ${s.recording ? `<button class="btn btn-primary" id="se-analyse">${ICON.play}Find the targets</button>` : ""}`;
    const b = $("#se-analyse", box);
    if (b) b.onclick = () => startJob("analyse", { id: s.id });
    return;
  }
  const d = a.details, h = d.target_height_px, tr = d.turn || {};
  const found = a.seen_pct + (a.filled_pct || 0);
  const checked = a.checked_at != null;
  const wrong = new Set(a.check_frames.filter(f => f.wrong).map(f => f.name));
  const turnBody = () => {
    if (!tr.ok) return callout("info", `<b>Turn rate not measured.</b> ${esc(tr.note || "")}${tr.smallest_tilt_pct != null ? ` The smallest right-stick tilt your pad sent was ${tr.smallest_tilt_pct}%: ${tr.smallest_tilt_pct < 1 ? "it rescales after its own deadzone, so the size of that deadzone can't be read from the values" : "below that it sends 0 (the pad's own deadzone)"}.` : ""}`);
    const part = (name, c) => c ? `<div class="stat"><div class="stat-label">${name}</div><div class="stat-value">${c.full_speed ?? "–"}<span class="stat-unit">px/s at full tilt</span></div>
      <div class="stat-foot">starts turning at ${c.starts_at_pct ?? "–"}% tilt · ${c.points} moments</div></div>` : "";
    return `<div class="hero four">${part("Hip-fire", tr.hip)}${part("Aimed in", tr.aimed)}
      <div class="stat"><div class="stat-label">Delay</div><div class="stat-value">${tr.delay_ms}<span class="stat-unit">ms</span></div><div class="stat-foot">stick to screen</div></div></div>
      <div class="chart" id="se-turn"></div><p class="small muted">${esc(tr.note)}</p>`;
  };
  box.innerHTML = `<div class="panel-head"><h2>Targets</h2><span class="hint">Detector v${a.version} · ${d.ms_per_frame} ms per frame</span></div>
    <div class="hero four">
      <div class="stat"><div class="stat-label">Target placed</div><div class="stat-value">${found.toFixed(1)}<span class="stat-unit">% of frames</span></div>
        <div class="stat-foot">found ${a.seen_pct}% · filled in ${a.filled_pct}% (short misses)</div></div>
      <div class="stat"><div class="stat-label">Your check</div><div class="stat-value md">${checked ? `${a.check_total - a.check_wrong} of ${a.check_total} right` : "Not done yet"}</div>
        <div class="stat-foot">${checked ? (a.check_wrong ? "kept the raw frames so the detector can be improved" : "nothing marked wrong") : "below: mark any frame that's wrong"}</div></div>
      <div class="stat"><div class="stat-label">Target size</div><div class="stat-value">${h ? Math.round(h.median) : "–"}<span class="stat-unit">px tall</span></div>
        <div class="stat-foot">${h ? `most between ${Math.round(h.p5)} and ${Math.round(h.p95)} px` : ""}</div></div>
      <div class="stat"><div class="stat-label">No target</div><div class="stat-value">${(100 - found).toFixed(1)}<span class="stat-unit">%</span></div>
        <div class="stat-foot">respawns, flicks away, or missed</div></div>
    </div>
    <h3 class="section-title">Is this right?</h3>
    <p class="small muted">${a.check_frames.length} random frames. Green box: target found; yellow: filled in between two found frames; no box: no target found.
      Click every frame where that's wrong (a box on something else, a visible target without a box, or a box clearly off the target), then save.</p>
    <div class="stills check" id="se-check">${a.check_frames.map(f => `<figure data-f="${f.name}" class="${wrong.has(f.name) ? "wrong" : ""}" tabindex="0" role="button" aria-pressed="${wrong.has(f.name)}">
      <img loading="lazy" alt="Check frame at ${mmss(f.at_s)}" src="/api/session/${s.id}/check/${f.name}?v=${Math.round(a.created_at)}"><figcaption>${mmss(f.at_s)}<span class="wrong-tag">wrong</span></figcaption></figure>`).join("")}</div>
    <div style="margin-top:12px;display:flex;gap:8px;flex-wrap:wrap">
      <button class="btn btn-primary" id="se-save-check">${checked ? "Save the check again" : "Save the check"}</button>
      ${s.recording ? `<button class="btn btn-ghost" id="se-reanalyse">Analyse again</button>` : ""}</div>
    <h3 class="section-title" style="margin-top:22px">Turn rate</h3>${turnBody()}`;
  const grid = $("#se-check", box);
  const toggle = fig => { fig.classList.toggle("wrong"); fig.setAttribute("aria-pressed", fig.classList.contains("wrong")); };
  grid.onclick = ev => { const f = ev.target.closest("[data-f]"); if (f) toggle(f); };
  grid.onkeydown = ev => { if (ev.key === " " || ev.key === "Enter") { const f = ev.target.closest("[data-f]"); if (f) { ev.preventDefault(); toggle(f); } } };
  $("#se-save-check", box).onclick = () => {
    const marked = [...grid.querySelectorAll("figure.wrong")].map(f => f.dataset.f);
    const sure = marked.length || !s.recording || confirm("Nothing marked wrong: the raw frames of this session will be deleted (the target positions, stills and timings stay). Save?");
    if (sure) act(`session/${s.id}/check`, r => { toast(r.deleted ? "Check saved; the raw frames are deleted." : `Check saved: ${r.total - r.wrong} of ${r.total} right.`); route(true); }, { wrong: marked });
  };
  const re = $("#se-reanalyse", box);
  if (re) re.onclick = () => { if (!checked || confirm("Analyse again? This clears your check.")) startJob("analyse", { id: s.id }); };
  if (tr.ok) {
    const xs = [...new Set([...(tr.hip ? tr.hip.curve : []), ...(tr.aimed ? tr.aimed.curve : [])].map(c => c.pct))].sort((p, q) => p - q);
    const at = (c, p) => { const e = c && c.curve.find(k => k.pct === p); return e ? e.speed : null; };
    const hip = xs.map(p => at(tr.hip, p)), aim = xs.map(p => at(tr.aimed, p));
    chart($("#se-turn", box), { height: 200, data: [xs, hip, aim], xTime: false, xRange: () => [0, 100], xFmt: v => v + "%",
      series: [{ label: "Hip-fire", color: css("--s-left"), width: 2 }, { label: "Aimed in", color: css("--s-right"), width: 2 }],
      yFmt: v => v + " px/s", tipHead: (u, i) => `${xs[i]}% tilt`,
      tip: (u, i) => tipRow(css("--s-left"), "Hip-fire", hip[i] == null ? "–" : hip[i] + " px/s") + tipRow(css("--s-right"), "Aimed in", aim[i] == null ? "–" : aim[i] + " px/s") });
  }
}


// ---------------------------------------------------------------- Milestone 5: home, profiles, calibration
const profLabel = (name, v) => name ? `${esc(name)} <span class="small muted">v${v}</span>` : `<span class="muted">no profile</span>`;

async function viewHome(root) {
  setCrumbs(`<h1>Home</h1><span class="sub">Am I improving?</span>`);
  const h = await api("home");
  const L = h.latest, cp = h.current_profile, tr = h.trend;
  const best = tr.length ? Math.max(...tr.map(r => r.score)) : null;
  // Game-version changes along the trend (review F16: scores from different patches aren't comparable)
  const changes = tr.filter((r, i) => i && (r.game_version || "") !== (tr[i - 1].game_version || ""));
  root.innerHTML = `<div class="page">
    <section class="panel"><div class="hero four">
      <div class="stat"><div class="stat-label">Latest score</div><div class="stat-value">${L ? L.score.toFixed(1) : "–"}<span class="stat-unit">% on target</span></div>
        <div class="stat-foot">${L ? `<a href="#/sessions/${L.id}">${fmt.dt(L.created_at)}</a> · ${esc(L.map || "no map name")}` : "no scored session yet"}</div></div>
      <div class="stat"><div class="stat-label">Best</div><div class="stat-value">${best == null ? "–" : best.toFixed(1)}<span class="stat-unit">%</span></div>
        <div class="stat-foot">${tr.length} scored session${tr.length === 1 ? "" : "s"} of ${h.sessions}</div></div>
      <div class="stat"><div class="stat-label">Current profile</div><div class="stat-value md">${cp ? esc(cp.name) : "None"}</div>
        <div class="stat-foot">${cp ? `version ${cp.latest.version} · ${cp.sessions} session${cp.sessions === 1 ? "" : "s"}` : ""} · <a href="#/profiles">Profiles</a></div></div>
      <div class="stat"><div class="stat-label">Re-finding (latest)</div><div class="stat-value">${L && L.refind_ms != null ? Math.round(L.refind_ms) : "–"}<span class="stat-unit">ms</span></div>
        <div class="stat-foot">time to first touch a target that came into view</div></div>
    </div></section>
    <section class="panel"><div class="panel-head"><h2>Score over time</h2><span class="hint">Each point is a session. Compare sessions on the same map, game version and profile.</span></div>
      <div class="legend" style="margin-bottom:6px"><span><span class="key-line" style="background:var(--s-right)"></span>Score: on target, whole session (%)</span>
        <span><span class="key-line" style="background:var(--s-left)"></span>On target while in view (%)</span></div>
      ${tr.length ? `<div class="chart" id="home-trend"></div>` : `<div class="chart-empty" style="height:160px">Scores appear here once a session is analysed.</div>`}
      ${changes.length ? `<div class="callouts">${callout("info", `<b>Game version changed</b> ${changes.map(r => `at ${fmt.dt(r.created_at)} (to ${esc(r.game_version || "blank")})`).join(", ")}. Scores across a patch may not compare.`)}</div>` : ""}
    </section>
    <section class="panel"><div class="panel-head"><h2>Recent sessions</h2><a class="hint" href="#/sessions">All sessions</a></div>
      ${h.recent.length ? `<table class="plain"><tr><th>When</th><th>Map</th><th>Profile</th><th class="n">Score</th><th class="n">Re-find</th><th>Targets</th></tr>
        ${h.recent.map(r => `<tr class="click" data-s="${r.id}"><td>${fmt.dt(r.created_at)}</td><td>${esc(r.map || "–")}</td><td>${profLabel(r.profile, r.profile_version)}</td>
          <td class="n"><b>${r.score == null ? "–" : r.score.toFixed(1) + "%"}</b></td><td class="n">${r.refind_ms == null ? "–" : Math.round(r.refind_ms) + " ms"}</td><td>${targetsCell(r)}</td></tr>`).join("")}</table>`
        : `<div class="chart-empty" style="height:90px">No sessions yet. <a href="#/sessions">Record one</a>.</div>`}
    </section></div>`;
  const page = root.firstElementChild;
  page.onclick = ev => { const tr_ = ev.target.closest("[data-s]"); if (tr_) location.hash = `#/sessions/${tr_.dataset.s}`; };
  if (tr.length) {
    const x = tr.map(r => r.created_at), sc = tr.map(r => r.score), iv = tr.map(r => r.on_in_view);
    chart($("#home-trend", page), { height: 240, data: [x, sc, iv], yRange: () => [0, 100], yFmt: v => v + "%",
      series: [{ label: "Score", color: css("--s-right"), width: 2 }, { label: "In view", color: css("--s-left"), width: 1.5, dash: [4, 4] }],
      tip: (u, i) => tipRow(css("--s-right"), "Score", sc[i].toFixed(1) + "%") + tipRow(css("--s-left"), "While in view", iv[i] == null ? "–" : iv[i].toFixed(1) + "%")
        + `<div class="small muted">${esc(tr[i].map || "no map")} · ${tr[i].profile ? esc(tr[i].profile) + " v" + tr[i].profile_version : "no profile"}${tr[i].game_version ? " · " + esc(tr[i].game_version) : ""}</div>` });
  }
  return {};
}

async function viewProfiles(root, arg) {
  setCrumbs(`<h1>Profiles</h1><span class="sub">Your Fortnite controller settings, typed in; every edit is kept as a version</span>`);
  const data = await api("profiles");
  const F = data.fields;
  let editing = arg === "new" ? null : (arg ? +arg : (data.current || (data.profiles[0] && data.profiles[0].id) || null));
  const show = (v, f) => v == null || v === "" ? "–" : `${esc(String(v))}${f && f.unit ? f.unit : ""}`;
  const diff = (a, b) => {          // changed fields between two versions
    const out = [];
    for (const f of F) if ((a[f.key] ?? null) !== (b[f.key] ?? null)) out.push(`${esc(f.label)}: ${show(b[f.key], f)} → ${show(a[f.key], f)}`);
    const ea = Object.fromEntries((a.extra || []).map(e => [e.name, e.value])), eb = Object.fromEntries((b.extra || []).map(e => [e.name, e.value]));
    for (const k of new Set([...Object.keys(ea), ...Object.keys(eb)])) if (ea[k] !== eb[k]) out.push(`${esc(k)}: ${show(eb[k])} → ${show(ea[k])}`);
    return out;
  };
  root.innerHTML = `<div class="page"><div class="two">
    <section class="panel"><div class="panel-head"><h2>Profiles</h2><a class="btn btn-ghost" href="#/profiles/new">New profile</a></div><div id="pr-list"></div></section>
    <section class="panel" id="pr-edit"></section></div>
    <section class="panel" id="pr-hist"></section></div>`;
  const page = root.firstElementChild;
  $("#pr-list", page).innerHTML = data.profiles.length ? `<table class="plain"><tr><th>Name</th><th class="n">Version</th><th class="n">Sessions</th><th></th></tr>
    ${data.profiles.map(p => `<tr class="click${p.id === editing ? " sel" : ""}" data-p="${p.id}"><td><b>${esc(p.name)}</b>${p.current ? ` <span class="chip ok">current</span>` : ""}</td>
      <td class="n">v${p.latest.version}</td><td class="n">${p.sessions}</td>
      <td class="n">${p.current ? "" : `<button class="btn btn-ghost" data-cur="${p.id}">Make current</button>`}</td></tr>`).join("")}</table>`
    : `<p class="small muted">No profiles yet. A profile holds your Fortnite controller settings; each session keeps the version it was played with.</p>`;
  $("#pr-list", page).onclick = async ev => {
    const c = ev.target.closest("[data-cur]");
    if (c) { ev.stopPropagation(); try { await post(`profile/${c.dataset.cur}/current`); toast("Current profile changed."); route(true); } catch (e) { toast(esc(e.message), 7000); } return; }
    const r = ev.target.closest("[data-p]"); if (r) location.hash = `#/profiles/${r.dataset.p}`;
  };
  const p = editing ? data.profiles.find(x => x.id === editing) : null;
  const cur = p ? p.latest.settings : {};
  const extras = (cur.extra || []).slice();
  const form = () => {
    $("#pr-edit", page).innerHTML = `<div class="panel-head"><h2>${p ? `Edit ${esc(p.name)}` : "New profile"}</h2>
        <span class="hint">${p ? `Saving changed settings makes version ${p.latest.version + 1}; version ${p.latest.version} stays as it was` : "Type the values from Fortnite's controller settings"}</span></div>
      <div class="form-row"><label class="field">Name<input id="pr-name" maxlength="60" value="${esc(p ? p.name : "")}" placeholder="e.g. Main settings"></label></div>
      <div class="pf-grid">${F.map(f => `<label class="field">${esc(f.label)}${f.unit ? ` (${f.unit})` : ""}
        <input data-k="${f.key}" ${f.kind === "number" ? `inputmode="decimal"` : `maxlength="40"`} value="${esc(cur[f.key] == null ? "" : String(cur[f.key]))}"></label>`).join("")}</div>
      <h3 class="section-title">Other settings</h3>
      <p class="small muted">Anything else from the settings screen, as name and value (for example Look Input Curve: Linear).</p>
      <div id="pr-extra">${extras.map((e, i) => `<div class="form-row"><label class="field">Name<input data-en="${i}" maxlength="60" value="${esc(e.name)}"></label>
        <label class="field">Value<input data-ev="${i}" maxlength="40" value="${esc(String(e.value))}"></label><button class="btn btn-ghost" data-rm="${i}">Remove</button></div>`).join("")}</div>
      <button class="btn btn-ghost" id="pr-add">Add a setting</button>
      <div class="form-row" style="margin-top:14px"><label class="field" style="flex:1">What changed (optional)<input id="pr-note" maxlength="200" style="width:100%" placeholder="e.g. right dead zone 10 → 8"></label></div>
      <button class="btn btn-primary" id="pr-save">${p ? "Save" : "Create profile"}</button>`;
    const box = $("#pr-edit", page);
    const read = () => {
      const settings = {};
      for (const inp of box.querySelectorAll("[data-k]")) settings[inp.dataset.k] = inp.value.trim();
      settings.extra = extras.map((e, i) => ({ name: box.querySelector(`[data-en="${i}"]`).value, value: box.querySelector(`[data-ev="${i}"]`).value }));
      return settings;
    };
    $("#pr-add", box).onclick = () => { const s = read(); extras.splice(0, extras.length, ...s.extra, { name: "", value: "" }); keep(s); };
    box.onclick = ev => { const rm = ev.target.closest("[data-rm]"); if (!rm) return; const s = read(); s.extra.splice(+rm.dataset.rm, 1); extras.splice(0, extras.length, ...s.extra); keep(s); };
    const keep = s => {          // redraw with one more or one fewer extra row, keeping everything typed
      const name = $("#pr-name", box).value, note = $("#pr-note", box).value;
      Object.assign(cur, s); delete cur.extra; form();
      const nb = $("#pr-edit", page);
      for (const inp of nb.querySelectorAll("[data-k]")) inp.value = s[inp.dataset.k] ?? "";
      $("#pr-name", nb).value = name; $("#pr-note", nb).value = note;
    };
    $("#pr-save", box).onclick = async () => {
      const body = { name: $("#pr-name", box).value, settings: read(), note: $("#pr-note", box).value };
      try {
        const r = await post(p ? `profile/${p.id}` : "profiles", body);
        toast(p ? (r.profile.latest.version > p.latest.version ? `Saved as version ${r.profile.latest.version}.` : "Saved (no settings changed, so no new version).") : "Profile created.");
        location.hash = `#/profiles/${r.profile.id}`; route(true);
      } catch (e) { toast(esc(e.message), 7000); }
    };
  };
  form();
  $("#pr-hist", page).innerHTML = p ? `<div class="panel-head"><h2>Versions of ${esc(p.name)}</h2><span class="hint">Sessions keep the version they were played with</span></div>
    <table class="plain"><tr><th>Version</th><th>Saved</th><th class="n">Sessions</th><th>Changes</th></tr>
    ${p.versions.map((v, i) => `<tr><td><b>v${v.version}</b></td><td>${fmt.dt(v.created_at)}</td><td class="n">${v.sessions}</td>
      <td class="small">${v.note ? `<b>${esc(v.note)}</b><br>` : ""}${i < p.versions.length - 1 ? (diff(v.settings, p.versions[i + 1].settings).join("<br>") || "no setting changed") : "first version"}</td></tr>`).join("")}</table>`
    : `<div class="panel-head"><h2>Versions</h2></div><p class="small muted">Pick a profile to see its versions.</p>`;
  return {};
}

async function viewCalibration(root) {
  setCrumbs(`<h1>Calibration</h1><span class="sub">How well the targets are found, per map</span>`);
  const data = await api("maps");
  root.innerHTML = `<div class="page"><section class="panel"><div class="panel-head"><h2>Maps</h2>
      <span class="hint">The detector learns each frame's backdrop by itself; your check on each session's page is the calibration step</span></div>
    ${data.maps.length ? `<table class="plain"><tr><th>Map</th><th class="n">Sessions</th><th class="n">Target placed</th><th class="n">Checked</th><th class="n">Check right</th><th class="n">Target size</th><th>Sessions to check</th></tr>
      ${data.maps.map(m => {
        const unchecked = m.sessions.filter(s => s.seen_pct != null && s.checked_at == null);
        const right = m.check_total ? `${m.check_total - m.check_wrong} of ${m.check_total}` : "–";
        return `<tr><td><b>${esc(m.map || "no map name")}</b></td><td class="n">${m.sessions.length}</td><td class="n">${m.found_avg == null ? "–" : m.found_avg + "%"}</td>
          <td class="n">${m.checked} of ${m.sessions.filter(s => s.seen_pct != null).length}</td><td class="n">${right}</td><td class="n">${m.target_px ? m.target_px + " px" : "–"}</td>
          <td>${unchecked.length ? unchecked.slice(0, 6).map(s => `<a href="#/sessions/${s.id}">${fmt.dt(s.created_at)}</a>`).join(", ") : `<span class="small muted">all checked</span>`}</td></tr>`;
      }).join("")}</table>` : `<div class="chart-empty" style="height:90px">No sessions yet.</div>`}
    ${callout("info", "Detection is built for grey dummies in front of a plain backdrop (the owner's aim map). On another map, record a session and check its frames: if many are wrong, the detector needs that map's look added.")}
    </section></div>`;
  return {};
}

// ---------------------------------------------------------------- router
function setCrumbs(html) { $("#crumbs").innerHTML = html; }
const VIEWS = { home: viewHome, sessions: viewSessions, profiles: viewProfiles, calibration: viewCalibration, devices: viewDevices, deadzone: viewDeadzone };
function parseHash() {
  const [name, arg] = location.hash.replace(/^#\/?/, "").split("/");
  return VIEWS[name] ? { name, arg } : { name: "home" };
}
let routing = 0;
async function route(soft = false) {
  const { name, arg } = parseHash();
  const my = ++routing;
  $$("#nav a").forEach(a => a.classList.toggle("active", a.dataset.view === name));
  const old = S.charts;
  S.charts = [];
  const holder = document.createElement("div");
  S.viewGen++;
  let ctl = null;
  try { ctl = await VIEWS[name](holder, arg); }
  catch (e) { holder.innerHTML = `<div class="page empty"><b>Couldn't load this view</b>${esc(e.message)}</div>`; }
  if (my !== routing) { if (ctl && ctl.cleanup) ctl.cleanup(); return; }
  if (S.current && S.current.cleanup) S.current.cleanup();
  for (const c of old) { c.ro.disconnect(); c.u.destroy(); }
  hideTip();
  if (soft && holder.firstElementChild) holder.firstElementChild.classList.remove("page");
  $("#view").replaceChildren(...holder.childNodes);
  S.current = { name, arg, ...(ctl || {}) };
  if (ctl && ctl.mounted) ctl.mounted();
}
function applyTheme(t, save = true) {
  document.documentElement.dataset.theme = t;
  if (save) localStorage.setItem("aim-theme", t);
  $("#theme-label").textContent = t === "dark" ? "Light theme" : "Dark theme";
}
function init() {
  applyTheme(document.documentElement.dataset.theme || "dark", false);
  $("#theme-toggle").onclick = () => { applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"); route(true); };
  addEventListener("hashchange", () => route(false));
  connectLive();
  route(false);
  api("job").then(r => { if (r.job && !FINISHED.includes(r.job.phase)) { S.job = r.job; watchJob(); } }).catch(() => {});
}
init();
