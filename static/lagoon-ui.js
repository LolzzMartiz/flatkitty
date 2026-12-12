/* ============================================================================================================
   LAGOON UI — the theme beyond the island.
   - Cards with depth: they fall in like leaves and settle (staggered), tilt softly under the pointer or a finger.
   - The island's life on the LEFT (a live "at home now" vignette under the nav) and on the RIGHT (wide screens: the
     sun and the tide, the Marshalls, the auto at the gate, today's outfits, island news), and as a sticky mini HUD on
     phones. Names and activities come from the 3D treehouse when it is live, else from life.js + /api/world.
   - Charts that feel alive: sea/leaf gradients, rounded bars, an animated doughnut, and live numbers (Overview and
     Nebula re-fetch every 60 s while visible and animate to the new values, via app.js liveChart()).
   Does nothing unless <html data-theme> starts with "lagoon", and cleans everything up when the theme changes.
   ============================================================================================================ */
(function () {
  "use strict";
  const html = document.documentElement;
  const on = () => (html.dataset.theme || "").startsWith("lagoon");
  const RM = (() => { try { return matchMedia("(prefers-reduced-motion: reduce)"); } catch { return null; } })();
  const reduced = () => !!(RM && RM.matches);   // one MediaQueryList, read on every pointer move without re-parsing
  const WIDE = (() => { try { return matchMedia("(min-width: 1500px)"); } catch { return null; } })();   // the right rail is shown
  const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const st = { active: false, appMo: null, timers: [], world: null, worldAt: 0, worldP: null, life: null, chars: null,
    fallHash: null, raf: 0, liveBusy: false, liveAt: 0, tiltEl: null, tallEl: null, tiltRect: null, tiltRaf: 0, tiltXY: null, off: [], chartReg: false,
    io: null, scrollT: 0, lifeAt: 0, cache: {}, chartSeen: new Set() };

  /* ---------------------------------------------------------------- lifecycle */
  function start() {
    if (st.active) return;
    st.active = true;
    registerCharts();
    const app = document.getElementById("app");
    if (app) { st.appMo = new MutationObserver(schedule); st.appMo.observe(app, { childList: true }); }
    // PERFORMANCE (item 48): every decorative CSS animation runs only while its element is on screen. Elements get
    // .lg-off when they leave the viewport (theme CSS pauses animation-play-state under it), and the whole page
    // layer pauses while the page is being scrolled (html.lg-scrolling), so scrolling never competes with ambience.
    if ("IntersectionObserver" in window) {
      st.io = new IntersectionObserver(es => es.forEach(e => e.target.classList.toggle("lg-off", !e.isIntersecting)), { rootMargin: "80px 0px" });
    }
    listen(document, "pointermove", onMove, { passive: true });
    listen(document, "pointerdown", onDown, { passive: true });
    ["pointerup", "pointercancel"].forEach(t => listen(document, t, onUp, { passive: true }));
    listen(window, "scroll", onScroll, { passive: true });
    listen(window, "resize", () => { st.tiltRect = null; st.tallEl = null; }, { passive: true });
    listen(document, "visibilitychange", () => { if (!document.hidden) { refreshLife(); if (Date.now() - st.liveAt > 60000) liveCharts(); } });
    listen(document, "click", onClick);
    listen(document, "keydown", e => { if ((e.key === "Enter" || e.key === " ") && e.target.closest && e.target.closest(".lg-mini")) { e.preventDefault(); onClick(e); } });
    listen(document, "keydown", e => { const hud = e.key === "Escape" && $("#world .w3-hud.lg-hud-open, #world .w3-hud.lg-hud-time"); if (hud) { hudMode(hud, false, false); const b = $(".lg-hud-more", hud); if (b) b.focus(); } });
    // the vignette/rail: every 30 s (the clock is minute-precise; put() leaves the DOM alone when nothing changed)
    st.timers.push(setInterval(refreshLife, 30000), setInterval(liveCharts, 60000));
    schedule();
  }
  function stop() {
    if (!st.active) return;
    st.active = false;
    if (st.appMo) st.appMo.disconnect(); st.appMo = null;
    if (st.io) st.io.disconnect(); st.io = null; watched.clear();
    st.off.forEach(f => f()); st.off = [];
    st.timers.forEach(clearInterval); st.timers = [];
    clearTimeout(st.scrollT); html.classList.remove("lg-scrolling");
    cancelAnimationFrame(st.raf); cancelAnimationFrame(st.tiltRaf);
    unregisterCharts();
    $$(".lg-vig, .lg-rail, .lg-mini, .lg-glint, .lg-phero, .lg-thali, .lg-mood, .lg-nbvig, .lg-hud-more, .lg-hud-br").forEach(n => n.remove());
    clearTimeout(hudTry); $$(".lg-hud-open, .lg-hud-time").forEach(n => n.classList.remove("lg-hud-open", "lg-hud-time"));
    $$(".lg-thali-on").forEach(n => n.classList.remove("lg-thali-on"));
    $$("[data-lg-mood]").forEach(n => { delete n.dataset.lgMood; n.classList.remove("lg-rowfall"); ["--lg-i", "--lg-rz"].forEach(p => n.style.removeProperty(p)); });
    st.thaliHash = null;
    $$(".lg-off").forEach(n => n.classList.remove("lg-off"));
    $$("[data-lg-obj]").forEach(n => delete n.dataset.lgObj);
    $$(".lg-fall, .lg-tilt, .lg-tilting, .lg-feature, .lg-pcard, .lg-bar").forEach(n => {
      n.classList.remove("lg-fall", "lg-tilt", "lg-tilting", "lg-press", "lg-feature", "lg-pcard", "lg-bar");
      ["--lg-i", "--lg-rz", "--pc", "transform"].forEach(p => n.style.removeProperty(p));
    });
    st.fallHash = null; st.tiltEl = null; st.tallEl = null; st.cache = {};
  }
  function listen(t, type, fn, opt) { t.addEventListener(type, fn, opt); st.off.push(() => t.removeEventListener(type, fn, opt)); }

  function schedule() { cancelAnimationFrame(st.raf); st.raf = requestAnimationFrame(decorate); }
  function onScroll() {
    onUp(); st.tiltRect = null;
    if (!html.classList.contains("lg-scrolling")) html.classList.add("lg-scrolling");
    clearTimeout(st.scrollT); st.scrollT = setTimeout(() => html.classList.remove("lg-scrolling"), 180);
  }
  const watched = new Set();
  const watch = el => { if (st.io && el && !watched.has(el)) { watched.add(el); st.io.observe(el); } };
  function prune() { watched.forEach(el => { if (!el.isConnected) { if (st.io) st.io.unobserve(el); watched.delete(el); } }); }

  /* ---------------------------------------------------------------- after every page draw */
  // What each tile below the island IS in the world (item 44): the umbrella of who spent what, the tide of daily spend,
  // the woven thali mat of categories, the jar shelf of top merchants, the coloured-glass door of each flatmate.
  const OBJ = [[/who spent|at a glance/, "umbrella"], [/daily spend|last 6 months|money in|trend/, "tide"], [/by category|where it went/, "thali"],
    [/top merchants|merchants|payees/, "jars"]];
  function decorate() {
    if (!on()) return;
    const main = $("main"), shell = $(".shell");
    if (!main || !shell) return;
    prune();   // a redraw replaced the cards: stop observing the old ones
    personHero(); thaliFromChart();   // before the card pass, so the hero falls in with the other cards
    const cards =$$("main .card:not(.world-card), main .panel").filter(c => !c.closest(".world-card"));
    // the falling-card entrance: once per page (not on a redraw of the same page), and only when cards exist
    const hash = location.hash || "#/";
    const fall = cards.length && st.fallHash !== hash && !reduced();
    if (cards.length) st.fallHash = hash;
    // READ everything first (one layout), then WRITE (no read-after-write thrash inside the loop)
    const vh = innerHeight + 40;
    const info = cards.map(c => {
      const h2 = $("h2", c), t = h2 ? h2.textContent.trim().toLowerCase() : "", ico = $(".ico, .avatar", c);
      return { c, t, ico, pc: ico && ico.style.backgroundColor, seen: fall ? c.getBoundingClientRect().top < vh : false };
    });
    let i = 0;
    info.forEach(({ c, t, ico, pc, seen }) => {
      if (fall && i < 10 && seen) {   // at most 10 cards fall (the rest are below the fold and just appear)
        c.style.setProperty("--lg-i", i);
        c.style.setProperty("--lg-rz", `${((i * 37) % 7) - 3}deg`);
        c.classList.add("lg-fall"); i++;
        c.addEventListener("animationend", function done(e) { if (e.target === c) { c.classList.remove("lg-fall"); c.removeEventListener("animationend", done); } });
      }
      if (c.classList.contains("card")) c.classList.add("lg-tilt");
      if (/who spent|at a glance|by category|where it went|daily spend|last 6 months|money in|top merchants/.test(t)) c.classList.add("lg-feature");
      const o = OBJ.find(([re]) => re.test(t));
      if (o) c.dataset.lgObj = o[1];
      if ((c.classList.contains("person") || c.classList.contains("pcard")) && ico) {
        c.classList.add("lg-pcard"); c.dataset.lgObj = "door"; c.style.setProperty("--pc", pc || "var(--mint)");
      }
      if (c.classList.contains("panel")) c.dataset.lgObj = c.dataset.lgObj || "lagoon";
      watch(c);
    });
    // Nebula's "where it went" bars grow in like the tide
    $$("main .li[data-cat]").forEach((li, k) => {
      const bar = $('div[style*="height:6px"] > div', li);
      if (bar) { bar.classList.add("lg-bar"); bar.style.setProperty("--lg-i", k); }
    });
    // the island on the left, the right and (phones) on top — new nodes are filled at once from the last drawing,
    // so a page redraw never flashes them empty and never waits on a refresh
    // REMOVED at the owner's request (22 Nov): the left "At home now" panel (time, scene, what everyone is doing), the right
    // rail (time, Marshalls, today's outfits) and their phone mini bar. Do not bring them back.
    $$(".lg-vig, .lg-rail, .lg-mini").forEach(n => n.parentNode && n.parentNode.removeChild(n));
    // Nebula: the hero's empty lagoon below the numbers gets a little live island (the same people, from the same moment)
    const nbMain = /^#\/nebula/.test(hash) ? $("main .g-hero > .panel.hero > .hero-main") : null;
    let nbNew = false;
    void nbMain;   // Nebula's little island vignette was part of the shelved 3D world (archive/little-flat-3d-2026-11-22)
    [$(".lg-vig"), $(".lg-mini"), $(".lg-nbvig"), $(".ticker"), $(".side"), ...$$(".lg-rail > .lg-rcard")].forEach(watch);
    phoneHud(0);
    if (Date.now() - st.lifeAt > 15000 || !st.cache.vig || nbNew) refreshLife();   // throttled (page redraws reuse a fresh drawing); a first Nebula island draws at once
    moodRows(fall);
  }

  /* ---------------------------------------------------------------- a person's page: who they are, what they're doing
     #/people/:id gets a hero: their big animated avatar (FSIcons.avatar, the same character as everywhere else) floating
     on a ring in the lagoon, what they are doing right now (the live treehouse, else life.js + /api/world: "Ravi: flipping
     dosas"), where in the flat, and their balance gem. Statement rows fall in like leaves, each with a feeling. */
  const appS = () => (typeof S !== "undefined" ? S : {});   // app.js's top-level state (classic script, shared global)
  const ROOM = [[/^bed_?|^br\d/, "in the bedroom"], [/^stove|^fridge/, "in the kitchen"], [/^shower|^bath/, "in the bathroom"],
    [/^fbal|^lookout|^front/, "out on the balcony"], [/^sofa|^pouf|^hall|^dance|^chair|^table/, "in the hall"], [/^desk/, "at the desk"],
    [/^mandir/, "at the mandir"], [/^door/, "at the door"], [/^washer|^util/, "by the washing machine"]];
  const roomOf = act => { const p = act && act.place, s = String((p && typeof p === "object" ? p.id || p.name || p.key : p) || ""); const r = ROOM.find(([re]) => re.test(s)); return r ? r[1] : ""; };
  /* Where someone is, from the life sim's own place (life.js PLACES → zone → PLAN room), so the status word, the
     "where" line, the sidebar and the 3D all agree. pose "away" alone is NOT "out": the bathroom is pose "away" too
     (hidden behind a closed door) but at home. Out = the front door spot (place "door"), or no activity at all.
     Words (item 2 of the R3 brief): "At home" / "In her room" / "At the office" / "Out and about". */
  const OWN_ZONE = { lala: ["br0", "bath0", "front"], sam: ["br0", "bath0", "front"], mitthu: ["br3"], yash: ["br1"], shivantika: ["br1"] };
  const ZONE_SAY = { hall: "in the hall", kitchen: "in the kitchen", util: "on the kitchen balcony", fbal: "on the main balcony", front: "on Asha's balcony",
    bath0: "in the bathroom", bath1: "in the bathroom", lookout: "up at the treehouse lookout", landing: "at the front door" };
  function whereOf(act, name, L) {
    const key = String(name || "").toLowerCase(), her = !!(L && L.PEOPLE && L.PEOPLE[key] && L.PEOPLE[key].girl);
    const pl = act && (typeof act.place === "object" ? act.place && (act.place.id || act.place.key) : act.place);
    if (!act) return { k: "out", status: "Out and about", room: "" };
    if (pl === "door") return /office|work|meeting|client/i.test(act.text || "") ? { k: "office", status: "At the office", room: "" } : { k: "out", status: "Out and about", room: "" };
    const P = L && L.PLACES && L.PLACES[pl], zone = P ? P.zone : null;
    let room = zone ? ZONE_SAY[zone] || "" : roomOf(act);
    if (zone && /^br\d/.test(zone)) {
      const own = (OWN_ZONE[key] || []).includes(zone), nm = L.PLAN && L.PLAN.rooms[zone] ? L.PLAN.rooms[zone].name : "";
      room = own ? (her ? "in her room" : "in his room") : nm ? `in ${nm}` : "in a bedroom";
      if (own) return { k: "room", status: (her ? "In her room" : "In his room") + (act.pose === "sleep" ? ", asleep" : ""), room };
    }
    return { k: "home", status: act.pose === "sleep" ? "At home, asleep" : "At home", room };
  }
  /* A sidebar-sized activity line that never needs an ellipsis: long texts keep their first clause and the room the
     sim puts them in ("hanging around, chatting with whoever's in the kitchen" → "hanging around in the kitchen"). */
  function shortLine(act, name, L) {
    const t = String((act && act.text) || "");
    if (t.length <= 52) return t;   // two sidebar lines
    const head = t.split(/,\s*|\s+—\s+|;\s*/)[0].trim(), room = whereOf(act, name, L).room;
    // add the room only when the first clause names no place of its own ("on his balcony with Ravi" stays as it is)
    const s = room && !/balcony|room|kitchen|hall|bath|desk|sofa|bed|fridge|stove|lookout|mandir|door|table|mirror|shower|washing|terrace/i.test(head) ? `${head} ${room}` : head;
    return s.length <= 52 ? s : s.slice(0, 52).replace(/\s+\S*$/, "").replace(/(\s+(on|in|at|the|with|to|a|and|of|for|her|his))+$/i, "");
  }
  function personHero() {
    const m = /^#\/people\/(\d+)/.exec(location.hash || ""), stmt = m && $("main .card.statement");
    if (!stmt || $("main .lg-phero")) return;
    const id = +m[1], A = appS(), p = (A.people || []).concat(A.me ? [A.me] : []).find(x => x && x.id === id);
    if (!p || !window.FSIcons) return;
    const host = stmt.parentElement, anchor = $(":scope > .grid", host) || stmt;
    anchor.insertAdjacentHTML("beforebegin", `<section class="card lg-phero" style="--pc:${esc(p.color || "#2f9ff0")}" aria-label="${esc(p.name)} at home" data-pid="${id}">
      <svg class="lg-phero-sea" viewBox="0 0 400 60" preserveAspectRatio="none" aria-hidden="true"><path class="w1" d="M0 30 Q25 18 50 30 T100 30 T150 30 T200 30 T250 30 T300 30 T350 30 T400 30 T450 30 T500 30 V60 H0z"/>
        <path class="w2" d="M0 40 Q25 30 50 40 T100 40 T150 40 T200 40 T250 40 T300 40 T350 40 T400 40 T450 40 T500 40 V60 H0z"/></svg>
      <div class="lg-phero-float"><span class="lg-phero-ring" aria-hidden="true"></span><span class="lg-phero-av lgi-av lgi-anim" role="img" aria-label="${esc(p.name)}">${window.FSIcons.avatar(p)}</span></div>
      <div class="lg-phero-txt">
        <small class="lg-phero-when"><span class="lg-orb"></span><span data-lg-when>At home</span></small>
        <div class="lg-phero-name">${esc(p.name)}</div>
        <p class="lg-phero-act"><span data-lg-fig></span><span><b>${esc(p.name)}:</b> <span data-lg-act>…</span></span></p>
        <p class="lg-phero-where" data-lg-where></p>
      </div>
      <span class="lg-phero-gem" data-lg-gem hidden></span>
    </section>`);
    moment().then(fillHero).catch(() => {});
  }
  function fillHero(mo) {
    const h = $("main .lg-phero"); if (!h || !mo) return;
    const id = +h.dataset.pid, A = appS(), base = (A.people || []).find(x => x.id === id) || {};
    const who = mo.people.find(x => x.id === id) || mo.people.find(x => x.name === base.name);
    const act = who && who.act, wh = whereOf(act, base.name || (who && who.name), mo.L), away = wh.k === "out" || wh.k === "office";
    const set = (sel, v) => { const n = $(sel, h); if (n && n.textContent !== v) n.textContent = v; };
    set("[data-lg-when]", `${wh.status} · ${hm(mo.now)}`);
    h.dataset.lgPlace = wh.k;
    h.classList.toggle("lg-phero-away", away);   // the live dot goes grey and still when they're not at home
    set("[data-lg-act]", act ? act.text : base.guest ? "not on the island today, maybe at the next party" : "out of the flat for now");
    // the room line repeats nothing the activity already says ("in the bathroom" · "in the bathroom" was shown twice)
    const room = wh.room && wh.k !== "room" && !(act && act.text.includes(wh.room)) ? wh.room : "";
    set("[data-lg-where]", act ? [room, mo.scene && mo.scene.title ? `the flat: ${mo.scene.title}` : ""].filter(Boolean).join(" · ") : "");
    const fig = $("[data-lg-fig]", h), key = act ? act.pose + "|" + act.text : "-";
    if (fig && fig.dataset.k !== key) { fig.dataset.k = key; fig.innerHTML = who ? figure(who, 30) : ""; }
    const row = ((mo.d && mo.d.people) || []).find(x => x.id === id), gem = $("[data-lg-gem]", h);
    if (row && gem) {
      const owes = row.outstanding > 0 && !row.is_owner, rs = v => (typeof window.money === "function" ? window.money(v) : "₹" + Math.round(v / 100));
      gem.hidden = false; gem.className = "lg-phero-gem " + (row.is_owner ? "own" : owes ? "owes" : "ok");
      const t = row.is_owner ? "Runs the flat" : owes ? `Owes ${rs(row.outstanding)}` : "All settled";
      if (gem.textContent !== t) gem.textContent = t;
    }
  }
  // each statement row's feeling: paid back → joy, covered for the flat → love, a big one → worry, shared → party, small → a happy coin
  function moodRows(fall) {
    if (!/^#\/people\/\d+/.test(location.hash || "") || !window.FSIcons) return;
    const rows = $$("main .card.statement .li:not([data-lg-mood])");
    if (!rows.length) return;
    const amt = li => { const n = $(".right .num.t", li); return n ? Math.abs(parseFloat(n.textContent.replace(/[^\d.]/g, ""))) || 0 : 0; };
    // a big one: top 20 % of this statement (at least ₹1,000), and always anything ≥ ₹10,000 (a 3-row guest page has no "top 20 %")
    const vals = rows.map(amt), sorted = [...vals].sort((a, b) => a - b), big = Math.min(10000, Math.max(1000, sorted[Math.floor(sorted.length * 0.8)] || 0));
    const vh = innerHeight + 40, tops = fall ? rows.slice(0, 14).map(li => li.getBoundingClientRect().top) : [];   // reads first
    rows.forEach((li, k) => {
      const txt = li.textContent, paid = !!$("[data-delpay]", li) || /Paid you/.test(txt), front = /Paid for/.test(txt);
      const ways = +((/split (\d+) ways/.exec(txt) || [])[1] || 1);
      const [key, say] = paid ? ["good", "paid back, yay"] : front ? ["love", "covered it for the flat"] : vals[k] >= big ? ["bad", "ouch, a big one"]
        : ways >= 3 ? ["party", `shared ${ways} ways`] : ["coin", "a small one"];
      li.dataset.lgMood = key;
      const right = $(".right", li);
      if (right) right.insertAdjacentHTML("beforebegin", `<span class="lg-mood lg-mood-${key}" role="img" aria-label="${say}" title="${say}">${window.FSIcons.icon(key)}</span>`);
      if (fall && k < 14 && tops[k] < vh && !reduced()) {
        li.classList.add("lg-rowfall"); li.style.setProperty("--lg-i", k); li.style.setProperty("--lg-rz", `${((k * 37) % 7) - 3}deg`);
        li.addEventListener("animationend", function done(e) { if (e.target === li) { li.classList.remove("lg-rowfall"); li.removeEventListener("animationend", done); } });
      }
    });
  }

  /* ---------------------------------------------------------------- "By category" as a thali
     One category (Other) is usually ~98 % of the month, so a linear bar chart shows one bar and five invisible ones.
     In Lagoon the chart becomes a steel thali: the biggest spend is the centre katori and every other category sits
     round the rim in its own katori, sized on a LOG scale (so ₹235 still shows beside ₹3 lakh), each with its drawn
     icon; beside it a legend with real amounts, shares and log-scaled bars, each a link to that category's expenses.
     The Chart.js chart stays (hidden) and keeps the data: app.js's liveChart() updates it every minute and the
     plug-in's afterUpdate redraws the thali only when the numbers changed. Technique reused: a log-scaled
     proportional-symbol (bubble) layout, as in log-scale bubble charts / d3-scale's scaleLog, done in plain CSS. */
  const CAT_ICON = { Food: "bento", Groceries: "cart", Utilities: "bulb", "Rent & Home": "house", Shopping: "bag", Transport: "auto", Other: "receipt" };
  const CAT_FOOD = { Food: "#ffb35c", Groceries: "#9be36a", Utilities: "#ffe066", "Rent & Home": "#d79b62", Shopping: "#ff8fc0", Transport: "#7fd6ff", Other: "#c9b8ff" };
  function thaliFromChart() {
    const cv = document.getElementById("ch-cats"), ch = cv && window.Chart && window.Chart.getChart(cv);
    if (ch) renderThali(ch);
  }
  function renderThali(ch) {
    if (!on() || !window.FSIcons) return;
    const cv = ch.canvas, card = cv && cv.closest(".card"), box = cv && cv.closest(".chart-box");
    if (!card || !box) return;
    const labels = ch.data.labels || [], data = ((ch.data.datasets || [])[0] || {}).data || [];
    const cats = labels.map((l, i) => { const name = String(l).replace(/^[^A-Za-z]+/, "").trim() || "Other", e = String(l).trim().split(" ")[0];
      return { name, v: +data[i] || 0, key: CAT_ICON[name] || window.FSIcons.forEmoji(e) || "sparkle", food: CAT_FOOD[name] || "#9fe7ff" }; })
      .filter(c => c.v > 0).sort((a, b) => b.v - a.v);
    const sig = JSON.stringify(cats.map(c => [c.name, c.v]));
    let el = $(":scope > .lg-thali", card);
    if (el && el.dataset.sig === sig) return;
    if (!el) { el = document.createElement("div"); el.className = "lg-thali"; box.after(el); }
    card.classList.add("lg-thali-on");
    el.dataset.sig = sig;
    const hash = location.hash || "#/", first = st.thaliHash !== hash && !reduced();
    st.thaliHash = hash;
    el.classList.toggle("lg-thali-in", first);
    if (!cats.length) { el.innerHTML = `<div class="empty">Nothing on the thali yet this month.</div>`; return; }
    const total = cats.reduce((s, c) => s + c.v, 0), lg = v => Math.log10(v + 1);
    const lmax = lg(cats[0].v), lmin = lg(cats[cats.length - 1].v), f = v => (lmax - lmin < 1e-6 ? 1 : (lg(v) - lmin) / (lmax - lmin));
    const rs = v => "₹" + Math.round(v).toLocaleString("en-IN");
    const pct = v => { const p = v / total * 100; return p >= 10 ? Math.round(p) + "%" : p >= 0.1 ? p.toFixed(1) + "%" : "<0.1%"; };
    const ring = cats.slice(1), n = ring.length;
    const katori = (c, i, x, y, d) => `<a class="lg-katori${i === 0 ? " mid" : ""}" href="#/expenses?cat=${encodeURIComponent(c.name)}" tabindex="-1" style="--i:${i};--x:${x.toFixed(2)}%;--y:${y.toFixed(2)}%;--d:${d.toFixed(2)}%;--food:${c.food}"
        title="${esc(c.name)}: ${rs(c.v)} (${pct(c.v)})"><span class="lg-katori-in">${window.FSIcons.icon(c.key)}</span><b>${pct(c.v)}</b></a>`;
    const bowls = [katori(cats[0], 0, 50, 50, 34)].concat(ring.map((c, k) => {
      const a = -Math.PI / 2 + (k / Math.max(n, 1)) * Math.PI * 2, d = 17 + 11 * f(c.v);
      return katori(c, k + 1, 50 + Math.cos(a) * 33.5, 50 + Math.sin(a) * 33.5, d);
    }));
    el.innerHTML = `<div class="lg-plate" aria-hidden="true"><span class="lg-plate-rim"></span>${bowls.join("")}</div>
      <div class="lg-thali-side"><ul class="lg-thali-list">${cats.map((c, i) => `<li style="--i:${i};--food:${c.food};--w:${(6 + 94 * f(c.v)).toFixed(1)}%">
        <a href="#/expenses?cat=${encodeURIComponent(c.name)}"><span class="lg-thali-ico">${window.FSIcons.icon(c.key)}</span>
          <span class="lg-thali-name">${esc(c.name)}</span><span class="lg-thali-amt num">${rs(c.v)}</span><span class="lg-thali-pct num">${pct(c.v)}</span>
          <span class="lg-thali-bar" aria-hidden="true"><i></i></span></a></li>`).join("")}</ul>
        <p class="lg-thali-note">Katoris and bars on a log scale, so small spends still show.</p></div>`;
    watch(el);
  }

  /* ---------------------------------------------------------------- tilt (pointer) and press (touch)
     Cheap by construction: the card's rect is measured ONCE when the pointer enters it (re-measured after scroll or
     resize), the tilt is written straight to style.transform (no inherited custom properties, so no style recalc of the
     card's contents or its chart canvas), and the sunlight glint is a child moved with transform. Compositor only. */
  function glint(el) {
    let g = el.querySelector(":scope > .lg-glint");
    if (!g) { g = document.createElement("i"); g.className = "lg-glint"; g.setAttribute("aria-hidden", "true"); g.appendChild(document.createElement("b")); el.appendChild(g); }
    return g.firstChild;
  }
  function setTilt(el, x, y, k, press) {
    const r = st.tiltRect || (st.tiltRect = el.getBoundingClientRect());
    const px = Math.min(1, Math.max(0, (x - r.left) / r.width)), py = Math.min(1, Math.max(0, (y - r.top) / r.height));
    el.style.transform = `perspective(900px) rotateX(${((0.5 - py) * 2 * k).toFixed(2)}deg) rotateY(${((px - 0.5) * 2 * k).toFixed(2)}deg) ${press ? "scale(.985)" : "translateY(-3px)"}`;
    glint(el).style.transform = `translate(${(px * r.width - 240).toFixed(0)}px, ${(py * r.height - 240).toFixed(0)}px)`;
  }
  function tiltTarget(t) {
    const el = t && t.closest && t.closest(".lg-tilt");
    if (!el || el.classList.contains("lg-fall")) return null;
    if (el === st.tiltEl) return el;
    if (el === st.tallEl) return null;   // a long list already measured: no layout read on every move over it
    st.tiltRect = el.getBoundingClientRect();   // one read, on entering a card
    if (st.tiltRect.height > 480) { st.tallEl = el; return null; }   // long lists stay put
    return el;
  }
  function onMove(e) {
    if (e.pointerType === "touch" || reduced()) return;
    const el = tiltTarget(e.target);
    if (st.tiltEl && st.tiltEl !== el) release(st.tiltEl);
    st.tiltEl = el;
    if (!el) { st.tiltRect = null; return; }
    st.tiltXY = [e.clientX, e.clientY];
    if (!st.tiltRaf) st.tiltRaf = requestAnimationFrame(() => {   // at most one write per frame
      st.tiltRaf = 0;
      if (st.tiltEl !== el || !st.tiltXY) return;
      el.classList.add("lg-tilting"); setTilt(el, st.tiltXY[0], st.tiltXY[1], 5);
    });
  }
  function onDown(e) {
    if (e.pointerType !== "touch" || reduced()) return;
    const el = tiltTarget(e.target);
    if (!el) return;
    st.tiltEl = el; el.classList.add("lg-tilting", "lg-press"); setTilt(el, e.clientX, e.clientY, 3, true);
  }
  function onUp() { if (st.tiltEl) { cancelAnimationFrame(st.tiltRaf); st.tiltRaf = 0; release(st.tiltEl); st.tiltEl = null; st.tiltRect = null; } }
  function release(el) { el.classList.remove("lg-tilting", "lg-press"); el.style.removeProperty("transform"); }

  /* ---------------------------------------------------------------- phone HUD over the 3D island (R3 item 1)
     Stages under 640 px keep ONE row over the world: View, Inside, the scene pill, the clock, and a ⋯ menu. Zoom
     (pinch does it), the picture-quality chip and the hour slider live behind ⋯; tapping the clock opens the slider
     alone. All of it is CSS on classes set here (.lg-hud-open / .lg-hud-time), so world3d.js and look3d.js keep their
     own buttons and handlers untouched, and the desktop HUD never sees the ⋯ button (hidden over 640 px).
     Pattern reused: the WAI-ARIA APG "disclosure" (menu button) pattern: a real <button> with aria-expanded and
     aria-controls, Escape closes, focus stays on the button. world3d's ResizeObserver on .w3-hud re-reads its height
     when the menu opens, so the people's labels keep clear of it. */
  const PHONE = (() => { try { return matchMedia("(max-width: 640px)"); } catch { return null; } })();
  let hudTry = 0;
  function phoneHud(n) {
    const hud = $("#world .w3-hud");
    if (!hud) {   // the treehouse loads three.js lazily: look again for a little while, then stop
      if ($("#world") && n < 24) { clearTimeout(hudTry); hudTry = setTimeout(() => on() && phoneHud(n + 1), 500); }
      return;
    }
    if ($(":scope > .lg-hud-more", hud)) return;
    hud.id = hud.id || "lg-hud";
    hud.insertAdjacentHTML("beforeend", `<i class="lg-hud-br" aria-hidden="true"></i><button type="button" class="world-chip lg-hud-more" aria-expanded="false" aria-controls="${hud.id}"
      aria-label="More controls: zoom, picture quality and the hour" title="More: zoom, quality, time"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="5" cy="12" r="2.2"/><circle cx="12" cy="12" r="2.2"/><circle cx="19" cy="12" r="2.2"/></svg></button>`);
  }
  function hudMode(hud, open, time) {
    hud.classList.toggle("lg-hud-open", open); hud.classList.toggle("lg-hud-time", time);
    const b = $(":scope > .lg-hud-more", hud); if (b) b.setAttribute("aria-expanded", String(open));
  }
  function onHud(e) {
    const t = e.target, hud = $("#world .w3-hud");
    if (!hud || !t.closest) return false;
    if (t.closest(".lg-hud-more")) { hudMode(hud, !hud.classList.contains("lg-hud-open"), false); return true; }
    // the clock is a toggle on phones (the label wraps the range input: stop the tap focusing the slider)
    if (t.closest("#w3-clock") && PHONE && PHONE.matches) { e.preventDefault(); hudMode(hud, false, !hud.classList.contains("lg-hud-time")); return true; }
    if ((hud.classList.contains("lg-hud-open") || hud.classList.contains("lg-hud-time")) && !t.closest(".w3-hud")) hudMode(hud, false, false);   // a tap elsewhere closes it
    return false;
  }

  function onClick(e) {
    if (onHud(e)) return;
    const mini = e.target.closest && e.target.closest(".lg-mini");
    if (mini) {
      const w = document.getElementById("world");
      if (w) w.scrollIntoView({ behavior: reduced() ? "auto" : "smooth", block: "start" });
      else location.hash = "#/overview";
      return;
    }
    const ex = e.target.closest && e.target.closest("[data-lg-exp]");
    if (ex && typeof window.openExpense === "function") { e.preventDefault(); window.openExpense(+ex.dataset.lgExp); }
  }

  /* ---------------------------------------------------------------- the island's life, as data */
  function worldData() {
    if (st.world && Date.now() - st.worldAt < 60000) return Promise.resolve(st.world);
    if (st.worldP) return st.worldP;
    st.worldP = fetch("/api/world", { credentials: "same-origin" }).then(r => (r.ok ? r.json() : null)).catch(() => null)
      .then(d => { st.worldP = null; if (d) { st.world = d; st.worldAt = Date.now(); } return st.world; });
    return st.worldP;
  }
  // a module that failed to load (a blip on the network) is tried again on the next refresh
  const lifeMod = () => (st.life ||= import("/static/life.js").catch(() => { st.life = null; return null; }));
  const charsMod = () => (st.chars ||= import("/static/characters.js").catch(() => { st.chars = null; return null; }));
  // the content studio's activity library (festival + everyday scenes, 300+ activities): the treehouse loads it into
  // life.js only on pages that show the 3D island, so without this the People page / sidebar / Nebula ran a thinner
  // day than the island ("Sunday brunch" on the overview, the bathroom elsewhere). Same shared promise as world3d.js.
  const libMod = L => (window.__fsLib || (window.__fsLib = fetch("/static/assets/activities-library.json").then(r => (r.ok ? r.json() : null)).catch(() => null)))
    .then(lib => { if (lib && L && L.loadLibrary && st.libFor !== lib) { L.loadLibrary(lib); st.libFor = lib; } return L; });

  /** Who is doing what right now: from the live treehouse if it is on screen, else the same day computed from life.js. */
  async function moment() {
    const [d, L, C] = await Promise.all([worldData(), lifeMod().then(libMod), charsMod()]);
    const w3 = window.FSWorld3D && window.FSWorld3D.current;
    const live = w3 && w3.stage && document.body.contains(w3.stage) && Array.isArray(w3.cast) && w3.cast.length;
    let now = live && typeof w3.now === "function" ? w3.now() : new Date();
    // no treehouse on this page: a preview hour (window.FSLagoonAt, e.g. 17.5: set by tests / the 3D slider's last
    // preview) shows the same simulated moment the island would, so every page can be checked at any hour
    const at = window.FSLagoonAt;
    if (!live && typeof at === "number" && at >= 0 && at < 24) { now = new Date(); now.setHours(Math.floor(at), Math.round((at % 1) * 60), 0, 0); }
    const extraOutfits = d && d.life && d.life.outfits;
    const outfit = name => (C && C.outfitFor ? C.outfitFor(name, now, extraOutfits) : null);
    const girl = name => !!(L && L.PEOPLE && L.PEOPLE[name.toLowerCase()] && L.PEOPLE[name.toLowerCase()].girl);
    let people = [], scene = null, music = null;
    if (live) {
      scene = w3.sceneNow || null; music = w3.musicAt || null;
      people = w3.cast.filter(c => c.act && !c.guest).map(c => ({ name: c.p.name, id: c.p.id, color: c.p.color, act: c.act, outfit: c.outfit || null }));
    }
    if (!people.length && d && L) {   // no live treehouse (or nobody placed in it yet): the same day, from life.js
      const opts = { party: !!d.party, trip: !!d.trip, extra: (d.life && d.life.activities) || [] };   // = world3d's lifeOpts
      const ppl = (d.people || []).filter(p => !p.guest);
      if (ppl.some(p => p.name.toLowerCase() === "yash")) ppl.push({ id: null, name: "Meera", color: "#f8c8d8" });
      const list = ppl.map(p => ({ name: p.name.toLowerCase(), p, act: L.doingAt(p.name, now, opts) }));
      if (L.together) L.together(list);
      scene = L.sceneAt ? L.sceneAt(now, opts) : null;
      const musician = list.find(x => x.act && ((x.act.props || []).includes("music") || x.act.pose === "guitar"));
      music = scene && scene.music ? scene.music : musician ? (musician.act.place.startsWith("fbal") ? "fbal" : "hall") : null;
      people = list.filter(x => x.act).map(x => ({ name: x.p.name, id: x.p.id, color: x.p.color, act: x.act, outfit: girl(x.p.name) ? outfit(x.p.name) : null }));
    }
    const girls = ["Ravi", "Meera"].map(n => ({ name: n, outfit: (people.find(p => p.name === n) || {}).outfit || outfit(n),
      home: people.some(p => p.name === n && p.act && p.act.pose !== "away") }));
    return { now, d, scene, music, people, girls, L };
  }

  /* ---------------------------------------------------------------- sun, tide, auto (same maths as the treehouse) */
  const LAT = 12.9203, LON = 77.7265, D2R = Math.PI / 180;
  function sunElev(date) {
    const d = date.getTime() / 86400000 - 10957.5;
    const g = (357.529 + 0.98560028 * d) * D2R, q = 280.459 + 0.98564736 * d;
    const L = (q + 1.915 * Math.sin(g) + 0.020 * Math.sin(2 * g)) * D2R, e = (23.439 - 0.00000036 * d) * D2R;
    const ra = Math.atan2(Math.cos(e) * Math.sin(L), Math.cos(L)), dec = Math.asin(Math.sin(e) * Math.sin(L));
    const gmst = ((18.697374558 + 24.06570982441908 * d) % 24 + 24) % 24;
    const H = (gmst * 15 + LON) * D2R - ra, lat = LAT * D2R;
    return Math.asin(Math.sin(lat) * Math.sin(dec) + Math.cos(lat) * Math.cos(dec) * Math.cos(H)) / D2R;
  }
  const sunDay = {};
  function sunTimes(now) {
    const k = now.toDateString();
    if (sunDay.k === k) return sunDay.v;
    const t0 = new Date(now); t0.setHours(0, 0, 0, 0);
    let rise = null, set = null, prev = sunElev(t0);
    for (let m = 5; m <= 1440; m += 5) {
      const t = new Date(t0.getTime() + m * 60000), e = sunElev(t);
      if (prev < -0.83 && e >= -0.83) rise = t;
      if (prev >= -0.83 && e < -0.83) set = t;
      prev = e;
    }
    sunDay.k = k; sunDay.v = { rise, set };
    return sunDay.v;
  }
  function tide(now) {   // the treehouse's semi-diurnal tide: period 12 h 25 m
    const h = now.getTime() / 3600000, ph = 2 * Math.PI * h / 12.42;
    const k = Math.ceil((ph - Math.PI / 2) / (2 * Math.PI));
    return { level: Math.sin(ph), rising: Math.cos(ph) > 0, high: new Date((Math.PI / 2 + 2 * Math.PI * k) / (2 * Math.PI) * 12.42 * 3600000) };
  }
  function autoNow(now) {   // "we usually go by auto": most weekday mornings, one waits at the gate
    const h = now.getHours() + now.getMinutes() / 60, wk = now.getDay() > 0 && now.getDay() < 6, morning = h >= 7.6 && h < 10.2;
    const day = ((now.getDate() * 7 + now.getMonth() * 3) % 10) < 7;
    return { wk, morning, on: wk && morning && day };
  }
  const hm = d => (d ? d.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" }) : "–");

  /* ---------------------------------------------------------------- tiny hand-made figures (drawn here, not emoji) */
  const LOOK = { lala: ["#c98d63", "#1b120c"], mitthu: ["#b97c55", "#140d08"], yash: ["#d39a70", "#22160e"], sam: ["#e7b893", "#2a1a10", 1], shivantika: ["#e9bd98", "#1e130b", 1] };
  function figure(p, size) {
    const key = (p.name || "").toLowerCase(), [skin, hair, girl] = LOOK[key] || ["#d8a27a", "#2a1a10"];
    const pose = (p.act && p.act.pose) || "stand", o = p.outfit;
    const top = o ? o.top : p.color || "#2f9ff0", bottom = o ? o.bottom : "#2c3a57", face = pose === "skincare" ? "#bfeedd" : skin;
    const dress = girl && o && o.kind !== "coord";
    const body = dress
      ? `<path d="M10 14 h8 l4 13 h-16 z" fill="${bottom}" stroke="#07303b" stroke-width="1.2" stroke-linejoin="round"/><rect x="9.5" y="13" width="9" height="7" rx="3" fill="${top}" stroke="#07303b" stroke-width="1.2"/>${o.dupatta ? `<path d="M9.5 14 q5 6 9 -1" fill="none" stroke="${o.dupatta}" stroke-width="1.8"/>` : ""}`
      : `<rect x="10.5" y="21" width="3" height="7" rx="1.4" fill="${bottom}"/><rect x="14.5" y="21" width="3" height="7" rx="1.4" fill="${bottom}"/><rect x="9" y="13" width="10" height="10" rx="4" fill="${top}" stroke="#07303b" stroke-width="1.2"/>`;
    const hairD = girl ? `<path d="M8.6 9 q0 -6 5.4 -6 q5.4 0 5.4 6 v6 q-1.6 1 -2 -1 v-5 h-6.8 v5 q-.4 2 -2 1 z" fill="${hair}"/>`
      : `<path d="M9.2 8 q0 -5 4.8 -5 q4.8 0 4.8 5 q-2 -2 -4.8 -2 q-2.8 0 -4.8 2 z" fill="${hair}"/>`;
    const extra = {
      guitar: `<g class="lg-strum"><rect x="15" y="17" width="9" height="3" rx="1.5" transform="rotate(-25 15 18)" fill="#8b4a1e"/><circle cx="16" cy="20" r="3" fill="#c67a3a" stroke="#07303b" stroke-width=".8"/></g>`,
      laptop: `<rect x="7" y="20" width="14" height="2" rx="1" fill="#9aa7b0"/><rect x="9" y="15" width="10" height="5.5" rx="1" fill="#3a4a55" class="lg-screen"/>`,
      shower: `<g class="lg-drops" fill="#8fd8ff"><circle cx="8" cy="2" r="1"/><circle cx="14" cy="0.8" r="1"/><circle cx="20" cy="3" r="1"/></g>`,
      sleep: `<text x="20" y="7" class="lg-z" font-size="7" font-weight="800" fill="#2f9ff0">z</text>`,
      cook: `<path class="lg-steam" d="M23 11 q2 -2 0 -4 q-2 -2 0 -4" stroke="#9cc6c4" stroke-width="1.2" fill="none"/><rect x="19" y="18" width="7" height="3" rx="1.2" fill="#3a3a3a"/>`,
      watch: `<rect x="1" y="1" width="26" height="30" rx="6" class="lg-tvglow" fill="#8fd8ff"/>`,
      sing: `<g class="lg-note"><path d="M21 8 v-5 l4 -1 v4" fill="none" stroke="#e4553e" stroke-width="1.3"/><circle cx="20" cy="8.5" r="1.4" fill="#e4553e"/></g>`,
      drink: `<rect x="19" y="14" width="3" height="6" rx="1" fill="#f6d36b" stroke="#07303b" stroke-width=".7"/>`,
    }[pose] || "";
    return `<svg class="lg-fig p-${esc(pose)}" viewBox="0 0 28 34" width="${size}" height="${Math.round(size * 34 / 28)}" aria-hidden="true">
      ${pose === "watch" ? extra : ""}<ellipse cx="14" cy="31.5" rx="7" ry="1.6" fill="rgba(7,48,59,.18)"/>
      <g class="lg-b">${body}<circle cx="14" cy="9" r="5.2" fill="${face}" stroke="#07303b" stroke-width="1.2"/>${hairD}
        <circle cx="12.2" cy="9.6" r=".7" fill="#07303b"/><circle cx="15.8" cy="9.6" r=".7" fill="#07303b"/>
        <path d="M12.6 11.6 q1.4 1.1 2.8 0" fill="none" stroke="#07303b" stroke-width=".8" stroke-linecap="round"/>
        ${girl && o && o.bindi ? `<circle cx="14" cy="7.4" r=".55" fill="#c2362a"/>` : ""}
        <circle cx="11" cy="11" r=".9" fill="#f29a8a" opacity=".6"/><circle cx="17" cy="11" r=".9" fill="#f29a8a" opacity=".6"/></g>${pose === "watch" ? "" : extra}</svg>`;
  }

  /* ---------------------------------------------------------------- draw the left vignette, the right rail, the phone HUD */
  let lifeBusy = false, lifeAgain = false;
  async function refreshLife() {
    if (!on() || document.hidden) return;
    if (lifeBusy) { lifeAgain = true; return; }   // the page was redrawn mid-refresh: draw again when this one ends
    if (!$(".lg-vig, .lg-rail, .lg-mini, .lg-nbvig")) return;
    lifeBusy = true; st.lifeAt = Date.now();
    try {
      const m = await moment();
      if (!on()) return;
      const vig = $(".lg-vig"), rail = $(".lg-rail"), mini = $(".lg-mini"), nb = $(".lg-nbvig");   // looked up after the wait: the page may have changed
      const sceneTitle = m.scene && m.scene.title ? m.scene.title : "";
      const href = p => (p.id ? `#/people/${p.id}` : "#/overview");
      const e = sunElev(m.now), sky = e < -4 ? "night" : e < 8 ? "dusk" : "day";
      if (vig && m.people.length) put(vig, `
        <div class="lg-vig-head ${sky}"><span class="lg-orb"></span><b>At home now</b><span class="t">${esc(hm(m.now))}</span>
          <svg class="lg-wave" viewBox="0 0 120 10" preserveAspectRatio="none" aria-hidden="true"><path d="M0 6 Q10 1 20 6 T40 6 T60 6 T80 6 T100 6 T120 6 V10 H0z"/></svg></div>
        ${sceneTitle ? `<div class="lg-vig-scene"><i></i>${esc(sceneTitle)}</div>` : ""}
        <ul>${m.people.slice(0, 6).map(p => `<li><a href="${href(p)}" title="${esc(p.name)}: ${esc(p.act.text)}">${figure(p, 26)}
          <span><b>${esc(p.name)}</b><small>${esc(shortLine(p.act, p.name, m.L))}</small></span></a></li>`).join("")}</ul>`);
      if (mini && m.people.length) put(mini, `
        <span class="lg-mini-time ${sky}"><span class="lg-orb"></span>${esc(hm(m.now))}</span>
        ${sceneTitle ? `<span class="lg-mini-scene">${esc(sceneTitle)}</span>` : ""}
        <span class="lg-mini-ppl"><span class="lg-mini-track">${(row => row + row)(m.people.slice(0, 6).map(p => `<span class="lg-mini-p">${figure(p, 18)}<b>${esc(p.name)}</b> ${esc(shortLine(p.act, p.name, m.L))}</span>`).join(""))}</span></span>`);
      if (nb && m.people.length) put(nb, nbHTML(m, sky, e));
      if (rail && (!WIDE || WIDE.matches)) { put(rail, railHTML(m, sky, e)); $$(":scope > .lg-rcard", rail).forEach(watch); }
      fillHero(m);
    } catch (err) { /* the vignettes are decoration: never break the page */ }
    finally { lifeBusy = false; if (lifeAgain) { lifeAgain = false; refreshLife(); } }
  }
  // only touch the DOM when something changed, so running animations don't restart on every refresh
  const hk = slot => (st.cache[slot] ? ` data-h="${st.cache[slot + "K"]}"` : "");
  function put(el, h) {
    const k = h.length + ":" + hashStr(h), slot = el.classList.contains("lg-vig") ? "vig" : el.classList.contains("lg-rail") ? "rail" : el.classList.contains("lg-nbvig") ? "nb" : "mini";
    st.cache[slot] = h; st.cache[slot + "K"] = k;
    if (el.dataset.h !== k) { el.innerHTML = h; el.dataset.h = k; }
  }
  function hashStr(s) { let h = 0; for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) | 0; return h; }

  function railHTML(m, sky, elev) {
    const now = m.now, s = sunTimes(now), td = tide(now), au = autoNow(now), d = m.d || {};
    // the sun (or moon) on its arc: x by the time between sunrise and sunset, y by its height
    const rise = s.rise ? s.rise.getTime() : now.getTime() - 6 * 3600e3, set = s.set ? s.set.getTime() : now.getTime() + 6 * 3600e3;
    const f = Math.max(0, Math.min(1, (now.getTime() - rise) / (set - rise)));
    const up = elev > -4;
    const sx = up ? 20 + f * 200 : 40 + (((now.getHours() + 6) % 24) / 12) * 80, sy = up ? 78 - Math.max(-6, Math.min(70, elev)) * 0.85 : 24;
    const ty = 92 - td.level * 4;
    const nextRise = s.rise && now < s.rise ? s.rise : s.rise ? new Date(s.rise.getTime() + 86400000) : null;
    const sunLine = elev > -0.83 ? `sun up, sets ${hm(s.set)}` : `night, sunrise ${hm(nextRise)}`;
    const musician = m.people.find(p => p.act && ((p.act.props || []).includes("music") || p.act.pose === "guitar"));
    const playing = !!m.music, where = m.music === "fbal" ? "on the forest balcony" : "in the hall";
    const musicLine = playing ? (m.scene && m.scene.title ? `${m.scene.title}, ${where}` : `${musician ? musician.name + " has the songs on" : "Songs on"} ${where}`)
      : "Resting, synced and ready";
    const autoLine = au.on ? "Waiting at the gate: the usual ride to work" : au.wk && au.morning ? "No auto at the gate this morning"
      : au.wk && now.getHours() < 8 ? "One usually turns up around 7:40" : "Back at the stand till a weekday morning";
    const rs = p => (typeof window.money === "function" ? window.money(p) : "₹" + Math.round((p || 0) / 100).toLocaleString("en-IN"));
    const news = [];
    if (d.party) news.push([`Party: ${d.party.merchant}`, d.party.id, "#e4553e"]);
    if (d.festival) news.push([d.festival.days >= 0 ? `${d.festival.name}: diyas and lights are up` : `${d.festival.name} in ${-d.festival.days} days`, null, "#ffcf55"]);
    if (d.grocery) news.push([`${d.grocery.merchant} groceries came in`, d.grocery.id, "#3c9d4e"]);
    if (d.food) news.push([`${d.food.merchant} delivered`, d.food.id, "#f29a3a"]);
    if (d.parcel) news.push([`${d.parcel.merchant} parcel at the door`, d.parcel.id, "#b07a45"]);
    if (d.rent) news.push([d.rent.paid ? "Rent paid for the month" : "Rent due this month", d.rent.id, d.rent.paid ? "#13773a" : "#c2362a"]);
    if (d.trip) news.push([`Flying home: ${d.trip.merchant}`, d.trip.id || null, "#2f9ff0"]);
    (d.payments || []).slice(0, 2).forEach(p => news.push([`${p.name} paid ${rs(p.amount)}`, null, p.color, `#/people/${p.person_id}`]));
    const waves = (y, a) => `M-40 ${y} ${"q10 -" + a + " 20 0 ".repeat(1)}${"t20 0 ".repeat(15)}V110 H-40z`;
    return `
      <section class="lg-rcard lg-r-sky ${sky}">
        <svg viewBox="0 0 240 110" class="lg-sky" aria-hidden="true">
          ${up ? "" : `<g class="lg-stars"><circle cx="30" cy="18" r="1"/><circle cx="96" cy="12" r="1.2"/><circle cx="160" cy="24" r=".9"/><circle cx="210" cy="14" r="1.1"/><circle cx="130" cy="40" r=".8"/><circle cx="64" cy="44" r=".8"/></g>`}
          <circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="${up ? 11 : 8}" class="lg-sun"/>
          <path d="M66 ${ty - 4} q24 -26 62 -20 q28 4 42 20 z" class="lg-isle"/>
          <path d="M60 ${ty - 2} q50 -8 116 0" class="lg-sand"/>
          <rect x="112" y="${ty - 32}" width="3.4" height="18" class="lg-trunk"/>
          <rect x="103" y="${ty - 30}" width="21" height="10" rx="1.5" class="lg-house"/><path d="M101 ${ty - 30} l12.5 -7 l12.5 7z" class="lg-roof"/>
          <rect x="107" y="${ty - 27}" width="3.5" height="3.5" class="lg-win"/><rect x="116" y="${ty - 27}" width="3.5" height="3.5" class="lg-win"/>
          <circle cx="92" cy="${ty - 22}" r="8" class="lg-crown"/><circle cx="138" cy="${ty - 20}" r="9" class="lg-crown blossom"/>
          <g class="lg-boat"><path d="M182 ${ty - 3} h20 l-3 4 h-14 z" fill="#7a4a24"/><path d="M192 ${ty - 4} v-16 l10 15 z" fill="#fff"/><path d="M191 ${ty - 4} v-12 l-6 11 z" fill="#f4f8ff"/></g>
          <g class="lg-waves"><path class="w1" d="${waves(ty, 4)}"/><path class="w2" d="${waves(ty + 6, 3)}"/></g>
        </svg>
        <div class="lg-rtxt"><b>${esc(hm(now))}</b> · ${esc(sunLine)}<br>Tide ${td.rising ? "coming in" : "going out"} · high at ${esc(hm(td.high))}</div>
      </section>
      <section class="lg-rcard lg-r-music ${playing ? "on" : ""}">
        <h3>The Marshalls</h3>
        <svg viewBox="0 0 240 72" aria-hidden="true">
          ${[[40, "Emberton II"], [152, "Emberton III"]].map(([x, n], i) => `<g transform="translate(${x} 8)">
            <g class="lg-spk s${i}"><rect width="48" height="34" rx="9" fill="#1d1d1d" stroke="#07303b" stroke-width="2"/>
            <rect x="5" y="6" width="38" height="22" rx="5" fill="#2b2b2b"/>
            ${Array.from({ length: 5 }, (_, k) => `<line x1="9" x2="39" y1="${9 + k * 4}" y2="${9 + k * 4}" stroke="#4a4a4a" stroke-width="1.6"/>`).join("")}
            <rect x="19" y="30" width="10" height="2" rx="1" fill="#c9a25a"/></g>
            <circle class="lg-ring r${i}" cx="24" cy="17" r="22" fill="none" stroke="#63e3c6" stroke-width="2"/>
            <text x="24" y="56" text-anchor="middle" font-size="8.5" font-weight="800" fill="currentColor">${n}</text></g>`).join("")}
          <path d="M90 25 h60" stroke="#63e3c6" stroke-width="1.6" stroke-dasharray="2 4" class="lg-sync"/>
          <g class="lg-note n1"><path d="M112 30 v-14 l10 -3 v12" fill="none" stroke="#e4553e" stroke-width="2"/><circle cx="110" cy="30" r="3" fill="#e4553e"/><circle cx="120" cy="25" r="3" fill="#e4553e"/></g>
          <g class="lg-note n2"><path d="M130 40 v-12" fill="none" stroke="#e0a526" stroke-width="2"/><circle cx="128" cy="40" r="2.6" fill="#e0a526"/></g>
        </svg>
        <p>${playing ? `<i class="lg-live"></i>` : ""}${esc(musicLine)}<br><small>${playing ? "Synced with AI, songs running, everyone vibing" : "Two speakers, synced with AI"}</small></p>
      </section>
      <section class="lg-rcard lg-r-auto ${au.on ? "on" : ""}">
        <h3>The auto</h3>
        <svg viewBox="0 0 240 64" aria-hidden="true">
          <rect x="0" y="50" width="240" height="14" fill="#3d4148"/>${Array.from({ length: 9 }, (_, k) => `<rect x="${k * 30}" y="56" width="16" height="2" fill="#e9e6dc"/>`).join("")}
          <rect x="30" y="14" width="7" height="36" fill="#e9e6dc" stroke="#07303b" stroke-width="1"/><rect x="26" y="10" width="15" height="5" rx="2" fill="#ffcf55" class="lg-gate"/>
          <path d="M37 22 h28" stroke="#7a6a58" stroke-width="2"/><path d="M37 30 h28 M37 38 h28 M37 46 h28" stroke="#7a6a58" stroke-width="1.2"/>
          <g transform="translate(${au.on ? 80 : 164} 0)" opacity="${au.on ? 1 : 0.6}"><g class="lg-auto">
            <path d="M6 22 q2 -10 18 -10 h22 v8 z" fill="#1d1d1d"/>
            <rect x="4" y="22" width="44" height="20" rx="6" fill="#2f9e44" stroke="#07303b" stroke-width="1.6"/>
            <path d="M36 22 h14 q6 0 6 8 v12 h-20 z" fill="#ffd43b" stroke="#07303b" stroke-width="1.6"/>
            <rect x="40" y="25" width="10" height="7" rx="2" fill="#bfe6ff"/>
            <circle cx="34" cy="28" r="3.4" fill="#c9905f"/><path d="M31 26 q3 -3 6 0" fill="#1b120c"/>
            <circle cx="13" cy="45" r="5.5" fill="#1a1a1a"/><circle cx="13" cy="45" r="2" fill="#8a8a8a"/><circle cx="48" cy="45" r="5.5" fill="#1a1a1a"/><circle cx="48" cy="45" r="2" fill="#8a8a8a"/></g>
            ${au.on ? `<path class="lg-puff" d="M2 42 q-6 -2 -8 2 q-6 0 -6 4" fill="none" stroke="#c9ced4" stroke-width="2"/>` : ""}
          </g>
        </svg>
        <p>${esc(autoLine)}</p>
      </section>
      ${m.girls.some(g => g.outfit) ? `<section class="lg-rcard lg-r-wear">
        <h3>Today's outfits</h3>
        <div class="lg-wear">${m.girls.filter(g => g.outfit).map(g => `<div>${dressSVG(g.outfit)}<b>${esc(g.name)}</b><small>${esc(g.outfit.name)}</small>
          <span class="lg-tag">${esc(g.outfit.style || "")}${g.outfit.jewel ? " · " + esc(g.outfit.jewel) : ""}</span>${g.name === "Meera" && !g.home ? `<em>visiting later</em>` : ""}</div>`).join("")}</div>
      </section>` : ""}
      ${news.length ? `<section class="lg-rcard lg-r-news"><h3>On the island</h3><ul>${news.slice(0, 7).map(([t, id, c, href]) =>
        `<li><a href="${href || "#/expenses"}" ${id ? `data-lg-exp="${id}"` : ""}><i style="background:${esc(c)}"></i>${esc(t)}</a></li>`).join("")}</ul></section>` : ""}`;
  }

  /* Nebula's hero: the island in the lagoon below your month's numbers. The rail's sky card (same sun, tide and
     treehouse maths), drawn wide and see-through over the hero's water, with everyone at home standing on the sand in
     what they're doing now; whoever is out is named in the caption. Static SVG + the same tiny figures (transform-only
     animation, paused off screen by the IntersectionObserver gate). No new 3D. */
  function nbHTML(m, sky, elev) {
    const now = m.now, s = sunTimes(now), td = tide(now), ty = 104 - td.level * 3;
    const rise = s.rise ? s.rise.getTime() : now - 6 * 3600e3, set = s.set ? s.set.getTime() : now + 6 * 3600e3;
    const f = Math.max(0, Math.min(1, (now - rise) / (set - rise))), up = elev > -4;
    const sx = up ? 40 + f * 520 : 500, sy = up ? 74 - Math.max(-6, Math.min(64, elev)) * 0.9 : 22;
    const home = [], out = [];
    m.people.forEach(p => { const w = whereOf(p.act, p.name, m.L); (w.k === "out" || w.k === "office" ? out : home).push(p); });
    // the sea runs past the drawing on both sides (the SVG viewport is the whole hero width; only the island is "meet")
    const waves = (y, a) => `M-600 ${y} q15 -${a} 30 0 ${"t30 0 ".repeat(60)}V260 H-600z`;
    const big = `translate(300 ${ty}) scale(1.35) translate(-300 ${-ty})`;
    // the figures stand ON the sand inside the same SVG (nested <svg x y>), so they scale with the island at any width
    const hs = home.slice(0, 6), x0 = 302 - hs.length * 17;
    const ppl = hs.map((p, i) => { const x = x0 + i * 34, y = ty - 36;
      return `<g class="lg-nb-p"><title>${esc(p.name)}: ${esc(p.act.text)}</title>${figure(p, 26).replace("<svg ", `<svg x="${x}" y="${y}" `)}
        <text x="${x + 13}" y="${ty + 12}" text-anchor="middle" class="lg-nb-name">${esc(p.name)}</text></g>`; }).join("");
    const cap = [`<b>${esc(hm(now))}</b>`, m.scene && m.scene.title ? esc(m.scene.title) : home.length ? `${home.length} at home` : "the flat is quiet",
      out.length ? `${esc(out.map(p => p.name).join(" & "))} out` : ""].filter(Boolean).join(" · ");
    return `<svg class="lg-nb-sky ${sky}" viewBox="0 0 600 130" preserveAspectRatio="xMidYMax meet" aria-hidden="true">
        ${up ? "" : `<g class="lg-stars"><circle cx="40" cy="20" r="1.2"/><circle cx="150" cy="34" r="1"/><circle cx="240" cy="12" r="1.3"/><circle cx="380" cy="28" r="1"/><circle cx="540" cy="16" r="1.2"/></g>`}
        <circle cx="${sx.toFixed(1)}" cy="${sy.toFixed(1)}" r="${up ? 12 : 9}" class="lg-sun"/>
        <g transform="${big}">
          <path d="M190 ${ty - 2} q40 -44 110 -40 q76 4 112 40 z" class="lg-isle"/>
          <path d="M180 ${ty - 1} q120 -14 244 0" class="lg-sand"/>
          <rect x="296" y="${ty - 58}" width="5" height="30" class="lg-trunk"/>
          <rect x="280" y="${ty - 62}" width="37" height="17" rx="2" class="lg-house"/><path d="M276 ${ty - 62} l22.5 -12 l22.5 12z" class="lg-roof"/>
          <rect x="287" y="${ty - 57}" width="6" height="6" class="lg-win"/><rect x="304" y="${ty - 57}" width="6" height="6" class="lg-win"/>
          <circle cx="252" cy="${ty - 40}" r="14" class="lg-crown"/><circle cx="346" cy="${ty - 36}" r="15" class="lg-crown blossom"/>
          <path d="M412 ${ty - 3} h42" stroke="#7a4a24" stroke-width="4" stroke-linecap="round"/><path d="M420 ${ty - 3} v8 M446 ${ty - 3} v8" stroke="#5a3412" stroke-width="3"/>
          <g class="lg-boat"><path d="M462 ${ty - 4} h26 l-4 5 h-18 z" fill="#7a4a24"/><path d="M475 ${ty - 5} v-20 l13 19 z" fill="#fff"/><path d="M474 ${ty - 5} v-15 l-8 14 z" fill="#f4f8ff"/></g>
        </g>
        <g class="lg-waves"><path class="w1" d="${waves(ty, 5)}"/><path class="w2" d="${waves(ty + 9, 4)}"/></g>
        <g transform="${big}">${ppl}</g>
      </svg>
      <div class="lg-nb-cap"><span class="lg-orb"></span><span>${cap}</span><span class="lg-nb-tide">tide ${td.rising ? "coming in" : "going out"}</span></div>`;
  }

  function dressSVG(o) {
    const jewel = { gold: "#d4a017", "temple gold": "#c8961e", kundan: "#e6c35c", polki: "#e9d9a0", pearl: "#f4efe6", silver: "#c9ced6", "oxidised silver": "#8d9299" }[o.jewel] || "#d4a017";
    const k = o.kind, wide = k === "lehenga" || k === "anarkali";
    const skirt = wide ? "M15 30 L6 66 H54 L45 30 Z" : k === "saree" ? "M17 30 L13 66 H47 L43 30 Z" : k === "korean" ? "M17 30 L11 58 H49 L43 30 Z"
      : k === "coord" ? "M17 36 L13 56 H47 L43 36 Z" : "M17 30 L15 50 H45 L43 30 Z";
    const hem = k === "suit" ? 48 : k === "coord" ? 54 : k === "korean" ? 56 : 63;
    return `<svg viewBox="0 0 60 72" class="lg-dress" aria-hidden="true">
      <circle cx="30" cy="9" r="6" fill="#e7b893" stroke="#07303b" stroke-width="1.4"/>
      <path d="M24 7 q6 -8 12 0" fill="#2a1a10"/>
      ${k === "suit" ? `<path d="M21 48 h7 v18 h-7z M32 48 h7 v18 h-7z" fill="${o.bottom}" stroke="#07303b" stroke-width="1.2"/>` : ""}
      <path d="${skirt}" fill="${o.bottom}" stroke="#07303b" stroke-width="1.5" stroke-linejoin="round"/>
      <path d="M20 18 q10 -4 20 0 l4 14 h-28 z" fill="${o.top}" stroke="#07303b" stroke-width="1.5" stroke-linejoin="round"/>
      <path d="M${wide ? 8 : 15} ${hem} H${wide ? 52 : 45}" stroke="${o.trim}" stroke-width="2.4"/>
      <path d="M24 17 q6 5 12 0" fill="none" stroke="${jewel}" stroke-width="1.8"/><circle cx="30" cy="20.5" r="1.4" fill="${jewel}"/>
      ${o.dupatta ? `<path class="lg-dupatta" d="M20 19 q-9 18 2 42" fill="none" stroke="${o.dupatta}" stroke-width="4" stroke-linecap="round" opacity=".92"/>` : ""}
      ${o.bow ? `<path d="M26 31 l4 2 l4 -2 v4 l-4 -2 l-4 2 z" fill="${o.bow}" stroke="#07303b" stroke-width=".8"/>` : ""}
      <circle cx="24.2" cy="11" r="1.3" fill="${jewel}"/><circle cx="35.8" cy="11" r="1.3" fill="${jewel}"/>
      ${o.bindi ? `<circle cx="30" cy="6.6" r=".8" fill="#c2362a"/>` : ""}
      <g class="lg-spark" fill="#fff" stroke="${jewel}" stroke-width=".5"><path d="M50 10 l1 3 l3 1 l-3 1 l-1 3 l-1 -3 l-3 -1 l3 -1z"/><path d="M9 24 l.7 2 l2 .7 l-2 .7 l-.7 2 l-.7 -2 l-2 -.7 l2 -.7z"/></g>
    </svg>`;
  }

  /* ---------------------------------------------------------------- charts (Chart.js is global) */
  const grads = new WeakMap(), wrapped = new WeakMap();
  function hex(c) { const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec((c || "").trim()); if (!m) return null; let h = m[1]; if (h.length === 3) h = h.replace(/./g, x => x + x);
    return [0, 2, 4].map(i => parseInt(h.slice(i, i + 2), 16)); }
  function mix(c, to, a) { const x = hex(c); if (!x) return c; const t = to === "w" ? [255, 255, 255] : [4, 30, 40];
    return `rgb(${x.map((v, i) => Math.round(v + (t[i] - v) * a)).join(",")})`; }
  function grad(ctx, base) {
    const c = Array.isArray(base) ? base[ctx.dataIndex % base.length] : base;
    if (typeof c !== "string") return c;
    const ch = ctx.chart, a = ch.chartArea;
    if (!a || !hex(c)) return c;
    let cache = grads.get(ch); if (!cache) grads.set(ch, cache = new Map());
    const round = (ch.config.type === "doughnut" || ch.config.type === "pie"), horiz = ch.options.indexAxis === "y";
    const key = `${c}|${a.left}|${a.top}|${a.right}|${a.bottom}`;
    if (cache.has(key)) return cache.get(key);
    const g2 = ch.ctx;
    let g;
    if (round) {
      const cx = (a.left + a.right) / 2, cy = (a.top + a.bottom) / 2, r = Math.max(1, Math.min(a.right - a.left, a.bottom - a.top) / 2);
      g = g2.createRadialGradient(cx, cy, r * 0.55, cx, cy, r);
      g.addColorStop(0, mix(c, "w", 0.42)); g.addColorStop(0.6, c); g.addColorStop(1, mix(c, "k", 0.18));
    } else {
      g = horiz ? g2.createLinearGradient(a.left, 0, a.right, 0) : g2.createLinearGradient(0, a.bottom, 0, a.top);
      g.addColorStop(0, mix(c, "k", 0.16)); g.addColorStop(0.6, c); g.addColorStop(1, mix(c, "w", 0.42));
    }
    if (cache.size > 200) cache.clear();
    cache.set(key, g);
    return g;
  }
  const cssv = n => getComputedStyle(html).getPropertyValue(n).trim();
  const SEA = () => [cssv("--sea-3"), cssv("--pink"), cssv("--yellow"), cssv("--lime"), cssv("--sea-2"), cssv("--mint"), cssv("--purple"), "#b07a45"];
  const plugin = {
    id: "lagoonUI",
    beforeInit(chart) {
      if (!on()) return;
      const o = chart.config.options || (chart.config.options = {}), type = chart.config.type;
      // charts animate ONCE per page: a redraw of the same page (sync finished, an expense assigned) re-creates its
      // charts, and those appear at once instead of growing from zero again; later live updates still glide (afterRender)
      const key = (location.hash || "#/") + "|" + ((chart.canvas && chart.canvas.id) || "");
      chart.$lgKey = key;
      if (reduced()) o.animation = false;
      else if (st.chartSeen.has(key)) { o.animation = false; chart.$lgQuiet = true; }
      else if (type === "doughnut") o.animation = { animateRotate: true, animateScale: true, duration: 1500, easing: "easeOutQuart" };
      else o.animation = { duration: 1100, easing: "easeOutQuart",
        delay: c => (c.type === "data" && c.mode === "default" && !chart.$lgShown ? c.dataIndex * 32 + c.datasetIndex * 140 : 0) };
      o.plugins = o.plugins || {};
      o.plugins.tooltip = Object.assign({ backgroundColor: "rgba(5,58,71,.95)", titleColor: "#ffffff", bodyColor: "#e4fbf7", borderColor: "#63e3c6",
        borderWidth: 1.5, cornerRadius: 12, padding: 10, boxPadding: 4, usePointStyle: true, caretSize: 7 }, o.plugins.tooltip || {});
    },
    beforeUpdate(chart) {
      if (!on()) return;
      const type = chart.config.type, id = chart.canvas && chart.canvas.id;
      (chart.config.data.datasets || []).forEach(ds => {
        if (wrapped.get(ds) === ds.backgroundColor) return;
        const base = id === "ch-cats" ? SEA() : ds.backgroundColor;   // "by category": a sea-and-leaf palette, never plain blue
        const fn = ctx => grad(ctx, base);
        ds.backgroundColor = fn; wrapped.set(ds, fn);
        if (type === "bar") { ds.borderRadius = chart.config.options.indexAxis === "y" ? 12 : 8; ds.borderSkipped = false; }
        if (type === "doughnut") { ds.hoverOffset = 10; ds.borderRadius = 6; ds.spacing = 2; }
      });
    },
    afterUpdate(chart) {
      if (on() && chart.canvas && chart.canvas.id === "ch-cats") renderThali(chart);   // only redraws when the numbers changed
    },
    afterRender(chart) {
      chart.$lgShown = true;
      if (chart.$lgKey) { if (st.chartSeen.size > 60) st.chartSeen.clear(); st.chartSeen.add(chart.$lgKey); }
      if (chart.$lgQuiet && !reduced()) { chart.$lgQuiet = false; chart.config.options.animation = { duration: 900, easing: "easeOutQuart" }; }
    },
    beforeDraw(chart) {
      if (!on() || chart.config.type !== "bar" || !chart.chartArea) return;
      // a soft sea-floor wash and two still wave lines behind the bars
      const { ctx, chartArea: a } = chart, night = (html.dataset.theme || "") === "lagoon-night";
      ctx.save();
      const g = ctx.createLinearGradient(0, a.top, 0, a.bottom);
      g.addColorStop(0, "rgba(143,216,255,0)"); g.addColorStop(1, night ? "rgba(79,232,198,.10)" : "rgba(47,159,240,.10)");
      ctx.fillStyle = g; ctx.fillRect(a.left, a.top, a.right - a.left, a.bottom - a.top);
      ctx.strokeStyle = night ? "rgba(79,232,198,.16)" : "rgba(21,102,200,.12)"; ctx.lineWidth = 1.5;
      [0.82, 0.93].forEach((k, j) => {
        const y = a.top + (a.bottom - a.top) * k; ctx.beginPath();
        for (let x = a.left; x <= a.right; x += 6) ctx.lineTo(x, y + Math.sin(x / 18 + j * 2) * 2.5);
        ctx.stroke();
      });
      ctx.restore();
    },
  };
  function registerCharts() { try { if (window.Chart && !st.chartReg) { window.Chart.register(plugin); st.chartReg = true; } } catch { /* no charts */ } }
  function unregisterCharts() { try { if (window.Chart && st.chartReg) { window.Chart.unregister(plugin); st.chartReg = false; } } catch { /* no charts */ } }

  /* ---------------------------------------------------------------- live charts: fresh numbers every minute */
  async function liveCharts() {
    if (!on() || document.hidden || st.liveBusy) return;
    if (document.querySelector("#sheet-root .backdrop")) return;   // not while a sheet is open
    // app.js is a classic script: its top-level S, route, drawOverviewCharts, nbCharts and liveChart are shared globals
    if (typeof S === "undefined" || typeof liveChart !== "function") return;
    const page = (location.hash.replace(/^#\/?/, "").split(/[/?]/)[0]) || "overview", hash = location.hash;
    st.liveBusy = true; st.liveAt = Date.now();
    try {
      if (page === "overview" && document.getElementById("ov-glance") && typeof drawOverviewCharts === "function") {
        const r = await fetch(`/api/summary?month=${encodeURIComponent(S.month)}`, { credentials: "same-origin" });
        if (!r.ok || location.hash !== hash || !on()) return;
        const s = await r.json();
        if (!document.getElementById("ov-glance")) return;
        drawOverviewCharts(s);
        const big = $("main .panel.hero .big");
        if (big && big.firstChild && big.firstChild.nodeType === 3) countTo(big.firstChild, s.total);
      } else if (page === "nebula" && document.getElementById("nb-trend") && typeof nbCharts === "function" && typeof route === "function") {
        const month = route().q.get("month") || S.month;
        const r = await fetch(`/api/money/summary?month=${encodeURIComponent(month)}`, { credentials: "same-origin" });
        if (!r.ok || location.hash !== hash || !on()) return;
        const s = await r.json();
        if (document.getElementById("nb-trend")) nbCharts(s, month);
      }
    } catch { /* offline for a moment: try again next minute */ }
    finally { st.liveBusy = false; }
  }
  function countTo(node, paise) {
    const fmt = p => (typeof window.money === "function" ? window.money(p) : "₹" + Math.round(p / 100)).replace("₹", "");
    const from = Math.round(parseFloat(node.nodeValue.replace(/[^\d.]/g, "")) * 100) || 0;
    if (from === paise) return;
    if (reduced()) { node.nodeValue = fmt(paise); return; }
    const t0 = performance.now(), dur = 1200;
    const step = t => { const k = Math.min(1, (t - t0) / dur), e = 1 - Math.pow(1 - k, 3);
      node.nodeValue = fmt(k < 1 ? Math.round(from + (paise - from) * e) : paise); if (k < 1 && on()) requestAnimationFrame(step); };
    requestAnimationFrame(step);
  }
  /* ---------------------------------------------------------------- go (last, once everything above is defined) */
  new MutationObserver(() => (on() ? start() : stop())).observe(html, { attributes: true, attributeFilter: ["data-theme"] });
  if (on()) start();
})();

/* Pinch inside the 3D window zooms the island, never the page (owner, item 51). A trackpad pinch arrives as ctrl+wheel;
   over a label, chip or HUD button the browser would zoom the whole page, so catch it anywhere in the stage and hand it
   to the 3D canvas. Safari's gesture events are stopped the same way. Touch pinch is handled by touch-action in CSS. */
(function () {
  const inStage = t => t && t.closest && t.closest(".w3-stage");
  window.addEventListener("wheel", ev => {
    const stage = inStage(ev.target);
    if (!stage) return;
    const canvas = stage.querySelector("canvas");
    if (ev.ctrlKey) ev.preventDefault();
    if (canvas && ev.target !== canvas) {
      ev.preventDefault();
      canvas.dispatchEvent(new WheelEvent("wheel", { deltaX: ev.deltaX, deltaY: ev.deltaY, deltaMode: ev.deltaMode, ctrlKey: ev.ctrlKey,
        clientX: ev.clientX, clientY: ev.clientY, bubbles: true, cancelable: true }));
    }
  }, { passive: false, capture: true });
  ["gesturestart", "gesturechange", "gestureend"].forEach(t => window.addEventListener(t, ev => { if (inStage(ev.target)) ev.preventDefault(); }, { passive: false }));
})();
