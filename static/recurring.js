/* Recurring payments & subscriptions UI (vanilla JS, loaded after static/app.js). */

const RC = {
  cats: [
    "Rent & Home",
    "Bills & Utilities",
    "Subscriptions",
    "Money to People",
    "Shopping",
    "Food & Dining",
    "Groceries",
    "Travel",
    "Transport",
    "Self Transfer",
    "Other",
  ],
  kinds: [
    ["subscription", "Subscription"],
    ["rent", "Rent"],
    ["card_bill", "Card bill"],
    ["utility", "Utility"],
    ["other", "Other"],
  ],
  methods: [
    ["", "—"],
    ["auto-debit", "Auto-debit"],
    ["link", "Payment link"],
    ["upi", "UPI"],
    ["card", "Card"],
    ["manual", "Manual"],
  ],
  filters: [
    ["all", "All"],
    ["due", "Due soon"],
    ["subs", "Subscriptions"],
    ["rent", "Rent"],
    ["cards", "Cards"],
    ["yearly", "Yearly"],
  ],
};

function recurringBadgeCount(sum) {
  return (sum?.due_soon || 0) + (sum?.overdue || 0);
}

function kindEmoji(kind) {
  return ({
    rent: "🏠",
    subscription: "🔁",
    card_bill: "🧾",
    utility: "💡",
    other: "📦",
  }[kind] || "📦");
}

function rcShortDate(iso) {
  if (!iso) return "";
  const d = new Date(iso.slice(0, 10) + "T00:00");
  if (Number.isNaN(d.getTime())) return "";
  return d.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
}

function rcDayNum(iso) {
  if (!iso) return "";
  const d = new Date(iso.slice(0, 10) + "T00:00");
  return Number.isNaN(d.getTime()) ? "" : String(d.getDate());
}

function dueText(x) {
  if (!x) return "";
  const state = x.state || x.status;
  const dueOn = x.due_on || x.next_due || x.current_cycle?.due_on || "";
  const dueEnd = x.due_end || dueOn;
  const estimated = !!(x.estimated || x.current_cycle?.estimated);
  const dueIn = typeof x.due_in_days === "number" ? x.due_in_days : null;

  if (state === "overdue") {
    let days = dueIn !== null ? -dueIn : 1;
    if (dueEnd && dueOn && dueEnd !== dueOn) {
      const endDate = new Date(dueEnd.slice(0, 10) + "T00:00");
      const now = new Date(today() + "T00:00");
      const diff = Math.round((now - endDate) / 86400000);
      if (diff > 0) days = diff;
    }
    const n = Math.max(1, days);
    return `overdue ${n} ${n === 1 ? "day" : "days"}`;
  }

  if (state === "paid") {
    const paidOn = x.last_paid?.on || x.current_cycle?.paid_on || x.paid_on;
    const short = rcShortDate(paidOn);
    return short ? `paid ${short}` : "paid";
  }

  if (estimated && dueOn) {
    return `~${rcShortDate(dueOn)} (estimated)`;
  }

  if (dueOn && dueEnd && dueEnd !== dueOn) {
    if (dueOn.slice(0, 7) === dueEnd.slice(0, 7)) {
      return `${rcDayNum(dueOn)}–${rcShortDate(dueEnd)}`;
    }
    return `${rcShortDate(dueOn)}–${rcShortDate(dueEnd)}`;
  }

  if (dueIn === 0) return "today";
  if (dueIn === 1) return "tomorrow";
  if (dueIn !== null && dueIn >= 2 && dueIn <= 13) return `in ${dueIn} days`;
  return rcShortDate(dueOn);
}

function rcChip(x) {
  const st = x?.state || x?.status || "upcoming";
  const pm = x?.pay_method;
  let cls = "rc-chip";
  let label = "Upcoming";

  if (st === "paid") {
    cls += " rc-paid";
    label = "Paid ✓";
  } else if (st === "partial") {
    cls += " rc-part";
    label = "Paid partly";
  } else if (st === "due_soon") {
    cls += " rc-soon";
    label = "Due soon";
  } else if (st === "overdue") {
    cls += " rc-over";
    label = "Overdue";
  } else if (st === "skipped") {
    cls += " rc-up";
    label = "Skipped";
  } else if (st === "suggested") {
    cls += " rc-up";
    label = "Suggested";
  } else if (st === "paused") {
    cls += " rc-up";
    label = "Paused";
  } else if (st === "ended") {
    cls += " rc-up";
    label = "Ended";
  } else if (pm === "auto-debit") {
    cls += " rc-up";
    label = "Auto-debit";
  } else {
    cls += " rc-up";
    label = "Upcoming";
  }
  return `<span class="${cls}">${esc(label)}</span>`;
}

function rcDisplayAmt(x) {
  const amt = x?.display_amount !== undefined ? x.display_amount : x?.amount;
  return amt === null || amt === undefined ? "varies" : money(amt);
}

/* "Autopay removed: pay by link" is about HOW to pay, not whether the subscription runs: it stays active. */
function rcPayByLink(u) { return !!(u && u.warning && /pay by link/i.test(u.warning)); }
function rcWarnHtml(u) {
  if (!u || !u.warning) return "";
  if (rcPayByLink(u)) return ` <span class="pill rc-note" title="${esc(u.warning)}">Active · pay by link</span>`;
  return ` <span class="pill warn rc-warn">${esc(u.warning)}</span>`;
}
function rcMethodWord(u) {
  if (rcPayByLink(u) || u.pay_method === "link") return "pay by link";
  return ({ "auto-debit": "auto-debit", upi: "UPI", card: "card", manual: "pay manually" })[u.pay_method] || "";
}
/* Due text for a Coming-up row. A card bill whose statement hasn't arrived shows when it should ("Statement ~7 Dec"). */
function rcRowDue(u) {
  const t = u.timeline;
  if (u.kind === "card_bill" && t && t.phase === "statement") {
    if (!t.statement_on) return "statement awaited";
    return (t.statement_late ? `statement late (was ~${rcShortDate(t.statement_on)})` : `statement ~${rcShortDate(t.statement_on)}`) + ` · due ${rcShortDate(t.due_on)}`;
  }
  if (u.kind === "card_bill" && t && t.phase === "due" && u.state === "upcoming") return `due ${rcShortDate(t.due_on)}`;
  return dueText(u);
}
/* The timeline in place of the old "Upcoming" chip. Card bills: last paid → statement → due, filled up to today.
   Everything else: the run-up to the next due date. Overdue / due soon / paid colour the track. */
function rcTimeline(u) {
  const st = u.state || "upcoming";
  const tone = st === "overdue" ? "is-over" : st === "due_soon" ? "is-soon" : st === "paid" || st === "partial" ? "is-paid" : "";
  const t = u.timeline;
  if (u.kind === "card_bill" && t) {
    const p = Math.max(0, Math.min(1, +t.progress || 0));
    const phase = t.phase;
    const prev = t.prev && (t.prev.paid_on || t.prev.due_on);
    const stmt = t.statement_on ? `${t.statement_expected ? "~" : ""}${rcShortDate(t.statement_on)}` : "?";
    const end = phase === "paid" ? `paid ${rcShortDate(t.paid_on || t.due_on)}` : st === "overdue" ? dueText(u) : `due ${rcShortDate(t.due_on)}`;
    const say = phase === "statement" ? `Statement expected ${stmt}, then due ${rcShortDate(t.due_on)}` :
      phase === "due" ? `Statement in (${stmt}), due ${rcShortDate(t.due_on)}` : `Paid ${rcShortDate(t.paid_on || t.due_on)}`;
    return `<span class="rc-tl rc-tl-card ${tone} ph-${esc(phase)}" style="--p:${p.toFixed(3)}" role="img" aria-label="${esc(say)}" title="${esc(say)}">
      <span class="rc-tl-track"><i class="rc-tl-fill"></i><b class="k0 on"></b><b class="k1${phase !== "statement" ? " on" : ""}"></b><b class="k2${phase === "paid" ? " on" : ""}"></b></span>
      <span class="rc-tl-lbl"><em>${prev ? `paid ${rcShortDate(prev)}` : "last bill"}</em><em>stmt ${esc(stmt)}</em><em>${esc(end)}</em></span></span>`;
  }
  const days = typeof u.due_in_days === "number" ? u.due_in_days : null;
  const span = days !== null && days > 45 ? 365 : 30;
  const p = st === "paid" ? 1 : days === null ? 0 : Math.max(0.03, Math.min(1, 1 - days / span));
  const end = st === "paid" ? "paid ✓" : st === "overdue" ? dueText(u) : u.due_on ? rcShortDate(u.due_on) : "";
  const say = `${rcMethodWord(u) || "Recurring"}: ${st === "paid" ? "paid" : st === "overdue" ? dueText(u) : `next ${rcShortDate(u.due_on)}`}`;
  return `<span class="rc-tl rc-tl-sub ${tone}" style="--p:${p.toFixed(3)}" role="img" aria-label="${esc(say)}" title="${esc(say)}">
    <span class="rc-tl-track"><i class="rc-tl-fill"></i><b class="k2${st === "paid" ? " on" : ""}"></b></span>
    <span class="rc-tl-lbl"><em>${esc(rcMethodWord(u) || "next due")}</em><em>${esc(end)}</em></span></span>`;
}

function comingUpCard(sum) {
  if (!sum) return "";
  // Most urgent first: overdue, due soon, part-paid, upcoming (by date), then paid / skipped last.
  const rank = { overdue: 0, due_soon: 1, partial: 2, upcoming: 3, paid: 4, skipped: 5 };
  const list = [...(sum.upcoming || [])].sort((a, b) =>
    ((rank[a.state] ?? 6) - (rank[b.state] ?? 6)) || String(a.due_on || "9999").localeCompare(String(b.due_on || "9999"))
  );
  const sugg = sum.suggestions || 0;
  const fixed = sum.month_total || 0;
  const cardsDue = sum.cards_due || 0;

  if (!list.length && !sugg) {
    return `<section class="card rc-coming">
      <h2>Coming up</h2>
      <div class="muted small">No recurring payments yet. They'll appear after the next sync.</div>
      <div class="rc-foot">
        <span class="small muted">${money(fixed)} fixed this month</span>
        <a href="#/recurring" class="arrow rc-seeall">See all</a>
      </div>
    </section>`;
  }

  const rowsHtml = list.map(u => {
    const id = Number(u.id) || 0;
    return `<a class="li rc-row rc-cu" href="#/recurring?open=${id}">
      <span class="rc-ico" aria-hidden="true">${kindEmoji(u.kind)}</span>
      <span class="rc-name"><span class="t">${esc(u.name)}</span>${rcWarnHtml(u)}</span>
      <span class="num rc-amt">${rcDisplayAmt(u)}</span>
      <span class="small muted rc-due">${esc(rcRowDue(u))}</span>
      <span class="rc-st">${rcTimeline(u)}</span>
    </a>`;
  }).join("");

  const suggHtml = sugg > 0
    ? `<div class="rc-sugg-bar small">${sugg} new recurring ${sugg === 1 ? "payment" : "payments"} found. <a href="#/recurring?review=1" data-rc-review="1">Review</a></div>`
    : "";

  const footText = `${money(fixed)} fixed this month` + (cardsDue > 0 ? ` · cards ${money(cardsDue)} due` : "");

  return `<section class="card rc-coming">
    <h2>Coming up${list.length ? ` <span class="rc-count">${list.length}</span>` : ""}</h2>
    ${list.length ? `<div class="list rc-scroll${list.length > 4 ? " rc-many" : ""}" tabindex="0" role="region" aria-label="Coming up: ${list.length} recurring payments${list.length > 4 ? ", scroll for more" : ""}">${rowsHtml}</div>` : `<div class="muted small">Nothing due right now.</div>`}
    ${suggHtml}
    <div class="rc-foot">
      <span class="small muted num">${footText}</span>
      <a href="#/recurring" class="arrow rc-seeall">See all</a>
    </div>
  </section>`;
}

function recurringTicker(sum) {
  if (!sum || !Array.isArray(sum.upcoming)) return [];
  const out = [];
  for (const u of sum.upcoming) {
    if (u.state !== "overdue" && u.state !== "due_soon") continue;
    const amt = u.amount !== null && u.amount !== undefined ? ` ${money(u.amount)}` : "";
    out.push(`${u.name}${amt} ${dueText(u)}`);
    if (out.length >= 2) break;
  }
  return out;
}

function rcCatOptions(current) {
  const list = RC.cats.includes(current) || !current ? RC.cats : [current, ...RC.cats];
  return list.map(c => `<option value="${esc(c)}" ${c === current ? "selected" : ""}>${esc(c)}</option>`).join("");
}

function rcKindOptions(current) {
  return RC.kinds.map(([v, l]) => `<option value="${esc(v)}" ${v === current ? "selected" : ""}>${esc(l)}</option>`).join("");
}

function rcMethodOptions(current) {
  const cur = current || "";
  return RC.methods.map(([v, l]) => `<option value="${esc(v)}" ${v === cur ? "selected" : ""}>${esc(l)}</option>`).join("");
}

function rcMethodLabel(pm) {
  const found = RC.methods.find(([v]) => v === (pm || ""));
  return found ? found[1] : (pm || "—");
}

function rcKindLabel(k) {
  const found = RC.kinds.find(([v]) => v === k);
  return found ? found[1] : (k || "Other");
}

function rcFilterItems(items, f) {
  if (f === "due") return items.filter(it => it.state === "overdue" || it.state === "due_soon");
  if (f === "subs") return items.filter(it => it.kind === "subscription");
  if (f === "rent") return items.filter(it => it.kind === "rent");
  if (f === "cards") return items.filter(it => it.kind === "card_bill");
  if (f === "yearly") return items.filter(it => it.cadence === "yearly");
  return items;
}

function rcActionsBar(f) {
  const seg = RC.filters.map(([v, l]) =>
    `<button type="button" class="${v === f ? "on" : ""}" data-rc-f="${esc(v)}">${esc(l)}</button>`
  ).join("");
  return `<div class="row wrap rc-topbar-act">
    <div class="seg" role="tablist" aria-label="Filter recurring">${seg}</div>
    <button type="button" class="btn primary" id="rc-add">${ICON.plus}Add</button>
    <button type="button" class="btn ghost sm" id="rc-rescan">Rescan email</button>
  </div>`;
}

function rcSuggestionCard(it) {
  const id = Number(it.id) || 0;
  const conf = it.confidence || "medium";
  const confCls = conf === "high" ? "good" : conf === "low" ? "" : "warn";
  const activePayees = (it.payees || []).filter(p => p.active !== 0);
  const payeeChips = activePayees.length
    ? `<div class="chips">${activePayees.map(p => `<span class="chip on">${esc(p.label || p.merchant_key)}</span>`).join("")}</div>`
    : "";
  const amtVal = it.amount !== null && it.amount !== undefined ? rupees(it.amount) : "";
  const isRent = it.kind === "rent";
  const needPayee = isRent && !activePayees.length;  // R6: rent can't be accepted without a payee
  const dueDayVal = it.due_day ? String(it.due_day) : "";
  const winEndVal = it.due_window_end ? String(it.due_window_end) : "";

  return `<div class="card rc-sugg" data-sugg-id="${id}">
    <div class="row wrap">
      <b>This looks like a recurring expense</b>
      <span class="pill ${confCls} right">${esc(conf)} confidence</span>
    </div>
    ${it.note ? `<div class="small muted rc-evidence">${esc(it.note)}</div>` : ""}
    <div class="grid g2 rc-sugg-grid">
      <div class="field">
        <label>Name</label>
        <input class="input" data-sf="name" value="${esc(it.name || "")}" placeholder="e.g. Rent">
      </div>
      <div class="field">
        <label>Category</label>
        <select class="input" data-sf="category">${rcCatOptions(it.category || "Other")}</select>
      </div>
      <div class="field">
        <label>Amount (₹)</label>
        <input class="input num" type="number" step="0.01" min="0" data-sf="amount" value="${esc(amtVal)}" placeholder="Varies if blank">
      </div>
      <div class="grid g2 rc-win-grid">
        <div class="field">
          <label>Due day</label>
          <input class="input num" type="number" min="1" max="31" data-sf="due_day" value="${esc(dueDayVal)}" placeholder="1–31">
        </div>
        <div class="field">
          <label>Window end</label>
          <input class="input num" type="number" min="1" max="31" data-sf="due_window_end" value="${esc(winEndVal)}" placeholder="Optional">
        </div>
      </div>
    </div>
    ${payeeChips}
    <div class="field">
      <label>${isRent ? "Paid to (name or UPI id)" : "New payee (name or UPI id)"}</label>
      <input class="input" data-sf="payee" ${needPayee ? "required" : ""} placeholder="${needPayee ? "Required: who you pay rent to" : "Optional — replaces detected payee"}">
    </div>
    ${isRent ? `<div class="field">
      <label>Your share (%)</label>
      <input class="input num" type="number" min="1" max="100" data-sf="share_pct" value="${esc(it.share_pct ? String(it.share_pct) : "")}" placeholder="100 if you pay it all">
    </div>` : ""}
    <div class="rc-actions">
      <button type="button" class="btn primary" data-sugg-confirm="${id}">Confirm</button>
      <button type="button" class="btn" data-sugg-edit="${id}">Edit</button>
      <button type="button" class="btn ghost" data-sugg-dismiss="${id}">Not recurring</button>
    </div>
  </div>`;
}

function rcThisMonthSection(activeItems) {
  const curYm = ym(new Date());
  const inMonth = [];
  for (const it of activeItems) {
    const dueOn = it.current_cycle?.due_on || it.next_due || "";
    const paidOn = it.last_paid?.on || it.current_cycle?.paid_on || "";
    const dateKey = dueOn.startsWith(curYm) ? dueOn : (paidOn.startsWith(curYm) ? paidOn : "");
    if (dateKey) inMonth.push({ item: it, date: dateKey });
  }
  inMonth.sort((a, b) => a.date.localeCompare(b.date) || a.item.name.localeCompare(b.item.name));

  if (!inMonth.length) {
    return `<section class="card">
      <h2>This month</h2>
      <div class="empty">Nothing due this month.</div>
    </section>`;
  }

  const groups = new Map();
  for (const entry of inMonth) {
    if (!groups.has(entry.date)) groups.set(entry.date, []);
    groups.get(entry.date).push(entry.item);
  }

  let body = "";
  for (const [dt, list] of groups.entries()) {
    body += `<div class="rc-date">${esc(rcShortDate(dt))}</div><div class="list">`;
    for (const it of list) {
      const id = Number(it.id) || 0;
      const done = it.state === "paid" || it.state === "partial" || it.state === "skipped";
      body += `<div class="li rc-month-row ${done ? "rc-done" : ""}" data-rc="${id}">
        <span class="rc-ico" aria-hidden="true">${kindEmoji(it.kind)}</span>
        <span class="rc-name"><span class="t">${esc(it.name)}</span></span>
        <span class="num rc-amt">${rcDisplayAmt(it)}</span>
        <span class="rc-st">${rcChip(it)}</span>
      </div>`;
    }
    body += `</div>`;
  }

  return `<section class="card">
    <h2>This month</h2>
    ${body}
  </section>`;
}

function rcAllItemsSection(filtered) {
  const active = filtered.filter(it => it.status === "active");
  const paused = filtered.filter(it => it.status === "paused");
  const ordered = [...active, ...paused];

  if (!ordered.length) {
    return `<section class="card">
      <h2>All items</h2>
      <div class="empty">
        No recurring payments yet. They'll appear after the next sync.
        <div style="margin-top:14px"><button type="button" class="btn primary" id="rc-empty-add">${ICON.plus}Add</button></div>
      </div>
    </section>`;
  }

  const tableRows = ordered.map(it => {
    const id = Number(it.id) || 0;
    const isPaused = it.status === "paused";
    const newBadge = it.is_new ? ` <span class="pill rc-new">New</span>` : "";
    const warnBadge = rcWarnHtml(it);
    const lp = it.last_paid?.on
      ? `${esc(rcShortDate(it.last_paid.on))}${it.last_paid.amount != null ? " · " + money(it.last_paid.amount) : ""}`
      : "—";
    return `<tr class="${isPaused ? "rc-dim" : ""}" data-rc="${id}">
      <td class="rc-td-name"><span class="rc-ico" aria-hidden="true">${kindEmoji(it.kind)}</span><span class="rc-name-txt">${esc(it.name)}</span>${newBadge}${warnBadge}</td>
      <td>${esc(rcKindLabel(it.kind))}</td>
      <td class="num">${rcDisplayAmt(it)}</td>
      <td class="small">${esc(rcRowDue(it) || "—")}</td>
      <td class="small">${esc(rcMethodLabel(it.pay_method))}</td>
      <td>${rcChip(it)}</td>
      <td class="small num">${lp}</td>
    </tr>`;
  }).join("");

  const mobileCards = ordered.map(it => {
    const id = Number(it.id) || 0;
    const isPaused = it.status === "paused";
    const newBadge = it.is_new ? ` <span class="pill rc-new">New</span>` : "";
    const warnBadge = rcWarnHtml(it);
    const lp = it.last_paid?.on
      ? `Last paid ${esc(rcShortDate(it.last_paid.on))}${it.last_paid.amount != null ? " (" + money(it.last_paid.amount) + ")" : ""}`
      : "";
    return `<div class="rc-item ${isPaused ? "rc-dim" : ""}" data-rc="${id}">
      <div class="row">
        <span class="rc-ico" aria-hidden="true">${kindEmoji(it.kind)}</span>
        <span class="rc-name"><span class="t">${esc(it.name)}</span>${newBadge}</span>
        <span class="num rc-amt">${rcDisplayAmt(it)}</span>
      </div>
      ${warnBadge ? `<div style="margin-top:6px">${warnBadge}</div>` : ""}
      <div class="row wrap rc-item-meta">
        <span class="small muted">${esc(rcKindLabel(it.kind))} · ${esc(rcRowDue(it) || "—")}</span>
        <span class="right">${rcChip(it)}</span>
      </div>
      ${lp ? `<div class="small faint" style="margin-top:4px">${lp}</div>` : ""}
    </div>`;
  }).join("");

  return `<section class="card">
    <h2>All items</h2>
    <div class="rc-table-wrap">
      <table class="rc-table">
        <thead>
          <tr>
            <th>Name</th>
            <th>Kind</th>
            <th>Amount</th>
            <th>Due</th>
            <th>Method</th>
            <th>Status</th>
            <th>Last paid</th>
          </tr>
        </thead>
        <tbody>${tableRows}</tbody>
      </table>
    </div>
    <div class="stack rc-cards">${mobileCards}</div>
  </section>`;
}

async function viewRecurring(r) {
  const req = r || route();
  const f = RC.filters.some(([v]) => v === req.q.get("f")) ? req.q.get("f") : "all";
  const actions = rcActionsBar(f);

  shell("recurring", `Recurring <span class="c-purple">payments</span>`, actions, '<div class="empty">Loading…</div>');

  const [listData, sumData] = await Promise.all([
    api("/api/recurring?status=active,suggested,paused"),
    api("/api/recurring/summary"),
  ]);
  S.recur = sumData;

  const items = listData?.items || [];
  const suggestions = items.filter(it => it.status === "suggested");
  const nonSugg = items.filter(it => it.status !== "suggested");
  const filtered = rcFilterItems(nonSugg, f);
  const activeFiltered = filtered.filter(it => it.status === "active");

  let html = `<div class="stack">`;
  if (suggestions.length) {
    html += `<div id="rc-sugg" class="stack">
      <h2 class="head">Looks recurring</h2>
      ${suggestions.map(rcSuggestionCard).join("")}
    </div>`;
  }
  html += rcThisMonthSection(activeFiltered);
  html += rcAllItemsSection(filtered);
  html += `<label class="row small muted rc-notify"><input type="checkbox" id="rc-notify" ${sumData?.notify ? "checked" : ""}>
    <span>Mac notification when a payment is due soon or overdue</span></label>`;
  html += `</div>`;

  shell("recurring", `Recurring <span class="c-purple">payments</span>`, actions, html);

  const main = $("main");
  if (!main) return;

  $$("[data-rc-f]", main).forEach(btn => {
    btn.onclick = () => {
      location.hash = "#/recurring?f=" + encodeURIComponent(btn.dataset.rcF);
    };
  });

  const addBtn = $("#rc-add", main);
  if (addBtn) addBtn.onclick = () => addRecurringSheet();
  const emptyAddBtn = $("#rc-empty-add", main);
  if (emptyAddBtn) emptyAddBtn.onclick = () => addRecurringSheet();

  const notifyBox = $("#rc-notify", main);
  if (notifyBox) {
    notifyBox.onchange = () => act(() => api("/api/setup/settings", { method: "POST", body: { recurring_notify: notifyBox.checked } }),
      notifyBox.checked ? "Notifications on" : "Notifications off").catch(() => { notifyBox.checked = !notifyBox.checked; });
  }

  const rescanBtn = $("#rc-rescan", main);
  if (rescanBtn) {
    rescanBtn.onclick = () => busy(rescanBtn, async () => {
      await act(() => api("/api/recurring/rescan", { method: "POST" }), "Re-reading bills and reminders in the background");
    });
  }

  $$("[data-sugg-confirm]", main).forEach(btn => {
    btn.onclick = () => busy(btn, async () => {
      const id = +btn.dataset.suggConfirm;
      const card = btn.closest(".rc-sugg");
      const name = $('[data-sf="name"]', card).value.trim();
      if (!name) return toast("Please enter a name", true);
      const category = $('[data-sf="category"]', card).value;
      const amtRaw = $('[data-sf="amount"]', card).value.trim();
      const dueRaw = $('[data-sf="due_day"]', card).value.trim();
      const endRaw = $('[data-sf="due_window_end"]', card).value.trim();
      const payee = $('[data-sf="payee"]', card).value.trim();
      const shareEl = $('[data-sf="share_pct"]', card);
      const shareRaw = shareEl ? shareEl.value.trim() : "";
      const isRent = !!shareEl;
      if (isRent && !payee && !card.querySelector(".chips .chip")) return toast("Add who you pay rent to", true);
      if (isRent && amtRaw === "") return toast("Add the monthly rent amount", true);

      const patch = {
        name,
        category,
        amount: amtRaw === "" ? null : Number(amtRaw),
        due_day: dueRaw === "" ? null : Number(dueRaw),
        due_window_end: endRaw === "" ? null : Number(endRaw),
        status: "active",
      };
      if (payee) patch.payee = payee;  // sent with the accept so the server checks rent has a payee
      if (shareRaw !== "") patch.share_pct = Number(shareRaw);
      await act(() => api(`/api/recurring/${id}`, { method: "PATCH", body: patch }), "Added to recurring");
      render();
    });
  });

  $$("[data-sugg-edit]", main).forEach(btn => {
    btn.onclick = () => rcOpen(+btn.dataset.suggEdit);
  });

  $$("[data-sugg-dismiss]", main).forEach(btn => {
    btn.onclick = () => busy(btn, async () => {
      const id = +btn.dataset.suggDismiss;
      await act(() => api(`/api/recurring/${id}`, { method: "PATCH", body: { status: "dismissed" } }), "Won't suggest this again");
      render();
    });
  });

  $$("[data-rc]", main).forEach(el => {
    el.tabIndex = 0;
    el.setAttribute("role", "button");
    el.onclick = () => rcOpen(+el.dataset.rc);
    el.onkeydown = e => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        rcOpen(+el.dataset.rc);
      }
    };
  });

  if (req.q.get("review")) {
    const suggEl = $("#rc-sugg", main);
    if (suggEl) suggEl.scrollIntoView({ behavior: "smooth", block: "start" });
  }

  const openId = Number(req.q.get("open"));
  if (openId > 0) {
    history.replaceState(null, "", "#/recurring" + (f !== "all" ? "?f=" + encodeURIComponent(f) : ""));
    S.lastHash = location.hash;
    rcOpen(openId);
  }
}

function rcCadenceFields(cadence, dueDay, everyDays, winEnd) {
  const cad = cadence || "monthly";
  const dd = dueDay != null ? String(dueDay) : "";
  const ed = everyDays != null ? String(everyDays) : "";
  const we = winEnd != null ? String(winEnd) : "";
  return `
    <div class="field">
      <label>Cadence</label>
      <select class="input" data-f="cadence">
        <option value="monthly" ${cad === "monthly" ? "selected" : ""}>Monthly</option>
        <option value="yearly" ${cad === "yearly" ? "selected" : ""}>Yearly</option>
        <option value="days" ${cad === "days" ? "selected" : ""}>Every N days</option>
      </select>
    </div>
    <div class="grid g2 rc-cad-sub">
      <div class="field ${cad === "days" ? "hidden" : ""}" data-cad-monthly>
        <label>Due day (1–31)</label>
        <input class="input num" type="number" min="1" max="31" data-f="due_day" value="${esc(dd)}" placeholder="e.g. 5">
      </div>
      <div class="field ${cad === "days" ? "hidden" : ""}" data-cad-win>
        <label>Window end (optional)</label>
        <input class="input num" type="number" min="1" max="31" data-f="due_window_end" value="${esc(we)}" placeholder="e.g. 5">
      </div>
      <div class="field ${cad !== "days" ? "hidden" : ""}" data-cad-days>
        <label>Every N days</label>
        <input class="input num" type="number" min="1" max="400" data-f="every_days" value="${esc(ed)}" placeholder="e.g. 84">
      </div>
    </div>`;
}

function rcBindCadenceToggle(el) {
  const sel = $('[data-f="cadence"]', el);
  if (!sel) return;
  const sync = () => {
    const isDays = sel.value === "days";
    $("[data-cad-monthly]", el)?.classList.toggle("hidden", isDays);
    $("[data-cad-win]", el)?.classList.toggle("hidden", isDays);
    $("[data-cad-days]", el)?.classList.toggle("hidden", !isDays);
  };
  sel.onchange = sync;
  sync();
}

/* Open the drawer from a click; a failed load (deleted item, network) shows a toast instead of failing silently. */
function rcOpen(id) {
  openRecurring(id).catch(e => toast(e?.message || "Could not open this item", true));
}

async function openRecurring(id) {
  const item = await api(`/api/recurring/${Number(id)}`);
  const amtStr = item.amount !== null && item.amount !== undefined ? rupees(item.amount) : "";
  const remindStr = item.remind_days != null ? String(item.remind_days) : "3";
  const isManual = item.source === "manual";
  const isPaused = item.status === "paused";
  const isEnded = item.status === "ended" || item.status === "dismissed";

  const payees = item.payees || [];
  const payeesHtml = payees.length
    ? `<div class="list">${payees.map(p => {
      const closed = p.active === 0 || !!p.until;
      const dates = [
        p.since ? `since ${rcShortDate(p.since)}` : "",
        p.until ? `until ${rcShortDate(p.until)}` : "",
      ].filter(Boolean).join(" · ");
      return `<div class="li rc-payee-row ${closed ? "rc-dim" : ""}">
        <div style="flex:1;min-width:0">
          <div class="t">${esc(p.label || p.merchant_key)}</div>
          <div class="s">${esc(p.merchant_key)}${dates ? " · " + esc(dates) : ""}</div>
        </div>
        ${closed ? `<span class="pill">Old</span>` : `<span class="pill good">Active</span>`}
      </div>`;
    }).join("")}</div>`
    : `<div class="small muted">No payees linked yet.</div>`;

  const cycles = [...(item.cycles || [])].sort((a, b) => String(b.due_on || "").localeCompare(String(a.due_on || "")));
  const cyclesHtml = cycles.length
    ? `<div class="list">${cycles.map(c => {
      const st = c.status || "upcoming";
      const isOpen = st === "upcoming" || st === "due_soon" || st === "overdue";
      const canUndo = (st === "paid" || st === "skipped") && !c.paid_txn;
      const dueStr = esc(c.due_on || "");
      const paidInfo = c.paid_on
        ? `paid on ${esc(rcShortDate(c.paid_on))}${c.paid_amount != null ? " (" + money(c.paid_amount) + ")" : ""}`
        : "";
      return `<div class="li rc-cycle-row">
        <div style="flex:1;min-width:0">
          <div class="row wrap">
            <b>${esc(rcShortDate(c.due_on))}</b>
            <span class="num">${c.amount != null ? money(c.amount) : "varies"}</span>
            ${rcChip({ state: st, pay_method: item.pay_method })}
          </div>
          ${paidInfo ? `<div class="s">${paidInfo}</div>` : ""}
          ${c.note ? `<div class="s">${esc(c.note)}</div>` : ""}
        </div>
        <div class="row wrap">
          ${c.paid_txn ? `<button type="button" class="btn ghost sm" data-view-txn="${Number(c.paid_txn)}">View payment</button>` : ""}
          ${isOpen ? `<button type="button" class="btn sm lime" data-cyc-paid="${dueStr}">Mark paid</button>
            <button type="button" class="btn ghost sm" data-cyc-skip="${dueStr}">Skip</button>` : ""}
          ${canUndo ? `<button type="button" class="btn ghost sm" data-cyc-undo="${dueStr}">Undo</button>` : ""}
        </div>
      </div>`;
    }).join("")}</div>`
    : `<div class="small muted">No cycles recorded yet.</div>`;

  const signals = item.signals || [];
  const txns = item.txns || [];
  let evidenceHtml = "";
  if (signals.length) {
    evidenceHtml += `<div class="list">${signals.map(s => `<div class="li rc-ev-row">
      <div style="flex:1;min-width:0">
        <div class="t">${esc(s.subject || s.detail || s.kind || "Email signal")}</div>
        ${s.subject && s.detail ? `<div class="s">${esc(s.detail)}</div>` : ""}
      </div>
      <div class="small muted right">${esc(rcShortDate(s.at))}</div>
    </div>`).join("")}</div>`;
  }
  if (txns.length) {
    evidenceHtml += `<div class="list" style="margin-top:8px">${txns.map(t => `<div class="li rc-ev-row" data-view-txn="${Number(t.id)}">
      <div style="flex:1;min-width:0">
        <div class="t">${esc(t.merchant || "Payment")}</div>
        <div class="s">${esc(rcShortDate(t.occurred_at))}</div>
      </div>
      <div class="num right">${money(t.amount)}</div>
    </div>`).join("")}</div>`;
  }
  if (!evidenceHtml) {
    evidenceHtml = `<div class="small muted">No emails or payments linked yet.</div>`;
  }

  const headDue = dueText(item);
  sheet(`
    <div class="row wrap" style="margin-bottom:14px">
      <h3 style="margin:0">${esc(item.name)}</h3>
      ${rcChip(item)}
      ${headDue ? `<span class="small muted">${esc(headDue)}</span>` : ""}
    </div>
    ${item.warning ? `<div class="alert" style="margin-bottom:14px">${esc(item.warning)}</div>` : ""}
    ${(item.reissue || []).map(r => `<div class="alert" style="margin-bottom:14px">
      Card reissued? ${esc(r.reason)}.
      <button type="button" class="btn sm" data-reissue-keep="${Number(r.new_id)}" data-reissue-old="${Number(r.old_id)}">Merge ${esc(r.old_name)} into ${esc(r.new_name)}</button>
    </div>`).join("")}
    ${(item.addons || []).length ? `<div class="small muted" style="margin-bottom:14px">Add-on charges (not part of the plan): ${item.addons.map(a => `₹${esc(rupees(a.amount))} on ${esc(a.on)}`).join(", ")}</div>` : ""}
    <div class="stack">
      <section class="card">
        <h2>Details</h2>
        <div class="stack">
          <div class="field">
            <label>Name</label>
            <input class="input" data-f="name" value="${esc(item.name || "")}">
          </div>
          <div class="grid g2">
            <div class="field">
              <label>Kind</label>
              <select class="input" data-f="kind">${rcKindOptions(item.kind || "subscription")}</select>
            </div>
            <div class="field">
              <label>Category</label>
              <select class="input" data-f="category">${rcCatOptions(item.category || "Other")}</select>
            </div>
          </div>
          <div class="grid g2">
            <div class="field">
              <label>Amount (₹, blank = varies)</label>
              <input class="input num" type="number" step="0.01" min="0" data-f="amount" value="${esc(amtStr)}" placeholder="Varies">
            </div>
            <div class="field">
              <label>Payment method</label>
              <select class="input" data-f="pay_method">${rcMethodOptions(item.pay_method)}</select>
            </div>
          </div>
          ${rcCadenceFields(item.cadence, item.due_day, item.every_days, item.due_window_end)}
          <div class="grid g2">
            <div class="field">
              <label>Remind days ahead</label>
              <input class="input num" type="number" min="0" max="30" data-f="remind_days" value="${esc(remindStr)}">
            </div>
            <div class="field">
              <label>Note</label>
              <input class="input" data-f="note" value="${esc(item.note || "")}" placeholder="Optional note">
            </div>
          </div>
          <div class="row">
            <button type="button" class="btn primary" id="rc-save">Save</button>
          </div>
        </div>
      </section>

      <section class="card">
        <h2>Payees</h2>
        <div class="stack">
          ${payeesHtml}
          <div class="field">
            <label>Landlord changed? New payee</label>
            <input class="input" id="rc-new-payee" placeholder="Payee name or UPI ID">
          </div>
          <label class="row small" style="cursor:pointer">
            <input type="checkbox" id="rc-rep-payee" ${item.kind === "rent" ? "checked" : ""}>
            <span>Replace the current payee</span>
          </label>
          <div class="row">
            <button type="button" class="btn" id="rc-add-payee">Add payee</button>
          </div>
        </div>
      </section>

      <section class="card">
        <h2>History</h2>
        ${cyclesHtml}
      </section>

      <section class="card">
        <h2>Evidence</h2>
        ${evidenceHtml}
      </section>

      <div class="row wrap">
        ${!isEnded ? `<button type="button" class="btn" id="rc-pause">${isPaused ? "Resume" : "Pause"}</button>
          <button type="button" class="btn danger" id="rc-end">End</button>` : ""}
        ${isManual ? `<button type="button" class="btn danger" id="rc-del">Delete</button>` : ""}
        <button type="button" class="btn right" data-close>Done</button>
      </div>
    </div>
  `, el => {
    el.classList.add("rc-full");
    rcBindCadenceToggle(el);
    S.afterSheet = render;

    const markDirtyAndReopen = async () => {
      S.sheetDirty = true;
      await openRecurring(item.id);
      S.sheetDirty = true;
    };

    $("#rc-save", el).onclick = () => busy($("#rc-save", el), async () => {
      const name = $('[data-f="name"]', el).value.trim();
      if (!name) return toast("Name cannot be empty", true);
      const kind = $('[data-f="kind"]', el).value;
      const category = $('[data-f="category"]', el).value;
      const amtRaw = $('[data-f="amount"]', el).value.trim();
      const amount = amtRaw === "" ? null : Number(amtRaw);
      const payMethod = $('[data-f="pay_method"]', el).value || null;
      const cadence = $('[data-f="cadence"]', el).value;
      const dueRaw = $('[data-f="due_day"]', el).value.trim();
      const winRaw = $('[data-f="due_window_end"]', el).value.trim();
      const everyRaw = $('[data-f="every_days"]', el).value.trim();
      const remRaw = $('[data-f="remind_days"]', el).value.trim();
      const note = $('[data-f="note"]', el).value;

      const next = {
        name,
        kind,
        category,
        amount,
        pay_method: payMethod,
        cadence,
        due_day: cadence === "days" ? null : (dueRaw === "" ? null : Number(dueRaw)),
        due_window_end: cadence === "days" ? null : (winRaw === "" ? null : Number(winRaw)),
        every_days: cadence === "days" ? (everyRaw === "" ? null : Number(everyRaw)) : null,
        remind_days: remRaw === "" ? 3 : Number(remRaw),
        note,
      };

      const origAmt = item.amount !== null && item.amount !== undefined ? Number(rupees(item.amount)) : null;
      const orig = {
        name: item.name || "",
        kind: item.kind || "subscription",
        category: item.category || "Other",
        amount: origAmt,
        pay_method: item.pay_method || null,
        cadence: item.cadence || "monthly",
        due_day: item.due_day ?? null,
        due_window_end: item.due_window_end ?? null,
        every_days: item.every_days ?? null,
        remind_days: item.remind_days ?? 3,
        note: item.note || "",
      };

      const patch = {};
      for (const k of Object.keys(next)) {
        if (next[k] !== orig[k]) patch[k] = next[k];
      }
      if (!Object.keys(patch).length) return toast("No changes");

      await act(() => api(`/api/recurring/${item.id}`, { method: "PATCH", body: patch }), "Saved");
      await markDirtyAndReopen();
    });

    $("#rc-add-payee", el).onclick = () => busy($("#rc-add-payee", el), async () => {
      const val = $("#rc-new-payee", el).value.trim();
      if (!val) return toast("Enter a payee name or UPI ID", true);
      const replace = $("#rc-rep-payee", el).checked;
      await act(() => api(`/api/recurring/${item.id}/payees`, {
        method: "POST",
        body: { merchant_key: val, label: val, replace },
      }), "Payee updated");
      await markDirtyAndReopen();
    });

    $$("[data-cyc-paid]", el).forEach(btn => {
      btn.onclick = () => busy(btn, async () => {
        const dueOn = btn.dataset.cycPaid;
        const base = `/api/recurring/${item.id}/cycles/${encodeURIComponent(dueOn)}`;
        // "Did you pay?": show likely payments first, then ask for the real date (never today's click by default).
        const info = await api(`${base}/candidates`);
        const body = { status: "paid", note: "Paid outside the app" };
        const best = (info.candidates || [])[0];
        if (best && confirm(`Looks like ₹${rupees(best.amount)} to ${best.merchant || "this payee"} on ${best.date}. Link that payment?`)) {
          body.txn_id = best.id;
        } else {
          const picked = prompt("When did you pay? (YYYY-MM-DD)", info.default_paid_on || dueOn);
          if (picked === null) return;
          if (picked.trim()) body.paid_on = picked.trim();
          if (info.too_early_days) {
            if (!confirm(`This bill is due in ${info.too_early_days} days. Mark it paid anyway?`)) return;
            body.force = true;
          }
        }
        await act(() => api(base, { method: "POST", body }), "Marked paid");
        await markDirtyAndReopen();
      });
    });

    $$("[data-cyc-skip]", el).forEach(btn => {
      btn.onclick = () => busy(btn, async () => {
        const dueOn = btn.dataset.cycSkip;
        await act(() => api(`/api/recurring/${item.id}/cycles/${encodeURIComponent(dueOn)}`, {
          method: "POST",
          body: { status: "skipped" },
        }), "Cycle skipped");
        await markDirtyAndReopen();
      });
    });

    $$("[data-cyc-undo]", el).forEach(btn => {
      btn.onclick = () => busy(btn, async () => {
        const dueOn = btn.dataset.cycUndo;
        await act(() => api(`/api/recurring/${item.id}/cycles/${encodeURIComponent(dueOn)}`, {
          method: "POST",
          body: { status: "open" },
        }), "Reopened cycle");
        await markDirtyAndReopen();
      });
    });

    $$("[data-reissue-keep]", el).forEach(btn => {
      btn.onclick = () => busy(btn, async () => {
        if (!confirm("Merge the old card into the new one? Its statements and payments move over.")) return;
        await act(() => api(`/api/recurring/${Number(btn.dataset.reissueKeep)}/merge`, {
          method: "POST",
          body: { other_id: Number(btn.dataset.reissueOld) },
        }), "Cards merged");
        await markDirtyAndReopen();
      });
    });

    $$("[data-view-txn]", el).forEach(btn => {
      btn.onclick = () => {
        const tid = Number(btn.dataset.viewTxn);
        if (tid > 0 && typeof nbTxnSheet === "function") nbTxnSheet(tid);
      };
    });

    const pauseBtn = $("#rc-pause", el);
    if (pauseBtn) {
      pauseBtn.onclick = () => busy(pauseBtn, async () => {
        const nextStatus = isPaused ? "active" : "paused";
        await act(() => api(`/api/recurring/${item.id}`, { method: "PATCH", body: { status: nextStatus } }), isPaused ? "Resumed" : "Paused");
        await markDirtyAndReopen();
      });
    }

    const endBtn = $("#rc-end", el);
    if (endBtn) {
      endBtn.onclick = () => {
        if (!confirm(`End "${item.name}"? Future cycles won't be tracked.`)) return;
        busy(endBtn, async () => {
          await act(() => api(`/api/recurring/${item.id}`, { method: "PATCH", body: { status: "ended" } }), "Ended");
          S.sheetDirty = true;
          closeSheet();
        });
      };
    }

    const delBtn = $("#rc-del", el);
    if (delBtn) {
      delBtn.onclick = () => {
        if (!confirm(`Delete "${item.name}" permanently?`)) return;
        busy(delBtn, async () => {
          await act(() => api(`/api/recurring/${item.id}`, { method: "DELETE" }), "Deleted");
          S.sheetDirty = true;
          closeSheet();
        });
      };
    }
  });
}

function addRecurringSheet(prefill) {
  const pre = prefill || {};
  const kind = pre.kind === "rent" ? "rent" : (pre.kind || "subscription");
  const defaultCat = kind === "rent" ? "Rent & Home" : (kind === "card_bill" ? "Self Transfer" : (kind === "utility" ? "Bills & Utilities" : "Subscriptions"));
  const category = pre.category || defaultCat;
  const amtStr = pre.amount != null ? String(pre.amount) : "";
  const dueStr = pre.due_day != null ? String(pre.due_day) : "";
  const winStr = pre.due_window_end != null ? String(pre.due_window_end) : "";
  const everyStr = pre.every_days != null ? String(pre.every_days) : "";

  sheet(`
    <h3>Add recurring payment</h3>
    <div class="stack">
      <div class="field">
        <label>Name</label>
        <input class="input" data-f="name" value="${esc(pre.name || "")}" placeholder="e.g. Rent, Gym, Wi-Fi">
      </div>
      <div class="grid g2">
        <div class="field">
          <label>Kind</label>
          <select class="input" data-f="kind">${rcKindOptions(kind)}</select>
        </div>
        <div class="field">
          <label>Category</label>
          <select class="input" data-f="category">${rcCatOptions(category)}</select>
        </div>
      </div>
      <div class="grid g2">
        <div class="field">
          <label>Amount (₹, blank = varies)</label>
          <input class="input num" type="number" step="0.01" min="0" data-f="amount" value="${esc(amtStr)}" placeholder="e.g. 40000">
        </div>
        <div class="field">
          <label>Payment method</label>
          <select class="input" data-f="pay_method">${rcMethodOptions(pre.pay_method || "")}</select>
        </div>
      </div>
      ${rcCadenceFields(pre.cadence || "monthly", dueStr || null, everyStr || null, winStr || null)}
      <div class="field">
        <label>Payee (merchant name or UPI ID)</label>
        <input class="input" data-f="payee" value="${esc(pre.payee || "")}" placeholder="Optional — helps auto-match future payments">
      </div>
      <div class="grid g2">
        <div class="field">
          <label>Remind days ahead</label>
          <input class="input num" type="number" min="0" max="30" data-f="remind_days" value="${esc(String(pre.remind_days ?? 3))}">
        </div>
        <div class="field">
          <label>Note</label>
          <input class="input" data-f="note" value="${esc(pre.note || "")}" placeholder="Optional note">
        </div>
      </div>
      <div class="row">
        <button type="button" class="btn ghost right" data-close>Cancel</button>
        <button type="button" class="btn primary" id="rc-create">Save</button>
      </div>
    </div>
  `, el => {
    rcBindCadenceToggle(el);
    $("#rc-create", el).onclick = () => busy($("#rc-create", el), async () => {
      const name = $('[data-f="name"]', el).value.trim();
      if (!name) return toast("Please enter a name", true);
      const selKind = $('[data-f="kind"]', el).value;
      const selCat = $('[data-f="category"]', el).value;
      const amtRaw = $('[data-f="amount"]', el).value.trim();
      const payMethod = $('[data-f="pay_method"]', el).value || null;
      const cadence = $('[data-f="cadence"]', el).value;
      const dueRaw = $('[data-f="due_day"]', el).value.trim();
      const winRaw = $('[data-f="due_window_end"]', el).value.trim();
      const everyRaw = $('[data-f="every_days"]', el).value.trim();
      const payee = $('[data-f="payee"]', el).value.trim();
      const remRaw = $('[data-f="remind_days"]', el).value.trim();
      const note = $('[data-f="note"]', el).value.trim();

      if (cadence === "monthly" && !dueRaw) {
        return toast("Enter a due day (1–31) for monthly payments", true);
      }
      if (cadence === "days" && (!everyRaw || Number(everyRaw) < 1)) {
        return toast("Enter the number of days between payments", true);
      }

      const body = {
        name,
        kind: selKind,
        category: selCat,
        amount: amtRaw === "" ? null : Number(amtRaw),
        cadence,
        due_day: cadence === "days" ? null : (dueRaw === "" ? null : Number(dueRaw)),
        due_window_end: cadence === "days" ? null : (winRaw === "" ? null : Number(winRaw)),
        every_days: cadence === "days" ? Number(everyRaw) : null,
        payees: payee ? [payee] : [],
        pay_method: payMethod,
        remind_days: remRaw === "" ? 3 : Number(remRaw),
        note: note || null,
      };

      await act(() => api("/api/recurring", { method: "POST", body }), "Added");
      closeSheet();
      render();
    });
  });
}
