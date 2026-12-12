/* Mobile home, floating nav and assistant extras. Only runs on phones (<= 640px); desktop markup is never produced.
   Reuses /api/summary and the existing assistant; no new backend. Styles: static/mobile.css. */
const mobileOn = () => window.matchMedia("(max-width: 640px)").matches;
const svgi = (d, w = 2) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="${w}" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
const MI = {
  more: svgi('<circle cx="5" cy="12" r="1.6"/><circle cx="12" cy="12" r="1.6"/><circle cx="19" cy="12" r="1.6"/>', 2.4),
  search: svgi('<circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/>'),
  bell: svgi('<path d="M6 16V11a6 6 0 0 1 12 0v5l1.5 2h-15z"/><path d="M10 21h4"/>'),
  up: svgi('<path d="M7 17 17 7"/><path d="M8 7h9v9"/>', 2.4),
  swap: svgi('<path d="M4 8h14"/><path d="m14 4 4 4-4 4"/><path d="M20 16H6"/><path d="m10 12-4 4 4 4"/>'),
  plus: svgi('<path d="M12 5v14M5 12h14"/>', 2.6),
  spark: svgi('<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z"/><path d="M19 16v4M17 18h4"/>'),
  wallet: svgi('<rect x="3" y="6" width="18" height="13" rx="3"/><path d="M3 10h18"/><circle cx="16.5" cy="14.5" r="1"/>'),
  arrow: svgi('<path d="M5 12h14"/><path d="m13 6 6 6-6 6"/>'),
  Food: svgi('<path d="M6 3v7a2 2 0 0 0 2 2v9"/><path d="M10 3v7"/><path d="M18 3c-2 2-3 5-3 8h3v10"/>'),
  Groceries: svgi('<path d="M3 4h2l2.4 11h10l2-8H6.2"/><circle cx="9" cy="19" r="1.2"/><circle cx="17" cy="19" r="1.2"/>'),
  Utilities: svgi('<path d="M13 3 5 14h6l-1 7 8-11h-6z"/>'),
  "Rent & Home": svgi('<path d="M4 11 12 4l8 7"/><path d="M6 10v10h12V10"/>'),
  Shopping: svgi('<path d="M5 8h14l-1 12H6z"/><path d="M9 8a3 3 0 0 1 6 0"/>'),
  Transport: svgi('<rect x="4" y="5" width="16" height="12" rx="3"/><path d="M4 12h16"/><circle cx="8" cy="19" r="1.2"/><circle cx="16" cy="19" r="1.2"/>'),
  Other: svgi('<path d="M4 12V5h7l9 9-7 7z"/><circle cx="8" cy="9" r="1"/>'),
};
const catIcon = c => MI[c] || MI.Other;
const MS = { mode: "week", sel: null, prev: {} };   // weekly card state; prev: cache of other months' summaries
const WD = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const isoOf = d => new Date(d - d.getTimezoneOffset() * 6e4).toISOString().slice(0, 10);
const shiftMonth = (m, n) => { const [y, mo] = m.split("-").map(Number); const d = new Date(y, mo - 1 + n, 1); return ym(d); };
const inr = p => "₹" + Math.round((p || 0) / 100).toLocaleString("en-IN");

async function monthSummary(m, fresh) {
  if (fresh) delete MS.prev[m];
  if (!MS.prev[m]) MS.prev[m] = api(`/api/summary?month=${m}`).catch(e => { delete MS.prev[m]; throw e; });
  return MS.prev[m];
}
/* Fetch what the phone home needs besides the current summary: last month (for the deltas and the week that spans it). */
async function mobilePrep(s) {
  if (!mobileOn()) return null;
  const pm = shiftMonth(S.month, -1);
  try {
    const prev = await monthSummary(pm, true);   // fresh each visit; the trend chart reuses it
    let cats = null;   // last month's categories over the same days (small server-side summary, not the full list)
    try { cats = (await api(`/api/summary/categories?month=${pm}&upto=${dayCap(S.month)}`)).by_category; } catch { cats = null; }
    return { prev, cats };
  } catch { return { prev: null, cats: null }; }
}

function greeting() {
  const h = new Date().getHours();
  return h < 12 ? "Good morning," : h < 17 ? "Good afternoon," : "Good evening,";
}
function deltaPill(cur, prev) {
  if (!(prev > 0)) return `<span class="m-pill">${MI.up}<b>New</b> no spend last month</span>`;
  const pct = (cur - prev) / prev * 100, up = pct >= 0;
  const txt = Math.abs(pct) >= 10 ? Math.round(Math.abs(pct)) : Math.abs(pct).toFixed(1);
  return `<span class="m-pill ${up ? "up" : "down"}"><span class="m-arr ${up ? "" : "flip"}">${MI.up}</span><b>${up ? "+" : "-"}${txt}%</b> vs same days last month</span>`;
}
/* Same days of the month last time round, so a half-finished month is not compared with a whole one. */
function dayCap(month) {
  const [y, m] = month.split("-").map(Number), now = new Date();
  return (now.getFullYear() === y && now.getMonth() + 1 === m) ? now.getDate() : 31;
}
function prevToDate(prev, month = S.month) {
  const last = dayCap(month);
  return (prev?.by_day || []).filter(d => +d.day.slice(8) <= last).reduce((a, d) => a + d.amount, 0);
}

/* ----- weekly spending ----- */
function weekBars(s, prev) {
  const byIso = {};
  [s, prev].forEach(x => (x?.by_day || []).forEach(d => { byIso[d.day] = d.amount; }));
  const [y, m] = S.month.split("-").map(Number), now = new Date();
  const isNow = now.getFullYear() === y && now.getMonth() + 1 === m;
  const anchor = isNow ? new Date(now.getFullYear(), now.getMonth(), now.getDate()) : new Date(y, m, 0);
  const todayIso = isoOf(new Date());
  if (MS.mode === "week") {
    const mon = new Date(anchor); mon.setDate(anchor.getDate() - ((anchor.getDay() + 6) % 7));
    return WD.map((w, i) => {
      const d = new Date(mon); d.setDate(mon.getDate() + i); const iso = isoOf(d);
      return { chip: w[0], name: w, v: byIso[iso] || 0, cur: iso === isoOf(anchor), future: iso > todayIso };
    });
  }
  const days = new Date(y, m, 0).getDate(), n = Math.ceil(days / 7), bars = [];
  for (let k = 0; k < n; k++) {
    let v = 0; for (let d = k * 7 + 1; d <= Math.min(days, k * 7 + 7); d++) v += byIso[`${S.month}-${String(d).padStart(2, "0")}`] || 0;
    bars.push({ chip: "W" + (k + 1), name: "Week " + (k + 1), v, cur: Math.floor((anchor.getDate() - 1) / 7) === k, future: isNow && k * 7 + 1 > now.getDate() });
  }
  return bars;
}
function weeklyCard(s, prev) {
  const bars = weekBars(s, prev), max = Math.max(1, ...bars.map(b => b.v));
  let sel = MS.sel != null && MS.sel < bars.length ? MS.sel : bars.findIndex(b => b.cur);
  if (sel < 0) sel = 0;
  const total = bars.reduce((a, b) => a + b.v, 0), H = 112;
  const cols = bars.map((b, i) => {
    const h = b.v > 0 ? Math.max(16, Math.round(b.v / max * H)) : 0, on = i === sel;
    const edge = i === 0 ? " lo" : i === bars.length - 1 ? " hi" : "";
    return `<button type="button" class="m-col${on ? " on" : ""}${b.future ? " fut" : ""}${edge}" data-i="${i}" aria-label="${b.name}: ${b.v ? inr(b.v) : "nothing"}" aria-pressed="${on}">
      <span class="m-track" style="height:${H}px">${h ? `<i class="m-fill" style="height:${h}px"></i>` : ""}
        ${on ? `<span class="m-dot" style="bottom:${h + 8}px"></span><span class="m-tip" style="bottom:${h + 20}px">${b.name} · ${inr(b.v)}</span>` : ""}</span>
      <span class="m-day">${b.chip}</span></button>`;
  }).join("");
  return `<div class="card m-week" id="m-week">
    <div class="m-week-top"><div><div class="m-k">Weekly spending</div>
      <div class="m-wtot num">${inr(total)}<small>${MS.mode === "week" ? "this week" : "this month"}</small></div></div>
      <div class="m-seg" role="group" aria-label="Range"><button type="button" data-mode="week" aria-pressed="${MS.mode === "week"}">Week</button><button type="button" data-mode="month" aria-pressed="${MS.mode === "month"}">Month</button></div></div>
    <div class="m-cols">${cols}</div></div>`;
}

/* ----- categories + insight ----- */
function chg(cur, prev) {
  if (!(prev > 0)) return { cls: "", txt: "new" };
  const p = (cur - prev) / prev * 100, a = Math.abs(p) >= 10 ? Math.round(Math.abs(p)) : Math.abs(p).toFixed(1);
  return p >= 0 ? { cls: "up", txt: `▲ ${a}%` } : { cls: "down", txt: `▼ ${a}%` };
}
function topCats(s, pm) {
  const cats = (s.by_category || []).filter(c => c.amount > 0).sort((a, b) => b.amount - a.amount).slice(0, 3);
  const rows = cats.map(c => { const d = pm ? chg(c.amount, pm[c.category]) : { cls: "", txt: "" };
    return `<li><span class="m-ci">${catIcon(c.category)}</span><span class="m-cn"><b>${esc(c.category)}</b><span class="m-sub"><span class="m-ca num">${shortMoney(c.amount)}</span><span class="m-ch ${d.cls}">${d.txt}</span></span></span></li>`; }).join("");
  return `<div class="card m-cats"><div class="m-k">Top categories</div>${rows ? `<ul>${rows}</ul>` : `<div class="m-empty">Nothing spent yet.</div>`}</div>`;
}
function insightText(s, pmap) {
  const top = (s.by_category || []).slice().sort((a, b) => b.amount - a.amount)[0];
  if (!top || !s.total) return "No spends yet this month. Sync or add one to see insights.";
  const pm = pmap && pmap[top.category];
  if (pm > 0) {
    const p = Math.round((top.amount - pm) / pm * 100);
    if (p !== 0) return `${top.category} is ${p > 0 ? "up" : "down"} ${Math.abs(p)}% on the same days last month. It is your biggest spend.`;
  }
  return `${top.category} is your biggest spend: ${pctOf(top.amount, s.total)} of ${monthName(S.month).split(" ")[0]}.`;
}
function insightCard(s, pmap) {
  return `<div class="card m-insight"><div class="m-k"><span class="m-ib">${MI.spark}</span>Insight</div>
    <p>${esc(insightText(s, pmap))}</p>
    <a class="m-go" href="#/expenses?month=${S.month}"><span>Full report</span><b aria-hidden="true">${MI.up}</b></a></div>`;
}

/* ----- home ----- */
function mobileHome(s, mp) {
  if (!mp) return "";
  const prev = mp.prev, me = S.me;
  const total = s.total || 0, big = String(Math.floor(total / 100)).replace(/\B(?=(\d{3})+(?!\d))/g, ","), dec = String(total % 100).padStart(2, "0");
  const dueN = (typeof recurringBadgeCount === "function" ? recurringBadgeCount(S.recur) : 0) + (S.todo || 0);
  const months = [...new Set([ym(new Date()), S.month, ...(s.months || [])])].sort().reverse();
  return `<div class="m-home">
    <header class="m-head">
      <button type="button" class="m-who" id="m-who" aria-label="Menu for ${esc(me.name)}">${avatar(me)}<span><small>${greeting()}</small><b>${esc(me.name)}</b></span></button>
      <button type="button" class="m-round" id="m-search" aria-label="Search expenses">${MI.search}</button>
      <button type="button" class="m-round dark" id="m-bell" aria-label="${dueN ? dueN + " things need you" : "Nothing needs you"}">${MI.bell}${dueN ? `<i class="m-notif"></i>` : ""}</button>
    </header>
    <section class="m-hero">
      <div class="m-label"><span>Spent in</span><select id="m-month" aria-label="Month">${months.map(m => `<option value="${m}" ${m === S.month ? "selected" : ""}>${monthName(m)}</option>`).join("")}</select></div>
      <div class="m-big num"><span class="m-cur">₹</span>${big}<span class="m-dec">.${dec}</span></div>
      ${deltaPill(total, prevToDate(prev))}
    </section>
    <div class="m-acts">
      <button type="button" class="m-act" id="m-add"><i>${MI.plus}</i>Add</button>
      <button type="button" class="m-act" id="m-settle"><i>${MI.swap}</i>Settle up</button>
      <button type="button" class="m-act" id="m-sync"><i>${ICON.sync}</i>Sync</button>
    </div>
    ${weeklyCard(s, prev)}
    <div class="m-pair">${topCats(s, mp.cats)}${insightCard(s, mp.cats)}</div>
  </div>`;
}
function mobileHomeBind(s, mp) {
  if (!mp) return;
  const go = h => { location.hash = h; };
  const el = id => document.getElementById(id);
  el("m-search").onclick = () => { go("#/expenses"); setTimeout(() => $("#q")?.focus(), 500); };
  el("m-bell").onclick = () => go(S.todo ? "#/inbox" : "#/recurring");
  el("m-add").onclick = () => addExpense();
  el("m-settle").onclick = () => go("#/people");
  el("m-sync").onclick = () => syncNow();
  el("m-month").onchange = e => { S.month = e.target.value; MS.sel = null; render(); };
  el("m-who").onclick = openMore;
  const redraw = () => { const w = el("m-week"); w.outerHTML = weeklyCard(s, mp.prev); bindWeek(); };
  const bindWeek = () => {
    el("m-week").querySelectorAll("[data-mode]").forEach(b => b.onclick = () => { MS.mode = b.dataset.mode; MS.sel = null; redraw(); });
    el("m-week").querySelectorAll(".m-col").forEach(b => b.onclick = () => { MS.sel = +b.dataset.i; redraw(); });
  };
  bindWeek();
}

/* The pages the 4-icon bar has no room for (Nebula, Recurring, Setup) plus theme and log out; opened from the bar's More button on every page. */
function openMore() {
  sheet(`<h3>${esc(S.me.name)}</h3><div class="m-menu">
      ${tabOn("nebula") ? `<a href="#/nebula" data-close>${ICON.orbit}Nebula <small>just you</small></a>` : ""}
      ${tabOn("recurring") ? `<a href="#/recurring" data-close>${ICON.repeat}Recurring bills</a>` : ""}
      <a href="#/setup" data-close>${ICON.gear}Setup</a>
      <button type="button" id="m-theme">${ICON.theme}Theme</button>
      <button type="button" id="m-out">${ICON.home}Log out</button></div>`, sh => {
    sh.querySelector("#m-theme").onclick = () => { closeSheet(); toggleTheme(); };
    sh.querySelector("#m-out").onclick = () => { closeSheet(); logout(); };
  });
}

/* ----- floating bottom nav (4 icons + raised assistant button) ----- */
function mobileNav(active, badge) {
  const it = (k, l, i) => `<a href="#/${k}" class="${k === active ? "on" : ""}" aria-label="${l}"><span class="m-ico">${i}</span>${badge(k)}</a>`;
  return `<nav class="m-nav" aria-label="Main">
    ${tabOn("overview") ? it("overview", "Overview", ICON.home) + it("expenses", "Expenses", ICON.list) : ""}
    ${modOn("assistant") ? `<button type="button" class="m-centre" id="m-centre" aria-label="Open the assistant">${MI.spark}</button>` : ""}
    ${tabOn("inbox") ? it("inbox", "To assign", ICON.inbox) + it("people", "People", ICON.people) : ""}
    <button type="button" class="m-more${["nebula", "recurring", "setup", "audit"].includes(active) ? " on" : ""}" id="m-more" aria-label="More: Nebula, Recurring, Setup"><span class="m-ico">${MI.more}</span>${badge("recurring")}</button></nav>`;
}
document.addEventListener("click", e => { if (e.target.closest("#m-more")) openMore(); });
document.addEventListener("click", e => { if (e.target.closest("#m-centre")) { if (typeof openChat === "function" && $("#chat")) openChat(true); } });

/* ----- assistant: greeting, suggestion chips, and a spending-trend answer card ----- */
const TREND = { months: null };
const chatChips = () => { const a = (S.people || []).find(p => !p.is_owner && !p.guest)?.name || "A flatmate";
  return [["trend", "Spending trend"], ["hint:Who owes me money?", "Who owes me?"], [`hint:${a} paid 500 for vegetables`, `${a} paid 500`], ["plus", "Add expense"]]; };
function mChatGreet() {
  if (!mobileOn()) return "";
  return `<div class="chat-greet"><small>${greeting()}</small><b>${esc(S.me?.name || "")}</b><h4>Ask me anything<br><span>about your money.</span></h4></div>`;
}
function mChatChips() {
  return `<div class="chat-chips" role="group" aria-label="Suggestions">${chatChips().map(([k, l]) =>
    k.startsWith("hint:") ? `<button type="button" class="hint" data-hint="${esc(k.slice(5))}">${esc(l)}</button>`
      : `<button type="button" class="hint" data-chat="${k}">${esc(l)}</button>`).join("")}</div>`;
}
async function mTrendLoad() {
  if (TREND.months) return TREND.months;
  const now = ym(new Date()), list = Array.from({ length: 12 }, (_, i) => shiftMonth(now, i - 11));
  TREND.months = await Promise.all(list.map(async m => ({ m, total: (await monthSummary(m)).total || 0, by_day: (await monthSummary(m)).by_day })));
  return TREND.months;
}
async function mTrendAsk() {
  if (Chat.busy) return;
  Chat.log.push({ role: "me", text: "How is my spending trending?" }); Chat.busy = true; drawChat();
  try { await mTrendLoad(); Chat.log.push({ role: "bot", text: "Here is how the flat's spending moved month by month.", chart: true, range: 6 }); }
  catch (e) { Chat.log.push({ role: "bot", text: e.message, error: true }); }
  Chat.busy = false; drawChat();
}
function trendCard(m, i) {
  const all = TREND.months || [], pts = all.slice(-m.range), W = 300, H = 112, pad = 8;
  if (pts.length < 2) return "";
  const max = Math.max(1, ...pts.map(p => p.total)), x = k => pad + k * (W - 2 * pad) / (pts.length - 1), y = v => H - pad - v / max * (H - 2 * pad);
  let d = `M${x(0)},${y(pts[0].total)}`;
  for (let k = 1; k < pts.length; k++) { const mx = (x(k - 1) + x(k)) / 2; d += ` C${mx},${y(pts[k - 1].total)} ${mx},${y(pts[k].total)} ${x(k)},${y(pts[k].total)}`; }
  const last = pts[pts.length - 1], prevT = prevToDate(pts[pts.length - 2], last.m), lx = x(pts.length - 1), ly = y(last.total);
  const mn = t => new Date(t + "-01T00:00").toLocaleDateString("en-IN", { month: "short" });
  const step = Math.ceil(pts.length / 6);
  return `<div class="trend" data-i="${i}">
    <div class="trend-top"><div><div class="m-k">Flat spending</div><div class="trend-v num">${inr(last.total)} ${deltaPill(last.total, prevT)}</div></div>
      <div class="m-seg sm" role="group" aria-label="Range">${[[3, "3M"], [6, "6M"], [12, "1Y"]].map(([n, l]) => `<button type="button" data-range="${i}:${n}" aria-pressed="${m.range === n}">${l}</button>`).join("")}</div></div>
    <div class="trend-plot"><svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="Monthly spend, last ${m.range} months">
      ${[0, 1, 2].map(g => `<line x1="0" x2="${W}" y1="${pad + g * (H - 2 * pad) / 2}" y2="${pad + g * (H - 2 * pad) / 2}" class="g"/>`).join("")}
      <path d="${d} L${lx},${H} L${x(0)},${H}z" class="a"/><path d="${d}" class="l"/></svg>
      <span class="trend-dot" style="left:${lx / W * 100}%;top:${ly / H * 100}%"></span>
      <span class="trend-tip" style="top:${ly / H * 100}%">${mn(last.m)} · ${inr(last.total)}</span></div>
    <div class="trend-x">${pts.map((p, k) => `<span ${k % step ? 'class="skip"' : ""}>${mn(p.m)}</span>`).join("")}</div></div>`;
}
