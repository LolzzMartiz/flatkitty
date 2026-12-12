"use strict";
/* FlatSplit dashboard: vanilla JS, hash routing, no build step. */

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const S = { me: null, boot: null, month: ym(new Date()), charts: [], todo: 0, people: [], polling: null, afterSheet: null, sheetDirty: false };

function ym(d) { return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`; }  // local month, like the server
function today() { const d = new Date(); return new Date(d - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 10); }
function nowLocal() { const d = new Date(); return new Date(d - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 16); }
function esc(s) { return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c])); }
/* The flat owner's display name from the people list (never a hard-coded household name). */
function ownerName() { return ((S.people || S.boot?.people || []).find(p => p.is_owner) || {}).name || "the owner"; }
function money(p, dec) {
  const r = (p || 0) / 100;
  const d = dec ?? (Number.isInteger(r) ? 0 : 2);
  return "₹" + r.toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
}
function rupees(p) { return ((p || 0) / 100).toFixed(2).replace(/\.00$/, ""); }
function fmtDate(iso, withTime) {
  if (!iso) return "";
  const d = new Date(iso.length <= 10 ? iso + "T00:00" : iso);
  const o = { day: "numeric", month: "short" };
  if (d.getFullYear() !== new Date().getFullYear()) o.year = "numeric";
  let s = d.toLocaleDateString("en-IN", o);
  if (withTime && iso.length > 10) s += ", " + d.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" });
  return s;
}
function monthName(m) { return new Date(m + "-01T00:00").toLocaleDateString("en-IN", { month: "long", year: "numeric" }); }
function ago(iso) {
  if (!iso) return "never";
  const s = (Date.now() - new Date(iso)) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return Math.floor(s / 60) + " min ago";
  if (s < 86400) return Math.floor(s / 3600) + " h ago";
  return fmtDate(iso, true);
}
function person(id) { return S.people.find(p => p.id === +id) || { name: "?", color: "#64748b" }; }
function onColor(hex) {
  const n = parseInt((hex || "#64748b").slice(1), 16), r = n >> 16, g = (n >> 8) & 255, b = n & 255;
  const lin = v => (v /= 255) <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  const L = 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);   /* pick whichever of white / near-black has the higher WCAG contrast */
  return 1.05 / (L + 0.05) >= (L + 0.05) / 0.0573 ? "#fff" : "#141513";
}
function avatar(p, cls = "") { return `<span class="avatar ${cls}" style="background:${p.color};color:${onColor(p.color)}">${esc(p.name[0])}</span>`; }

const ICON = {
  home: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/></svg>',
  inbox: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/></svg>',
  list: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/></svg>',
  people: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M23 21v-2a4 4 0 0 0-3-3.87M16 3.13a4 4 0 0 1 0 7.75"/></svg>',
  gear: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/></svg>',
  sync: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 0 1-15.5 6.2L3 16M3 12a9 9 0 0 1 15.5-6.2L21 8"/><path d="M21 3v5h-5M3 21v-5h5"/></svg>',
  plus: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M12 5v14M5 12h14"/></svg>',
  mic: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 17v5M8 22h8"/></svg>',
  send: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg>',
  orbit: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3.2"/><ellipse cx="12" cy="12" rx="10" ry="4.2" transform="rotate(-28 12 12)"/><circle cx="20.2" cy="7.6" r="1.2" fill="currentColor"/></svg>',
  repeat: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M17 2l4 4-4 4"/><path d="M3 11V9a3 3 0 0 1 3-3h15"/><path d="M7 22l-4-4 4-4"/><path d="M21 13v2a3 3 0 0 1-3 3H3"/></svg>',
  theme: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2"><circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 0 0 18z" fill="currentColor"/></svg>',
};
const CAT_EMOJI = { Food: "🍱", Groceries: "🛒", Utilities: "💡", "Rent & Home": "🏠", Shopping: "🛍️", Transport: "🛺", Other: "🧾" };
const CATEGORIES = Object.keys(CAT_EMOJI);

/* ---------- api ---------- */
async function api(path, opts = {}) {
  const o = { method: opts.method || "GET", headers: {} };
  if (opts.body instanceof FormData) o.body = opts.body;
  else if (opts.body !== undefined) { o.body = JSON.stringify(opts.body); o.headers["Content-Type"] = "application/json"; }
  const r = await fetch(path, o);
  let data = null;
  try { data = await r.json(); } catch { /* empty body */ }
  if (r.status === 401 && !path.startsWith("/api/login") && !path.startsWith("/api/auth/")) {
    [S.polling, S.imPoll, S.aiPoll, NB.poll].forEach(clearInterval);
    S.me = null; render(); throw new Error("Please log in");
  }
  if (!r.ok) {
    let msg = data?.detail;
    if (Array.isArray(msg)) msg = msg.map(d => d.msg).join(", ");
    const err = new Error(msg || `Request failed (${r.status})`);
    err.status = r.status;
    throw err;
  }
  return data;
}
/* Disable a button while its request runs, so a double tap can't record a payment or an expense twice. */
async function busy(btn, fn) {
  if (btn?.disabled) return;
  if (btn) btn.disabled = true;
  try { return await fn(); } finally { if (btn) btn.disabled = false; }
}
function toast(msg, err) {
  const t = $("#toast");
  t.textContent = msg; t.className = "show" + (err ? " err" : "");
  clearTimeout(toast.t); toast.t = setTimeout(() => t.className = "", err ? 4200 : 2400);
}
async function act(fn, okMsg) {
  try { const r = await fn(); if (okMsg) toast(okMsg); return r; }
  catch (e) { toast(e.message, true); throw e; }
}

/* ---------- sheets ---------- */
function sheet(html, bind) {
  const root = $("#sheet-root");
  root.innerHTML = `<div class="backdrop"><div class="sheet" role="dialog" aria-modal="true">${html}</div></div>`;
  const bd = $(".backdrop", root);
  bd.addEventListener("click", e => { if (e.target === bd) closeSheet(); });
  $$("[data-close]", root).forEach(b => b.onclick = closeSheet);
  bind && bind($(".sheet", root));
  a11yRows(root);
  setTimeout(() => $(".sheet input:not([type=hidden])", root)?.focus(), 50);
}
/* An order opened from a list (statement, ledger, Nebula) redraws that page when its sheet closes, if anything was
   saved, even when the sheet was replaced by Edit / Custom split on the way. */
function closeSheet() {
  const after = S.afterSheet, dirty = S.sheetDirty;
  S.afterSheet = null; S.sheetDirty = false;
  $("#sheet-root").innerHTML = "";
  if (S.blobUrl) { URL.revokeObjectURL(S.blobUrl); S.blobUrl = null; }
  if (after && dirty) after();
}
/* After a change that alters which orders exist (separate, combine, delete): close and redraw once. */
function closeAndRefresh() { const had = !!S.afterSheet; S.sheetDirty = true; closeSheet(); if (!had) render(); }
document.addEventListener("keydown", e => {
  if (e.key === "Escape") return closeSheet();
  // rows that open something are divs: make Enter / Space work on them like a click
  if ((e.key === "Enter" || e.key === " ") && e.target.matches?.("[data-open],[data-txn]")) { e.preventDefault(); e.target.click(); }
});
function a11yRows(root = document) {
  $$("[data-open],[data-txn]", root).forEach(x => { if (!x.hasAttribute("tabindex")) { x.tabIndex = 0; x.setAttribute("role", "button"); } });
}

/* ---------- boot & routing ---------- */
async function boot() {
  S.boot = await api("/api/bootstrap");
  S.people = S.boot.people;
  try { S.me = await api("/api/me"); } catch { S.me = null; }
  render();
  if (S.me?.is_owner) recurBadgeRefresh();
}
/* The Recurring nav badge (due soon + overdue). Loaded in the background; a failure only hides the badge. */
function recurBadgeRefresh() {
  api("/api/recurring/summary").then(x => {
    S.recur = x; const n = typeof recurringBadgeCount === "function" ? recurringBadgeCount(x) : 0;
    $$(".rc-badge").forEach(b => { b.textContent = n; b.classList.toggle("hidden", !n); });
  }).catch(() => {});
}
window.addEventListener("hashchange", () => { S.afterSheet = null; closeSheet(); render(); });
function route() {
  const h = location.hash.replace(/^#\/?/, "");
  const [path, qs] = h.split("?");
  return { parts: path.split("/").filter(Boolean), q: new URLSearchParams(qs || "") };
}

const VIEWS = () => ({ overview: viewOverview, inbox: viewInbox, expenses: viewExpenses, people: viewPeople, nebula: viewNebula, recurring: r => viewRecurring(r), setup: viewSetup, audit: viewAudit });
/* Modules (app/modules.py): /api/me lists what this household's plan includes; tabs of a disabled module are hidden. */
const TAB_MODULE = { overview: "flatsplit", inbox: "flatsplit", expenses: "flatsplit", people: "flatsplit", audit: "flatsplit", nebula: "nebula", recurring: "recurring" };
function modOn(m) { const l = S.me && S.me.modules; return !l || !m || l.includes(m); }
function tabOn(k) { return modOn(TAB_MODULE[k]); }
function curPage() {
  const p = route().parts[0] || "overview", ok = VIEWS()[p] ? p : "overview";
  if (tabOn(ok)) return ok;
  return Object.keys(TAB_MODULE).find(tabOn) || "setup";  // first tab this plan includes (Setup is always there)
}
function render() {
  S.charts.forEach(c => c.destroy()); S.charts = [];
  ensureChat();
  if (!S.me) return S.boot.saas ? viewAuth() : S.boot.needs_owner_pin ? viewFirstPin() : viewLogin();
  const same = S.lastHash === location.hash, y = window.scrollY;  // a redraw of the same page keeps its scroll
  S.lastHash = location.hash;
  const shown = r => { if (same && y) window.scrollTo(0, y); a11yRows(); return r; };
  const fail = e => {
    if (e?.stale) return;  // the user already moved to another page
    const loading = $("main .empty"); if (loading) loading.textContent = "";
    const m = $("main");
    if (m) m.insertAdjacentHTML("beforeend", `<div class="alert bad" style="margin-top:14px">${esc(e?.message || "Something went wrong")}</div>`);
    else toast(e?.message || "Something went wrong", true);
  };
  if (!S.me.is_owner) return Promise.resolve(viewMember()).then(shown, fail);
  const r = route();
  return Promise.resolve(VIEWS()[curPage()](r)).then(shown, fail);
}

const TAGS = { overview: "Dashboard", inbox: "Inbox", expenses: "Ledger", people: "Flatmates", nebula: "Just you", recurring: "Due dates", setup: "Configuration", audit: "Audit" };
function shell(active, title, actions, body) {
  // A slow view that finishes after the user moved on must not paint over the page they are on now.
  if (active !== curPage()) throw { stale: true };
  const nav = [["overview", "Overview", ICON.home], ["inbox", "To assign", ICON.inbox], ["expenses", "Expenses", ICON.list],
               ["people", "People", ICON.people], ["nebula", "Nebula", ICON.orbit],
               ["recurring", "Recurring", ICON.repeat, "Bills"], ["setup", "Setup", ICON.gear]].filter(n => tabOn(n[0]));
  const rc = typeof recurringBadgeCount === "function" ? recurringBadgeCount(S.recur) : 0;
  const badge = n => (n === "inbox" && S.todo ? `<span class="badge">${S.todo}</span>`
    : n === "recurring" ? `<span class="badge rc-badge ${rc ? "" : "hidden"}">${rc}</span>` : "");
  const tick = (S.tick && S.tick.length ? S.tick : ["FlatSplit", "Split fair, stay friends", "Invoices in, arguments out"]);
  const ticker = `<div class="ticker" aria-hidden="true"><div class="track">${[...tick, ...tick].map(t => `<span>✦ ${esc(t)}</span>`).join("")}</div></div>`;
  $("#app").innerHTML = ticker + `
  <div class="shell">
    <aside class="side">
      <div class="brand"><span class="wordmark">Flat<i></i>Split</span></div>
      <nav class="nav">${nav.map(([k, l, i]) => `<a href="#/${k}" class="${k === active ? "on" : ""}">${i}${l}${badge(k)}</a>`).join("")}</nav>
      <div class="who">${avatar(S.me)}<span>${esc(S.me.name)}</span>
        <button class="btn ghost sm right" id="theme" title="Change theme" aria-label="Change theme">${ICON.theme}</button>
        <button class="btn ghost sm" id="logout">Log out</button></div>
    </aside>
    <main>
      <div class="topbar"><div class="titles"><span class="tag">${TAGS[active] || ""}</span><h1>${title}</h1></div><div class="spacer"></div>${actions || ""}</div>
      ${body}
    </main>
    <nav class="bottom-nav">${nav.map(([k, l, i, p]) => `<a href="#/${k}" class="${k === active ? "on" : ""}">${i}<span>${p || l}</span>${badge(k)}</a>`).join("")}</nav>
    ${typeof mobileNav === "function" ? mobileNav(active, badge) : ""}
  </div>`;
  const lo = $("#logout"); if (lo) lo.onclick = logout;
  const th = $("#theme"); if (th) th.onclick = toggleTheme;
  const sb = $("#sync-btn"); if (sb) sb.onclick = syncNow;
  const ms = $("#month-sel"); if (ms) ms.onchange = () => { S.month = ms.value; render(); };
  a11yRows();
}
function monthSelect(months) {
  const set = [...new Set([ym(new Date()), S.month, ...(months || [])])].sort().reverse();
  return `<select class="input" id="month-sel" style="width:auto;min-height:40px">${set.map(m =>
    `<option value="${m}" ${m === S.month ? "selected" : ""}>${monthName(m)}</option>`).join("")}</select>`;
}
/* A month picker for pages that keep the month in the URL and can show every month at once. */
function monthPick(months, current) {
  const set = [...new Set([ym(new Date()), ...(months || [])])].filter(m => m && m !== "all").sort().reverse();
  return `<select class="input" id="month-pick" style="width:auto;min-height:40px">
    <option value="all" ${current === "all" ? "selected" : ""}>All months</option>
    ${set.map(m => `<option value="${m}" ${m === current ? "selected" : ""}>${monthName(m)}</option>`).join("")}</select>`;
}
const monthLabel = m => (m === "all" ? "all months" : monthName(m));
function syncButton(state) {
  const running = state?.running;
  return `<button class="btn" id="sync-btn" ${running ? "disabled" : ""} title="Fetch new invoices from Gmail now">
    <span class="${running ? "spin" : ""}" style="display:inline-flex">${ICON.sync}</span>${running ? "Syncing…" : "Sync"}</button>`;
}
function syncRing(state) {
  return `<button class="ring ${state?.running ? "busy" : ""}" id="sync-btn" title="Fetch new invoices from Gmail now" aria-label="Sync now">
    <svg class="txt" viewBox="0 0 100 100"><defs><path id="ringp" d="M50,50 m-38,0 a38,38 0 1,1 76,0 a38,38 0 1,1 -76,0"/></defs>
      <text><textPath href="#ringp" textLength="236" lengthAdjust="spacing">${state?.running ? "syncing • syncing • syncing • " : "sync now • sync now • "}</textPath></text></svg>
    <span class="mid">${state?.running ? `<span class="spin" style="display:inline-flex">${ICON.sync}</span>` : ICON.sync}</span></button>`;
}
/* Themes. Classic (light/dark) is the original look and stays the default; Lagoon adds the beach palette and the
   Little Flat world on Overview (static/theme-lagoon.css, static/world.js). */
const THEMES = [
  ["light", "Classic", "The original: cream paper, ink and purple", "#fcfaf7", "#7e5af2", "#facc15", "#0a0a0a"],
  ["dark", "Classic Dark", "The original, after hours", "#110d1f", "#7e5af2", "#66ff80", "#f6f3ff"],
  ["lagoon", "Lagoon", "Sand, forest and turquoise water, with a little island home", "#f6eedb", "#2fc4c2", "#3c9d4e", "#07303b"],
  ["lagoon-night", "Lagoon Night", "The lagoon after sunset, glowing", "#051922", "#0c8c96", "#4fe8c6", "#bdf3ea"]];
const isLagoon = () => (document.documentElement.dataset.theme || "").startsWith("lagoon");
function setTheme(t) {
  document.documentElement.dataset.theme = t;
  try { localStorage.setItem("fs-theme", t); } catch { /* private mode: still switches for this visit */ }
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.content = (THEMES.find(x => x[0] === t) || THEMES[0])[3];
  render();  // charts read colours at draw time
}
function toggleTheme() {
  const cur = document.documentElement.dataset.theme || "light";
  sheet(`<h3>Theme</h3><div class="theme-grid">${THEMES.map(([k, name, sub, bg, a, b, ink]) => `
    <button class="theme-opt" data-theme-k="${k}" aria-pressed="${k === cur}">
      <span class="theme-sw" style="background:${bg}">
        ${k.startsWith("lagoon") ? `<i style="inset:0;background:linear-gradient(118deg, ${k === "lagoon" ? "#8ff0e0, #2fc4c2 40%, #0a5d78" : "#0b4a5c, #031a28"})"></i>
          <i style="left:10%;top:18%;width:46%;height:64%;border-radius:50%;background:${k === "lagoon" ? "#f3dfb4" : "#3a3a2e"}"></i>
          <i style="left:12%;top:22%;width:30%;height:48%;border-radius:50%;background:${b}"></i>
          <i style="left:58%;top:30%;width:18px;height:18px;border-radius:50%;background:#ffcf55;border:2px solid #07303b"></i>`
        : `<i style="left:10%;top:22%;width:42%;height:22%;border-radius:6px;background:${a};border:2px solid ${ink}"></i>
          <i style="left:10%;top:56%;width:28%;height:20%;border-radius:999px;background:${b};border:2px solid ${ink}"></i>
          <i style="left:62%;top:22%;width:26%;height:54%;border-radius:8px;background:transparent;border:2px solid ${ink}"></i>`}
      </span><span>${name}<br><small>${sub}</small></span></button>`).join("")}</div>
    <div class="row" style="margin-top:16px"><button class="btn right" data-close>Done</button></div>`, el => {
    el.querySelectorAll("[data-theme-k]").forEach(b => b.onclick = () => {
      setTheme(b.dataset.themeK);
      el.querySelectorAll("[data-theme-k]").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
    });
  });
}
/* The Little Flat: only in Lagoon themes, on Overview. Never blocks the page: it draws when its data arrives. */
async function mountWorld() {
  // Little Flat (the 3D island) is shelved: archived in archive/little-flat-3d-2026-11-22 (too heavy).
}
async function logout() { await api("/api/logout", { method: "POST" }); S.me = null; location.hash = ""; render(); }

/* ---------- sync ---------- */
async function syncNow() {
  const r = await act(() => api("/api/sync", { method: "POST" }));
  toast(r.started ? "Checking your mail…" : "Already syncing");
  pollSync();
}
function pollSync() {
  clearInterval(S.polling);
  const btn = $("#sync-btn");
  if (btn?.classList.contains("ring")) btn.outerHTML = syncRing({ running: true });
  else if (btn) { btn.disabled = true; btn.innerHTML = `<span class="spin" style="display:inline-flex">${ICON.sync}</span>Syncing…`; }
  S.polling = setInterval(async () => {
    const s = await api("/api/sync").catch(() => null);
    if (!s || s.running) return;
    clearInterval(S.polling);
    const l = s.last;
    if (l?.error) toast("Sync problem: " + l.error, true);
    else if (l) toast(l.created ? `${l.created} new spend${l.created > 1 ? "s" : ""} found` : "No new spends");
    render();
  }, 2500);
}

/* ---------- login ---------- */
function pinPad(onDone, label = "Enter PIN") {
  let pin = "";
  const draw = el => { $(".pin-dots", el).innerHTML = Array.from({ length: Math.max(4, pin.length) }, (_, i) => `<span class="${i < pin.length ? "f" : ""}"></span>`).join(""); };
  return {
    html: `<div class="muted small">${label}</div><div class="pin-dots"></div>
      <div class="keypad">${[1, 2, 3, 4, 5, 6, 7, 8, 9, "⌫", 0, "→"].map(k => `<button data-k="${k}">${k}</button>`).join("")}</div>`,
    bind(el) {
      draw(el);
      const press = k => {
        if (k === "⌫") pin = pin.slice(0, -1);
        else if (k === "→") { if (pin.length >= 4) onDone(pin, () => { pin = ""; draw(el); }); return; }
        else if (pin.length < 8) pin += k;
        draw(el);
      };
      $$(".keypad button", el).forEach(b => b.onclick = () => press(b.dataset.k));
      el.onkeydown = e => { if (/^\d$/.test(e.key)) press(e.key); if (e.key === "Backspace") press("⌫"); if (e.key === "Enter") press("→"); };
    },
  };
}
function viewLogin() {
  let chosen = null;
  const pad = pinPad(async (pin, reset) => {
    if (!chosen) return toast("Pick who you are first", true);
    try { await api("/api/login", { method: "POST", body: { person_id: chosen, pin } }); S.me = await api("/api/me"); render(); }
    catch (e) { toast(e.message, true); reset(); }
  });
  $("#app").innerHTML = `<div class="login"><div class="card" tabindex="0">
    <span class="wordmark" style="font-size:30px">Flat<i></i>Split</span>
    <h2>FlatSplit</h2>
    <div class="muted">Who's checking?</div>
    <div class="who-pick">${S.people.filter(p => !p.guest).map(p => `<button data-id="${p.id}">${avatar(p, "")}<span>${esc(p.name)}</span></button>`).join("")}</div>
    ${pad.html}</div></div>`;
  const card = $(".login .card");
  $$(".who-pick button").forEach(b => b.onclick = () => {
    chosen = +b.dataset.id; $$(".who-pick button").forEach(x => x.classList.toggle("on", x === b)); card.focus();
  });
  pad.bind(card); card.focus();
}
function viewFirstPin() {
  if (!S.boot.is_local) {
    $("#app").innerHTML = `<div class="login"><div class="card"><h2>Almost there</h2>
      <p class="muted">${esc(ownerName())} needs to open <b>http://localhost:8787</b> on the host computer once to set the owner PIN.</p></div></div>`;
    return;
  }
  let first = null;
  const pad = pinPad(async (pin, reset) => {
    if (!first) { first = pin; $(".muted.small", card).textContent = "Repeat the PIN"; reset(); return; }
    if (pin !== first) { first = null; $(".muted.small", card).textContent = "Didn't match. Choose a 4-8 digit PIN"; reset(); return toast("PINs didn't match", true); }
    try { await api("/api/setup/first-pin", { method: "POST", body: { pin } }); S.me = await api("/api/me"); location.hash = "#/setup"; render(); }
    catch (e) { toast(e.message, true); first = null; reset(); }
  }, "Choose a 4-8 digit PIN");
  $("#app").innerHTML = `<div class="login"><div class="card" tabindex="0">
    <span class="wordmark" style="font-size:30px">Flat<i></i>Split</span>
    <h2>Welcome, ${esc(ownerName())}</h2>
    <div class="muted" style="margin-bottom:8px">Set your owner PIN. You'll use it on your phone and laptop.</div>
    ${pad.html}</div></div>`;
  const card = $(".login .card"); pad.bind(card); card.focus();
}

/* ---------- overview ---------- */
async function viewOverview() {
  shell("overview", "Overview", "", `<div class="empty">Loading…</div>`);
  const s = await api(`/api/summary?month=${S.month}`);
  S.people = s.people; S.todo = s.unassigned_count;
  if (s.recurring) S.recur = s.recurring;
  const mp = typeof mobilePrep === "function" ? await mobilePrep(s) : null;   // phones only (static/mobile.js)
  const recurTick = s.recurring && typeof recurringTicker === "function" ? recurringTicker(s.recurring) : [];
  S.tick = [...recurTick, `${money(s.total)} spent in ${monthName(S.month)}`,
    s.unassigned_count ? `${s.unassigned_count} order${s.unassigned_count > 1 ? "s" : ""} to assign` : "everything assigned",
    ...s.balances.filter(b => !b.is_owner).map(b => b.outstanding > 0 ? `${b.name} owes ${money(b.outstanding)}` : `${b.name} is settled`),
    `last sync ${ago(s.sync.last?.finished || s.sync.last?.started)}`, "split fair, stay friends"];
  const assignedTotal = Object.values(s.per_person).reduce((a, b) => a + b, 0);
  const owner = s.people.find(p => p.is_owner);
  const accounts = s.sync.accounts || [];
  const broken = accounts.filter(a => a.status !== "ok");
  const setupNeeded = !accounts.length;
  const top = s.balances.filter(b => !b.is_owner && b.outstanding > 0).sort((a, b) => b.outstanding - a.outstanding)[0];
  const isl = (document.documentElement.dataset.theme || "").startsWith("lagoon") ? window.FSIsland : null;
  const cards = s.balances.map((b, bi) => {
    const share = s.per_person[b.id] || 0;
    const o = b.outstanding;
    const hl = top && b.id === top.id;
    const value = b.is_owner ? money(share) : o > 0 ? money(o) : o < 0 ? "+" + money(-o) : "Settled";
    const line = b.is_owner ? `your share in ${monthName(S.month).split(" ")[0]}` : `${o > 0 ? "owes you" : o < 0 ? "you owe them" : "nothing pending"} · ${money(share)} this month`;
    return `<a class="card person ${hl ? "hl" : ""}${isl ? " has-isl" : ""}" href="#/people/${b.id}">
      ${isl ? `<span class="isl-scene isl-pscene" aria-hidden="true">${isl.person(bi, b.color)}</span>` : ""}
      <span class="ico" style="background:${b.color};color:${onColor(b.color)}">${esc(b.name[0])}</span>
      <span class="go btn sm ${hl ? "primary" : "lime"} arrow">${b.is_owner ? "You" : "View"}</span>
      <div class="name">${esc(b.name)}</div>
      <div class="owes num ${!b.is_owner && o <= 0 ? "zero" : ""}">${value.replace(/(\.\d\d)$/, '<span class="paise">$1</span>')}</div>
      <div class="muted small">${line}</div></a>`;
  }).join("");
  shell("overview", `Spending at the <span class="c-purple">flat</span>`, monthSelect(s.months), `
    ${typeof mobileHome === "function" ? mobileHome(s, mp) : ""}
    ${setupNeeded ? `<div class="alert" style="margin-bottom:14px">No Gmail account connected yet. <a href="#/setup" class="arrow">Finish setup </a></div>` : ""}
    ${broken.map(a => `<div class="alert bad" style="margin-bottom:14px">${esc(a.email)} needs attention (${esc(a.status)}). <a href="#/setup" class="arrow">Reconnect </a></div>`).join("")}
    <div class="grid g-hero" style="margin-bottom:14px">
      <div class="panel hero">
        ${isl ? `<div class="isl-scene isl-hero" aria-hidden="true">${isl.hero()}</div>` : ""}
        <div class="hero-main">
          <div class="label">Spent in ${monthName(S.month)}</div>
          <div class="big num">${money(s.total).replace("₹", "")}<small>INR</small></div>
          <div class="sub">${money(assignedTotal)} assigned · ${money(s.per_person[owner.id] || 0)} is yours${
            s.guest_total ? ` · ${money(s.guest_total)} of it was guests' (flat alone: ${money(s.flat_total)})` : ""}</div>
          <div class="sub small" style="margin-top:6px;opacity:.8">${s.orders} order${s.orders === 1 ? "" : "s"} counted${
            s.excluded.ignored ? ` · leaves out <a href="#/expenses?month=${S.month}&status=ignored" style="color:inherit">${s.excluded.ignored.n} ignored (${money(s.excluded.ignored.amount)})</a>` : ""}${
            s.excluded.linked ? ` and <a href="#/expenses?month=${S.month}&status=linked" style="color:inherit">${s.excluded.linked.n} duplicate alerts</a>` : ""}</div>
          <div class="panel-row" style="max-width:340px;margin-top:22px"><span class="dot" style="background:var(--lime)"></span>
            <span class="small">Last sync ${ago(s.sync.last?.finished || s.sync.last?.started)}</span></div>
        </div>
        <div class="hero-side">
          ${s.unassigned_count ? `<a class="glass" href="#/inbox"><div class="l">To assign</div><div class="v num">${money(s.unassigned_amount)}</div><div class="l">${s.unassigned_count} order${s.unassigned_count > 1 ? "s" : ""} waiting ↗</div></a>`
            : `<div class="glass"><div class="l">To assign</div><div class="v">All done</div><div class="l">every order is split ✓</div></div>`}
          ${syncRing(s.sync)}
        </div>
      </div>
      <div class="card ov-glance" id="ov-glance"><h2>Month at a glance</h2><div class="ov-glance-body"></div></div>
    </div>
    ${s.recurring && typeof comingUpCard === "function" ? `<div style="margin-bottom:14px">${comingUpCard(s.recurring)}</div>` : ""}
    <div class="card" id="ov-settle" style="margin-bottom:14px" hidden><h2>Settle up</h2><div class="list" id="ov-settle-body"></div></div>
    <div class="grid g4" style="margin-bottom:14px">${cards}</div>
    <div class="grid g2">
      <div class="card"><h2>Daily spend</h2><div id="cal-days" class="spend-cal" aria-label="Spending calendar"></div></div>
      <div class="card ov-cats" id="ov-cats"><h2>By category</h2><div class="ov-cats-body"></div></div>
    </div>
    <div class="card" style="margin-top:14px"><h2>Top merchants</h2>
      ${s.top_merchants.length ? `<div class="list">${s.top_merchants.map((m, i) => `<div class="li" style="cursor:default">
        <span class="idx">0${i + 1}</span>
        <span class="exp-icon" style="width:36px;height:36px;font-size:16px">${CAT_EMOJI[m.category] || "🧾"}</span>
        <div><div class="t">${esc(m.merchant)}</div><div class="s">${m.n} order${m.n > 1 ? "s" : ""}</div></div>
        <div class="right num t">${money(m.amount)}</div></div>`).join("")}</div>` : `<div class="empty">No spends this month yet.</div>`}
    </div>`);
  if (typeof mobileHomeBind === "function") mobileHomeBind(s, mp);
  if (s.sync.running) pollSync();
  drawOverviewCharts(s);
  drawSettleUp();
  if (isl) isl.watch();
  mountWorld();
}
/* "Settle up" card on the owner home: the fewest transfers that square everyone (GET /api/settle-up). Hidden when nothing is owed. */
async function drawSettleUp() {
  const card = $("#ov-settle"); if (!card) return;
  try {
    const d = await api("/api/settle-up"), plan = d.plan || [];
    if (!$("#ov-settle") || !plan.length) return;
    $("#ov-settle-body").innerHTML = plan.map(t => `<div class="li" style="cursor:default"><div style="flex:1;min-width:0;overflow-wrap:anywhere">
      <div class="t">${esc(t.from_name)} pays ${esc(t.to_name)}</div></div><div class="num t">${money(t.amount)}</div></div>`).join("");
    card.hidden = false;
  } catch { /* the card is optional */ }
}
function cssVar(n) { return getComputedStyle(document.documentElement).getPropertyValue(n).trim(); }
/* A chart on a canvas that already has one is updated in place (it animates to the new numbers): Lagoon's live charts
   (static/lagoon-ui.js) redraw Overview and Nebula this way every minute. A fresh page always gets a new chart, as before. */
function liveChart(canvas, cfg) {
  const old = canvas && Chart.getChart(canvas);
  if (!old) { const c = new Chart(canvas, cfg); S.charts.push(c); return c; }
  // same numbers (the usual minute): leave the chart alone, no redraw at all
  const same = JSON.stringify(old.data.labels) === JSON.stringify(cfg.data.labels) && old.data.datasets.length === cfg.data.datasets.length &&
    cfg.data.datasets.every((d, i) => JSON.stringify(old.data.datasets[i].data) === JSON.stringify(d.data));
  if (same) return old;
  old.data.labels = cfg.data.labels;
  cfg.data.datasets.forEach((d, i) => { if (old.data.datasets[i]) Object.assign(old.data.datasets[i], d); else old.data.datasets.push(d); });
  old.data.datasets.length = cfg.data.datasets.length;
  old.update();
  return old;
}
function chartDefaults() {
  Chart.defaults.color = cssVar("--muted");
  Chart.defaults.borderColor = cssVar("--border");
  Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
}
/* Overview's two summary cards, drawn as plain HTML (every theme; no chart canvas). Lagoon's live refresh calls this
   again every minute with fresh numbers; a card is only rewritten when its numbers changed. */
function drawOverviewCharts(s) {
  spendCalendar($("#cal-days"), s);
  glanceCard($("#ov-glance .ov-glance-body"), s);
  categoryCard($("#ov-cats .ov-cats-body"), s);
}
function setIfChanged(el, sig, html) {
  if (!el || el.dataset.sig === sig) return false;
  el.dataset.sig = sig; el.innerHTML = html; return true;
}
const pctOf = (v, t) => { const p = t > 0 ? v / t * 100 : 0; return p >= 10 ? Math.round(p) + "%" : p >= 0.1 ? p.toFixed(1) + "%" : p > 0 ? "<0.1%" : "0%"; };
function shortMoney(p) {   // ₹3.04L / ₹15k / ₹780: tile-sized
  const r = Math.round((p || 0) / 100);
  return r >= 1e7 ? `₹${(r / 1e7).toFixed(2)}Cr` : r >= 1e5 ? `₹${(r / 1e5).toFixed(2)}L` : r >= 1e4 ? `₹${Math.round(r / 1e3)}k` : "₹" + r.toLocaleString("en-IN");
}
/* "Month at a glance": who carried how much of the month (one stacked bar + a legend with amounts and shares), then
   four facts: the biggest day, the top category, recurring bills vs everything else, and the guests' part. */
function glanceCard(el, s) {
  if (!el) return;
  const total = s.total || 0;
  const ppl = s.people.filter(p => (s.per_person[p.id] || 0) > 0).map(p => ({ name: p.name, color: p.color, v: s.per_person[p.id] }))
    .sort((a, b) => b.v - a.v);
  const un = total - ppl.reduce((a, p) => a + p.v, 0);
  if (un > 0) ppl.push({ name: "Not assigned", color: "", v: un, un: true });
  const days = s.by_day || [];
  const big = days.reduce((m, d) => (d.amount > (m ? m.amount : 0) ? d : m), null);
  const cat = (s.by_category || [])[0];
  const fixed = Math.min(total, (s.recurring && s.recurring.month_total) || 0);
  const guests = s.guest_total || 0;
  const sig = JSON.stringify([total, ppl.map(p => [p.name, p.v]), big, cat && [cat.category, cat.amount], fixed, guests]);
  if (!total) { setIfChanged(el, sig, `<div class="empty">No spends this month yet.</div>`); return; }
  const seg = p => `<i style="flex-grow:${Math.max(p.v / total, 0.012).toFixed(4)};${p.un ? "" : `--c:${p.color}`}" class="${p.un ? "un" : ""}" title="${esc(p.name)}: ${money(p.v)}"></i>`;
  const fact = (k, v, sub, extra = "") => `<div class="ov-fact"><div class="k">${k}</div><div class="v num">${v}</div><div class="s">${sub}</div>${extra}</div>`;
  setIfChanged(el, sig, `
    <div class="ov-split" role="img" aria-label="Share of ${esc(money(total))} by person">${ppl.map(seg).join("")}</div>
    <ul class="ov-legend">${ppl.map(p => `<li><span class="sw${p.un ? " un" : ""}" style="${p.un ? "" : `background:${p.color}`}"></span><span class="n">${esc(p.name)}</span>
      <span class="a num">${shortMoney(p.v)}</span><span class="p num">${pctOf(p.v, total)}</span></li>`).join("")}</ul>
    <div class="ov-facts">
      ${big ? fact("Biggest day", shortMoney(big.amount), `${fmtDay(big.day)} · ${pctOf(big.amount, total)} of the month`) : ""}
      ${cat ? fact("Top category", esc(cat.category), `${shortMoney(cat.amount)} · ${cat.n} order${cat.n === 1 ? "" : "s"}`) : ""}
      ${fact("Fixed vs one-off", `${shortMoney(fixed)} <small>fixed</small>`, `${shortMoney(total - fixed)} everything else`,
        `<span class="ov-mini" aria-hidden="true"><i style="width:${(Math.max(fixed / total, fixed ? 0.02 : 0) * 100).toFixed(1)}%"></i></span>`)}
      ${fact("Guests' part", shortMoney(guests), `${pctOf(guests, total)} · flat alone ${shortMoney(s.flat_total || 0)}`)}
    </div>`);
}
function fmtDay(iso) { return new Date(iso + "T00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short" }); }
/* "By category": a share strip (true proportions), then one row per category with its icon, amount, share and a
   bar on a log scale, so a ₹211 category still shows next to a ₹3 lakh one. */
const CAT_COLOR = { Food: "#ffb35c", Groceries: "#9be36a", Utilities: "#ffe066", "Rent & Home": "#d79b62", Shopping: "#ff8fc0", Transport: "#7fd6ff", Other: "#c9b8ff" };
function categoryCard(el, s) {
  if (!el) return;
  const cats = (s.by_category || []).filter(c => c.amount > 0).slice().sort((a, b) => b.amount - a.amount);
  const sig = JSON.stringify(cats.map(c => [c.category, c.amount, c.n]));
  if (!cats.length) { setIfChanged(el, sig, `<div class="empty">Nothing spent yet this month.</div>`); return; }
  const total = cats.reduce((a, c) => a + c.amount, 0), lg = v => Math.log10(v / 100 + 1);
  const hi = lg(cats[0].amount), lo = Math.min(lg(cats[cats.length - 1].amount), hi * 0.5);
  const w = v => (hi - lo < 1e-6 ? 100 : 8 + 92 * (lg(v) - lo) / (hi - lo)).toFixed(1);
  const col = c => CAT_COLOR[c] || "#9fe7ff";
  setIfChanged(el, sig, `
    <div class="ov-cstrip" aria-hidden="true">${cats.map(c => `<i style="flex-grow:${Math.max(c.amount / total, 0.01).toFixed(4)};--c:${col(c.category)}"></i>`).join("")}</div>
    <div class="small muted ov-cnote">${cats.length} categor${cats.length === 1 ? "y" : "ies"} · ${money(total)}</div>
    <ul class="ov-clist">${cats.map((c, i) => `<li style="--c:${col(c.category)};--w:${w(c.amount)}%;--i:${i}">
      <span class="exp-icon">${CAT_EMOJI[c.category] || "🧾"}</span>
      <span class="ov-cname"><b>${esc(c.category)}</b><span class="small muted">${c.n} order${c.n === 1 ? "" : "s"}</span></span>
      <span class="ov-camt num"><b>${money(c.amount)}</b><span class="small muted">${pctOf(c.amount, total)}</span></span>
      <span class="ov-cbar" aria-hidden="true"><i></i></span></li>`).join("")}</ul>
    <p class="small muted ov-cfoot">Bar lengths use a log scale so small categories still show; the strip above is to true scale.</p>`);
}

/* ---------- daily spend as a calendar ----------
   One huge day (rent, a deposit) made every other bar invisible. A month calendar shows every day: colour depth on a
   log scale (a ₹1,500 day still reads next to a ₹1.2 lakh day), the amount on each tile, week totals, the biggest day
   crowned, and a tap opens that day's orders. */
function spendCalendar(el, s) {
  if (!el) return;
  const [y, m] = S.month.split("-").map(Number);
  const days = new Date(y, m, 0).getDate(), lead = (new Date(y, m - 1, 1).getDay() + 6) % 7;   // Monday first
  const byDay = Object.fromEntries(s.by_day.map(d => [+d.day.slice(8), d.amount]));
  const vals = Object.values(byDay).filter(v => v > 0), peak = Math.max(0, ...vals);
  const today = new Date(), isThisMonth = today.getFullYear() === y && today.getMonth() + 1 === m;
  const lastDay = isThisMonth ? today.getDate() : days;
  const lo = Math.log10(Math.max(1, Math.min(...vals, peak) || 1)), hi = Math.log10(Math.max(peak, 10));
  const level = v => v > 0 ? 1 + Math.round(((Math.log10(v) - lo) / Math.max(0.3, hi - lo)) * 4) : 0;   // 1..5
  const short = p => { const r = p / 100; return r >= 100000 ? "₹" + (r / 100000).toFixed(r >= 1000000 ? 0 : 1) + "L" : r >= 1000 ? "₹" + (r / 1000).toFixed(r >= 10000 ? 0 : 1) + "k" : "₹" + Math.round(r); };
  const spentDays = vals.length, sorted = vals.slice().sort((a, b) => a - b), median = sorted.length ? sorted[Math.floor(sorted.length / 2)] : 0;
  const peakDay = +Object.keys(byDay).find(k => byDay[k] === peak);
  const cells = [];
  for (let i = 0; i < lead; i++) cells.push(`<div class="sc-cell sc-pad"></div>`);
  let week = 0, row = [];
  const rows = [];
  const flush = () => { rows.push(row.join("") + `<div class="sc-week num" title="This week">${week ? short(week) : ""}</div>`); row = []; week = 0; };
  for (let i = 0; i < lead; i++) row.push(`<div class="sc-cell sc-pad"></div>`);
  for (let d = 1; d <= days; d++) {
    const v = byDay[d] || 0, lv = level(v), future = d > lastDay;
    week += v;
    row.push(`<button type="button" class="sc-cell sc-l${lv}${future ? " sc-future" : ""}${d === peakDay && peak ? " sc-peak" : ""}${isThisMonth && d === today.getDate() ? " sc-today" : ""}"
      data-day="${d}" ${future ? "disabled" : ""} aria-label="${d} ${monthName(S.month)}: ${v ? money(v) : "nothing spent"}">
      <span class="sc-d">${d}</span>${v ? `<span class="sc-a num"><span class="sc-r">₹</span>${short(v).slice(1)}</span>` : ""}${d === peakDay && peak ? `<span class="sc-crown" aria-hidden="true">👑</span>` : ""}</button>`);
    if ((lead + d) % 7 === 0) flush();
  }
  if (row.length) { while (row.length < 7) row.push(`<div class="sc-cell sc-pad"></div>`); flush(); }
  el.innerHTML = `<div class="sc-sum small muted">${spentDays ? `Spent on <b>${spentDays}</b> of ${lastDay} days · usual day <b class="num">${money(median)}</b>
      ${peak ? ` · biggest <b class="num">${money(peak)}</b> on ${peakDay} ${monthName(S.month).split(" ")[0].slice(0, 3)}` : ""}` : "Nothing spent yet this month."}</div>
    <div class="sc-grid">${["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map(w => `<div class="sc-h">${w}</div>`).join("")}<div class="sc-h">Week</div>${rows.join("")}</div>
    <div class="sc-legend small faint"><span>less</span>${[1, 2, 3, 4, 5].map(l => `<i class="sc-l${l}"></i>`).join("")}<span>more</span></div>`;
  el.querySelectorAll("[data-day]").forEach(b => b.onclick = () => dayOrders(+b.dataset.day));
}
async function dayOrders(day) {
  const key = `${S.month}-${String(day).padStart(2, "0")}`;
  const list = (await api(`/api/expenses?month=${S.month}`)).filter(e => (e.occurred_at || "").startsWith(key) && !["ignored", "linked", "merged"].includes(e.status));
  const total = list.reduce((a, e) => a + e.total, 0);
  sheet(`<h3>${day} ${monthName(S.month)}</h3><p class="muted">${list.length ? `${list.length} order${list.length > 1 ? "s" : ""} · <b class="num">${money(total)}</b>` : "Nothing counted this day."}</p>
    <div class="list">${list.map(e => `<div class="li" data-open="${e.id}" role="button" tabindex="0"><span class="exp-icon">${CAT_EMOJI[e.category] || "🧾"}</span>
      <div style="flex:1;min-width:0"><div class="t">${esc(e.merchant)}</div><div class="s">${esc((e.occurred_at || "").slice(11, 16))} · ${esc(e.category || "")}</div></div>
      <div class="num t">${money(e.total)}</div></div>`).join("")}</div>
    <div class="row" style="margin-top:14px"><button class="btn right" data-close>Done</button></div>`, el => {
    el.querySelectorAll("[data-open]").forEach(li => li.onclick = () => openExpense(+li.dataset.open));
  });
}

/* ---------- expense card (assignment UI) ---------- */
function statusPill(e) {
  return { unassigned: `<span class="pill warn">To assign</span>`, review: `<span class="pill bad">Check amount</span>`,
    assigned: `<span class="pill good">Assigned</span>`, ignored: `<span class="pill">Ignored</span>`, linked: `<span class="pill">Duplicate</span>`,
    merged: `<span class="pill">Combined</span>` }[e.status] || "";
}
function allocSummary(part) {
  const ids = Object.keys(part.allocations);
  if (!ids.length) return "";
  const bar = ids.map(id => `<span style="width:${(part.allocations[id] / part.amount) * 100}%;background:${person(id).color}"></span>`).join("");
  const txt = ids.length > 1 ? ids.map(id => `${esc(person(id).name)} ${money(part.allocations[id])}`).join(" · ") : "";
  return `<div class="split-bar">${bar}</div>${txt ? `<div class="small muted num">${txt}</div>` : ""}`;
}
function itemsLine(items) {
  if (!items?.length) return "";
  const names = items.map(i => `${i.quantity > 1 ? i.quantity + "× " : ""}${esc(i.name)}`);
  return `<div class="items">${names.slice(0, 4).join(", ")}${names.length > 4 ? ` +${names.length - 4} more` : ""}</div>`;
}
/* Guests (one-off people) only show on orders they were added to. */
const GUESTS = new Map();  // expense id -> guest ids added on that card this visit
const regulars = () => S.people.filter(p => !p.guest);
function cardPeople(e) {
  const used = new Set(e.parts.flatMap(p => Object.keys(p.allocations).map(Number)));
  (GUESTS.get(e.id) || []).forEach(id => used.add(id));
  return S.people.filter(p => !p.guest || used.has(p.id));
}
const OPEN = ["unassigned", "review", "assigned"];  // still counted, so can be combined
function expenseCard(e) {
  const multi = e.parts.length > 1, combined = e.source === "combined";
  const ppl = cardPeople(e);
  // A zero-amount cart (a free item) has nothing to split, so it doesn't decide who is on the whole order.
  const live = e.parts.filter(p => p.amount !== 0);
  const inAll = id => (live.length ? live : e.parts).every(p => p.allocations[id] !== undefined);
  const guestBtn = `<button class="chip add-guest" data-guest="${e.id}" title="Add someone just for this order">${ICON.plus}Guest</button>`;
  const chips = (part, scope) => `<div class="chips">${ppl.map(p => {
    const on = scope === "part" ? part.allocations[p.id] !== undefined : inAll(p.id);
    return `<button class="chip ${on ? "on" : ""}" aria-pressed="${on}" style="--c:${p.color}" data-${scope}="${scope === "part" ? part.id : e.id}" data-person="${p.id}">${avatar(p)}${esc(p.name)}</button>`;
  }).join("")}${scope === "all" || !multi ? guestBtn : ""}</div>`;
  return `<div class="card exp" data-exp="${e.id}">
    <div class="exp-head">
      <span class="exp-icon">${CAT_EMOJI[e.category] || "🧾"}</span>
      <div style="min-width:0;flex:1">
        <div class="exp-title">${esc(e.merchant)}</div>
        <div class="row wrap small muted" style="gap:6px;margin-top:3px">${fmtDate(e.occurred_at, true)}
          ${e.payment_method ? `<span class="pill">${esc(e.payment_method)}</span>` : ""}${statusPill(e)}
          ${e.source === "manual" ? `<span class="pill">Manual</span>` : ""}${combined ? `<span class="pill lime">Combined · ${e.merged.length}</span>` : ""}
          ${e.paid_by ? `<span class="pill good">Paid by ${esc(person(e.paid_by).name)}</span>` : ""}</div>
      </div>
      <div class="exp-amt num">${money(e.total)}</div>
    </div>
    ${e.status === "review" ? `<div style="padding:0 18px 10px"><div class="alert small">${e.note ? esc(e.note) : "Couldn't read this email exactly. Check the amount with Edit before assigning."}</div></div>` : ""}
    ${e.status === "linked" ? `<div style="padding:0 18px 10px" class="small muted">Same payment as another order, so it isn't counted twice.</div>` : ""}
    ${e.status === "merged" ? `<div style="padding:0 18px 10px" class="small muted">Clubbed into a combined order, which is where it's counted and split.</div>` : ""}
    ${multi ? `<div class="part all"><div class="small muted">Split the whole order (${e.parts.length} ${combined ? "payments" : "carts"}) between</div>${chips(null, "all")}</div>` : ""}
    ${e.parts.map(p => `<div class="part" ${p.amount === 0 ? 'data-zero="1"' : ""}>
      <div class="part-top"><span class="part-label">${multi ? esc(p.label) : "Who is this for?"}</span>
        ${p.paid_by && !e.paid_by ? `<span class="pill good">Paid by ${esc(person(p.paid_by).name)}</span>` : ""}
        <span class="right num" style="font-weight:650">${money(p.amount)}</span></div>
      ${itemsLine(p.items)}
      ${chips(p, "part")}
      ${p.items?.length > 1 ? `<button class="btn sm ghost item-btn" data-items="${p.id}">Split by item</button>` : ""}
      ${allocSummary(p)}
    </div>`).join("")}
    ${orderSettle(e)}
    <div class="exp-foot">
      <button class="btn sm" data-custom="${e.id}">Custom split</button>
      <button class="btn sm" data-edit="${e.id}">Edit</button>
      ${OPEN.includes(e.status) ? `<button class="btn sm" data-combine="${e.id}" title="Club this with other orders and split them together">Combine</button>` : ""}
      ${combined ? `<button class="btn sm" data-separate="${e.id}" title="Back to the original separate orders">Separate</button>` : ""}
      ${e.status === "merged" ? "" : ["ignored", "linked"].includes(e.status) ? `<button class="btn sm" data-restore="${e.id}">Count it</button>`
        : `<button class="btn sm ghost" data-ignore="${e.id}" title="Not a shared/real spend">Ignore</button>`}
      ${e.linked?.length ? `<span class="small muted right">Paid via ${esc(e.linked[0].payment_method || "card/UPI")} · alert matched</span>` : ""}
    </div>
  </div>`;
}
/* When someone paid for one cart themselves: who paid what, and what each person owes for this order. */
function orderSettle(e) {
  if (e.paid_by || !e.parts.some(p => p.paid_by)) return "";
  const owner = S.boot.owner_id, paid = {}, share = {};
  e.parts.forEach(p => {
    const by = p.paid_by || owner;
    paid[by] = (paid[by] || 0) + p.amount;
    Object.entries(p.allocations).forEach(([id, v]) => share[id] = (share[id] || 0) + v);
  });
  const done = e.parts.filter(p => p.amount !== 0).every(p => Object.keys(p.allocations).length);
  const who = Object.entries(paid).map(([id, v]) => `${esc(person(id).name)} ${money(v)}`).join(" · ");
  const nets = S.people.filter(p => p.id !== owner && (share[p.id] || paid[p.id])).map(p => {
    const n = (share[p.id] || 0) - (paid[p.id] || 0);
    return n > 0 ? `${esc(p.name)} owes you ${money(n)}` : n < 0 ? `you owe ${esc(p.name)} ${money(-n)}` : `${esc(p.name)} is even`;
  });
  return `<div class="settle"><div><b>Who paid:</b> ${who}</div>
    ${done ? `<div><b>For this order:</b> ${nets.join(" · ") || "only you"}</div>`
      : `<div class="muted">Pick who ate each cart to see what everyone owes for this order.</div>`}</div>`;
}
/* Wire up every expense card inside `root`; onChange(updatedExpense) is called after each save. */
/* Quick taps on split chips: each tap updates the chips at once and queues a request; requests for one order go
   one at a time, each sending the latest picks, and the card is redrawn only from the last answer. (Before, two quick
   taps both read the not-yet-updated card and the second one wiped the first.) */
const SPLITQ = new Map();  // expense id -> { chain, n }
function queueSplit(eid, send, replace) {
  const q = SPLITQ.get(eid) || { chain: Promise.resolve(), n: 0 };
  SPLITQ.set(eid, q);
  q.n++;
  q.chain = q.chain.then(async () => {
    let e = null;
    try { e = await act(send); } catch { /* shown as a toast */ }
    if (--q.n === 0) {
      SPLITQ.delete(eid);
      try { replace(e || await api(`/api/expenses/${eid}`)); } catch { /* card stays as is */ }
    }
  });
}
function setChip(b, on) { b.classList.toggle("on", on); b.setAttribute("aria-pressed", on); }
function bindExpenseCards(root, onChange) {
  const replace = (e) => {
    S.sheetDirty = true;
    const old = $(`[data-exp="${e.id}"]`, root);
    if (old) { const tmp = document.createElement("div"); tmp.innerHTML = expenseCard(e); old.replaceWith(tmp.firstElementChild); bindExpenseCards(root, onChange); }
    onChange && onChange(e);
  };
  const picked = (sel, card) => $$(`${sel}.on`, card).map(x => +x.dataset.person);
  $$("[data-part]", root).forEach(b => b.onclick = () => {
    const card = b.closest("[data-exp]"), eid = +card.dataset.exp;
    const pid = +b.dataset.part, who = +b.dataset.person;
    setChip(b, !b.classList.contains("on"));
    queueSplit(eid, () => {  // read the picks when the request goes out: later taps are included
      const next = picked(`[data-part="${pid}"]`, card);
      return api(`/api/parts/${pid}/allocate`, { method: "POST", body: next.length ? { mode: "equal", people: next } : { mode: "clear" } });
    }, replace);
  });
  $$("[data-all]", root).forEach(b => b.onclick = () => {  // every cart split equally between the picked people
    const card = b.closest("[data-exp]"), eid = +card.dataset.exp, who = +b.dataset.person;
    const parts = [...new Set($$("[data-part]", card).map(x => x.dataset.part))];
    const sets = parts.filter(pid => !$(`[data-part="${pid}"]`, card).closest(".part")?.dataset.zero)
      .map(pid => picked(`[data-part="${pid}"]`, card).sort().join(","));
    if (new Set(sets).size > 1 && !confirm("The carts are split differently now. Picking here splits every cart the same way. Continue?")) return;
    setChip(b, !b.classList.contains("on"));
    const next = picked("[data-all]", card);
    $$("[data-part]", card).forEach(x => setChip(x, next.includes(+x.dataset.person)));
    queueSplit(eid, () => {
      const now = picked("[data-all]", card);
      return api(`/api/expenses/${eid}/allocate-all`, { method: "POST", body: now.length ? { mode: "equal", people: now } : { mode: "clear" } });
    }, replace);
  });
  $$("[data-guest]", root).forEach(b => b.onclick = () => addGuest(+b.dataset.guest, async () => replace(await api(`/api/expenses/${b.dataset.guest}`))));
  $$("[data-ignore]", root).forEach(b => b.onclick = async () =>
    replace(await act(() => api(`/api/expenses/${b.dataset.ignore}`, { method: "PATCH", body: { status: "ignored" } }), "Ignored")));
  $$("[data-restore]", root).forEach(b => b.onclick = async () =>
    replace(await act(() => api(`/api/expenses/${b.dataset.restore}`, { method: "PATCH", body: { status: "restore" } }), "Counted again")));
  $$("[data-edit]", root).forEach(b => b.onclick = async () => editExpense(await api(`/api/expenses/${b.dataset.edit}`), replace));
  $$("[data-custom]", root).forEach(b => b.onclick = async () => customSplit(await api(`/api/expenses/${b.dataset.custom}`), replace));
  // Combining or separating changes which cards exist, so the whole view is redrawn.
  $$("[data-combine]", root).forEach(b => b.onclick = () => combineSheet(+b.dataset.combine));
  $$("[data-separate]", root).forEach(b => b.onclick = async () => {
    if (!confirm("Separate this back into the original orders?")) return;
    const url = `/api/expenses/${b.dataset.separate}/separate`;
    let back;
    try { back = await api(url, { method: "POST" }); }
    catch (e) {  // 409: something done on the combined order can't go back to the originals
      if (e.status !== 409) return toast(e.message, true);
      if (!confirm(e.message + "\n\nSeparate anyway?")) return;
      back = await act(() => api(url + "?force=true", { method: "POST" }));
    }
    if (back) { toast(`Back to ${back.length} separate orders`); closeAndRefresh(); }
  });
  $$("[data-items]", root).forEach(b => b.onclick = async () => {
    const e = await api(`/api/expenses/${b.closest("[data-exp]").dataset.exp}`);
    itemSplit(e, e.parts.find(p => p.id === +b.dataset.items), replace);
  });
}

/* Combine: club this order with others (e.g. two UPI payments to the same person) into one to split together.
   Orders to the same merchant within a week are ticked to start with. */
async function combineSheet(eid) {
  const all = (await api("/api/expenses?status=todo")).concat(await api("/api/expenses?status=assigned"));
  const me = all.find(e => e.id === eid) || await api(`/api/expenses/${eid}`);
  const near = e => e.merchant === me.merchant && Math.abs(new Date(e.occurred_at) - new Date(me.occurred_at)) < 7 * 864e5;
  const recent = e => e.status !== "assigned" || Math.abs(new Date(e.occurred_at) - new Date(me.occurred_at)) < 31 * 864e5;
  const others = all.filter(e => e.id !== eid && recent(e)).sort((a, b) => near(b) - near(a) || b.occurred_at.localeCompare(a.occurred_at));
  const picked = new Set(others.filter(near).map(e => e.id));
  sheet(`<h3>Combine orders</h3>
    <div class="stack">
      <div class="small muted">Pick the orders to club with <b>${esc(me.merchant)}</b> (${money(me.total)}, ${fmtDate(me.occurred_at, true)}).
        They become one order you can split in one go. Separate undoes it.</div>
      ${others.length ? `<div class="list" style="max-height:50vh;overflow:auto">${others.map(e => `<label class="li" style="cursor:pointer">
        <input type="checkbox" data-pick="${e.id}" ${picked.has(e.id) ? "checked" : ""}>
        <div style="flex:1;min-width:0"><div class="t">${esc(e.merchant)}</div>
          <div class="s">${fmtDate(e.occurred_at, true)}${payMethod(e) ? " · " + esc(payMethod(e)) : ""}${e.status === "assigned" ? " · already split" : ""}</div></div>
        <div class="right num t">${money(e.total)}</div></label>`).join("")}</div>`
        : `<div class="empty">No other open orders to combine with.</div>`}
      <div class="row"><span class="muted">Combined total</span><b class="right num" id="ctot"></b></div>
      <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="go">Combine</button></div>
    </div>`, el => {
    const draw = () => {
      $("#ctot", el).textContent = money(me.total + others.filter(e => picked.has(e.id)).reduce((a, e) => a + e.total, 0));
      $("#go", el).textContent = picked.size ? `Combine ${picked.size + 1} orders` : "Pick at least one";
      $("#go", el).disabled = !picked.size;
    };
    $$("[data-pick]", el).forEach(c => c.onchange = () => { c.checked ? picked.add(+c.dataset.pick) : picked.delete(+c.dataset.pick); draw(); });
    draw();
    $("#go", el).onclick = () => busy($("#go", el), async () => {
      const e = await act(() => api("/api/expenses/combine", { method: "POST", body: { ids: [eid, ...picked] } }));
      if (!e) return;
      toast(`Combined into one ${money(e.total)} order`); closeAndRefresh();
    });
  });
}

/* Split by item: pick who shares each item; fees, taxes and discounts follow in proportion to item value. */
function shareOut(total, weights) {  // paise, largest remainder, mirrors ledger.distribute
  const sum = weights.reduce((a, w) => a + w, 0);
  const raw = weights.map(w => total * w / sum), out = raw.map(Math.floor);
  let left = total - out.reduce((a, v) => a + v, 0);
  raw.map((v, i) => [v - out[i], i]).sort((a, b) => b[0] - a[0]).forEach(([, i]) => { if (left > 0) { out[i]++; left--; } });
  return out;
}
function itemSplit(e, part, done) {
  const items = part.items.map(i => ({ name: i.name, qty: i.quantity, price: i.price, who: new Set() }));
  const all = new Set();
  const chipRow = (sel, attr) => `<div class="chips">${cardPeople(e).map(p =>
    `<button class="chip ${sel.has(p.id) ? "on" : ""}" style="--c:${p.color}" ${attr} data-person="${p.id}">${avatar(p)}${esc(p.name)}</button>`).join("")}</div>`;
  sheet(`<h3>Split by item</h3>
    <div class="row" style="margin-bottom:6px"><b>${esc(part.label)}</b><span class="right num">${money(part.amount)}</span></div>
    <div class="small muted" style="margin-bottom:12px">Tap who shares each item. Fees, taxes and discounts are shared in the same proportion.</div>
    <div class="item-all"><div class="small" style="font-weight:650;margin-bottom:6px">Same for every item</div>${chipRow(all, `data-allp`)}</div>
    <div class="stack item-list">${items.map((it, k) => `<div class="item-row" data-k="${k}">
      <div class="row"><span class="item-name">${it.qty > 1 ? it.qty + "× " : ""}${esc(it.name)}</span>
        <input class="input num item-price" inputmode="decimal" data-price="${k}" value="${it.price}" aria-label="Price"></div>
      ${chipRow(it.who, `data-ik="${k}"`)}</div>`).join("")}</div>
    <div class="item-sum" id="isum"></div>
    <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="save">Save split</button></div>`, el => {
    const calc = () => {
      if (items.some(i => !i.who.size)) return null;
      const w = {};
      items.forEach(i => i.who.forEach(id => w[id] = (w[id] || 0) + (parseFloat(i.price) || 0) / i.who.size));
      const ids = Object.keys(w).filter(id => w[id] > 0);
      if (!ids.length) return null;
      const amts = shareOut(part.amount, ids.map(id => w[id]));
      return Object.fromEntries(ids.map((id, k) => [id, amts[k]]));
    };
    const upd = () => {
      $$("[data-allp]", el).forEach(b => b.classList.toggle("on", items.every(i => i.who.has(+b.dataset.person))));
      $$("[data-ik]", el).forEach(b => b.classList.toggle("on", items[b.dataset.ik].who.has(+b.dataset.person)));
      const r = calc(), left = items.filter(i => !i.who.size).length;
      $("#isum", el).innerHTML = r ? Object.entries(r).map(([id, v]) => `<div class="row">${avatar(person(id))}<span>${esc(person(id).name)}</span><b class="right num">${money(v, 2)}</b></div>`).join("")
        : `<div class="small muted">${left ? `${left} item${left > 1 ? "s" : ""} still need someone.` : "Add a price above zero."}</div>`;
      $("#save", el).disabled = !r;
    };
    $$("[data-allp]", el).forEach(b => b.onclick = () => {
      const id = +b.dataset.person, on = items.every(i => i.who.has(id));
      items.forEach(i => on ? i.who.delete(id) : i.who.add(id)); upd();
    });
    $$("[data-ik]", el).forEach(b => b.onclick = () => {
      const w = items[b.dataset.ik].who, id = +b.dataset.person;
      w.has(id) ? w.delete(id) : w.add(id); upd();
    });
    $$("[data-price]", el).forEach(i => i.oninput = () => { items[i.dataset.price].price = i.value; upd(); });
    $("#save", el).onclick = () => busy($("#save", el), async () => {
      const r = calc(); if (!r) return;
      const amounts = Object.fromEntries(Object.entries(r).map(([id, v]) => [id, v / 100]));
      done(await act(() => api(`/api/parts/${part.id}/allocate`, { method: "POST", body: { mode: "custom", amounts } }), "Split saved"));
      closeSheet();
    });
    upd();
  });
}

function addGuest(eid, done) {
  const known = S.people.filter(p => p.guest && !(GUESTS.get(eid) || []).includes(p.id));
  sheet(`<h3>Add a guest</h3>
    <div class="stack">
      <div class="small muted">Someone outside the flat who shared this order. They show only on this order, and on People so you can track what they owe.</div>
      ${known.length ? `<div class="field"><label>Earlier guests</label><div class="chips">${known.map(p =>
        `<button class="chip" style="--c:${p.color}" data-pick="${p.id}">${avatar(p)}${esc(p.name)}</button>`).join("")}</div></div>` : ""}
      <div class="field"><label>Name</label><input class="input" id="gname" placeholder="e.g. Rahul" maxlength="30"></div>
      <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="gadd">Add</button></div>
    </div>`, el => {
    const use = id => { GUESTS.set(eid, [...(GUESTS.get(eid) || []), id]); closeSheet(); done(); };
    $$("[data-pick]", el).forEach(b => b.onclick = () => use(+b.dataset.pick));
    const add = async () => {
      const name = $("#gname", el).value.trim();
      if (!name) return toast("Type a name", true);
      const r = await act(() => api("/api/people/guest", { method: "POST", body: { name } }));
      S.people = r.people; use(r.person.id);
    };
    $("#gadd", el).onclick = add;
    $("#gname", el).onkeydown = ev => { if (ev.key === "Enter") add(); };
  });
}

function customSplit(e, done) {
  let idx = 0;
  const draw = () => {
    const p = e.parts[idx];
    sheet(`<h3>Custom split</h3>
      ${e.parts.length > 1 ? `<div class="seg" style="margin-bottom:14px">${e.parts.map((x, i) => `<button data-i="${i}" class="${i === idx ? "on" : ""}">${esc(x.label)}</button>`).join("")}</div>` : ""}
      <div class="row" style="margin-bottom:12px"><b>${esc(p.label)}</b><span class="right num">${money(p.amount)}</span></div>
      <div class="field" style="margin-bottom:14px"><label>Split evenly between</label><div class="chips">${cardPeople(e).map(x =>
        `<button class="chip ${p.allocations[x.id] !== undefined ? "on" : ""}" style="--c:${x.color}" data-even="${x.id}">${avatar(x)}${esc(x.name)}</button>`).join("")}</div>
        <div class="small muted">Tap names to fill the amounts below, then adjust any of them by hand.</div></div>
      <div class="stack">${cardPeople(e).map(x => `<div class="row">${avatar(x)}<span style="flex:1">${esc(x.name)}</span>
        <input class="input num" style="width:130px;text-align:right" inputmode="decimal" data-amt="${x.id}" value="${p.allocations[x.id] !== undefined ? rupees(p.allocations[x.id]) : ""}" placeholder="0"></div>`).join("")}</div>
      <div class="row" style="margin:14px 0"><span class="muted">Remaining</span><b class="right num" id="remain"></b></div>
      <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="save">Save</button></div>`, el => {
      const inputs = $$("[data-amt]", el);
      const upd = () => {
        const sum = inputs.reduce((a, i) => a + Math.round((parseFloat(i.value) || 0) * 100), 0);
        const rem = p.amount - sum;
        $("#remain", el).textContent = money(rem, 2);
        $("#remain", el).style.color = rem === 0 ? cssVar("--good") : cssVar("--bad");
        $("#save", el).disabled = rem !== 0;
      };
      inputs.forEach(i => i.oninput = upd); upd();
      $$(".seg button", el).forEach(b => b.onclick = () => { idx = +b.dataset.i; draw(); });
      $$("[data-even]", el).forEach(b => b.onclick = () => {
        b.classList.toggle("on");
        const ids = $$("[data-even].on", el).map(x => x.dataset.even);
        const use = inputs.filter(i => ids.includes(i.dataset.amt));
        const base = Math.floor(p.amount / (use.length || 1));
        inputs.forEach(i => i.value = "");
        use.forEach((i, k) => i.value = rupees(base + (k === 0 ? p.amount - base * use.length : 0)));
        upd();
      });
      $("#save", el).onclick = () => busy($("#save", el), async () => {
        const amounts = {};
        inputs.forEach(i => { const v = parseFloat(i.value) || 0; if (v) amounts[i.dataset.amt] = v; });
        e = await act(() => api(`/api/parts/${p.id}/allocate`, { method: "POST", body: { mode: "custom", amounts } }), "Split saved");
        done(e);
        if (e.parts.length > 1 && idx < e.parts.length - 1) { idx++; draw(); } else closeSheet();
      });
    });
  };
  draw();
}

/* Who can be a payer: the flatmates plus any guest on this order (guests sometimes pay too). */
function payerChoices(e, sel) {
  const onOrder = e ? new Set(cardPeople(e).map(p => p.id)) : new Set();
  return S.people.filter(p => !p.guest || onOrder.has(p.id) || p.id === sel);
}
const isOwner = p => p.id === S.boot.owner_id;
function payerSelect(sel, e) {
  const chosen = sel || S.boot.owner_id;
  const opt = p => `<option value="${p.id}" ${chosen === p.id ? "selected" : ""}>${esc(p.name)}${isOwner(p) ? " (you)" : ""}</option>`;
  const main = payerChoices(e, sel);
  // a new or hand-added expense: any guest may have paid (on an email order, only guests on it are offered)
  const guests = !e || e.source === "manual" ? S.people.filter(p => p.guest && !main.includes(p)) : [];
  return `<div class="field"><label>Paid by</label><select class="input" id="pb">${main.map(opt).join("")}${
    guests.length ? `<optgroup label="Guests">${guests.map(opt).join("")}</optgroup>` : ""}</select></div>`;
}
function editExpense(e, done) {
  const parts = e.parts.map(p => ({ id: p.id, label: p.label, amount: rupees(p.amount), paid_by: p.paid_by || 0, merged_from: p.merged_from }));
  const origAt = e.occurred_at || "";
  const cartPayer = (p, i) => e.paid_by ? "" : `<div class="row cart-payer"><span class="small muted">Paid by</span>
    <select class="input" data-pb="${i}">${payerChoices(e, p.paid_by).map(x =>
      `<option value="${isOwner(x) ? 0 : x.id}" ${(p.paid_by || 0) === (isOwner(x) ? 0 : x.id) ? "selected" : ""}>${esc(x.name)}${isOwner(x) ? " (you)" : ""}</option>`).join("")}</select></div>`;
  const draw = () => sheet(`<h3>Edit expense</h3>
    <div class="stack">
      <div class="field"><label>Merchant</label><input class="input" id="m" value="${esc(e.merchant)}"></div>
      <div class="grid g2" style="gap:12px">
        <div class="field"><label>Category</label><select class="input" id="c">${CATEGORIES.map(c => `<option ${c === e.category ? "selected" : ""}>${esc(c)}</option>`).join("")}</select></div>
        <div class="field"><label>Date</label><input class="input" type="datetime-local" id="d" value="${(e.occurred_at || "").slice(0, 16)}"></div>
      </div>
      ${e.source === "manual" ? payerSelect(e.paid_by, e) : ""}
      <div class="field"><label>Carts / parts (must add up to the total)</label>
        <div class="stack" id="parts">${parts.map((p, i) => `<div class="cart-edit"><div class="row"><input class="input" data-l="${i}" value="${esc(p.label)}">
          <input class="input num" style="width:120px;text-align:right" inputmode="decimal" data-a="${i}" value="${p.amount}">
          ${parts.length > 1 && !p.merged_from ? `<button class="btn ghost sm" data-rm="${i}" aria-label="Remove">✕</button>` : ""}</div>${cartPayer(p, i)}</div>`).join("")}</div>
        ${e.source === "combined" ? `<div class="small muted">Carts that came from another order can't be removed here: use Separate to take an order out.</div>` : ""}
        <button class="btn sm ghost" id="addp" style="align-self:flex-start">+ Add a part</button>
        ${e.paid_by ? "" : `<div class="small muted">Did a flatmate pay for one cart themselves (say their own add-on order)? Add it as a part and set Paid by. They get credit for it, and everyone still pays for what they ate.</div>`}
      </div>
      <div class="row"><span class="muted">Total</span><b class="right num" id="tot"></b></div>
      <div class="field"><label>Note</label><input class="input" id="n" value="${esc(e.note || "")}" placeholder="optional"></div>
      <div class="small muted">Changing an amount clears that part's split so you can reassign it.</div>
      <div class="row">${e.source === "manual" ? `<button class="btn danger" id="del">Delete</button>` : ""}
        <button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="save">Save</button></div>
    </div>`, el => {
    const sync = () => { $$("[data-l]", el).forEach(i => parts[i.dataset.l].label = i.value); $$("[data-a]", el).forEach(i => parts[i.dataset.a].amount = i.value);
      $$("[data-pb]", el).forEach(i => parts[i.dataset.pb].paid_by = +i.value);
      $("#tot", el).textContent = money(Math.round(parts.reduce((a, p) => a + (parseFloat(p.amount) || 0), 0) * 100)); };
    $$("input, select", $("#parts", el)).forEach(i => i.oninput = sync); sync();
    $("#addp", el).onclick = () => { sync(); parts.push({ label: "Part " + (parts.length + 1), amount: "0" }); keep(); draw(); };
    $$("[data-rm]", el).forEach(b => b.onclick = () => { sync(); parts.splice(+b.dataset.rm, 1); keep(); draw(); });
    const keep = () => { e.merchant = $("#m", el).value; e.category = $("#c", el).value; e.occurred_at = $("#d", el).value; e.note = $("#n", el).value;
      if ($("#pb", el)) e.paid_by = +$("#pb", el).value; };
    const del = $("#del", el);
    if (del) del.onclick = async () => { if (!confirm("Delete this manual expense?")) return; await act(() => api(`/api/expenses/${e.id}`, { method: "DELETE" }), "Deleted"); closeAndRefresh(); };
    $("#save", el).onclick = () => busy($("#save", el), async () => {
      sync(); keep();
      // unchanged date: send it back exactly as stored (with its time zone)
      const at = e.occurred_at === origAt.slice(0, 16) ? origAt : e.occurred_at;
      const body = { merchant: e.merchant, category: e.category, note: e.note, occurred_at: at,
        parts: parts.map(p => ({ id: p.id ?? null, label: p.label, amount: parseFloat(p.amount) || 0, paid_by: p.paid_by || 0 })) };
      if (e.source === "manual") body.paid_by = e.paid_by || 0;
      body.total = body.parts.reduce((a, p) => a + p.amount, 0);
      done(await act(() => api(`/api/expenses/${e.id}`, { method: "PATCH", body }), "Saved"));
      closeSheet();
    });
  });
  draw();
}

function addExpense() {
  const chosen = new Set();
  sheet(`<h3>Add an expense</h3>
    <div class="stack">
      <div class="small muted">For cash, rent or anything that never sends an email.</div>
      <div class="field"><label>What was it?</label><input class="input" id="m" placeholder="e.g. Rent, Maid, Gas cylinder"></div>
      <div class="grid g2" style="gap:12px">
        <div class="field"><label>Amount (₹)</label><input class="input num" id="t" inputmode="decimal" placeholder="0"></div>
        <div class="field"><label>Category</label><select class="input" id="c">${CATEGORIES.map(c => `<option>${c}</option>`).join("")}</select></div>
      </div>
      <div class="grid g2" style="gap:12px">
        <div class="field"><label>When</label><input class="input" type="datetime-local" id="d" value="${nowLocal()}"></div>
        ${payerSelect()}
      </div>
      <div class="field"><label>Split equally between</label><div class="chips">${regulars().map(p =>
        `<button class="chip" style="--c:${p.color}" data-p="${p.id}">${avatar(p)}${esc(p.name)}</button>`).join("")}</div>
        <div class="small muted">Leave empty to assign later. For uneven amounts, use Custom split after saving.</div></div>
      <div class="field"><label>Note</label><input class="input" id="n" placeholder="optional"></div>
      <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="save">Add</button></div>
    </div>`, el => {
    $$("[data-p]", el).forEach(b => b.onclick = () => { const id = +b.dataset.p; chosen.has(id) ? chosen.delete(id) : chosen.add(id); b.classList.toggle("on", chosen.has(id)); });
    $("#save", el).onclick = () => busy($("#save", el), async () => {
      const total = parseFloat($("#t", el).value);
      if (!$("#m", el).value.trim() || !(total > 0)) return toast("Add a name and an amount", true);
      const e = await act(() => api("/api/expenses", { method: "POST", body: { merchant: $("#m", el).value, category: $("#c", el).value,
        occurred_at: $("#d", el).value, total, note: $("#n", el).value, paid_by: +$("#pb", el).value } }));
      closeSheet(); render();  // it exists now: never leave the sheet open to be added twice
      if (chosen.size) {
        try { await act(() => api(`/api/expenses/${e.id}/allocate-all`, { method: "POST", body: { mode: "equal", people: [...chosen] } })); render(); }
        catch { toast("Expense added, but the split didn't save. Split it in To assign.", true); return; }
      }
      toast("Expense added");
    });
  });
}

/* ---------- inbox ---------- */
/* How it was paid: the bank alert matched to the order knows best, else what the invoice says. */
function payMethod(e) { return e.linked?.[0]?.payment_method || e.payment_method || ""; }
function payGroup(e) {
  const m = payMethod(e);
  return /upi/i.test(m) ? "UPI" : /card|credit|debit/i.test(m) ? "Card" : /wallet|gift|voucher/i.test(m) ? "Wallet / voucher" : m ? "Other" : "Not stated";
}
async function viewInbox(r) {
  shell("inbox", "To assign", "", `<div class="empty">Loading…</div>`);
  const [all, st] = await Promise.all([api("/api/expenses?status=todo"), api("/api/sync")]);
  S.todo = all.length;
  const f = { month: r.q.get("month") || "", sort: r.q.get("sort") || "new", via: r.q.get("via") || "", by: r.q.get("by") || "" };
  const payer = e => e.paid_by || S.boot.owner_id;
  const paidBy = (e, id) => payer(e) === id || (!e.paid_by && e.parts.some(p => p.paid_by === id));
  const list = all.filter(e => (!f.month || e.occurred_at.startsWith(f.month)) && (!f.via || payGroup(e) === f.via)
    && (!f.by || paidBy(e, +f.by)));
  const by = { new: (a, b) => b.occurred_at.localeCompare(a.occurred_at), old: (a, b) => a.occurred_at.localeCompare(b.occurred_at),
               high: (a, b) => b.total - a.total, low: (a, b) => a.total - b.total };
  list.sort(by[f.sort] || by.new);
  const months = [...new Set(all.map(e => e.occurred_at.slice(0, 7)))].sort().reverse();
  const groups = [...new Set(all.map(payGroup))].sort();
  const payers = S.people.filter(p => all.some(e => paidBy(e, p.id)));
  const sel = (k, opts) => `<select class="input" data-f="${k}" style="width:auto">${opts.map(([v, l]) =>
    `<option value="${esc(v)}" ${v === f[k] ? "selected" : ""}>${esc(l)}</option>`).join("")}</select>`;
  const top = list.reduce((m, e) => (!m || e.total > m.total ? e : m), null);
  const sum = list.reduce((a, e) => a + e.total, 0);
  const filtered = f.month || f.via || f.by;
  const bar = all.length ? `<div class="inbox-tools">
      ${sel("month", [["", "All months"], ...months.map(m => [m, monthName(m)])])}
      ${sel("sort", [["new", "Newest first"], ["old", "Oldest first"], ["high", "Biggest ₹ first"], ["low", "Smallest ₹ first"]])}
      ${sel("via", [["", "Any payment"], ...groups.map(g => [g, g])])}
      ${sel("by", [["", "Paid by anyone"], ...payers.map(p => [String(p.id), "Paid by " + p.name])])}
      ${filtered ? `<button class="btn sm ghost" id="clear-f">Clear</button>` : ""}
    </div>
    ${top ? `<div class="inbox-sum"><span><b class="num">${list.length}</b> order${list.length === 1 ? "" : "s"} · <b class="num">${money(sum)}</b></span>
      <span class="muted">Biggest: <a href="#" id="go-top"><b class="num">${money(top.total)}</b> ${esc(top.merchant)}</a>, ${fmtDate(top.occurred_at, true)},
      ${esc(payMethod(top) || "payment not stated")}, paid by ${esc(person(payer(top)).name)}</span></div>` : ""}` : "";
  const body = all.length ? `${bar}<div class="small muted" style="margin-bottom:12px">Tap everyone who shares each cart (it splits equally), or use Split by item. Tap Done when an order is finished.</div>
    ${list.length ? `<div class="stack" id="cards">${list.map(expenseCard).join("")}</div>`
      : `<div class="card empty"><b>No orders match these filters.</b></div>`}`
    : `<div class="card empty"><div class="big">🎉</div><b>Nothing to assign.</b><div>New invoices appear here after each sync.</div></div>`;
  const quiet = (st.silent_sources || []).map(v => `<div class="card" style="margin-bottom:10px;border-left:3px solid var(--bad)"><b>${esc(v.source)} went quiet.</b>
    <div class="small muted">${esc(v.message)} <a href="#/setup">Upload a statement</a> · <a href="#" data-dismiss-silent="${esc(v.source)}">Dismiss</a></div></div>`).join("");
  shell("inbox", `To <span class="c-pink">assign</span>`, `<button class="btn" id="add">${ICON.plus}Add</button>` + syncButton(st), quiet + body);
  const go = (k, v) => { const q = new URLSearchParams(r.q); v ? q.set(k, v) : q.delete(k); location.hash = "#/inbox" + (q.toString() ? "?" + q : ""); };
  $$(".inbox-tools [data-f]").forEach(x => x.onchange = () => go(x.dataset.f, x.value));
  if ($("#clear-f")) $("#clear-f").onclick = () => location.hash = "#/inbox" + (f.sort !== "new" ? "?sort=" + f.sort : "");
  if (top) {
    $(`[data-exp="${top.id}"] .exp-head .row`)?.insertAdjacentHTML("beforeend", `<span class="pill top">Biggest</span>`);
    $("#go-top").onclick = ev => { ev.preventDefault(); $(`[data-exp="${top.id}"]`)?.scrollIntoView({ behavior: "smooth", block: "center" }); };
  }
  $$("[data-dismiss-silent]").forEach(a => a.onclick = async ev => {
    ev.preventDefault();
    await act(() => api("/api/source-silence/dismiss", { method: "POST", body: { source: a.dataset.dismissSilent } }));
    a.closest(".card").style.display = "none";
  });
  $("#add").onclick = addExpense;
  if (st.running) pollSync();
  const cards = $("#cards");
  const drop = el => el?.animate([{ opacity: 1 }, { opacity: 0, transform: "translateY(-6px)" }], { duration: 250 }).finished.then(() => {
    el.remove(); S.todo--; updateBadge();
    if (!$$("[data-exp]", cards).length) render();
  });
  // Assigned cards stay put (so a third name can still be added) until Done is tapped.
  if (cards) bindExpenseCards(cards, e => {
    const el = $(`[data-exp="${e.id}"]`, cards);
    if (!el) return;
    if (e.status === "ignored" || e.status === "linked") return setTimeout(() => drop(el), 500);
    if (e.status === "assigned") {
      $(".exp-foot", el).insertAdjacentHTML("beforeend", `<button class="btn sm primary" data-done>Done ✓</button>`);
      $("[data-done]", el).onclick = () => drop(el);
    }
  });
}
function updateBadge() { $$(".badge:not(.rc-badge)").forEach(b => { b.textContent = S.todo; b.classList.toggle("hidden", !S.todo); }); }

/* ---------- expenses ---------- */
async function viewExpenses(r) {
  const status = r.q.get("status") || "";
  const q = r.q.get("q") || "";
  const who = r.q.get("person") || "";
  const month = r.q.get("month") || "all";  // search everything unless a month is picked
  shell("expenses", "Expenses", "", `<div class="empty">Loading…</div>`);
  const params = new URLSearchParams({ month });
  if (status) params.set("status", status);
  if (q) params.set("q", q);
  if (who) params.set("person", who);
  const filtered = status || q || who;
  // a redraw of the same list (after an edit) keeps the rows already shown, so the scroll position doesn't jump
  const first = S.expKey === location.hash ? Math.max(EXP_FIRST, S.expShown || 0) : EXP_FIRST;
  S.expKey = location.hash; S.expShown = first;
  const [list, sm, st, pend] = await Promise.all([api("/api/expenses?" + params),
    api(`/api/summary?month=${month === "all" ? S.month : month}`), api("/api/expenses-stats?" + params),
    api("/api/expenses-stats?month=all&status=pending")]);
  S.people = sm.people; S.todo = sm.unassigned_count;
  const off = e => ["ignored", "linked", "merged", "pending"].includes(e.status);  // not counted on their own
  const counted = list.filter(e => !off(e));
  const tabs = [["", "All"], ["todo", "To assign"], ["assigned", "Assigned"], ["ignored", "Ignored"], ["linked", "Duplicates"],
    ...(pend.count || status === "pending" ? [["pending", `Pending approval (${pend.count})`]] : [])];
  const go = (k, v) => { const p = new URLSearchParams(r.q); v ? p.set(k, v) : p.delete(k); location.hash = "#/expenses?" + p; };
  shell("expenses", `Every <span class="c-purple">rupee</span>`, monthPick(sm.months, month) + `<button class="btn primary" id="add">${ICON.plus}Add</button>`, `
    <div class="row wrap" style="margin-bottom:14px">
      <div class="seg">${tabs.map(([k, l]) => `<button data-st="${k}" class="${k === status ? "on" : ""}">${l}</button>`).join("")}</div>
      <select class="input" id="who" style="width:auto">${[`<option value="">Everyone</option>`, ...S.people.map(p => `<option value="${p.id}" ${String(p.id) === who ? "selected" : ""}>${esc(p.name)}</option>`)].join("")}</select>
      <input class="input" id="q" type="search" placeholder="Search merchant, item, note or ₹ amount" value="${esc(q)}" style="flex:1;min-width:180px">
    </div>
    <div class="card">
      <div class="row small muted" style="margin-bottom:6px"><span>${st.count} expense${st.count === 1 ? "" : "s"}${st.truncated ? ` · showing the latest ${list.length}` : ""}</span><span class="right num">${money(st.total)} counted</span></div>
      ${month !== "all" && !filtered && sm.total !== st.total ? `<div class="small muted" style="margin-bottom:8px">Overview shows ${money(sm.total)} for ${monthName(month)}: a combined order's carts count in the month each was paid.</div>` : ""}
      ${list.length ? `<div class="list" id="exp-list">${list.slice(0, first).map(expRow).join("")}</div>${list.length > first ? `<div id="exp-more" class="small muted" style="text-align:center;padding:14px">Loading more…</div>` : ""}` : `<div class="empty">Nothing here for ${q ? `“${esc(q)}” in ` : ""}${monthLabel(month)}.</div>`}
    </div>`);
  function expRow(e) {
        const ids = [...new Set(e.parts.flatMap(p => Object.keys(p.allocations)))];
        return `<div class="li" data-open="${e.id}">
          <span class="exp-icon" style="width:38px;height:38px;font-size:18px">${CAT_EMOJI[e.category] || "🧾"}</span>
          <div style="min-width:0;flex:1"><div class="t">${esc(e.merchant)}${e.parts.length > 1 ? ` <span class="faint small">· ${e.parts.length} ${e.source === "combined" ? "payments" : "carts"}</span>` : ""}</div>
            <div class="s row" style="gap:6px">${fmtDate(e.occurred_at, true)} ${ids.map(id => `<span class="dot" style="background:${person(id).color}" title="${esc(person(id).name)}"></span>`).join("")}
            ${["unassigned", "review"].includes(e.status) ? statusPill(e) : ""}${off(e) ? statusPill(e) : ""}</div></div>
          <div class="right num t" style="${off(e) ? "text-decoration:line-through;color:var(--faint)" : ""}">${money(e.total)}</div></div>`;
  }
  // Long lists (All months is 300+ orders) draw the first rows at once and the rest as you scroll, so the page
  // opens instantly instead of laying out every row and its icon up front.
  const listEl = $("#exp-list"), more = $("#exp-more");
  if (listEl) listEl.onclick = ev => { const li = ev.target.closest("[data-open]"); if (li) openExpense(+li.dataset.open); };
  moreRows(listEl, more, list, expRow, first, n => { S.expShown = n; });
  $("#add").onclick = addExpense;
  $$("[data-st]").forEach(b => b.onclick = () => go("status", b.dataset.st));
  $("#who").onchange = e => go("person", e.target.value);
  $("#q").onkeydown = e => { if (e.key === "Enter") go("q", e.target.value.trim()); };
  $("#q").onsearch = e => { if (!e.target.value) go("q", ""); };
  $("#month-pick").onchange = e => go("month", e.target.value === "all" ? "" : e.target.value);
}
const EXP_FIRST = 60, EXP_STEP = 80;
/* Draws the rest of a long list as its "Loading more…" marker comes within ~a screen of view, EXP_STEP rows at a time. */
function moreRows(listEl, more, list, rowFn, shown, onShown) {
  if (!listEl || !more) return;
  const io = new IntersectionObserver(es => {
    if (!more.isConnected) return io.disconnect();
    if (!es.some(x => x.isIntersecting)) return;
    listEl.insertAdjacentHTML("beforeend", list.slice(shown, shown + EXP_STEP).map(rowFn).join(""));
    shown += EXP_STEP; a11yRows(listEl); if (onShown) onShown(shown);
    if (shown >= list.length) { io.disconnect(); more.hidden = true; }
    else { io.unobserve(more); io.observe(more); }   // still in view after a short batch: check again
  }, { rootMargin: "900px 0px" });
  io.observe(more);
}
/* One order, opened from anywhere (ledger, a person's statement, Nebula): the same card as To assign. */
async function openExpense(id, after = render) {
  const e = await api(`/api/expenses/${id}`);
  const pend = e.status === "pending" ? `<div class="alert" style="margin:12px 0 0">Waiting for your approval.
    <button class="btn primary sm" data-approve>Approve</button> <button class="btn sm" data-reject>Reject</button></div>` : "";
  sheet(`<div style="margin:-22px -22px 0">${expenseCard(e)}</div>${pend}<div class="row" style="margin-top:16px"><button class="btn right" data-close>Done</button></div>`,
    el => { bindExpenseCards(el, null);
      const decide = (sel, verb) => { const b = $(sel, el); if (b) b.onclick = () => busy(b, async () => {
        await act(() => api(`/api/expenses/${id}/${verb}`, { method: "POST" })); closeSheet(); render(); }); };
      decide("[data-approve]", "approve"); decide("[data-reject]", "reject"); });
  S.afterSheet = after; S.sheetDirty = false;  // closeSheet() redraws the page only if something was saved
}

/* ---------- people ---------- */
async function viewPeople(r) {
  if (r.parts[1]) return viewPerson(+r.parts[1]);
  shell("people", "People", "", `<div class="empty">Loading…</div>`);
  const s = await api(`/api/summary?month=${S.month}`);
  S.people = s.people; S.todo = s.unassigned_count;
  shell("people", `Who owes <span class="c-pink">what</span>`, monthSelect(s.months), `<div class="grid g2">${s.balances.map(b => `
    <div class="card pcard">
      <div class="row">${avatar(b, "")}<div><div class="name">${esc(b.name)}</div><div class="small muted">${b.is_owner ? "You pay the bills" : b.guest ? "Guest" : "Flatmate"}</div></div>
        ${b.is_owner ? "" : `<div class="right"><div class="owes num ${b.outstanding <= 0 ? "zero" : ""}" style="margin:0">${b.outstanding > 0 ? money(b.outstanding) : b.outstanding < 0 ? "+" + money(-b.outstanding) : "Settled"}</div><div class="small muted">${b.outstanding > 0 ? "owes you" : b.outstanding < 0 ? "you owe them" : ""}</div></div>`}</div>
      <div class="grid g3" style="gap:8px;margin:14px 0">
        <div><div class="small muted">${monthName(S.month).split(" ")[0]}</div><b class="num">${money(s.per_person[b.id] || 0)}</b></div>
        <div><div class="small muted">All time</div><b class="num">${money(b.charged)}</b></div>
        <div><div class="small muted">Paid / fronted</div><b class="num">${b.is_owner ? "-" : money(b.paid + b.fronted)}</b></div>
      </div>
      <div class="row">${b.is_owner ? "" : `<button class="btn primary sm" data-pay="${b.id}">Record payment</button>`}<a class="btn sm" href="#/people/${b.id}">Statement</a></div>
    </div>`).join("")}</div>`);
  $$("[data-pay]").forEach(b => b.onclick = () => recordPayment(+b.dataset.pay));
}
async function viewPerson(id) {
  shell("people", "", "", `<div class="empty">Loading…</div>`);
  const d = await api(`/api/people/${id}/statement`);
  const b = d.balance;
  shell("people", `<a href="#/people" class="muted" style="text-decoration:none">People</a> / ${esc(b.name)}`,
    `<button class="btn" id="share" title="Make a picture of this statement to send on WhatsApp">Share</button>` +
    (b.is_owner ? "" : `<button class="btn primary" id="pay">Record payment</button>`), `
    <div class="grid g3" style="margin-bottom:16px">
      <div class="card"><h2>${b.is_owner ? "Your total share" : "Outstanding"}</h2><div class="owes num" style="font-size:28px;font-weight:750">${b.is_owner ? money(b.charged) : money(b.outstanding)}</div></div>
      <div class="card"><h2>Charged (all time)</h2><div class="num" style="font-size:22px;font-weight:700">${money(b.charged)}</div></div>
      <div class="card"><h2>Paid back / fronted</h2><div class="num" style="font-size:22px;font-weight:700">${b.is_owner ? "-" : money(b.paid + b.fronted)}</div></div>
    </div>
    <div class="card statement"><h2>Statement</h2>${d.statement.length ? `<div class="list">${d.statement.map(r => r.type === "fronted" ? frontedRow(r) : r.type === "charge" ? `
      <div class="li" data-open="${r.expense_id}" title="Open this order"><span class="exp-icon" style="width:34px;height:34px;font-size:16px">${CAT_EMOJI[r.category] || "🧾"}</span>
        <div style="flex:1;min-width:0"><div class="t">${esc(r.merchant)}${r.label !== r.merchant ? ` <span class="faint small">· ${esc(r.label)}</span>` : ""}</div>
        <div class="s">${fmtDate(r.at, true)}${r.shared_with > 1 ? ` · split ${r.shared_with} ways` : ""}</div></div>
        <div class="right"><div class="num t">${money(r.amount)}</div>${b.is_owner ? "" : `<div class="s num">bal ${money(r.balance)}</div>`}</div></div>` : `
      <div class="li"><span class="exp-icon" style="width:34px;height:34px;font-size:16px;background:var(--good-soft)">💸</span>
        <div style="flex:1"><div class="t" style="color:var(--good)">Paid you</div><div class="s">${fmtDate(r.at)}${r.note ? " · " + esc(r.note) : ""}</div></div>
        <div class="right"><div class="num t" style="color:var(--good)">−${money(r.amount)}</div><div class="s num">bal ${money(r.balance)}</div></div>
        <button class="btn ghost sm" data-delpay="${r.id}" title="Delete payment">✕</button></div>`).join("")}</div>` : `<div class="empty">No activity yet.</div>`}</div>`);
  const pay = $("#pay"); if (pay) pay.onclick = () => recordPayment(id);
  $("#share").onclick = () => shareStatement(d).catch(e => toast(e.message, true));
  $$("[data-open]").forEach(li => li.onclick = () => openExpense(+li.dataset.open));
  $$("[data-delpay]").forEach(x => x.onclick = async ev => {
    ev.stopPropagation();
    if (!confirm("Delete this payment?")) return;
    await act(() => api(`/api/payments/${x.dataset.delpay}`, { method: "DELETE" }), "Payment deleted"); render();
  });
}
function frontedRow(r, open = true) {
  return `<div class="li" ${open ? `data-open="${r.expense_id}" title="Open this order"` : ""}><span class="exp-icon" style="width:34px;height:34px;font-size:16px;background:var(--good-soft)">🧾</span>
    <div style="flex:1;min-width:0"><div class="t" style="color:var(--good)">Paid for ${r.label ? `${esc(r.label)} (${esc(r.merchant)})` : esc(r.merchant)}</div><div class="s">${fmtDate(r.at, true)} · ${r.label ? "one cart" : "whole bill"}, credited</div></div>
    <div class="right"><div class="num t" style="color:var(--good)">−${money(r.amount)}</div><div class="s num">bal ${money(r.balance)}</div></div></div>`;
}
/* ---------- share a statement as a PNG card (WhatsApp-friendly) ----------
   Drawn on a canvas in the app's style, always in light colours so it reads the same on any phone. */
async function statementCard(d) {
  const b = d.balance, ownerName = S.me.name;
  const W = 540, PAD = 28, SCALE = 2;
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const display = css("--display") || "Archivo Black, sans-serif", body = css("--body") || "Inter, sans-serif";
  try { await document.fonts.ready; } catch { /* draw with fallback fonts */ }
  const rows = d.statement.slice(0, 14), more = d.statement.length - rows.length;
  const ROW = 50, H = 360 + Math.max(rows.length, 1) * ROW + (more > 0 ? 34 : 0) + 70;
  const cv = document.createElement("canvas");
  cv.width = W * SCALE; cv.height = H * SCALE;
  const g = cv.getContext("2d");
  g.scale(SCALE, SCALE);
  const INK = "#141513", CREAM = "#faf8f3", MUTED = "#6b6b66", PURPLE = "#7e5af2", GOOD = "#15803d", HAIR = "#e7e3da";
  const rrect = (x, y, w, h, r, fill, stroke, lw = 2.5) => {
    g.beginPath();
    if (g.roundRect) g.roundRect(x, y, w, h, r);
    else { g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r); g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath(); }
    if (fill) { g.fillStyle = fill; g.fill(); }
    if (stroke) { g.lineWidth = lw; g.strokeStyle = stroke; g.stroke(); }
  };
  const text = (t, x, y, font, color, align = "left", maxW) => {
    g.font = font; g.fillStyle = color; g.textAlign = align;
    let s = String(t);
    if (maxW) while (s.length > 1 && g.measureText(s).width > maxW) s = s.slice(0, -2) + "…";
    g.fillText(s, x, y);
  };
  // page + card with the app's hard shadow
  g.fillStyle = CREAM; g.fillRect(0, 0, W, H);
  rrect(PAD + 5, 20 + 5, W - PAD * 2, H - 50, 22, INK);
  rrect(PAD, 20, W - PAD * 2, H - 50, 22, "#fff", INK);
  const L = PAD + 22, R = W - PAD - 22;
  // brand + tag
  text("Flat", L, 64, `400 24px ${display}`, INK);
  const fw = g.measureText("Flat").width;
  g.save(); g.translate(L + fw + 6, 52); g.rotate(0.42); g.fillStyle = "#ec4899"; g.fillRect(-2, -13, 4, 26); g.restore();
  text("Split", L + fw + 13, 64, `400 24px ${display}`, INK);
  g.font = `800 11px ${body}`;
  const tag = "STATEMENT", tw = g.measureText(tag).width + 22;
  rrect(R - tw, 44, tw, 26, 13, "#facc15", INK, 2);
  text(tag, R - tw / 2, 61, `800 11px ${body}`, INK, "center");
  // who
  g.beginPath(); g.arc(L + 22, 112, 22, 0, Math.PI * 2); g.fillStyle = b.color || PURPLE; g.fill(); g.lineWidth = 2.5; g.strokeStyle = INK; g.stroke();
  text(b.name[0], L + 22, 120, `800 20px ${body}`, onColor(b.color), "center");
  text(b.name, L + 56, 108, `800 20px ${body}`, INK, "left", R - (L + 56));
  text(`with ${ownerName} · ${new Date().toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" })}`, L + 56, 128, `500 13px ${body}`, MUTED, "left", R - (L + 56));
  // headline panel
  const o = b.outstanding;
  rrect(L, 150, R - L, 104, 18, PURPLE, INK);
  const head = b.is_owner ? "Your total share" : o > 0 ? `${b.name} owes ${ownerName}` : o < 0 ? `${ownerName} owes ${b.name}` : "All settled";
  text(head.toUpperCase(), L + 18, 178, `800 11px ${body}`, "#fff");
  text(b.is_owner ? money(b.charged) : o ? money(Math.abs(o)) : "₹0", L + 18, 230, `400 40px ${display}`, "#fff", "left", R - L - 36);
  // stats
  const stats = [["Charged (all time)", money(b.charged)], ["Paid back", money(b.paid)], ["Paid for the flat", money(b.fronted)]];
  const cw = (R - L) / 3;
  stats.forEach(([k, v], i) => {
    text(k, L + i * cw, 284, `600 11px ${body}`, MUTED);
    text(v, L + i * cw, 304, `800 15px ${body}`, INK, "left", cw - 8);
  });
  g.fillStyle = HAIR; g.fillRect(L, 322, R - L, 2);
  text("RECENT ACTIVITY", L, 346, `800 11px ${body}`, MUTED);
  // rows
  let y = 360;
  rows.forEach(r => {
    const pay = r.type === "payment", fronted = r.type === "fronted";
    const title = pay ? `Paid ${ownerName}` : fronted ? `Paid for ${r.label ? r.label + " (" + r.merchant + ")" : r.merchant}`
      : r.merchant + (r.label && r.label !== r.merchant ? ` · ${r.label}` : "");
    const sub = fmtDate(r.at) + (r.type === "charge" && r.shared_with > 1 ? ` · split ${r.shared_with} ways` : "") + (pay && r.note ? ` · ${r.note}` : "");
    text(title, L, y + 20, `700 14px ${body}`, pay || fronted ? GOOD : INK, "left", R - L - 130);
    text(sub, L, y + 38, `500 12px ${body}`, MUTED, "left", R - L - 130);
    text((pay || fronted ? "−" : "") + money(r.amount), R, y + 20, `800 14px ${body}`, pay || fronted ? GOOD : INK, "right");
    if (!b.is_owner && r.balance !== undefined) text(`bal ${money(r.balance)}`, R, y + 38, `500 12px ${body}`, MUTED, "right");
    g.fillStyle = HAIR; g.fillRect(L, y + ROW - 2, R - L, 1.5);
    y += ROW;
  });
  if (more > 0) { text(`+ ${more} earlier entr${more === 1 ? "y" : "ies"}`, L, y + 22, `600 12px ${body}`, MUTED); y += 34; }
  if (!rows.length) { text("No activity yet.", L, y + 22, `600 13px ${body}`, MUTED); }
  text("Made with FlatSplit · split fair, stay friends", W / 2, H - 46, `600 11px ${body}`, MUTED, "center");
  return new Promise(res => cv.toBlob(res, "image/png"));
}
async function shareStatement(d) {
  // Start the clipboard write inside the click (browsers only allow it right after one); the PNG fills it in.
  const pending = statementCard(d);
  const copied = navigator.clipboard?.write && window.ClipboardItem
    ? navigator.clipboard.write([new ClipboardItem({ "image/png": pending })]).then(() => true, () => false) : Promise.resolve(false);
  const blob = await pending;
  const url = URL.createObjectURL(blob);
  const file = `${d.balance.name}-statement-${today()}.png`;
  if (S.blobUrl) URL.revokeObjectURL(S.blobUrl);
  sheet(`<h3>Share ${esc(d.balance.name)}'s statement</h3>
    <div class="stack">
      <img src="${url}" alt="Statement card" style="width:100%;border-radius:14px;border:2px solid var(--line)">
      <div class="row wrap">
        <a class="btn ghost" id="sh-dl" href="${url}" download="${esc(file)}">Download</a>
        ${navigator.canShare && navigator.canShare({ files: [new File([blob], file, { type: "image/png" })] }) ? `<button class="btn" id="sh-share">Share…</button>` : ""}
        <button class="btn primary right" id="sh-copy">Copy image</button></div>
      <div class="small muted" id="sh-msg">Copied images paste straight into a WhatsApp chat (WhatsApp Web or Desktop).</div>
    </div>`, el => {
    S.blobUrl = url;  // freed when the sheet closes
    const copy = async () => {
      try {
        await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
        toast("Copied. Paste it in WhatsApp");
        $("#sh-msg", el).textContent = "Copied to your clipboard ✓ Paste it into the chat.";
        return true;
      } catch {
        $("#sh-msg", el).textContent = "This browser can't copy images here (it needs http://localhost or https). Use Download or Share instead.";
        return false;
      }
    };
    $("#sh-copy", el).onclick = copy;
    copied.then(ok => { if (ok) { toast("Copied. Paste it in WhatsApp"); $("#sh-msg", el).textContent = "Copied to your clipboard ✓ Paste it into the chat."; } });
    if ($("#sh-share", el)) $("#sh-share", el).onclick = () =>
      navigator.share({ files: [new File([blob], file, { type: "image/png" })], title: `${d.balance.name}'s statement` }).catch(() => {});
  });
}

async function recordPayment(pid) {
  const p = person(pid);
  sheet(`<h3>${esc(p.name)} paid you</h3>
    <div class="stack">
      <div class="field"><label>Settling expenses up to</label><input class="input" type="date" id="asof" value="${today()}"></div>
      <div class="card" style="box-shadow:none;background:var(--surface-2);border:0;padding:14px">
        <div class="small muted">Owed up to that date</div><div class="num" id="owed" style="font-size:24px;font-weight:750">…</div>
      </div>
      <div class="field"><label>Amount received (₹)</label><input class="input num" id="amt" inputmode="decimal">
        <div class="small muted" id="after"></div></div>
      <div class="field"><label>Received on</label><input class="input" type="date" id="on" value="${today()}"></div>
      <div class="field"><label>Note</label><input class="input" id="note" placeholder="e.g. UPI, cash"></div>
      <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="save">Save payment</button></div>
    </div>`, async el => {
    let owed = 0, touched = false;
    const after = () => {
      const a = Math.round((parseFloat($("#amt", el).value) || 0) * 100);
      const left = owed - a;
      $("#after", el).textContent = a ? (left > 0 ? `${money(left)} will still be pending` : left < 0 ? `${money(-left)} extra goes as advance` : "Fully settled up to this date") : "";
    };
    const load = async () => {
      const r = await api(`/api/people/${pid}/outstanding?as_of=${$("#asof", el).value}`);
      owed = Math.max(r.outstanding, 0);
      $("#owed", el).textContent = money(owed);
      if (!touched) $("#amt", el).value = rupees(owed);
      after();
    };
    $("#asof", el).onchange = load;
    $("#amt", el).oninput = () => { touched = true; after(); };
    await load();
    $("#save", el).onclick = () => busy($("#save", el), async () => {
      const amount = parseFloat($("#amt", el).value);
      if (!(amount > 0)) return toast("Enter the amount received", true);
      await act(() => api("/api/payments", { method: "POST", body: { person_id: pid, amount, paid_on: $("#on", el).value, note: $("#note", el).value } }),
        `Recorded ${money(Math.round(amount * 100))} from ${p.name}`);
      closeSheet(); render();
    });
  });
}

/* ---------- Nebula: your own money (owner only) ----------
   Built from the same mail as the flat ledger. "Your spend" counts only your share of flat orders;
   "Paid out" is what actually left your account. Self-transfers, card bills and investments aren't spending. */
const NB = { cats: { out: [], in: [] }, poll: null };
function nbCat(name, dir) {
  return (NB.cats[dir === "in" ? "in" : "out"] || []).find(c => c.name === name) || { name, emoji: "🪐", color: "#a8a29e", counted: true };
}
function nbAmount(t) {
  const sign = t.direction === "in" ? "+" : "−";
  const style = !t.counted ? "text-decoration:line-through;color:var(--faint)" : t.direction === "in" ? "color:var(--good)" : "";
  return `<div class="num t" style="${style}">${sign}${money(t.amount)}</div>`;
}
function nbRow(t) {
  const c = nbCat(t.category, t.direction);
  const how = t.instrument || t.method || "";
  const tag = t.status === "duplicate" ? `<span class="pill">Duplicate</span>` : t.status === "excluded" ? `<span class="pill">Not counted</span>`
    : !t.counted ? `<span class="pill">Not ${t.direction === "in" ? "income" : "spending"}</span>` : "";
  return `<div class="li" data-txn="${t.id}">
    <span class="exp-icon" style="width:38px;height:38px;font-size:18px">${c.emoji}</span>
    <div style="flex:1;min-width:0"><div class="t">${esc(t.merchant)}</div>
      <div class="s row wrap" style="gap:6px">${fmtDate(t.occurred_at, true)} · ${esc(t.category)}${how ? ` · ${esc(how)}` : ""}
        ${t.flat ? `<span class="pill lime">Flat</span>` : ""}${tag}${t.needs_person ? `<button class="btn sm lime" data-who="${t.id}" style="padding:2px 10px">Who paid?</button>` : ""}</div>
      ${t.summary && t.summary !== t.merchant ? `<div class="s" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(t.summary)}</div>` : ""}</div>
    <div class="right" style="text-align:right">${nbAmount(t)}
      ${t.flat && t.direction === "out" ? `<div class="s num">yours ${money(t.cost)}</div>` : ""}</div></div>`;
}
async function viewNebula(r) {
  const month = r.q.get("month") || S.month, view = r.q.get("view") || "", q = r.q.get("q") || "", cat = r.q.get("cat") || "";
  shell("nebula", "Nebula", "", `<div class="empty">Loading…</div>`);
  const qs = new URLSearchParams({ month });
  if (view) qs.set("view", view);
  if (q) qs.set("q", q);
  if (cat) qs.set("category", cat);
  const [s, list] = await Promise.all([api(`/api/money/summary?month=${month}`), api(`/api/money/txns?${qs}`)]);
  NB.cats = s.categories; S.people = s.people;
  const go = (k, v, more = {}) => {
    const p = new URLSearchParams(r.q); v ? p.set(k, v) : p.delete(k);
    Object.entries(more).forEach(([a, b]) => b ? p.set(a, b) : p.delete(a));
    location.hash = "#/nebula" + (p.toString() ? "?" + p : "");
  };
  const label = monthLabel(month), cov = s.coverage;
  const tabs = [["", "All"], ["out", "Spent"], ["in", "Received"], ["flatmates", "From flatmates"], ["not_counted", "Not counted"],
    ["uncategorised", `To sort${s.counts.uncategorised ? " · " + s.counts.uncategorised : ""}`]];
  const maxCat = Math.max(1, ...s.by_category.map(c => c.amount));
  const outSum = list.filter(t => t.direction === "out" && t.counted).reduce((a, t) => a + t.cost, 0);
  const inSum = list.filter(t => t.direction === "in" && t.counted).reduce((a, t) => a + t.amount, 0);
  const job = s.job || {};
  const body = `
    ${!s.self_names ? `<div class="alert" style="margin-bottom:14px">Tell Nebula your name as your bank prints it, so money you move between your own accounts isn't counted as spending or income.
      <button class="btn sm" id="nb-names-2" style="margin-left:8px">Add your name</button></div>` : ""}
    <div class="grid g-hero" style="margin-bottom:14px">
      <div class="panel hero" style="align-self:start">
        <div class="hero-main">
          <div class="label">Your spend · ${esc(label)}</div>
          <div class="big num">${money(s.your_spend).replace("₹", "")}<small>INR</small></div>
          <div class="sub">Paid out ${money(s.paid_out)}${s.for_flatmates ? ` · ${money(s.for_flatmates)} of that was your flatmates' share` : ""}${
            s.covered_by_flatmates ? ` · flatmates paid ${money(s.covered_by_flatmates)} of yours` : ""}</div>
          ${s.pending_split ? `<div class="sub small" style="margin-top:6px">Includes ${money(s.pending_split)} of flat orders not split yet: it drops once you assign them.</div>` : ""}
          <div class="sub small" style="margin-top:6px;opacity:.8">${s.counts.spends} spend${s.counts.spends === 1 ? "" : "s"} counted · self-transfers${
            s.self_moves ? ` (${money(s.self_moves)})` : ""}, card bills and investments${s.invested ? ` (${money(s.invested)})` : ""} are left out</div>
        </div>
        <div class="hero-side" style="flex-wrap:wrap">
          <a class="glass" href="#/nebula?month=${month}&view=in"><div class="l">Money in</div><div class="v num">${money(s.income)}</div>
            <div class="l">${s.from_flatmates ? `+ ${money(s.from_flatmates)} from flatmates` : "salary, refunds, other"}</div></a>
          <div class="glass" style="background:${s.net >= 0 ? "var(--mint)" : "var(--yellow)"}"><div class="l">${s.net >= 0 ? "Saved" : "Overspent"}</div>
            <div class="v num">${money(Math.abs(s.net))}</div><div class="l">income − your spend</div></div>
        </div>
      </div>
      <div class="card"><h2>Where it went</h2>${s.by_category.length ? `<div class="list">${s.by_category.slice(0, 8).map(c => `
        <div class="li" data-cat="${esc(c.category)}" style="padding:9px 4px">
          <span style="font-size:18px;width:26px;text-align:center">${c.emoji}</span>
          <div style="flex:1;min-width:0"><div class="row" style="gap:8px"><span class="t" style="font-size:14px">${esc(c.category)}</span>
            <span class="right num t" style="font-size:14px">${money(c.amount)}</span></div>
            <div style="height:6px;border-radius:6px;background:var(--hair);margin-top:5px"><div style="height:6px;border-radius:6px;width:${Math.max(2, c.amount / maxCat * 100)}%;background:${c.color}"></div></div></div>
        </div>`).join("")}</div>${s.by_category.length > 8 ? `<div class="small muted" style="margin-top:8px">+ ${s.by_category.length - 8} smaller categories in the list below</div>` : ""}` : `<div class="empty">No spends in ${esc(label)}.</div>`}</div>
    </div>
    <div class="grid g2" style="margin-bottom:14px">
      <div class="card"><h2>Money in</h2>${s.income_by_category.length ? `<div class="list">${s.income_by_category.map(c => `
        <div class="li" data-incat="${esc(c.category)}" style="padding:9px 4px"><span style="font-size:18px;width:26px;text-align:center">${c.emoji}</span>
          <div style="flex:1"><div class="t" style="font-size:14px">${esc(c.category)}</div><div class="s">${c.n} credit${c.n === 1 ? "" : "s"}${c.counted ? "" : c.category === "From Flatmates" ? " · paying you back, not income" : " · not income"}</div></div>
          <div class="right num t" style="font-size:14px;${c.counted ? "color:var(--good)" : "color:var(--muted)"}">+${money(c.amount)}</div></div>`).join("")}</div>`
        : `<div class="empty">No money in found for ${esc(label)}. ${cov.unread_bank || !cov.money_only ? "Try “Re-scan skipped emails” below." : ""}</div>`}</div>
      <div class="card"><h2>Last 6 months</h2><div class="chart-box"><canvas id="nb-trend"></canvas></div></div>
    </div>
    ${month !== "all" ? `<div class="card" style="margin-bottom:14px"><h2>Daily spend (your share)</h2><div class="chart-box"><canvas id="nb-days"></canvas></div></div>` : ""}
    <div class="row wrap" style="margin-bottom:12px">
      <div class="seg">${tabs.map(([k, l]) => `<button data-view="${k}" class="${k === view ? "on" : ""}">${l}</button>`).join("")}</div>
      <input class="input" id="nb-q" type="search" placeholder="Search payee, category, card or ₹ amount" value="${esc(q)}" style="flex:1;min-width:180px">
      ${cat ? `<button class="btn sm" id="nb-cat-clear">${esc(cat)} ✕</button>` : ""}
    </div>
    <div class="card" style="margin-bottom:14px">
      <div class="row small muted" style="margin-bottom:6px"><span>${list.length} transaction${list.length === 1 ? "" : "s"}</span>
        <span class="right num">${outSum ? `−${money(outSum)} yours` : ""}${outSum && inSum ? " · " : ""}${inSum ? `+${money(inSum)} in` : ""}</span></div>
      ${list.length ? `<div class="list" id="nb-list">${list.slice(0, EXP_FIRST).map(nbRow).join("")}</div>${list.length > EXP_FIRST ? `<div id="nb-more" class="small muted" style="text-align:center;padding:14px">Loading more…</div>` : ""}${list.length > 400 ? `<div class="small muted" style="margin-top:8px">Showing the latest 400. Search or pick a month to narrow it.</div>` : ""}`
        : `<div class="empty">Nothing here for ${esc(label)}.</div>`}
    </div>
    <div class="card"><h2>How complete is this?</h2>
      <div class="grid g4" style="gap:10px;margin:6px 0 12px">
        <div><div class="small muted">Emails read</div><b class="num">${cov.emails}</b></div>
        <div><div class="small muted">Spends found</div><b class="num">${cov.spends}</b></div>
        <div><div class="small muted">Money in / own moves</div><b class="num">${cov.money_only}</b></div>
        <div><div class="small muted">Couldn't read</div><b class="num" style="${cov.errors + cov.unread_bank ? "color:var(--bad)" : ""}">${cov.errors + cov.unread_bank}</b></div>
      </div>
      <div class="small muted" style="margin-bottom:12px">Bank, card and UPI alerts are read by exact rules (debits, credits, card bills, ATM, salary); bills and receipts by the local AI, PDFs included.
        Anything a rule can't read is left for you in the Audit, never guessed. An order paid by card and also emailed as an invoice is counted once.</div>
      ${job.running ? `<div class="alert small" style="margin-bottom:10px">Sorting payees with AI… ${job.done}/${job.total}</div>` : ""}
      <div class="row wrap">
        <button class="btn" id="nb-rescan" title="Read skipped bank alerts and PDF invoices again with the latest rules">Re-scan skipped emails</button>
        <button class="btn" id="nb-ai" ${job.running ? "disabled" : ""} title="Ask the local AI about payees still in Other or a person's name">Sort with AI</button>
        <button class="btn ghost" id="nb-names">Your names${s.self_names ? `: ${esc(s.self_names)}` : ""}</button>
        <a class="btn ghost arrow" href="#/audit">Audit a date range </a>
      </div>
    </div>`;
  shell("nebula", `Your <span class="c-purple">money</span>`, monthPick(s.months, month) +
    `<button class="btn" id="nb-add">${ICON.plus}Cash</button>` + syncButton(s.sync), body);
  $("#month-pick").onchange = e => go("month", e.target.value);
  $("#nb-add").onclick = nbAddCash;
  $$("[data-view]").forEach(b => b.onclick = () => go("view", b.dataset.view));
  $$("[data-cat]").forEach(b => b.onclick = () => go("cat", b.dataset.cat, { view: "out" }));
  $$("[data-incat]").forEach(b => b.onclick = () => go("cat", b.dataset.incat, { view: "" }));
  if ($("#nb-cat-clear")) $("#nb-cat-clear").onclick = () => go("cat", "");
  $("#nb-q").onkeydown = e => { if (e.key === "Enter") go("q", e.target.value.trim()); };
  $("#nb-q").onsearch = e => { if (!e.target.value) go("q", ""); };
  const nbList = $("#nb-list");
  if (nbList) nbList.onclick = ev => { const w = ev.target.closest("[data-who]"); if (w) return nbWhoPaid(+w.dataset.who); const li = ev.target.closest("[data-txn]"); if (li) nbTxnSheet(+li.dataset.txn); };
  moreRows(nbList, $("#nb-more"), list.slice(0, 400), nbRow, EXP_FIRST);
  [$("#nb-names"), $("#nb-names-2")].forEach(b => b && (b.onclick = () => nbNames(s.self_names)));
  $("#nb-rescan").onclick = async () => {
    const res = await act(() => api("/api/money/rescan", { method: "POST" }));
    toast(res.started ? `Re-reading ${res.count} skipped email${res.count === 1 ? "" : "s"}…` : "Nothing left to re-scan");
    if (res.started) pollSync();
  };
  $("#nb-ai").onclick = async () => {
    const res = await act(() => api("/api/money/classify", { method: "POST" }));
    if (res.started) { toast("Sorting payees with the local AI…"); nbPollJob(); }
  };
  if (s.sync.running) pollSync();
  if (job.running) nbPollJob();
  nbCharts(s, month);
}
function nbPollJob() {
  clearInterval(NB.poll);
  NB.poll = setInterval(async () => {
    const s = await api(`/api/money/summary?month=${S.month}`).catch(() => null);
    if (!s || s.job.running) return;
    clearInterval(NB.poll);
    toast(s.job.error && !s.job.changed ? "AI sorting had a problem: " + s.job.error : `Sorted ${s.job.total} payee${s.job.total === 1 ? "" : "s"}, ${s.job.changed} transaction${s.job.changed === 1 ? "" : "s"} changed`);
    if (route().parts[0] === "nebula") render();
  }, 2500);
}
function nbCharts(s, month) {
  chartDefaults();
  const fmt = v => "₹" + Number(v).toLocaleString("en-IN");
  liveChart($("#nb-trend"), {
    type: "bar",
    data: { labels: s.trend.map(t => monthName(t.month).split(" ")[0].slice(0, 3)),
      datasets: [{ label: "Money in", data: s.trend.map(t => t.income / 100), backgroundColor: cssVar("--mint"), borderColor: cssVar("--line"), borderWidth: 2, borderRadius: 6, maxBarThickness: 22 },
                 { label: "Your spend", data: s.trend.map(t => t.spend / 100), backgroundColor: cssVar("--pink"), borderColor: cssVar("--line"), borderWidth: 2, borderRadius: 6, maxBarThickness: 22 }] },
    options: { maintainAspectRatio: false, plugins: { legend: { position: "bottom", labels: { boxWidth: 10, usePointStyle: true } },
      tooltip: { callbacks: { label: c => ` ${c.dataset.label}: ${fmt(c.raw)}` } } },
      scales: { x: { grid: { display: false } }, y: { ticks: { callback: fmt, maxTicksLimit: 5 } } } },
  });
  if (month === "all" || !$("#nb-days")) return;
  const [y, m] = month.split("-").map(Number);
  const days = new Date(y, m, 0).getDate();
  const byDay = Object.fromEntries(s.by_day.map(d => [+d.day.slice(8), d.amount / 100]));
  liveChart($("#nb-days"), {
    type: "bar",
    data: { labels: Array.from({ length: days }, (_, i) => i + 1),
      datasets: [{ data: Array.from({ length: days }, (_, i) => byDay[i + 1] || 0), backgroundColor: cssVar("--purple"), borderRadius: 6, maxBarThickness: 14 }] },
    options: { maintainAspectRatio: false, plugins: { legend: { display: false }, tooltip: { callbacks: { title: c => `${c[0].label} ${monthName(month)}`, label: c => fmt(c.raw) } } },
      scales: { x: { grid: { display: false }, ticks: { maxTicksLimit: 10 } }, y: { ticks: { callback: fmt, maxTicksLimit: 5 } } } },
  });
}
const nbMateOpts = sel => `<option value="">Pick a flatmate…</option>` + S.people.filter(p => p.id !== S.boot.owner_id)
  .map(p => `<option value="${p.id}" ${p.id === sel ? "selected" : ""}>${esc(p.name)}</option>`).join("");
function nbWhoPaid(id) {
  sheet(`<h3>Who paid you?</h3>
    <div class="stack">
      <div class="small muted">This money came from a flatmate. Say which one, so it can go against their balance.</div>
      <div class="field"><label>Which flatmate</label><select class="input" id="nb-wp">${nbMateOpts()}</select></div>
      <div class="small" id="nb-wp-err" style="color:var(--bad,#c0392b);display:none"></div>
      <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="nb-wp-ok">Save</button></div>
    </div>`, el => {
    const err = m => { const e = $("#nb-wp-err", el); e.textContent = m || ""; e.style.display = m ? "" : "none"; };
    $("#nb-wp-ok", el).onclick = () => busy($("#nb-wp-ok", el), async () => {
      const pid = +$("#nb-wp", el).value;
      if (!pid) return err("Say which flatmate paid you.");
      try { await api(`/api/money/txns/${id}`, { method: "PATCH", body: { person_id: pid } }); }
      catch (e) { return err(e.message); }
      toast(`Saved: ${person(pid).name} paid you`); closeSheet(); render();
    });
  });
}
async function nbTxnSheet(id) {
  const t = await api(`/api/money/txns/${id}`);
  const cats = NB.cats[t.direction === "in" ? "in" : "out"];
  const cover = t.covered_by;
  const settled = !!t.payment_id;
  sheet(`<h3>${esc(t.merchant)}</h3>
    <div class="stack">
      <div class="row"><div class="num" style="font-size:28px;font-weight:750;${t.direction === "in" ? "color:var(--good)" : ""}">${t.direction === "in" ? "+" : "−"}${money(t.amount)}</div>
        <div class="right small muted" style="text-align:right">${fmtDate(t.occurred_at, true)}<br>${esc([t.method, t.instrument].filter(Boolean).join(" · "))}</div></div>
      ${t.summary ? `<div class="small">${esc(t.summary)}</div>` : ""}
      ${t.email ? `<div class="small muted">From the email “${esc(t.email.subject)}”</div>` : t.source === "manual" ? `<div class="small muted">Added by hand</div>` : ""}
      ${t.flat ? `<div class="settle"><div><b>Flat order.</b> Your share is ${money(t.cost)} of ${money(t.amount)}${t.cash !== t.amount ? `, and you paid ${money(t.cash)}` : ""}.
          Only your share counts as your spend.</div><div style="margin-top:8px"><button class="btn sm" id="nb-flat">See the split</button></div></div>`
        : t.expense_id ? `<div><button class="btn sm ghost" id="nb-flat">Open in the flat ledger</button></div>` : ""}
      ${t.status === "duplicate" ? `<div class="alert small">Same money as another email, so it's counted once.</div>` : ""}
      <div class="field"><label>Category</label><select class="input" id="nb-cat">${cats.map(c =>
        `<option value="${esc(c.name)}" ${c.name === t.category ? "selected" : ""}>${c.emoji} ${esc(c.name)}${c.counted ? "" : " (not counted)"}</option>`).join("")}</select></div>
      <div class="field" id="nb-person-f" style="${t.category === "From Flatmates" ? "" : "display:none"}"><label>Which flatmate</label>
        <select class="input" id="nb-person" required>${nbMateOpts(t.person_id)}</select></div>
      <div class="small" id="nb-err" style="color:var(--bad,#c0392b);display:none"></div>
      <label class="row small" style="gap:8px;cursor:pointer"><input type="checkbox" id="nb-all" checked>
        Remember for ${esc(t.merchant)}${t.merchant_count > 1 ? ` (all ${t.merchant_count})` : ""}</label>
      <div class="field"><label>Note</label><input class="input" id="nb-note" value="${esc(t.note || "")}" placeholder="What was it for?"></div>
      ${t.direction === "in" ? `<div id="nb-settle-box" style="${t.category === "From Flatmates" ? "" : "display:none"}">${settled
        ? `<span class="pill good">Recorded as a payment in the flat ledger ✓</span>`
        : cover ? `<div class="small">Already covered by payment #${cover.id} (${money(cover.amount)} on ${fmtDate(cover.paid_on)}) that you recorded in People.</div>
            <div class="row wrap" style="margin-top:6px"><button class="btn lime" id="nb-link">Link it to that payment</button>
            <button class="btn ghost sm" id="nb-settle" data-force="1">Record a new payment anyway</button></div>`
        : `<button class="btn lime" id="nb-settle">Record as this flatmate's payment</button><div class="small muted" style="margin-top:4px">Adds it to People, so their balance goes down.</div>`}</div>` : ""}
      <div class="row wrap">
        <button class="btn ghost" id="nb-count">${t.status === "ok" ? "Don't count this" : "Count it"}</button>
        ${t.source === "manual" && !t.expense_id ? `<button class="btn ghost" id="nb-del">Delete</button>` : ""}
        <button class="btn primary right" id="nb-save">Save</button></div>
    </div>`, el => {
    const flatMode = () => {
      const fm = $("#nb-cat", el).value === "From Flatmates";
      $("#nb-person-f", el).style.display = fm ? "" : "none";
      if ($("#nb-settle-box", el)) $("#nb-settle-box", el).style.display = fm ? "" : "none";
    };
    $("#nb-cat", el).onchange = flatMode;
    const after = () => { closeSheet(); render(); };
    if ($("#nb-flat", el)) $("#nb-flat", el).onclick = () => openExpense(t.flat_expense_id || t.expense_id);
    $("#nb-save", el).onclick = () => busy($("#nb-save", el), async () => {
      const body = { note: $("#nb-note", el).value, scope: $("#nb-all", el).checked ? "merchant" : "one" };
      const nbErr = m => { const e = $("#nb-err", el); e.textContent = m || ""; e.style.display = m ? "" : "none"; };
      nbErr("");
      if ($("#nb-cat", el).value === "From Flatmates" && t.direction === "in" && !+$("#nb-person", el).value) return nbErr("Say which flatmate paid you.");
      if ($("#nb-cat", el).value !== t.category || ($("#nb-cat", el).value === "From Flatmates" && +$("#nb-person", el).value !== t.person_id)) {
        body.category = $("#nb-cat", el).value;
        if (body.category === "From Flatmates") body.person_id = +$("#nb-person", el).value;
      }
      let res; try { res = await api(`/api/money/txns/${id}`, { method: "PATCH", body }); } catch (e) { return nbErr(e.message); }
      toast(res.also_changed ? `Saved, and ${res.also_changed} more from ${t.merchant}` : "Saved");
      after();
    });
    $("#nb-count", el).onclick = async () => {
      await act(() => api(`/api/money/txns/${id}`, { method: "PATCH", body: { status: t.status === "ok" ? "excluded" : "ok" } }),
        t.status === "ok" ? "Left out of your totals" : "Counted again");
      after();
    };
    if ($("#nb-del", el)) $("#nb-del", el).onclick = async () => {
      if (!confirm("Delete this entry?")) return;
      await act(() => api(`/api/money/txns/${id}`, { method: "DELETE" }), "Deleted"); after();
    };
    if ($("#nb-settle", el)) $("#nb-settle", el).onclick = () => busy($("#nb-settle", el), async () => {
      const pid = +$("#nb-person", el).value;
      if (!pid) return toast("Pick the flatmate first", true);
      const force = !!$("#nb-settle", el).dataset.force;
      if (force && !confirm("A payment you recorded already covers this. Record it again as a new payment?")) return;
      await act(() => api(`/api/money/txns/${id}/settle`, { method: "POST", body: { person_id: pid, force } }),
        `Recorded ${money(t.amount)} from ${person(pid).name}`);
      after();
    });
    if ($("#nb-link", el)) $("#nb-link", el).onclick = () => busy($("#nb-link", el), async () => {
      await act(() => api(`/api/money/txns/${id}/settle`, { method: "POST", body: { person_id: t.person_id, link_payment_id: cover.id } }),
        `Linked to payment #${cover.id}`);
      after();
    });
  });
}
function nbAddCash() {
  let dir = "out";
  const opts = () => NB.cats[dir].map(c => `<option value="${esc(c.name)}">${c.emoji} ${esc(c.name)}</option>`).join("");
  sheet(`<h3>Add a cash entry</h3>
    <div class="stack">
      <div class="small muted">For money that never shows up in email: cash spends, cash you were given.</div>
      <div class="seg" id="nb-dir"><button data-d="out" class="on">Spent</button><button data-d="in">Received</button></div>
      <div class="field"><label id="nb-who-l">Paid to</label><input class="input" id="nb-who" placeholder="e.g. Vegetable vendor"></div>
      <div class="field"><label>Amount (₹)</label><input class="input num" id="nb-amt" inputmode="decimal"></div>
      <div class="field"><label>When</label><input class="input" type="datetime-local" id="nb-at" value="${nowLocal()}"></div>
      <div class="field"><label>Category</label><select class="input" id="nb-c">${opts()}</select></div>
      <div class="field" id="nb-p-f" style="display:none"><label>Which flatmate paid you</label><select class="input" id="nb-p" required>${nbMateOpts()}</select></div>
      <div class="field"><label>Note</label><input class="input" id="nb-n"></div>
      <div class="small" id="nb-add-err" style="color:var(--bad,#c0392b);display:none"></div>
      <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="nb-ok">Add</button></div>
    </div>`, el => {
    $$("[data-d]", el).forEach(b => b.onclick = () => {
      dir = b.dataset.d;
      $$("[data-d]", el).forEach(x => x.classList.toggle("on", x === b));
      $("#nb-c", el).innerHTML = opts();
      $("#nb-who-l", el).textContent = dir === "out" ? "Paid to" : "Received from";
      pickMode();
    });
    const pickMode = () => { $("#nb-p-f", el).style.display = dir === "in" && $("#nb-c", el).value === "From Flatmates" ? "" : "none"; };
    $("#nb-c", el).onchange = pickMode;
    $("#nb-ok", el).onclick = () => busy($("#nb-ok", el), async () => {
      const amount = parseFloat($("#nb-amt", el).value);
      if (!(amount > 0) || !$("#nb-who", el).value.trim()) return toast("Fill in who and how much", true);
      const e = $("#nb-add-err", el), fm = dir === "in" && $("#nb-c", el).value === "From Flatmates";
      const fail = m => { e.textContent = m; e.style.display = ""; };
      e.style.display = "none";
      if (fm && !+$("#nb-p", el).value) return fail("Say which flatmate paid you.");
      const body = { direction: dir, merchant: $("#nb-who", el).value.trim(), amount,
        occurred_at: $("#nb-at", el).value, category: $("#nb-c", el).value, note: $("#nb-n", el).value };
      if (fm) body.person_id = +$("#nb-p", el).value;
      try { await api("/api/money/txns", { method: "POST", body }); } catch (x) { return fail(x.message); }
      toast("Added"); closeSheet(); render();
    });
  });
}
function nbNames(current) {
  sheet(`<h3>Your names</h3>
    <div class="stack">
      <div class="small muted">How your bank prints your name on transfers (for example <b>Asha Rao</b>). Money moved between your own
        accounts is then shown as a self-transfer instead of spending or income. Separate several with commas.</div>
      <input class="input" id="nb-nm" value="${esc(current || "")}" placeholder="Your full name">
      <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="nb-nm-ok">Save</button></div>
    </div>`, el => {
    $("#nb-nm-ok", el).onclick = async () => {
      const r = await act(() => api("/api/money/settings", { method: "POST", body: { self_names: $("#nb-nm", el).value } }));
      toast(r.updated ? `Saved. ${r.updated} transaction${r.updated === 1 ? "" : "s"} marked as self-transfer` : "Saved");
      closeSheet(); render();
    };
  });
}

/* ---------- setup ---------- */
/* Setup → "Share with your flatmates": the LAN link, refreshed every 30 s so a new Wi-Fi address shows up by itself. */
async function shareCard() {
  const box = $("#share-card"); if (!box) return;
  let last = "";
  const draw = async () => {
    if (!document.body.contains(box)) return clearInterval(t);
    let d; try { d = await api("/api/share"); } catch { return; }
    const url = d.url || d.url_name || location.origin;
    $("#share-url", box).textContent = d.url || "No Wi-Fi address found — is the host computer on Wi-Fi?";
    $("#share-name", box).textContent = d.url_name || "—";
    if (url !== last && window.qrcode) {
      last = url; const q = qrcode(0, "M"); q.addData(url); q.make();
      $("#share-qr", box).innerHTML = q.createSvgTag({ cellSize: 5, margin: 2, scalable: true });
    }
  };
  $$("[data-copy]", box).forEach(b => b.onclick = async () => {
    const txt = $("#" + b.dataset.copy, box).textContent;
    try { await navigator.clipboard.writeText(txt); toast("Link copied"); }
    catch { const r = document.createRange(); r.selectNodeContents($("#" + b.dataset.copy, box)); getSelection().removeAllRanges(); getSelection().addRange(r); toast("Selected: press ⌘C"); }
  });
  const t = setInterval(draw, 30000); draw();
}
async function viewSetup(r) {
  if (S.boot?.saas && !S.boot.gmail) return viewSaasSetup(r);  // static/saas.js: household, forwarding, devices
  if (r.q.get("connected")) { toast(`Connected ${r.q.get("connected")}`); history.replaceState(null, "", "#/setup"); }
  if (r.q.get("error")) { toast("Google sign-in failed: " + r.q.get("error"), true); history.replaceState(null, "", "#/setup"); }
  shell("setup", "Setup", "", `<div class="empty">Loading…</div>`);
  const s = await api("/api/setup/status");
  const log = await api("/api/emails");
  const aiS = await api("/api/setup/ai");
  const syncS = await api("/api/sync");
  const importDone = s.imported;
  const aiDone = aiS.provider === "off" || (aiS.provider === "ollama" ? aiS.model_ready : aiS.anthropic_key);
  const counts = log.reduce((a, m) => (a[m.status] = (a[m.status] || 0) + 1, a), {});
  const pinsDone = s.people.every(p => p.has_pin);
  const acctsOk = s.accounts.length > 0 && s.accounts.every(a => (a.status || "ok") === "ok");
  const firstOpen = [pinsDone, s.google_client, acctsOk, aiDone].indexOf(false) + 1;
  const step = (n, done, title, body) => `<details ${n === firstOpen ? "open" : ""}><summary><span class="n">0${n}</span><span class="q">${title}</span>
    <span class="plus ${done ? "done" : "open-sign"}">${done ? "✓" : "+"}</span></summary><div class="body">${body}</div></details>`;
  shell("setup", `Set it up <span class="c-purple">once</span>`, syncButton({}), `<div class="stack">
    <div class="card share-card" id="share-card"><h2>Share with your flatmates</h2>
      <p class="muted small">They open this link on their phone or laptop while on the same Wi-Fi, then log in with their own PIN.</p>
      <div class="share-body"><div class="share-qr" id="share-qr" aria-label="QR code of the link"></div>
        <div class="stack" style="gap:10px;flex:1;min-width:0">
          <div><div class="faint small">Link (updates itself if the Wi-Fi gives this Mac a new address)</div>
            <div class="row wrap"><code class="share-url" id="share-url">…</code><button class="btn sm" data-copy="share-url">Copy</button></div></div>
          <div><div class="faint small">Same link by name (works on iPhones and Macs even after the address changes)</div>
            <div class="row wrap"><code class="share-url" id="share-name">…</code><button class="btn sm" data-copy="share-name">Copy</button></div></div>
          ${s.people.filter(p => !p.is_owner && !p.guest && !p.has_pin).length ? `<div class="alert" style="margin:0">Set a PIN for ${s.people.filter(p => !p.is_owner && !p.guest && !p.has_pin).map(p => esc(p.name)).join(" and ")} below so they can log in.</div>` : ""}
        </div></div></div>
    <div class="card faq">
    ${step(1, pinsDone, "PINs for everyone", `<p class="muted small">Each flatmate logs in with their own PIN and sees only their own balance. You see everything.</p>
      <div class="list">${s.people.map(p => `<div class="li" style="cursor:default">${avatar(person(p.id))}<div class="t" style="flex:1">${esc(p.name)}${p.is_owner ? ' <span class="faint small">(you)</span>' : ""}</div>
        ${p.has_pin ? '<span class="pill good">PIN set</span>' : '<span class="pill warn">No PIN</span>'}<button class="btn sm" data-pin="${p.id}">${p.has_pin ? "Change" : "Set PIN"}</button></div>`).join("")}</div>`)}

    ${step(2, s.google_client, "Create your Google key (one time, ~5 minutes)", `
      <p class="muted small">This lets FlatSplit read (never send or delete) your invoice emails. Do this on the laptop.</p>
      <ol class="how">
        <li>Open <a href="https://console.cloud.google.com/projectcreate" target="_blank" rel="noopener">Google Cloud → New project</a>, name it <code>FlatSplit</code>, click <b>Create</b>.</li>
        <li>Open <a href="https://console.cloud.google.com/apis/library/gmail.googleapis.com" target="_blank" rel="noopener">Gmail API</a> (check the FlatSplit project is selected at the top) and click <b>Enable</b>.</li>
        <li>Open <a href="https://console.cloud.google.com/auth/branding" target="_blank" rel="noopener">Google Auth Platform</a> → <b>Get started</b>. App name <code>FlatSplit</code>, your email as support and contact email, audience <b>External</b>. Finish.</li>
        <li><b>Make a privacy page</b> (Google needs a public link before it lets you publish): open <a href="https://gist.github.com/" target="_blank" rel="noopener">gist.github.com</a>, name the file <code>flatsplit-privacy.md</code>, paste the text from <a href="#" id="copyprivacy">this privacy policy (click to copy)</a>, then <b>Create public gist</b> and copy the page's URL.</li>
        <li>Back on <a href="https://console.cloud.google.com/auth/branding" target="_blank" rel="noopener">Branding</a>: paste that gist URL into both <b>Application home page</b> and <b>Application privacy policy link</b>. Under <b>Authorised domains</b>, add <code>github.com</code>. <b>Save</b>.</li>
        <li>Go to <a href="https://console.cloud.google.com/auth/clients" target="_blank" rel="noopener">Clients</a> → <b>Create client</b> → type <b>Desktop app</b> → name <code>FlatSplit Mac</code> → <b>Create</b> → <b>Download JSON</b>.</li>
        <li>Go to <a href="https://console.cloud.google.com/auth/audience" target="_blank" rel="noopener">Audience</a> and click <b>Publish app</b> → Confirm. Ignore any prompt to submit for verification: that's only for apps used by the public. <b>Why publish:</b> while the app is in "Testing", Google expires your sign-in every 7 days. Published, it keeps working.</li>
        <li>Upload the downloaded JSON here:</li>
      </ol>
      <div class="row wrap"><input type="file" id="gfile" accept=".json,application/json" class="input" style="max-width:340px">
        ${s.google_client ? '<span class="pill good">Key uploaded</span>' : ""}</div>`)}

    ${step(3, acctsOk, "Connect your Gmail accounts", `
      <p class="muted small">Connect both inboxes. Google will say <i>"Google hasn't verified this app"</i>: that's your own app, click <b>Advanced → Go to FlatSplit</b>, then allow read access. You sign in once; FlatSplit refreshes access by itself after that.</p>
      ${s.accounts.length ? `<div class="list">${s.accounts.map(a => `<div class="li" style="cursor:default">
        <div style="flex:1;min-width:0"><div class="t">${esc(a.email)}</div><div class="s">Last sync ${ago(a.last_sync)}${a.status_detail ? " · " + esc(a.status_detail) : ""}</div></div>
        ${(a.status || "ok") === "ok" ? '<span class="pill good">Connected</span>' : `<span class="pill bad">${esc(a.status)}</span>`}
        <button class="btn sm" data-connect>Reconnect</button><button class="btn sm ghost danger" data-rmacct="${esc(a.email)}">Remove</button></div>`).join("")}</div>` : ""}
      <div class="row wrap" style="margin-top:10px"><button class="btn primary" data-connect ${s.google_client && s.is_local ? "" : "disabled"}>Connect a Gmail account</button>
        ${!s.is_local ? '<span class="small muted">Open <b>http://localhost:8787</b> on the host computer to connect (Google only returns to this computer).</span>' : !s.google_client ? '<span class="small muted">Upload the Google key first.</span>' : ""}</div>`)}

    ${step(4, aiDone, "AI that reads your invoices", `<div id="aibox"></div>`)}

    ${step(5, !!importDone, "Import past emails", `<div id="importbox"></div>`)}

    ${step(6, true, "Open it on your phone", `<p class="muted small">On the home WiFi, open <b><a href="${s.lan_url}">${esc(s.lan_url)}</a></b> on any phone, then use <b>Share → Add to Home Screen</b> (iPhone) or <b>⋮ → Add to Home screen</b> (Android) to get an app icon. The Mac has to be awake and on the same WiFi.</p>
      <p class="muted small">Syncing runs on its own whenever the host computer joins a network, and every 30 minutes while it's online.</p>`)}

    </div>
    <div class="card"><h2>Mail log</h2><div class="row wrap">${Object.entries(counts).map(([k, v]) => `<button class="pill ${k === "error" ? "bad" : k === "parsed" ? "good" : ""}" data-log="${k}" style="border:0;cursor:pointer">${k} · ${v}</button>`).join("") || '<span class="muted small">No mail processed yet.</span>'}</div>
      <div id="logbox"></div></div>
    <button class="btn ghost" id="logout2" style="align-self:flex-start">Log out</button>
  </div>`);
  $("#logout2").onclick = logout;
  $("#copyprivacy").onclick = async ev => {
    ev.preventDefault();
    const txt = await (await fetch("/privacy.md")).text();
    try { await navigator.clipboard.writeText(txt); toast("Privacy policy copied. Paste it into the gist"); }
    catch { sheet(`<h3>Privacy policy</h3><textarea class="input" style="height:320px" readonly>${esc(txt)}</textarea><div class="row" style="margin-top:12px"><button class="btn right" data-close>Done</button></div>`); }
  };
  shareCard();
  $$("[data-pin]").forEach(b => b.onclick = () => setPin(+b.dataset.pin));
  $("#gfile").onchange = async e => {
    const fd = new FormData(); fd.append("file", e.target.files[0]);
    await act(() => api("/api/setup/google-client", { method: "POST", body: fd }), "Google key saved"); render();
  };
  $$("[data-connect]").forEach(b => b.onclick = async () => { const { url } = await act(() => api("/api/setup/google/start")); location.href = url; });
  $$("[data-rmacct]").forEach(b => b.onclick = async () => {
    if (!confirm(`Disconnect ${b.dataset.rmacct}? Already-imported expenses stay.`)) return;
    await act(() => api(`/api/setup/accounts/${encodeURIComponent(b.dataset.rmacct)}`, { method: "DELETE" }), "Disconnected"); render();
  });
  renderAi(aiS);
  renderImport(syncS, s);
  $$("[data-log]").forEach(b => b.onclick = () => {
    const rows = log.filter(m => m.status === b.dataset.log);
    $("#logbox").innerHTML = `<div class="list" style="margin-top:10px">${rows.map(m => `<div class="li" style="cursor:default"><div style="flex:1;min-width:0">
      <div class="t" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(m.subject || m.msg_id)}</div>
      <div class="s">${esc((m.sender || "").replace(/<.*>/, ""))} · ${fmtDate(m.received_at, true)}${m.detail ? " · " + esc(m.detail) : ""}</div></div></div>`).join("")}</div>`;
  });
}
function addDays(iso, n) { const d = new Date(iso + "T00:00"); d.setDate(d.getDate() + n); return new Date(d - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 10); }
function renderImport(st, setup) {
  const box = $("#importbox"); if (!box) return;
  const last = st.last || {};
  const isImport = last.trigger === "import";
  const running = st.running && isImport;
  const t = today();
  const presets = [["This month", t.slice(0, 8) + "01"], ["Last 30 days", addDays(t, -30)], ["Last 90 days", addDays(t, -90)], ["Since Jan 1", t.slice(0, 4) + "-01-01"]];
  let progress = "";
  if (running) {
    const pct = last.total ? Math.round((last.fetched || 0) / last.total * 100) : 0;
    progress = `<div class="card" style="background:var(--surface-2);margin-top:14px;padding:16px">
      <div class="row"><b class="head">${last.phase === "listing" ? "Counting emails in Gmail…" : `Reading ${last.fetched || 0} of ${last.total} emails`}</b>
        <span class="pill lime right">${fmtDate(last.range_from)} → ${fmtDate(last.range_to)}</span></div>
      <div class="split-bar" style="height:8px;margin:12px 0 8px"><span style="width:${pct}%;background:var(--lime)"></span></div>
      <div class="small muted">${last.created || 0} spends found (${money(last.amount || 0)}) · ${last.ignored || 0} not spends${last.already ? ` · ${last.already} already imported` : ""}${last.failed ? ` · ${last.failed} errors` : ""}</div>
      <div class="small faint" style="margin-top:6px">Invoices take ~15 s each on the local AI, bank alerts are instant. You can leave this page; it keeps going.</div></div>`;
  } else if (isImport && last.finished) {
    progress = `<div class="card" style="background:var(--surface-2);margin-top:14px;padding:16px">
      <div class="row wrap"><b class="head">Import finished: ${fmtDate(last.range_from)} → ${fmtDate(last.range_to)}</b><span class="small muted right">${ago(last.finished)}</span></div>
      <div class="grid g4" style="gap:10px;margin:12px 0">
        <div><div class="small muted">Emails checked</div><b class="money" style="font-size:22px">${last.total ?? 0}</b></div>
        <div><div class="small muted">Spends found</div><b class="money" style="font-size:22px">${last.created ?? 0}</b></div>
        <div><div class="small muted">Worth</div><b class="money" style="font-size:22px">${money(last.amount || 0)}</b></div>
        <div><div class="small muted">Skipped</div><b class="money" style="font-size:22px">${(last.ignored || 0) + (last.already || 0)}</b></div>
      </div>
      <div class="small muted">${last.ignored || 0} ${(last.ignored || 0) === 1 ? "wasn't a spend" : "weren't spends"} (promos, OTPs, cancellations)${last.already ? `, ${last.already} were already imported` : ""}${last.failed ? `, <span style="color:var(--bad)">${last.failed} failed and will be retried on the next sync</span>` : ""}.${last.error ? ` <span style="color:var(--bad)">${esc(last.error)}</span>` : ""}</div>
      <div class="row wrap" style="margin-top:12px">${last.created ? `<a class="btn lime arrow" href="#/inbox">Assign them </a>` : ""}
        ${last.range_from ? `<a class="btn arrow" href="#/audit?from=${last.range_from}&to=${last.range_to}">Audit this import </a>` : ""}</div></div>`;
  }
  box.innerHTML = `<p class="muted small">Pull in invoices from before today. Pick a range and FlatSplit counts the matching emails in both inboxes, reads each one, then reports what it found. Emails it already read are skipped, so you can run a range again safely.</p>
    <div class="chips" style="margin:10px 0;flex-wrap:wrap">${presets.map(([l, d]) => `<button class="chip" style="padding:5px 12px" data-from="${d}">${l}</button>`).join("")}</div>
    <div class="row wrap">
      <div class="field"><label>From</label><input class="input" type="date" id="imfrom" value="${setup.start_date}" max="${t}"></div>
      <div class="field"><label>To</label><input class="input" type="date" id="imto" value="${t}" max="${t}"></div>
      <button class="btn primary" id="imgo" style="align-self:flex-end" ${running || !setup.accounts.length ? "disabled" : ""}>${running ? "Importing…" : "Scan Gmail"}</button>
      <a class="btn lime arrow" id="imaudit" style="align-self:flex-end">Audit this range </a>
    </div>
    <label class="row small muted" style="margin-top:10px;gap:8px;cursor:pointer"><input type="checkbox" id="imre">
      Re-read emails already imported in this range with the latest rules (orders you've already split are kept)</label>
    ${setup.accounts.length ? "" : '<div class="small muted" style="margin-top:8px">Connect a Gmail account first (step 3).</div>'}
    ${progress}
    <div style="margin-top:16px"><b class="head">Fill a gap from a bank statement</b>
    <p class="muted small">No SBI alerts lately? In net banking or YONO choose Account Statement and download it, then open it in Excel or Google Sheets and save it as CSV (with the Balance column). Only CSV files are read, not PDF, XLS or XLSX. Upload the CSV here. Payments already recorded are skipped, so nothing is counted twice.</p>
    <div class="row wrap"><input class="input" type="file" id="stfile" accept=".csv" style="width:auto">
      <button class="btn primary" id="stgo">Import statement</button></div><div class="small muted" id="stout" style="margin-top:8px"></div></div>`;
  $("#stgo", box).onclick = async () => {
    const f = $("#stfile", box).files[0]; if (!f) return toast("Choose a statement file first", true);
    const fd = new FormData(); fd.append("file", f);
    const r = await act(() => api("/api/statement/import", { method: "POST", body: fd }));
    if (r) $("#stout", box).textContent = `${r.rows} rows read: ${r.added} added, ${r.duplicates} already recorded (${r.first} to ${r.last}).`;
  };
  $$("[data-from]", box).forEach(b => b.onclick = () => { $("#imfrom", box).value = b.dataset.from; $("#imto", box).value = t; });
  $("#imgo", box).onclick = async () => {
    const body = { range_from: $("#imfrom", box).value, range_to: $("#imto", box).value, reprocess: $("#imre", box).checked };
    await act(() => api("/api/import", { method: "POST", body }), "Import started");
    pollImport(setup);
  };
  $("#imaudit", box).onclick = () => { location.hash = `#/audit?from=${$("#imfrom", box).value}&to=${$("#imto", box).value}`; };
  if (running) pollImport(setup);
}
function pollImport(setup) {
  clearInterval(S.imPoll);
  S.imPoll = setInterval(async () => {
    if (!$("#importbox")) return clearInterval(S.imPoll);
    const st = await api("/api/sync").catch(() => null);
    if (!st) return;
    renderImport(st, setup);
    if (!st.running) {
      clearInterval(S.imPoll);
      const l = st.last || {};
      toast(l.error ? "Import finished with problems" : `Import done: ${l.created || 0} spends found`, !!l.error);
      S.todo += l.created || 0; updateBadge();
    }
  }, 2000);
}
async function viewAudit(r) {
  const st = await api("/api/setup/status");
  const from = r.q.get("from") || st.start_date, to = r.q.get("to") || today();
  const head = `<div class="row wrap" style="margin-bottom:14px">
      <div class="field"><label>From</label><input class="input" type="date" id="afrom" value="${from}"></div>
      <div class="field"><label>To</label><input class="input" type="date" id="ato" value="${to}"></div>
      <button class="btn primary" id="arun" style="align-self:flex-end">Run audit</button></div>`;
  shell("audit", `Is everything <span class="c-pink">accounted</span> for?`, "", head + `<div class="card empty">Checking every email in Gmail for ${fmtDate(from)} → ${fmtDate(to)}…</div>`);
  const bind = () => { $("#arun").onclick = () => { location.hash = `#/audit?from=${$("#afrom").value}&to=${$("#ato").value}`; }; };
  bind();
  let a;
  try { a = await api(`/api/audit?range_from=${from}&range_to=${to}`); }
  catch (e) { shell("audit", `Is everything <span class="c-pink">accounted</span> for?`, "", head + `<div class="alert bad">${esc(e.message)}</div>`); bind(); return; }
  const cov = a.coverage.reduce((x, c) => ({ all: x.all + c.all, matched: x.matched + c.matched, read: x.read + c.read, unread: x.unread + c.unread }), { all: 0, matched: 0, read: 0, unread: 0 });
  const decision = e => ({ parsed: '<span class="pill good">spend</span>', review: '<span class="pill warn">check</span>', ignored: '<span class="pill">skipped</span>', error: '<span class="pill bad">error</span>' }[e.status] || esc(e.status));
  const reader = p => !p ? "" : p.startsWith("rule") ? "rules" : p.startsWith("ollama") ? "local AI" : p.startsWith("llm") ? "Claude" : esc(p);
  shell("audit", `Is everything <span class="c-pink">accounted</span> for?`, "", head + `
    <div class="grid g4" style="margin-bottom:14px">
      <div class="card"><h2>Emails in range</h2><div class="money" style="font-size:30px">${cov.all}</div><div class="small muted">everything in ${a.coverage.length} inbox${a.coverage.length > 1 ? "es" : ""}</div></div>
      <div class="card"><h2>Look like spends</h2><div class="money" style="font-size:30px">${cov.matched}</div><div class="small muted">matched the invoice search</div></div>
      <div class="card ${cov.unread ? "" : "person hl"}" style="min-height:0"><h2>Read by FlatSplit</h2><div class="money" style="font-size:30px">${cov.read} / ${cov.matched}</div>
        <div class="small ${cov.unread ? "muted" : ""}">${cov.unread ? `${cov.unread} still to read` : "all of them ✓"}</div></div>
      <div class="card"><h2>Spends found</h2><div class="money" style="font-size:30px">${money(a.spends.amount)}</div><div class="small muted">${a.spends.count} orders and payments, duplicates removed</div></div>
    </div>
    ${cov.unread ? `<div class="alert" style="margin-bottom:14px">${cov.unread} matching emails haven't been read yet. <a href="#/setup" class="arrow">Import this range </a></div>` : ""}

    <div class="card" style="margin-bottom:14px"><h2 class="head">Possibly missed</h2>
      <p class="small muted">Emails that didn't match the invoice search but mention money or come from a bank or shop. Promotions are left out.</p>
      ${a.possibly_missed.length ? `<div class="list">${a.possibly_missed.map((m, i) => `<label class="li" style="cursor:pointer">
        <input type="checkbox" data-miss="${i}"><div style="flex:1;min-width:0"><div class="t">${esc(m.subject)}</div>
        <div class="s">${esc(m.sender.replace(/<.*>/, ""))} · ${fmtDate(m.received_at, true)} · ${m.why.map(esc).join(", ")}</div>
        <div class="s faint">${esc(m.snippet)}</div></div></label>`).join("")}</div>
        <button class="btn primary" id="readmissed" style="margin-top:12px">Read the selected emails</button>`
        : `<div class="alert good">Nothing missed. Every email that looks like a spend was picked up.</div>`}
    </div>

    <div class="grid g2" style="margin-bottom:14px">
      <div class="card"><h2 class="head">Needs a look (${a.flags.length})</h2>
        ${a.flags.length ? `<div class="list">${a.flags.map(f => `<div class="li" data-open="${f.id}"><div style="flex:1;min-width:0"><div class="t">${esc(f.merchant)}</div>
          <div class="s">${fmtDate(f.occurred_at, true)} · ${f.why.map(esc).join(" · ")}</div></div><div class="num t">${money(f.total)}</div></div>`).join("")}</div>`
          : `<div class="muted small">Nothing unusual.</div>`}</div>
      <div class="card"><h2 class="head">Duplicates merged (${a.duplicates.length})</h2>
        <p class="small muted">A bank or UPI alert and the shop's invoice for the same payment, counted once.</p>
        ${a.duplicates.length ? `<div class="list">${a.duplicates.map(d => `<div class="li" style="cursor:default"><div style="flex:1;min-width:0">
          <div class="t">${esc(d.invoice.merchant || "?")} <span class="faint small">← ${esc(d.alert.merchant)} ${esc(d.alert.payment_method || "")} alert</span></div>
          <div class="s">${fmtDate(d.invoice.occurred_at, true)}</div></div><div class="num t">${money(d.invoice.total)}</div></div>`).join("")}</div>`
          : `<div class="muted small">None in this range.</div>`}</div>
    </div>

    <div class="grid g2" style="margin-bottom:14px">
      <div class="card"><h2 class="head">Skipped, and why</h2>
        ${a.skipped.length ? `<div class="list">${a.skipped.map(k => `<div class="li" style="cursor:default"><div style="flex:1;min-width:0"><div class="t">${esc(k.reason)}</div>
          <div class="s">${k.examples.map(esc).join(" · ")}</div></div><span class="pill">${k.count}</span></div>`).join("")}</div>` : `<div class="muted small">Nothing skipped.</div>`}</div>
      <div class="card"><h2 class="head">Errors (${a.errors.length})</h2>
        ${a.errors.length ? `<p class="small muted">Background syncs retry these a few times, waiting longer each time. Retry now to read them again straight away.</p>
          <div class="list">${a.errors.map(e => `<div class="li" style="cursor:default"><div style="flex:1;min-width:0">
            <div class="t" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(e.subject || "(email not fetched yet)")}</div>
            <div class="s">${e.sender ? esc(e.sender.replace(/<.*>/, "")) + " · " : ""}${e.received_at ? fmtDate(e.received_at, true) + " · " : ""}${esc(e.detail)}${e.attempts ? ` · ${e.attempts} tr${e.attempts === 1 ? "y" : "ies"}` : ""}</div></div></div>`).join("")}</div>
          <button class="btn" id="retryerr" style="margin-top:12px">Retry these now</button>`
          : `<div class="alert good">No errors.</div>`}</div>
    </div>

    ${a.ai_doubts?.length ? `<div class="card" style="margin-bottom:14px"><h2 class="head">The AI said these aren't spends (${a.ai_doubts.length})</h2>
      <p class="small muted">They look like receipts or bills. If one is a real spend, add it with + Add.</p>
      <div class="list">${a.ai_doubts.map(e => `<div class="li" style="cursor:default"><div style="flex:1;min-width:0">
        <div class="t" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(e.subject || "")}</div>
        <div class="s">${esc((e.sender || "").replace(/<.*>/, ""))} · ${fmtDate(e.received_at, true)} · ${esc(e.detail || "")}</div></div></div>`).join("")}</div></div>` : ""}
    <div class="card"><h2 class="head">Every email in this range (${a.emails.length})</h2>
      <div class="seg" style="margin:6px 0 10px">${[["all", "All"], ["parsed", "Spends"], ["review", "Check"], ["ignored", "Skipped"], ["error", "Errors"]].map(([k, l]) => `<button data-ef="${k}" class="${k === "all" ? "on" : ""}">${l}</button>`).join("")}</div>
      <div class="list" id="emaillist">${a.emails.map(e => `<div class="li" data-st="${e.status}" ${e.expense_id ? `data-open="${e.expense_id}"` : 'style="cursor:default"'}>
        <div style="flex:1;min-width:0"><div class="t" style="overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(e.subject || "")}</div>
        <div class="s">${esc((e.sender || "").replace(/<.*>/, ""))} · ${fmtDate(e.received_at, true)}${e.parser ? " · read by " + reader(e.parser) : ""}${e.attachments ? " · " + esc(e.attachments) : ""}${e.detail ? " · " + esc(e.detail) : ""}</div></div>
        <div class="right">${decision(e)}${e.amount ? `<div class="num small" style="margin-top:4px">${money(e.amount)} ${esc(e.merchant || "")}</div>` : ""}</div></div>`).join("")}</div>
    </div>`);
  bind();
  $$("[data-ef]").forEach(b => b.onclick = () => { $$("[data-ef]").forEach(x => x.classList.toggle("on", x === b));
    $$("#emaillist .li").forEach(li => li.classList.toggle("hidden", b.dataset.ef !== "all" && li.dataset.st !== b.dataset.ef)); });
  $$("[data-open]").forEach(li => li.onclick = async () => {
    const e = await api(`/api/expenses/${li.dataset.open}`);
    sheet(`<div style="margin:-26px -26px 0">${expenseCard(e)}</div><div class="row" style="margin-top:16px"><button class="btn right" data-close>Done</button></div>`, el => bindExpenseCards(el, null));
  });
  const re = $("#retryerr");
  if (re) re.onclick = () => busy(re, async () => {
    const items = a.errors.map(e => ({ account: e.account, msg_id: e.msg_id }));
    await act(() => api("/api/audit/include", { method: "POST", body: { items } }), `Reading ${items.length} email${items.length > 1 ? "s" : ""} again…`);
    location.hash = "#/setup";
  });
  const rm = $("#readmissed");
  if (rm) rm.onclick = async () => {
    const items = $$("[data-miss]:checked").map(c => a.possibly_missed[+c.dataset.miss]).map(m => ({ account: m.account, msg_id: m.msg_id }));
    if (!items.length) return toast("Tick the emails to read first", true);
    await act(() => api("/api/audit/include", { method: "POST", body: { items } }), `Reading ${items.length} email${items.length > 1 ? "s" : ""}…`);
    location.hash = "#/setup";
  };
}
function renderAi(a) {
  const box = $("#aibox"); if (!box) return;
  const pull = a.pull || {};
  const pct = pull.total ? Math.round(pull.done / pull.total * 100) : 0;
  const choices = [...a.choices];
  a.installed.filter(m => !choices.some(c => c.name === m)).forEach(m => choices.push({ name: m, label: m + " (installed)" }));
  const ollama = `
    <p class="muted small">Bank and UPI alerts are read by built-in rules. Order invoices (Swiggy carts, Blinkit, bills) are read by an open-source
      model running <b>on this Mac</b> through <a href="https://github.com/ollama/ollama" target="_blank" rel="noopener">Ollama</a>. Free, and no email ever leaves your computer.</p>
    <div class="row wrap" style="margin:10px 0">
      ${a.ollama_running ? '<span class="pill good">Ollama running</span>' : '<span class="pill bad">Ollama not running</span>'}
      ${a.model_ready ? `<span class="pill good">${esc(a.model)} ready</span>` : `<span class="pill warn">${esc(a.model)} not downloaded</span>`}
    </div>
    ${a.ollama_running ? "" : `<div class="alert small" style="margin-bottom:10px">Start it once in Terminal: <code>brew services start ollama</code>. It then starts with the host computer.</div>`}
    <div class="row wrap">
      <select class="input" id="aimodel" style="max-width:420px">${choices.map(c => `<option value="${esc(c.name)}" ${c.name === a.model ? "selected" : ""}>${esc(c.label)}</option>`).join("")}</select>
      ${pull.running ? "" : a.model_ready ? `<button class="btn lime arrow" id="aitest">Test it </button>` : `<button class="btn primary" id="aipull" ${a.ollama_running ? "" : "disabled"}>Download model</button>`}
    </div>
    ${pull.running || pull.error ? `<div style="margin-top:12px">
      <div class="small muted">${pull.error ? `<span style="color:var(--bad)">${esc(pull.error)}</span>` : `${esc(pull.model)}: ${esc(pull.status || "")} ${pull.total ? `· ${pct}%` : ""}`}</div>
      ${pull.running ? `<div class="split-bar" style="height:8px;margin-top:6px"><span style="width:${pct}%;background:var(--lime)"></span></div>` : ""}</div>` : ""}
    <div id="airesult"></div>`;
  const claude = `
    <p class="muted small">Optional paid alternative: Claude Haiku reads invoices in the cloud (a few rupees a month).</p>
    <ol class="how"><li>Open <a href="https://console.anthropic.com/settings/keys" target="_blank" rel="noopener">Anthropic Console → API keys</a>, create a key, copy it.</li><li>Paste it below. It's checked, then stored only on this Mac.</li></ol>
    <div class="row wrap"><input class="input" id="akey" type="password" placeholder="${a.anthropic_key ? "Key saved. Paste a new one to replace it" : "sk-ant-…"}" style="max-width:380px" autocomplete="off">
      <button class="btn primary" id="savekey">Save key</button>${a.anthropic_key ? '<span class="pill good">Key saved</span><button class="btn sm ghost danger" id="rmkey">Remove</button><button class="btn lime arrow sm" id="aitest">Test it </button>' : ""}</div>
    <div id="airesult"></div>`;
  const off = `<p class="muted small">Only bank and UPI alerts are read automatically. Other invoices land in "To assign" as <b>Check amount</b>, with a guessed total for you to confirm.</p>`;
  box.innerHTML = `<div class="seg" style="margin-bottom:12px">${[["ollama", "Local AI (free)"], ["anthropic", "Claude API"], ["off", "Off"]].map(([k, l]) =>
    `<button data-prov="${k}" class="${a.provider === k ? "on" : ""}">${l}</button>`).join("")}</div>
    ${a.provider === "ollama" ? ollama : a.provider === "anthropic" ? claude : off}`;
  $$("[data-prov]", box).forEach(b => b.onclick = async () => renderAi(await act(() => api("/api/setup/ai", { method: "POST", body: { provider: b.dataset.prov } }), "Saved")));
  const sel = $("#aimodel", box);
  if (sel) sel.onchange = async () => renderAi(await act(() => api("/api/setup/ai", { method: "POST", body: { provider: "ollama", model: sel.value } }), "Model selected"));
  const pb = $("#aipull", box);
  if (pb) pb.onclick = async () => { await act(() => api("/api/setup/ai/pull", { method: "POST", body: { provider: "ollama", model: a.model } })); pollAi(); };
  if (pull.running) pollAi();
  const tb = $("#aitest", box);
  if (tb) tb.onclick = async () => {
    tb.disabled = true; tb.textContent = "Reading sample order…";
    try {
      const r = await act(() => api("/api/setup/ai/test", { method: "POST" }));
      const x = r.result;
      $("#airesult", box).innerHTML = `<div class="card" style="background:var(--surface-2);margin-top:14px;padding:16px">
        <div class="row"><b class="head">Sample Swiggy order, 3 restaurants</b><span class="pill lime right">${r.seconds}s</span></div>
        ${x.skip ? `<div class="alert bad small" style="margin-top:8px">Model said: ${esc(x.skip)}</div>` : `
        <div class="small muted" style="margin:6px 0 10px">${esc(x.merchant)} · total ${money(x.total)} (expected ₹1,067) · ${esc(x.payment_method || "")}${x.review ? ' · <span style="color:var(--orange)">flagged for review</span>' : ""}</div>
        <div class="list">${(x.parts || []).map(p => `<div class="li" style="cursor:default;padding:8px 4px"><div style="flex:1"><div class="t">${esc(p.label)}</div>
          <div class="s">${(p.items || []).map(i => esc(i.name)).join(", ")}</div></div><div class="num">${money(p.subtotal)}</div></div>`).join("")}</div>`}
      </div>`;
    } finally { tb.disabled = false; tb.textContent = "Test it "; }
  };
  const sk = $("#savekey", box);
  if (sk) sk.onclick = async () => {
    const key = $("#akey", box).value.trim(); if (!key) return toast("Paste the key first", true);
    await act(() => api("/api/setup/anthropic-key", { method: "POST", body: { key } }), "Claude key verified and saved");
    renderAi(await api("/api/setup/ai"));
  };
  const rk = $("#rmkey", box);
  if (rk) rk.onclick = async () => { await act(() => api("/api/setup/anthropic-key", { method: "DELETE" }), "Key removed"); renderAi(await api("/api/setup/ai")); };
}
function pollAi() {
  clearInterval(S.aiPoll);
  S.aiPoll = setInterval(async () => {
    if (!$("#aibox")) return clearInterval(S.aiPoll);
    const a = await api("/api/setup/ai").catch(() => null);
    if (!a) return;
    renderAi(a);
    if (!a.pull.running) { clearInterval(S.aiPoll); if (a.model_ready) toast(`${a.model} is ready`); }
  }, 1500);
}
function setPin(pid) {
  const p = person(pid), mine = pid === S.me.id;
  sheet(`<h3>PIN for ${esc(p.name)}</h3><div class="stack">
    ${mine ? `<div class="field"><label>Current PIN</label><input class="input num" id="curpin" type="password" inputmode="numeric" maxlength="8" autocomplete="current-password"></div>` : ""}
    <div class="field"><label>New PIN (4-8 digits)</label><input class="input num" id="pin" inputmode="numeric" maxlength="8" autocomplete="off"></div>
    <div class="small muted">Tell ${esc(p.name)} the PIN in person. Changing it logs them out everywhere.</div>
    <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="save">Save</button></div></div>`, el => {
    $("#save", el).onclick = () => busy($("#save", el), async () => {
      const body = { person_id: pid, pin: $("#pin", el).value.trim() };
      if (mine) body.current_pin = $("#curpin", el).value.trim();
      await act(() => api("/api/setup/pin", { method: "POST", body }), `PIN set for ${p.name}`);
      closeSheet(); if (mine) { S.me = null; } boot();
    });
  });
}

/* ---------- flatmate view ---------- */
async function viewMember() {
  const d = await api(`/api/my?month=${S.month}`);
  const b = d.balance;
  $("#app").innerHTML = `<main class="member-main" style="max-width:720px;margin:0 auto">
    <div class="topbar"><div class="titles"><span class="tag">Your balance</span><h1>Hi ${esc(d.person.name)}</h1></div><div class="spacer"></div><button class="btn primary" id="m-add-exp">Add expense</button><button class="btn ghost" id="logout">Log out</button></div>
    <div class="panel" style="margin-bottom:14px;min-height:0">
      <div class="label">${b.outstanding > 0 ? `You owe ${esc(ownerName())}` : b.outstanding < 0 ? `${esc(ownerName())} owes you` : "You're all settled"}</div>
      <div class="big num">${money(Math.abs(b.outstanding)).replace("₹", "")}<small>INR</small></div>
      <div class="sub">Your share in ${monthName(d.month)}: ${money(d.month_share)} · Paid back so far: ${money(b.paid + b.fronted)}</div>
    </div>
    <div class="card statement"><h2>Your expenses and payments</h2>${d.statement.length ? `<div class="list">${d.statement.map(r => r.type === "fronted" ? frontedRow(r, false) : r.type === "charge" ? `
      <div class="li"><span class="exp-icon" style="width:34px;height:34px;font-size:16px">${CAT_EMOJI[r.category] || "🧾"}</span>
        <div style="flex:1;min-width:0"><div class="t">${esc(r.merchant)}${r.label !== r.merchant ? ` <span class="faint small">· ${esc(r.label)}</span>` : ""}</div>
        <div class="s">${fmtDate(r.at, true)}${r.shared_with > 1 ? ` · split ${r.shared_with} ways` : ""}</div></div>
        <div class="right"><div class="num t">${money(r.amount)}</div><div class="s num">bal ${money(r.balance)}</div></div></div>` : `
      <div class="li"><span class="exp-icon" style="width:34px;height:34px;font-size:16px;background:var(--good-soft)">💸</span>
        <div style="flex:1"><div class="t" style="color:var(--good)">You paid</div><div class="s">${fmtDate(r.at)}${r.note ? " · " + esc(r.note) : ""}</div></div>
        <div class="right"><div class="num t" style="color:var(--good)">−${money(r.amount)}</div><div class="s num">bal ${money(r.balance)}</div></div></div>`).join("")}</div>`
      : `<div class="empty">Nothing yet.</div>`}</div>
    ${(d.my_expenses || []).length ? `<div class="card" style="margin-top:14px"><h2>Expenses you added</h2><div class="list">${d.my_expenses.map(x => `
      <div class="li" style="cursor:default"><div style="flex:1;min-width:0"><div class="t">${esc(x.merchant)}${x.status === "pending" ? ' <span class="pill">waiting for approval</span>' : x.status === "ignored" ? ' <span class="pill">ignored</span>' : ""}</div>
        <div class="s">${fmtDate(x.occurred_at, true)} · ${money(x.total)}</div></div>
        ${["merged", "linked", "ignored"].includes(x.status) ? "" : `<button class="btn sm" data-edit-exp="${x.id}">Edit</button> <button class="btn sm" data-del-exp="${x.id}">Delete</button>`}</div>`).join("")}</div></div>` : ""}</main>`;
  $("#logout").onclick = logout;
  $("#m-add-exp").onclick = () => memberAddExpense();
  $$("[data-edit-exp]").forEach(b => b.onclick = () => memberAddExpense(d.my_expenses.find(x => x.id === +b.dataset.editExp)));
  $$("[data-del-exp]").forEach(b => b.onclick = () => { if (!confirm("Delete this expense?")) return;
    busy(b, async () => { await act(() => api(`/api/my/expenses/${b.dataset.delExp}`, { method: "DELETE" })); render(); toast("Deleted"); }); });
}

/* a flatmate records something they paid; they are the payer, split equally unless they untick people. */
function memberAddExpense(ex) {
  const chosen = new Set(ex?.people?.length ? ex.people : regulars().map(p => p.id));
  sheet(`<h3>${ex ? "Edit your expense" : "Add an expense you paid"}</h3>
    <div class="stack">
      <div class="field"><label>What was it?</label><input class="input" id="m" maxlength="200" value="${esc(ex?.merchant || "")}" placeholder="e.g. Gas cylinder, Vegetables"></div>
      <div class="grid g2" style="gap:12px">
        <div class="field"><label>Amount (₹)</label><input class="input num" id="t" inputmode="decimal" value="${ex ? ex.total / 100 : ""}" placeholder="0"></div>
        <div class="field"><label>Category</label><select class="input" id="c">${(ex?.category && !CATEGORIES.includes(ex.category) ? [ex.category, ...CATEGORIES] : CATEGORIES).map(c => `<option ${c === ex?.category ? "selected" : ""}>${esc(c)}</option>`).join("")}</select></div>
      </div>
      <div class="field"><label>When</label><input class="input" type="datetime-local" id="d" value="${ex ? ex.occurred_at.slice(0, 16) : nowLocal()}"></div>
      <div class="field"><label>Split equally between</label><div class="chips">${regulars().map(p =>
        `<button class="chip ${chosen.has(p.id) ? "on" : ""}" style="--c:${p.color}" data-p="${p.id}">${avatar(p)}${esc(p.name)}</button>`).join("")}</div></div>
      <div class="field"><label>Note</label><input class="input" id="n" maxlength="1000" value="${esc(ex?.note || "")}" placeholder="optional"></div>
      <div class="row"><button class="btn ghost right" data-close>Cancel</button><button class="btn primary" id="save">${ex ? "Save" : "Add"}</button></div>
    </div>`, el => {
    $$("[data-p]", el).forEach(b => b.onclick = () => { const id = +b.dataset.p; chosen.has(id) ? chosen.delete(id) : chosen.add(id); b.classList.toggle("on", chosen.has(id)); });
    $("#save", el).onclick = () => busy($("#save", el), async () => {
      const total = parseFloat($("#t", el).value);
      if (!$("#m", el).value.trim() || !(total > 0)) return toast("Add a name and an amount", true);
      if (!chosen.size) return toast("Pick at least one person to split with", true);
      const e = await act(() => api(ex ? `/api/my/expenses/${ex.id}` : "/api/my/expenses", { method: ex ? "PATCH" : "POST", body: { merchant: $("#m", el).value, category: $("#c", el).value,
        occurred_at: $("#d", el).value, total, note: $("#n", el).value, people: [...chosen] } }));
      closeSheet(); render();
      toast(e.status === "pending" ? "Added. It counts once the owner approves it" : "Expense added");
    });
  });
}

/* ---------- chat ("Ravi paid 500 for vegetables") ---------- */
/* Speak or type one sentence; the local AI turns it into a card you can correct, and nothing is saved until "Add it". */
const Chat = { log: [], busy: false, rec: null };
const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
/* Example sentences use this flat's own flatmates, not the original household's names. */
const flatmateNames = () => (S.people || []).filter(p => !p.is_owner && !p.guest).map(p => p.name);
const chatHints = () => { const [a = "A flatmate", b = a] = flatmateNames();
  return [`${a} paid 500 for vegetables`, `${b} gave me 2000 yesterday`, "I paid 1200 for gas, split with everyone", "Who owes me money?"]; };

function ensureChat() {
  const root = $("#chat-root");
  if (!S.me?.is_owner || !modOn("assistant")) { root.innerHTML = ""; return; }
  if ($("#chat", root)) return;
  root.innerHTML = `<button class="chat-fab" id="chat-fab" aria-label="Open the assistant">${ICON.mic}<span>Ask</span></button>
    <section class="chat hidden" id="chat" role="dialog" aria-label="FlatSplit assistant"></section>`;
  $("#chat-fab").onclick = () => openChat(true);
  const el = $("#chat");
  el.addEventListener("submit", ev => { ev.preventDefault(); const i = $("#chat-text"); chatSend(i.value); });
  el.addEventListener("click", chatClick);
  el.addEventListener("input", chatEdit);
  el.addEventListener("change", chatEdit);
  drawChat();
}
function openChat(open) {
  $("#chat").classList.toggle("hidden", !open);
  $("#chat-fab").classList.toggle("hidden", open);
  if (open) { scrollChat(); setTimeout(() => $("#chat-text")?.focus(), 30); }
  else if (Chat.rec) Chat.rec.abort();
}
document.addEventListener("keydown", e => { if (e.key === "Escape" && $("#chat") && !$("#chat").classList.contains("hidden") && !$("#sheet-root").innerHTML) openChat(false); });
function scrollChat() { const l = $("#chat-log"); if (l) l.scrollTop = l.scrollHeight; }

function drawChat() {
  const el = $("#chat"); if (!el) return;
  const typed = $("#chat-text")?.value || "";
  el.innerHTML = `<div class="chat-head"><div><span class="tag">Assistant</span><div class="chat-title">Tell me what <span class="c-pink">happened</span></div></div>
      <button class="btn ghost sm right" data-chat="close" aria-label="Close">✕</button></div>
    <div class="chat-log" id="chat-log">
      ${Chat.log.length ? Chat.log.map(chatMsg).join("") : `<div class="chat-intro">
        ${typeof mChatGreet === "function" ? mChatGreet() : ""}
        <p>Say it the way you'd text it. I'll fill in a card, you check it and tap <b>Add it</b>.</p>
        <div class="chat-hints">${chatHints().map(h => `<button type="button" class="hint" data-hint="${esc(h)}">${esc(h)}</button>`).join("")}</div></div>`}
      ${Chat.busy ? `<div class="msg bot"><div class="bubble typing"><span></span><span></span><span></span></div></div>` : ""}
    </div>
    ${typeof mChatChips === "function" ? mChatChips() : ""}
    <form class="chat-in" autocomplete="off">
      <button type="button" class="plus" data-chat="plus" aria-label="Add an expense">${ICON.plus}</button>
      <button type="button" class="mic ${Chat.rec ? "live" : ""}" data-chat="mic" aria-label="${Chat.rec ? "Stop listening" : "Speak"}">${ICON.mic}</button>
      <input class="input" id="chat-text" placeholder="${Chat.rec ? "Listening…" : "Ravi paid 500 for vegetables"}" value="${esc(typed)}" ${Chat.busy ? "disabled" : ""}>
      <button class="send" aria-label="Send" ${Chat.busy ? "disabled" : ""}>${ICON.send}</button>
    </form>`;
  scrollChat();
}
function chatMsg(m, i) {
  if (m.role === "me") return `<div class="msg me"><div class="bubble">${esc(m.text)}</div></div>`;
  return `<div class="msg bot"><div class="bubble ${m.error ? "err" : ""}">${esc(m.text).replace(/\n/g, "<br>")}</div>${m.proposal ? propCard(m, i) : ""}${m.chart ? trendCard(m, i) : ""}</div>`;
}
function propCard(m, i) {
  const p = m.proposal;
  if (m.state === "done") return `<div class="prop done">✓ ${esc(m.doneText)} <a href="${m.link}" class="arrow">Open</a></div>`;
  if (m.state === "cancelled") return `<div class="prop off">Cancelled</div>`;
  const opts = (list, sel) => list.map(x => `<option value="${x.id}" ${x.id === sel ? "selected" : ""}>${esc(x.name)}${x.is_owner ? " (you)" : ""}</option>`).join("");
  const amount = `<div class="field"><label>Amount (₹)</label><input class="input num ${p.check ? "warn" : ""}" data-f="amount" inputmode="decimal" value="${p.amount}"></div>`;
  const day = `<div class="field"><label>Date</label><input class="input" type="date" data-f="date" value="${p.date}" max="${today()}"></div>`;
  const check = p.check ? `<div class="small" style="color:var(--warn)">I wasn't sure about the amount. Please check it.</div>` : "";
  if (p.action === "record_payment") return `<div class="prop" data-i="${i}">
    <div class="prop-title">💸 Money you got back</div>
    <div class="prop-grid">
      <div class="field"><label>From</label><select class="input" data-f="person_id">${opts(S.people.filter(x => x.id !== S.boot.owner_id), p.person_id)}</select></div>
      ${amount}${day}
      <div class="field"><label>Note</label><input class="input" data-f="note" value="${esc(p.note)}" placeholder="optional"></div>
    </div>${check}
    <div class="row"><button type="button" class="btn ghost sm right" data-no="${i}">Cancel</button><button type="button" class="btn primary sm" data-yes="${i}">Record it</button></div></div>`;
  return `<div class="prop" data-i="${i}">
    <div class="prop-title">${CAT_EMOJI[p.category] || "🧾"} New expense</div>
    <div class="prop-grid">
      <div class="field wide"><label>What was it?</label><input class="input ${p.what ? "" : "warn"}" data-f="what" value="${esc(p.what)}" placeholder="e.g. Vegetables"></div>
      ${amount}
      <div class="field"><label>Paid by</label><select class="input" data-f="paid_by">${opts(S.people, p.paid_by)}</select></div>
      ${day}
      <div class="field"><label>Category</label><select class="input" data-f="category">${CATEGORIES.map(c => `<option ${c === p.category ? "selected" : ""}>${esc(c)}</option>`).join("")}</select></div>
      <div class="field wide"><label>Split equally between <span class="faint">(or leave empty, split later)</span></label>
        <div class="chips">${regulars().map(x => `<button type="button" class="chip ${p.split_with.includes(x.id) ? "on" : ""}" style="--c:${x.color}" data-split="${i}:${x.id}">${avatar(x)}${esc(x.name)}</button>`).join("")}</div></div>
    </div>${check}
    ${p.unknown_person ? `<div class="small" style="color:var(--warn)">I didn't recognise who paid, so I put you. Change it if needed.</div>` : ""}
    <div class="row"><button type="button" class="btn ghost sm right" data-no="${i}">Cancel</button><button type="button" class="btn primary sm" data-yes="${i}">Add it</button></div></div>`;
}
function chatEdit(ev) {
  const f = ev.target.dataset.f; const card = ev.target.closest("[data-i]");
  if (!f || !card) return;
  const p = Chat.log[+card.dataset.i].proposal;
  p[f] = ["person_id", "paid_by"].includes(f) ? +ev.target.value : ev.target.value;
  if (f === "amount") { p.check = false; ev.target.classList.remove("warn"); }
}
async function chatClick(ev) {
  const t = ev.target.closest("button"); if (!t) return;
  if (t.dataset.chat === "close") return openChat(false);
  if (t.dataset.chat === "mic") return listen();
  if (t.dataset.chat === "plus") { openChat(false); return addExpense(); }
  if (t.dataset.chat === "trend") return mTrendAsk();
  if (t.dataset.range) { const [i, n] = t.dataset.range.split(":").map(Number); Chat.log[i].range = n; return drawChat(); }
  if (t.dataset.hint) return chatSend(t.dataset.hint);
  if (t.dataset.split) {
    const [i, pid] = t.dataset.split.split(":").map(Number); const p = Chat.log[i].proposal;
    p.split_with = p.split_with.includes(pid) ? p.split_with.filter(x => x !== pid) : [...p.split_with, pid];
    return t.classList.toggle("on", p.split_with.includes(pid));
  }
  if (t.dataset.no) { Chat.log[+t.dataset.no].state = "cancelled"; return drawChat(); }
  if (t.dataset.yes) return chatDo(+t.dataset.yes, t);
}
async function chatSend(text) {
  text = (text || "").trim();
  if (!text || Chat.busy) return;
  Chat.log.push({ role: "me", text }); Chat.busy = true;
  const inp = $("#chat-text"); if (inp) inp.value = "";
  drawChat();
  try {
    const r = await api("/api/assistant", { method: "POST", body: { text } });
    Chat.log.push({ role: "bot", text: r.reply, proposal: r.proposal, state: r.proposal ? "pending" : null });
  } catch (e) { Chat.log.push({ role: "bot", text: e.message, error: true }); }
  Chat.busy = false; drawChat();
  $("#chat-text")?.focus();
}
async function chatDo(i, btn) {
  const m = Chat.log[i], p = m.proposal;
  const amount = parseFloat(String(p.amount).replace(/[,₹\s]/g, ""));
  if (!(amount > 0)) return toast("Enter the amount", true);
  btn.disabled = true;
  const when = p.date === today() ? nowLocal() + ":00" : p.date + "T12:00:00";
  try {
    if (p.action === "record_payment") {
      await api("/api/payments", { method: "POST", body: { person_id: p.person_id, amount, paid_on: p.date, note: p.note || "" } });
      Object.assign(m, { state: "done", doneText: `Recorded ${money(Math.round(amount * 100))} from ${person(p.person_id).name}`, link: `#/people/${p.person_id}` });
    } else {
      if (!p.what.trim()) { btn.disabled = false; return toast("Say what it was for", true); }
      const e = await api("/api/expenses", { method: "POST", body: { merchant: p.what.trim(), category: p.category, occurred_at: when,
        total: amount, note: "Added from chat", paid_by: p.paid_by } });
      if (p.split_with.length) await api(`/api/expenses/${e.id}/allocate-all`, { method: "POST", body: { mode: "equal", people: p.split_with } });
      Object.assign(m, { state: "done", link: p.split_with.length ? "#/expenses" : "#/inbox",
        doneText: `Added ${money(Math.round(amount * 100))} ${p.what.trim()}${p.split_with.length ? `, split ${p.split_with.length} ways` : ", waiting in To assign"}` });
    }
  } catch (e) { btn.disabled = false; return toast(e.message, true); }
  drawChat(); render();  // refresh the numbers behind the chat
}

/* Voice: the browser's own speech-to-text (Safari/Chrome). Needs localhost or HTTPS; Brave switches it off. */
function listen() {
  if (Chat.rec) return Chat.rec.stop();
  if (!SpeechRec || !window.isSecureContext) {
    toast(window.isSecureContext ? "This browser has no voice typing. Use Safari or Chrome, or type." :
      "Phones can't use the mic over plain http. Tap the box and use your keyboard's 🎤 key.", true);
    return $("#chat-text")?.focus();
  }
  const rec = new SpeechRec();
  rec.lang = "en-IN"; rec.interimResults = true; rec.continuous = false;
  let heard = "", failed = false;
  rec.onresult = ev => { heard = [...ev.results].map(r => r[0].transcript).join(""); const i = $("#chat-text"); if (i) i.value = heard; };
  rec.onerror = ev => {
    failed = true;
    toast({ "not-allowed": "Microphone blocked. Allow it for this site in the browser settings.",
      "service-not-allowed": "Voice typing is switched off in this browser. Use Safari or Chrome, or type.",
      network: "Voice typing isn't available in this browser (Brave blocks it). Use Safari or Chrome, or type.",
      "no-speech": "Didn't catch that. Tap the mic and try again." }[ev.error] || `Voice error: ${ev.error}`, true);
  };
  rec.onend = () => { Chat.rec = null; drawChat(); if (heard.trim() && !failed) chatSend(heard); };
  Chat.rec = rec; drawChat();
  try { rec.start(); } catch (e) { Chat.rec = null; drawChat(); toast(e.message, true); }
}

boot().catch(e => { $("#app").innerHTML = `<div class="login"><div class="card"><b>Can't reach FlatSplit</b><p class="muted">${esc(e.message)}</p></div></div>`; });
