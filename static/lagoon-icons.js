/* Lagoon icons & avatars (brief items 21, 22, 40): a hand-made, 3D-looking, "poppy" icon set drawn as inline SVG,
   and animated character avatars for every flatmate. It only ever acts while <html data-theme> starts with "lagoon":
   it decorates what app.js renders (nav icons, category emoji, .avatar, Overview .ico squares, Little Flat chips)
   in place, and puts everything back the moment the theme switches away. Classic themes never see any of it.
   Exposes window.FSIcons { icon(key), avatar(person), enhance(), revert() } for other Lagoon files. */
(function () {
  "use strict";
  const ROOT = document.documentElement;
  const isOn = () => (ROOT.dataset.theme || "").startsWith("lagoon");
  const INK = "#16324a";
  const S = `stroke="${INK}" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round"`;
  const s = w => `stroke="${INK}" stroke-width="${w}" stroke-linejoin="round" stroke-linecap="round"`;
  const U = n => `url(#lgi-${n})`;

  /* ---------- colour helpers ---------- */
  const hex = c => { c = (c || "#64748b").replace("#", ""); if (c.length === 3) c = c.split("").map(x => x + x).join(""); return [0, 2, 4].map(i => parseInt(c.slice(i, i + 2), 16) || 0); };
  const toHex = a => "#" + a.map(v => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, "0")).join("");
  const mix = (a, b, t) => { const x = hex(a), y = hex(b); return toHex(x.map((v, i) => v + (y[i] - v) * t)); };
  const rgbToHex = str => { const m = (str || "").match(/\d+(\.\d+)?/g); return m && m.length >= 3 ? toHex(m.slice(0, 3).map(Number)) : null; };

  /* ---------- shared gradients (one hidden sprite in <body>) ---------- */
  const RAMPS = {
    sea: ["#8fe3ff", "#1f86e0"], leaf: ["#b6f070", "#22a447"], wood: ["#d79b62", "#7c4520"], sand: ["#fff4d2", "#f0c57a"],
    coral: ["#ffb29e", "#ff5a5f"], white: ["#ffffff", "#d9e7f1"], sun: ["#fff08a", "#ffb300"], red: ["#ff8f8f", "#e02f3f"],
    pink: ["#ffc2e2", "#ec4899"], pinkl: ["#fff0f7", "#ffb6d8"], purple: ["#cdb2ff", "#7348ee"], teal: ["#7ff5e6", "#11a39b"],
    gold: ["#fff6a6", "#f2a900"], box: ["#f1c58b", "#c9853f"], boxd: ["#d9a066", "#9c6128"], boxl: ["#ffe1b3", "#e4ad6a"],
    night: ["#5d6aa0", "#232a4f"], blueg: ["#a9c2d6", "#5f7f9c"], orange: ["#ffc98a", "#fb7d1c"], clay: ["#f0a466", "#a8521e"],
    flame: ["#fffbe0", "#ff9d1c"], steel: ["#f3f7fb", "#9fb3c4"], glass: ["#e9fbff", "#8fd3f0"], mint: ["#d6fbe9", "#43c99d"],
    note: ["#d5ffe0", "#3fc66d"], plum: ["#e3c8ff", "#9a5cf0"],
    chai: ["#f6cf98", "#b8692c"], corn: ["#fff6a8", "#f5b400"]
  };
  /* face shading (Fluent-3D-emoji-style soft volume, our own values): glossy iris, shaded mouth, soft cheeks */
  const FACE_DEFS = `<radialGradient id="lgi-iris" cx=".38" cy=".3" r=".75"><stop offset="0" stop-color="#5a4a86"/><stop offset=".55" stop-color="#2a1d48"/><stop offset="1" stop-color="#0f0a1c"/></radialGradient>
       <linearGradient id="lgi-mouth" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="#5a0f26"/><stop offset="1" stop-color="#b3294f"/></linearGradient>
       <radialGradient id="lgi-blush"><stop offset="0" stop-color="#ff5c86" stop-opacity=".75"/><stop offset="1" stop-color="#ff5c86" stop-opacity="0"/></radialGradient>
       <radialGradient id="lgi-blushb"><stop offset="0" stop-color="#6fb8ff" stop-opacity=".7"/><stop offset="1" stop-color="#6fb8ff" stop-opacity="0"/></radialGradient>`;
  function sprite() {
    let el = document.getElementById("lgi-defs");
    if (el) return el;
    el = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    el.id = "lgi-defs"; el.setAttribute("aria-hidden", "true"); el.setAttribute("width", "0"); el.setAttribute("height", "0");
    el.style.cssText = "position:absolute;width:0;height:0;overflow:hidden;pointer-events:none";
    el.innerHTML = "<defs>" + Object.entries(RAMPS).map(([k, [a, b]]) =>
      `<linearGradient id="lgi-${k}" x1="0" y1="0" x2=".35" y2="1"><stop offset="0" stop-color="${a}"/><stop offset="1" stop-color="${b}"/></linearGradient>`).join("") +
      `<radialGradient id="lgi-shd"><stop offset="0" stop-color="#062a3a" stop-opacity=".38"/><stop offset="1" stop-color="#062a3a" stop-opacity="0"/></radialGradient>
       <radialGradient id="lgi-gloss"><stop offset="0" stop-color="#fff" stop-opacity=".95"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>
       <radialGradient id="lgi-glow"><stop offset="0" stop-color="#ffe680" stop-opacity=".9"/><stop offset=".55" stop-color="#ffb84d" stop-opacity=".35"/><stop offset="1" stop-color="#ffb84d" stop-opacity="0"/></radialGradient>
       <radialGradient id="lgi-spot" cx=".35" cy=".25" r=".8"><stop offset="0" stop-color="#fff" stop-opacity=".55"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient>` + FACE_DEFS +
      "</defs>";
    (document.body || ROOT).appendChild(el);
    return el;
  }
  const personGrad = new Set();
  function pgrad(c) {  // a glossy bubble in the person's own app colour
    const k = c.replace("#", "").toLowerCase();
    if (!personGrad.has(k)) {
      personGrad.add(k);
      const g = document.createElementNS("http://www.w3.org/2000/svg", "radialGradient");
      g.id = "lgi-pc-" + k; g.setAttribute("cx", ".32"); g.setAttribute("cy", ".22"); g.setAttribute("r", ".95");
      g.innerHTML = `<stop offset="0" stop-color="${mix(c, "#ffffff", .55)}"/><stop offset=".55" stop-color="${c}"/><stop offset="1" stop-color="${mix(c, "#0b2a44", .3)}"/>`;
      sprite().firstChild.appendChild(g);
    }
    return `url(#lgi-pc-${k})`;
  }

  /* ---------- drawing bits ---------- */
  const shadow = (cx = 24, cy = 44, rx = 15) => `<ellipse cx="${cx}" cy="${cy}" rx="${rx}" ry="${(rx / 5.5).toFixed(1)}" fill="${U("shd")}"/>`;
  const shine = (x, y, rx, ry, rot = -30) => `<ellipse cx="${x}" cy="${y}" rx="${rx}" ry="${ry}" fill="${U("gloss")}" transform="rotate(${rot} ${x} ${y})"/>`;
  const spark = (x, y, r, cls = "lgi-tw", fill = "#fff7b8") =>
    `<path class="${cls}" d="M${x} ${y - r}Q${x + r * .22} ${y - r * .22} ${x + r} ${y}Q${x + r * .22} ${y + r * .22} ${x} ${y + r}Q${x - r * .22} ${y + r * .22} ${x - r} ${y}Q${x - r * .22} ${y - r * .22} ${x} ${y - r}Z" fill="${fill}" ${s(1)}/>`;
  const heart = (cx, cy, r) => `M${cx} ${cy + r * .95}C${cx - r * 1.7} ${cy - r * .15} ${cx - r * .95} ${cy - r * 1.45} ${cx} ${cy - r * .45}C${cx + r * .95} ${cy - r * 1.45} ${cx + r * 1.7} ${cy - r * .15} ${cx} ${cy + r * .95}Z`;
  /* ---------- faces: every icon has one, and it feels something ----------
     Owner: "icons not emotional enough". A face is drawn from parts, sized for where it is shown:
       eyes   big glossy ovals: a radial-gradient iris (the soft volume of Microsoft's Fluent 3D emoji, MIT: the shading
              technique only, applied to our own drawn shapes; no art copied), a large catch-light and a small bounce-light
       brows  always drawn: their tilt carries most of the feeling at 28 px
       mouth  shaped per feeling, a shaded inside and a tongue when it is open
       blush  soft radial cheeks (cool blue when worried)
     The expression set, picked by context (rowLook for list rows, NAVFACE for the nav):
       happy     open smile, brows soft                                   plain rows; the nav (with a blink)
       worried   brows up in the middle, wobbly mouth, sweat drop          To assign, Check amount, still owes
       confused  one brow up one down, uneven eyes, squiggle mouth, "?"    Duplicate
       sleepy    droopy shut eyes, a little "o", a bubble, z z             Ignored, Not counted, Combined
       proud     smug ^ ^ eyes, brows up, wide toothy grin, sparkle        Assigned, Paid, settled, top merchants
       excited   huge starry eyes, big open laugh, confetti               refunds, money in, a party
     The icons' own personalities (joy, love, wow, wink, calm, grin, sheep, curious) are drawn with the same parts.
     Small placements scale the features up (FB) more than their spacing, with a floor (KMIN), so a face still reads
     at 28 px (nav) and 40 px (rows). Every face has an everyday (.lgi-f0) and a delighted (.lgi-f1) expression that
     the CSS swaps in when the icon is pointed at, tapped or focused. */
  const ALIAS = { worry: "worried", sleep: "sleepy", ecstatic: "excited" };
  const DELIGHT = { happy: "excited", worried: "happy", confused: "joy", sleepy: "wow", proud: "excited", excited: "love",
    calm: "joy", wink: "joy", grin: "love", joy: "love", love: "love", wow: "joy", sheep: "grin", curious: "joy" };
  const MOODS = ["happy", "worried", "confused", "sleepy", "proud", "excited"];
  const EYE0 = "#1d1630";
  /* size tiers: [face spacing factor, feature boost, smallest feature scale] */
  const TIERS = { s: [1.05, 1.7, 1.2], m: [1.12, 1.3, .92], l: [1, 1.12, .62] };
  let MOODX = null, FACEK = 1, FB = 1.12, KMIN = .62;
  const tierOf = px => !px ? "l" : px <= 30 ? "s" : px <= 46 ? "m" : "l";
  const n2 = v => +v.toFixed(2);
  function expr(x, y, s, f, mood, eye) {
    const ex = 3.9 * s, ey = y - .7 * s, my = y + 2.35 * s, sw = n2(1.2 * f), irisF = eye === EYE0 ? U("iris") : eye;
    const ln = (d, w = sw, c = eye) => `<path d="${d}" fill="none" stroke="${c}" stroke-width="${n2(w)}" stroke-linecap="round" stroke-linejoin="round"/>`;
    const P = (...a) => a.map(n2).join(" ");
    /* eyes */
    const open = (dx, g = 1, lx = 0, ly = 0) => { const cx = x + dx, rx = 1.75 * f * g, ry = 2.25 * f * g;
      return `<ellipse cx="${n2(cx)}" cy="${n2(ey)}" rx="${n2(rx)}" ry="${n2(ry)}" fill="${irisF}"/>` +
        `<circle cx="${n2(cx + .55 * f * g + lx * f)}" cy="${n2(ey - .85 * f * g + ly * f)}" r="${n2(.8 * f * g)}" fill="#fff"/>` +
        `<circle cx="${n2(cx - .6 * f * g + lx * f * .5)}" cy="${n2(ey + .9 * f * g)}" r="${n2(.36 * f * g)}" fill="#fff" opacity=".8"/>`; };
    const starry = dx => { const cx = x + dx, r = 1.25 * f;   // excited: a big glossy eye with a star for a catch-light
      return `<ellipse cx="${n2(cx)}" cy="${n2(ey)}" rx="${n2(2.05 * f)}" ry="${n2(2.6 * f)}" fill="${irisF}"/>` +
        `<path d="M${P(cx + .35 * f, ey - .6 * f - r)}Q${P(cx + .55 * f, ey - .8 * f)} ${P(cx + .35 * f + r, ey - .6 * f)}Q${P(cx + .55 * f, ey - .4 * f)} ${P(cx + .35 * f, ey - .6 * f + r)}Q${P(cx + .15 * f, ey - .4 * f)} ${P(cx + .35 * f - r, ey - .6 * f)}Q${P(cx + .15 * f, ey - .8 * f)} ${P(cx + .35 * f, ey - .6 * f - r)}Z" fill="#fff"/>` +
        `<circle cx="${n2(cx - .7 * f)}" cy="${n2(ey + 1.1 * f)}" r="${n2(.45 * f)}" fill="#fff" opacity=".85"/>`; };
    const up = dx => ln(`M${P(x + dx - 1.85 * f, ey + .7 * f)}Q${P(x + dx, ey - 2.1 * f)} ${P(x + dx + 1.85 * f, ey + .7 * f)}`, sw * 1.2);   // ^ shut, smiling
    const down = (dx, lash) => ln(`M${P(x + dx - 1.85 * f, ey - .1 * f)}Q${P(x + dx, ey + 1.7 * f)} ${P(x + dx + 1.85 * f, ey - .1 * f)}`, sw * 1.15) +
      (lash ? ln(`M${P(x + dx + (dx < 0 ? -1.85 : 1.85) * f, ey - .1 * f)}l${P((dx < 0 ? -.8 : .8) * f, .7 * f)}`, sw * .8) : "");   // shut, at rest
    const hrt = dx => `<path d="${heart(x + dx, ey, 2 * f)}" fill="#ff3d6e" stroke="#b3123f" stroke-width="${n2(.35 * f)}"/><circle cx="${n2(x + dx - .8 * f)}" cy="${n2(ey - .7 * f)}" r="${n2(.45 * f)}" fill="#fff" opacity=".85"/>`;
    /* brows: side = -1 left eye, +1 right; o = outer end lift, i = inner end lift, a = arch, l = whole lift */
    const brow = (dx, o, i, a = -.5, l = 0) => { const side = dx < 0 ? -1 : 1, by = ey - 3.25 * f - l * f;
      const ox = x + dx + side * 2 * f, ix = x + dx - side * 1.7 * f;
      return ln(`M${P(ox, by - o * f)}Q${P((ox + ix) / 2, by + a * f - (o + i) * f / 2)} ${P(ix, by - i * f)}`, sw * 1.05); };
    const brows = (o, i, a, l) => brow(-ex, o, i, a, l) + brow(ex, o, i, a, l);
    /* mouths */
    const openM = (w, d, tongue = true) => `<path d="M${P(x - w, my)}Q${P(x, my + .7 * f)} ${P(x + w, my)}Q${P(x + w * .92, my + d)} ${P(x, my + d)}Q${P(x - w * .92, my + d)} ${P(x - w, my)}Z" fill="${U("mouth")}" stroke="${eye}" stroke-width="${n2(sw * .75)}" stroke-linejoin="round"/>` +
      (tongue ? `<ellipse cx="${n2(x + .2 * f)}" cy="${n2(my + d * .72)}" rx="${n2(w * .48)}" ry="${n2(d * .24)}" fill="#ff7d9b"/>` : "");
    const teeth = (w) => `<path d="M${P(x - w * .78, my + .55 * f)}Q${P(x, my + 1.1 * f)} ${P(x + w * .78, my + .55 * f)}" fill="none" stroke="#fff" stroke-width="${n2(.95 * f)}" stroke-linecap="round"/>`;
    const smile = (w, d, dx = 0) => ln(`M${P(x - w + dx, my)}Q${P(x + dx, my + d)} ${P(x + w + dx, my)}`);
    const oM = (rx, ry, dx = 0) => `<ellipse cx="${n2(x + dx)}" cy="${n2(my + ry * .5)}" rx="${n2(rx)}" ry="${n2(ry)}" fill="${U("mouth")}" stroke="${eye}" stroke-width="${n2(sw * .7)}"/>`;
    let eyes, br, mouth;
    switch (mood) {
      case "worried": eyes = open(-ex, .95, -.15, -.35) + open(ex, .95, -.15, -.35); br = brows(-.5, 1.15, -.15, -.1);
        mouth = ln(`M${P(x - 2.5 * s, my + 1.3 * f)}Q${P(x - 1.25 * s, my + .1 * f)} ${P(x, my + 1.1 * f)}T${P(x + 2.5 * s, my + .9 * f)}`); break;
      case "confused": eyes = open(-ex, .8) + open(ex, 1.18, .2, -.2); br = brow(-ex, .1, -.6, .1) + brow(ex, .3, .9, -1.4, 1);
        mouth = ln(`M${P(x - 1.9 * s, my + 1 * f)}q${P(.95 * s, -1.1 * f)} ${P(1.9 * s, 0)}t${P(1.9 * s, -.2 * f)}`); break;
      case "sleepy": eyes = down(-ex, true) + down(ex, true); br = brows(-.2, -.2, .2, -.4);
        mouth = oM(.95 * f, .8 * f, .3 * f) + `<circle cx="${n2(x + 2.4 * s)}" cy="${n2(my + .6 * f)}" r="${n2(1 * f)}" fill="#e8f8ff" stroke="#7cc6ea" stroke-width="${n2(.4 * f)}" opacity=".9"/>`; break;
      case "proud": eyes = up(-ex) + up(ex); br = brows(.25, .6, -.9, .6);
        mouth = openM(2.9 * s, 3.1 * f, false) + teeth(2.9 * s); break;
      case "excited": eyes = starry(-ex) + starry(ex); br = brows(.4, .5, -1, 1.1); mouth = openM(3 * s, 4.4 * f); break;
      case "joy": eyes = up(-ex) + up(ex); br = brows(.1, .2, -.7, .3); mouth = openM(2.5 * s, 3.4 * f); break;
      case "love": eyes = hrt(-ex) + hrt(ex); br = brows(.2, .5, -.7, .5); mouth = openM(2.5 * s, 3.4 * f); break;
      case "wow": eyes = open(-ex, 1.1) + open(ex, 1.1); br = brows(.5, .6, -1, 1); mouth = oM(1.35 * f, 1.7 * f); break;
      case "wink": eyes = open(-ex) + up(ex); br = brow(-ex, .1, .2, -.6, .4) + brow(ex, -.2, -.3, .1, -.2);
        mouth = smile(2.3 * s, 2.7 * f) + `<ellipse cx="${n2(x + 1 * s)}" cy="${n2(my + 1.7 * f)}" rx="${n2(1 * f)}" ry="${n2(.8 * f)}" fill="#ff6f91"/>`; break;
      case "calm": eyes = down(-ex) + down(ex); br = brows(-.1, -.1, -.3, -.3); mouth = smile(2 * s, 1.9 * f); break;
      case "grin": eyes = open(-ex) + open(ex); br = brows(.1, .3, -.6, .3); mouth = openM(2.8 * s, 3 * f, false) + teeth(2.8 * s); break;
      case "sheep": eyes = open(-ex - .8 * f, 1, -.6, .3) + open(ex - .8 * f, 1, -.6, .3); br = brows(-.3, .7, -.2, 0);
        mouth = ln(`M${P(x - 2 * s, my + .5 * f)}Q${P(x + .1 * s, my + 2.2 * f)} ${P(x + 2.4 * s, my - .3 * f)}`); break;
      case "curious": eyes = open(-ex, 1, .2, -.3) + open(ex, 1.18, .2, -.3); br = brow(-ex, .1, .1, -.3) + brow(ex, .2, .5, -1.5, 1); mouth = oM(.95 * f, 1.15 * f, .9 * f); break;
      default: eyes = open(-ex) + open(ex); br = brows(.15, .25, -.7, .2); mouth = openM(2.4 * s, 2.9 * f);   // happy
    }
    return `<g class="lgi-eye">${eyes}</g>${br}${mouth}`;
  }
  function face(x, y, k = 1, mood = "happy", eye = EYE0) {
    if (MOODX) mood = MOODX;
    mood = ALIAS[mood] || mood;
    const f = Math.max(k * FACEK * FB, KMIN), sp = Math.max(k * FACEK, .8 * f);
    const ex = 3.9 * sp, cool = mood === "worried", big = mood === "sheep" || mood === "excited" || mood === "proud" ? 1.25 : 1;
    const bx = ex + 1.75 * f, by = y + 1.45 * sp, brx = n2(2.5 * f * big), bry = n2(1.55 * f * big), bf = U(cool ? "blushb" : "blush");
    const blush = `<ellipse cx="${n2(x - bx)}" cy="${n2(by)}" rx="${brx}" ry="${bry}" fill="${bf}"/><ellipse cx="${n2(x + bx)}" cy="${n2(by)}" rx="${brx}" ry="${bry}" fill="${bf}"/>`;
    const dx = x + ex + 2.9 * f, dy = y - 4.6 * sp;
    const sweat = cool ? `<path class="lgi-drop" d="M${n2(dx)} ${n2(dy)}q${n2(2 * f)} ${n2(2.9 * f)} 0 ${n2(4.1 * f)}q${n2(-2 * f)} ${n2(-1.2 * f)} 0 ${n2(-4.1 * f)}Z" fill="#9fe0ff" ${s(.7)}/><path d="M${n2(dx - .5 * f)} ${n2(dy + 2.4 * f)}q.3 ${n2(-.9 * f)} ${n2(.6 * f)} ${n2(-1.2 * f)}" stroke="#fff" stroke-width="${n2(.5 * f)}" fill="none" stroke-linecap="round"/>` : "";
    return `<g class="lgi-face">${blush}<g class="lgi-f0">${expr(x, y, sp, f, mood, eye)}${sweat}</g><g class="lgi-f1">${expr(x, y, sp, f, DELIGHT[mood] || "joy", eye)}</g></g>`;
  }
  function gearPath(cx, cy, ro, ri, n) {
    const p = Math.PI * 2 / n; let d = "";
    for (let i = 0; i < n; i++) {
      const a = i * p - Math.PI / 2;
      [[ri, a - p * .3], [ro, a - p * .17], [ro, a + p * .17], [ri, a + p * .3]].forEach(([r, t], j) =>
        d += (i === 0 && j === 0 ? "M" : "L") + (cx + r * Math.cos(t)).toFixed(2) + " " + (cy + r * Math.sin(t)).toFixed(2));
    }
    return d + "Z";
  }
  const coin = (cx, cy, r, mood = "joy", rupee = true) =>
    `<circle cx="${cx}" cy="${cy + r * .14}" r="${r}" fill="#c98200" ${S}/><circle cx="${cx}" cy="${cy}" r="${r}" fill="${U("gold")}" ${S}/>
     <circle cx="${cx}" cy="${cy}" r="${r * .74}" fill="none" stroke="#d99500" stroke-width="${(r * .1).toFixed(2)}" opacity=".7"/>
     ${rupee ? `<text x="${cx}" y="${cy - r * .22}" font-size="${(r * .62).toFixed(1)}" font-weight="900" text-anchor="middle" fill="#b86e00" font-family="system-ui,sans-serif">₹</text>` : ""}
     ${face(cx, cy + (rupee ? r * .3 : 0), r / 11, mood)}${shine(cx - r * .45, cy - r * .5, r * .32, r * .18)}`;
  function house(mood = "happy") {
    return `<rect x="30" y="7" width="5" height="10" rx="1" fill="${U("wood")}" ${S}/>
      <path class="lgi-rise" d="${heart(32.5, 3.6, 2)}" fill="#ff6f91" ${s(1)}/>
      <path d="M10 22V38.5Q10 41 12.5 41H35.5Q38 41 38 38.5V22Z" fill="${U("blueg")}" ${S}/>
      <path d="M8 31H10M38 31H40" stroke="#4d6a85" stroke-width="1.2"/>
      <path d="M5.5 23.5L24 8L42.5 23.5Q43 25.5 41 25.4L24 12.5L7 25.4Q5 25.5 5.5 23.5Z" fill="${U("coral")}" ${S}/>
      <circle cx="24" cy="19" r="2.6" fill="#ffe27a" ${s(1.2)}/>
      <rect x="27" y="29" width="7.5" height="12" rx="1.6" fill="${U("wood")}" ${S}/><circle cx="32.5" cy="35.5" r=".9" fill="#ffd166"/>
      ${face(18, 31.5, .78, mood)}${shine(13, 25.5, 2.6, 1.2)}`;
  }
  function planet(body, ring, mood) {
    return `${shadow(24, 44.5, 12)}
      <ellipse cx="24" cy="24" rx="21" ry="6" fill="none" stroke="${U(ring)}" stroke-width="3.6" transform="rotate(-20 24 24)"/>
      <ellipse cx="24" cy="24" rx="21" ry="6" fill="none" stroke="${INK}" stroke-width=".9" opacity=".5" transform="rotate(-20 24 24)"/>
      <circle cx="24" cy="24" r="12.5" fill="${U(body)}" ${S}/>
      <path d="M13 20Q24 23 35 19.5M12.5 28Q24 31 35.5 27" fill="none" stroke="#fff" stroke-width="1.6" opacity=".35" stroke-linecap="round"/>
      ${face(24, 25, .88, mood)}
      <path d="M3 24A21 6 0 0 0 45 24" fill="none" stroke="${U(ring)}" stroke-width="3.6" transform="rotate(-20 24 24)"/>
      <path d="M3 24A21 6 0 0 0 45 24" fill="none" stroke="${INK}" stroke-width=".9" opacity=".5" transform="rotate(-20 24 24)"/>
      ${shine(18.5, 16.5, 4, 2.2)}${spark(41, 8, 3.2)}${spark(7, 38, 2.4, "lgi-tw lgi-d2")}<circle cx="40.5" cy="33" r="2.4" fill="${U("sand")}" ${s(1)}/>`;
  }
  function receipt(withCoin) {
    return `${shadow(23, 44, 13)}
      <path d="M8 5H36V40L32.5 37.5L29 40L25.5 37.5L22 40L18.5 37.5L15 40L11.5 37.5L8 40Z" fill="${U("white")}" ${S}/>
      <path d="M8.8 5.8H35.2V10H8.8Z" fill="${U("sea")}" opacity=".85"/>
      <path d="M13 15H31M13 19.5H25" stroke="#9fb7c9" stroke-width="2.2" stroke-linecap="round"/>
      ${face(withCoin ? 20 : 22, 28, .95, withCoin ? "happy" : "wink")}${shine(13, 13, 2.6, 1.1, 0)}
      ${withCoin ? coin(35.5, 33.5, 8, "joy", false) : `<path class="lgi-beat" d="${heart(31, 32, 2.6)}" fill="#ff5a5f" ${s(1)}/><text x="31" y="9.4" font-size="4.5" font-weight="900" text-anchor="middle" fill="#fff" font-family="system-ui,sans-serif">₹</text>`}`;
  }

  /* a speech bubble holding a "?" (everyday) that becomes "!" (pointed at): what a to-assign row is asking you */
  const ASK = (cx, cy, r) => `<g class="lgi-ask"><path d="M${cx - r * .55} ${cy + r * .8}L${cx - r * .95} ${cy + r * 1.35}L${cx - r * .1} ${cy + r * .95}Z" fill="#fff" ${s(1.1)}/>
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="#fff" ${s(1.3)}/><path d="M${cx - r * .62} ${cy + r * .78}L${cx - r * .2} ${cy + r * .93}" stroke="#fff" stroke-width="2.4"/>
      <text class="lgi-q0" x="${cx}" y="${cy + r * .42}" font-size="${(r * 1.35).toFixed(1)}" font-weight="900" text-anchor="middle" fill="#1f86e0" font-family="system-ui,sans-serif">?</text>
      <text class="lgi-q1" x="${cx}" y="${cy + r * .45}" font-size="${(r * 1.35).toFixed(1)}" font-weight="900" text-anchor="middle" fill="#ff5a5f" font-family="system-ui,sans-serif">!</text></g>`;
  /* What a feeling adds around a row's icon, so the meaning reads at a glance even at 44 px:
     curious (to assign) asks "?", worry (owes / check the amount) sweats a big drop, joy (settled, paid, top merchant)
     sparkles, ecstatic (a party) throws confetti, calm (ignored / duplicate) dozes off. */
  const MOODFX = {
    confused: () => ASK(39.5, 7.5, 9.5),
    worried: () => `<g class="lgi-sweat"><path d="M41 -1Q48.5 9 41 13.2Q33.5 9 41 -1Z" fill="#9fe0ff" ${s(1.3)}/><path d="M38.4 8.4Q38.6 5.4 40.4 3.4" stroke="#fff" stroke-width="1.4" fill="none" stroke-linecap="round"/></g>
      <path class="lgi-sweat lgi-d2" d="M5 3Q9 8.6 5 11Q1 8.6 5 3Z" fill="#9fe0ff" ${s(1)}/><path d="M1.5 16L-1.5 15M2.5 20.5L-1 21" stroke="#5aa8d6" stroke-width="1.3" stroke-linecap="round"/>`,
    proud: () => `${spark(41, 5.5, 5.2)}${spark(5, 8, 3.6, "lgi-tw lgi-d2")}${spark(45.5, 26, 3, "lgi-tw lgi-d3", "#c9f6ff")}`,
    excited: () => `<g class="lgi-conf"><rect x="35" y="1.5" width="4.2" height="2.4" rx=".8" fill="#ff5a5f" transform="rotate(30 37 2.7)"/><rect x="2.5" y="5" width="4.2" height="2.4" rx=".8" fill="#1f86e0" transform="rotate(-25 4.6 6.2)"/>
      <circle cx="44" cy="10" r="1.7" fill="#ffb300"/><circle cx="10" cy="1.5" r="1.5" fill="#ec4899"/><rect x="42" y="20" width="3.8" height="2.2" rx=".8" fill="#22a447" transform="rotate(60 44 21)"/></g>${spark(27, 1, 2.6, "lgi-tw lgi-d2")}`,
    sleepy: () => `<g fill="#3d8fd0" font-weight="900" font-family="system-ui,sans-serif" stroke="#fff" stroke-width="1.4" paint-order="stroke" stroke-linejoin="round"><text class="lgi-rise" x="35" y="12" font-size="12">z</text><text class="lgi-rise lgi-d2" x="41.5" y="5" font-size="8.5">z</text></g>`
  };
  Object.assign(MOODFX, { curious: MOODFX.confused, worry: MOODFX.worried, joy: MOODFX.proud, ecstatic: MOODFX.excited, calm: MOODFX.sleepy });


  /* ---------- the icon set (48 × 48) ---------- */
  const ICONS = {
    /* nav */
    home: () => `${shadow(24, 44.5, 16)}
      <path d="M3.5 41.5Q9 38.5 14.5 41.5T25.5 41.5T36.5 41.5T45 40.8" fill="none" stroke="${U("sea")}" stroke-width="3" stroke-linecap="round"/>
      <path d="M20.5 42C21 37 21.6 33 20 29H28C26.4 33 27 37 27.5 42Z" fill="${U("wood")}" ${S}/>
      <g fill="${U("leaf")}" ${S}><circle cx="12.5" cy="21.5" r="8"/><circle cx="35.5" cy="21.5" r="8"/><circle cx="24" cy="13.5" r="10"/></g>
      ${shine(19, 7.5, 3.4, 1.6)}${shine(8.5, 17.5, 2.2, 1.1)}
      <rect x="15" y="20" width="18" height="12.5" rx="2.4" fill="${U("sand")}" ${S}/>
      <path d="M12 21.5L24 11.5L36 21.5Z" fill="${U("coral")}" ${S}/>
      <circle cx="24" cy="17.4" r="1.9" fill="#ffe27a" ${s(1.1)}/>
      ${face(24, 26, .78, "happy")}${spark(42, 9, 2.8)}`,
    inbox: () => `${shadow(24, 44.5, 15)}
      <path class="lgi-rise" d="${heart(24, 8.5, 3.6)}" fill="${U("coral")}" ${S}/>
      <path d="M9 21L24 15L39 21L24 27Z" fill="#7a4a1e" ${S}/>
      <path d="M9 21L2.8 15.8L17.6 10.4L24 15Z" fill="${U("boxl")}" ${S}/><path d="M39 21L45.2 15.8L30.4 10.4L24 15Z" fill="${U("boxl")}" ${S}/>
      <path d="M9 21L24 27V43L9 37Z" fill="${U("boxd")}" ${S}/><path d="M24 27L39 21V37L24 43Z" fill="${U("box")}" ${S}/>
      <path d="M13.5 22.8L18.5 24.8V40.8L13.5 38.8Z" fill="#f6dfb0" opacity=".85"/>
      ${face(31.6, 31.5, .72, "wow")}${spark(40, 7, 2.8)}${spark(8, 8, 2, "lgi-tw lgi-d2")}`,
    list: () => receipt(true),
    people: () => `${shadow(24, 44.5, 17)}
      <path class="lgi-beat" d="${heart(24, 6.5, 3)}" fill="${U("red")}" ${s(1.2)}/>
      <path d="M3 41Q3.5 30.5 12.5 30Q21.5 30.5 22 41Z" fill="${U("pink")}" ${S}/><circle cx="12.5" cy="21.5" r="7" fill="#f2c6a0" ${S}/>
      <path d="M5.8 21C5.6 15 9 13.5 12.5 13.5S19.4 15 19.2 21C17.5 17.5 15 17 12.5 17.2S7.5 17.5 5.8 21Z" fill="#3a2414" ${s(1.2)}/>${face(12.5, 22.5, .55, "joy")}
      <path d="M26 41Q26.5 30.5 35.5 30Q44.5 30.5 45 41Z" fill="${U("sun")}" ${S}/><circle cx="35.5" cy="21.5" r="7" fill="#c98d63" ${S}/>
      <g fill="#24160c" ${s(1)}><circle cx="30.5" cy="17" r="2.6"/><circle cx="33.8" cy="15" r="2.8"/><circle cx="37.6" cy="15" r="2.8"/><circle cx="40.6" cy="17.4" r="2.5"/></g>${face(35.5, 22.5, .55, "happy")}
      <path d="M13 44Q13.5 32.5 24 32Q34.5 32.5 35 44Z" fill="${U("purple")}" ${S}/><circle cx="24" cy="24" r="8.2" fill="#d9a27a" ${S}/>
      <path d="M15.9 23.5C15.6 16.5 19.5 15 24 15S32.4 16.5 32.1 23.5C30 19.5 27 19.2 24 19.4S18 19.5 15.9 23.5Z" fill="#1b120c" ${s(1.2)}/>
      ${face(24, 25.5, .66, "happy")}${shine(20.5, 19.5, 1.8, .9)}`,
    orbit: () => planet("purple", "sun", "joy"),
    /* Recurring: a calendar page with a round-trip arrow (bills that come back every month) */
    repeat: () => `${shadow(24, 44.5, 14)}
      <rect x="8" y="10" width="32" height="31" rx="5" fill="${U("white")}" ${S}/>
      <path d="M8 15Q8 10 13 10H35Q40 10 40 15V18.5H8Z" fill="${U("coral")}" ${S}/>
      <path d="M16 6.5V13M32 6.5V13" stroke="${INK}" stroke-width="2.6" stroke-linecap="round"/>
      <path d="M15.5 27A9 9 0 0 1 31.5 23.5" fill="none" stroke="${U("teal")}" stroke-width="2.6" stroke-linecap="round"/>
      <path d="M29.2 20L34 23.6L28.6 25.6Z" fill="${U("teal")}" ${s(1)}/>
      ${face(24, 32, .6, "happy")}${shine(13.5, 13.5, 2.4, 1.1)}${spark(42.5, 7.5, 2.6)}`,
    gear: () => `${shadow(24, 44.5, 14)}
      <path d="${gearPath(24, 23, 18, 14, 9)}" fill="${U("teal")}" ${S}/>
      <circle cx="24" cy="23" r="9.8" fill="${U("white")}" ${S}/>
      ${face(24, 23.6, .82, "wink")}${shine(15, 10, 3, 1.4)}${spark(41.5, 40, 2.8)}`,

    /* flat ledger + Nebula categories */
    bento: () => `${shadow(24, 45, 16)}
      <g class="lgi-steam" fill="none" stroke="#9cc3dc" stroke-width="1.8" stroke-linecap="round"><path d="M17 8.5Q15.5 6 17 4T17 .5"/><path d="M31 8.5Q29.5 6 31 4T31 .5"/></g>
      <path d="M11.5 15V8.6Q11.5 5.4 14.7 5.4H33.3Q36.5 5.4 36.5 8.6V15" fill="none" stroke="${INK}" stroke-width="4.2" stroke-linecap="round"/>
      <path d="M11.5 15V8.6Q11.5 5.4 14.7 5.4H33.3Q36.5 5.4 36.5 8.6V15" fill="none" stroke="${U("steel")}" stroke-width="2.2" stroke-linecap="round"/>
      <rect x="20.5" y="3.4" width="7" height="4" rx="2" fill="${U("coral")}" ${s(1.2)}/>
      <rect x="9.5" y="11.5" width="29" height="5" rx="2.5" fill="${U("steel")}" ${S}/>
      <rect x="8.5" y="16" width="31" height="8" rx="3" fill="${U("coral")}" ${S}/><path d="M11 18.2H37" stroke="#fff" stroke-width="1.1" opacity=".45" stroke-linecap="round"/>
      <rect x="7.5" y="23.5" width="33" height="12.5" rx="3.6" fill="${U("orange")}" ${S}/><path d="M10 26H38" stroke="#fff" stroke-width="1.1" opacity=".45" stroke-linecap="round"/>
      <rect x="8.5" y="35.5" width="31" height="7.5" rx="3" fill="${U("steel")}" ${S}/><path d="M11 38H37" stroke="#fff" stroke-width="1.1" opacity=".7" stroke-linecap="round"/>
      <g fill="${U("steel")}" ${s(1.2)}><rect x="5" y="14" width="3.2" height="27" rx="1.6"/><rect x="39.8" y="14" width="3.2" height="27" rx="1.6"/></g>
      <g fill="#7c8fa1"><circle cx="6.6" cy="20" r=".8"/><circle cx="6.6" cy="29.7" r=".8"/><circle cx="41.4" cy="20" r=".8"/><circle cx="41.4" cy="29.7" r=".8"/></g>
      <path d="M33 16.4Q35.5 12.6 38.4 13.8Q36.6 16.6 33 16.4Z" fill="${U("leaf")}" ${s(.9)}/><path d="M12.5 16.4Q13 13.4 16 13.2" stroke="#e02f3f" stroke-width="1.6" fill="none" stroke-linecap="round"/>
      ${face(24, 29.2, .95, "happy")}${shine(12.5, 13.2, 2.4, .9, 0)}${shine(11.5, 27, 1.6, 2.4, 10)}${spark(44.5, 8, 2.6)}`,
    noodles: () => `${shadow(24, 45, 14)}
      <g class="lgi-steam" fill="none" stroke="#8fb9d3" stroke-width="2" stroke-linecap="round"><path d="M14 13Q12 10 14 7.5T14 2.5"/><path d="M20 14Q18 11 20 8.5T20 3.5"/></g>
      <ellipse cx="24" cy="24" rx="18" ry="5" fill="${U("orange")}" ${S}/>
      <ellipse cx="15.5" cy="23" rx="4.2" ry="2.8" fill="#fff" ${s(1.1)}/><circle cx="15.5" cy="23" r="1.7" fill="${U("sun")}"/>
      <circle cx="30.5" cy="22.6" r="2.8" fill="#fff" ${s(1.1)}/><path d="M29.4 22.6Q30.5 21 31.6 22.6T29.8 23.4" fill="none" stroke="#ff6f91" stroke-width="1"/>
      <path d="M6 24Q6 42 24 42Q42 42 42 24Z" fill="${U("coral")}" ${S}/>
      <path d="M9.5 30.5Q13 28 16.5 30.5T23.5 30.5T30.5 30.5T38.5 30.5" fill="none" stroke="#fff" stroke-width="1.5" opacity=".85" stroke-linecap="round"/>
      ${face(24, 35.5, .72, "joy")}<rect x="17.5" y="41" width="13" height="3" rx="1.5" fill="${U("coral")}" ${s(1.2)}/>
      <path d="M26 21.5Q24.5 17 27 14T26.5 8.5M28.5 21.5Q27 17 29.5 14T29 9" fill="none" stroke="${U("sun")}" stroke-width="1.8" stroke-linecap="round"/>
      <path d="M33 3L25 21M38 4L28 21.5" stroke="${U("wood")}" stroke-width="2.4" stroke-linecap="round"/>${shine(11, 34, 2.4, 1.2, 40)}`,
    cart: () => `${shadow(25, 44.5, 15)}
      <circle cx="17.5" cy="14" r="4.6" fill="${U("red")}" ${s(1.3)}/><path d="M16 9.8Q17.5 8.5 19 9.8" stroke="#2d8a3e" stroke-width="1.4" fill="none"/>
      <path d="M24.5 18L28 4.8L31.5 18Z" fill="${U("orange")}" ${s(1.3)}/><path d="M27 9.5H29.3M26.3 13H30.3" stroke="#c25a10" stroke-width="1"/>
      <path d="M33.5 18C32 11 35 7 38.5 6.5C39.5 11 38.5 15 36 18Z" fill="${U("leaf")}" ${s(1.3)}/>
      <path d="M3.5 11H8.5L10.5 18" fill="none" ${s(2.4)}/><path d="M2.6 11H6" stroke="#ff5a5f" stroke-width="3.2" stroke-linecap="round"/>
      <path d="M10 17.5H41L37 33H14Z" fill="${U("sea")}" ${S}/>
      <path d="M16.5 21.5H38.8M15.5 25.3H37.8" stroke="#fff" stroke-width="1" opacity=".45"/>
      ${face(25.5, 25.2, .76, "happy")}
      <path d="M14 33L12.8 37H37.5" fill="none" ${s(2)}/>
      <g fill="#34495e" ${S}><circle cx="17" cy="39.6" r="3"/><circle cx="34" cy="39.6" r="3"/></g><circle cx="17" cy="39.6" r="1" fill="#cfdbe6"/><circle cx="34" cy="39.6" r="1" fill="#cfdbe6"/>
      ${shine(15, 20, 2.4, 1, -10)}`,
    basket: () => `${shadow(24, 44.5, 16)}
      <path d="M13.5 21L7 4.5" stroke="${U("leaf")}" stroke-width="4.4" stroke-linecap="round"/><path d="M13.5 21L10.5 13" stroke="#f3fbe8" stroke-width="4.4" stroke-linecap="round"/>
      <path d="M29.5 21L37 5.5L39.5 9Z" fill="${U("orange")}" ${s(1.2)}/><path d="M37 5.5L39 2.5M38.5 6.5L41.5 4.8" stroke="#22a447" stroke-width="1.6" stroke-linecap="round"/>
      <path d="M10 20Q24 1 38 20" fill="none" stroke="${U("wood")}" stroke-width="3.2" stroke-linecap="round"/>
      <circle cx="21" cy="17" r="4.6" fill="${U("red")}" ${s(1.2)}/><circle cx="19.8" cy="15.6" r="1" fill="#fff"/>
      <path d="M6.5 21H41.5L37.8 39.5Q37.3 42 34.8 42H13.2Q10.7 42 10.2 39.5Z" fill="${U("wood")}" ${S}/>
      <path d="M8.5 27.5H39.5M9.5 33.5H38.5M15 22V41.5M24 22V42M33 22V41.5" stroke="#7c4520" stroke-width="1" opacity=".55"/>
      <rect x="4.5" y="18.5" width="39" height="5" rx="2.5" fill="${U("boxl")}" ${S}/>
      <rect x="16" y="26.5" width="16" height="10.5" rx="4" fill="#ffe7c2" ${s(1)} opacity=".95"/>${face(24, 31.2, .7, "happy")}`,
    bulb: () => `<circle class="lgi-glow" cx="24" cy="18.5" r="18" fill="${U("glow")}"/>
      <path d="M24 1V3.5M8 6L10 8M40 6L38 8M3 18.5H5.5M42.5 18.5H45" stroke="#ffb300" stroke-width="2" stroke-linecap="round"/>
      <path d="M24 5C32.5 5 37.5 11 37.5 18.2C37.5 24 33.4 26.4 31.4 30.4L30.6 33H17.4L16.6 30.4C14.6 26.4 10.5 24 10.5 18.2C10.5 11 15.5 5 24 5Z" fill="${U("sun")}" ${S}/>
      ${face(24, 19, .95, "joy")}${shine(17.5, 11.5, 3.5, 1.8)}
      <rect x="17.2" y="33" width="13.6" height="3.6" rx="1.4" fill="${U("steel")}" ${S}/><rect x="18.2" y="36.6" width="11.6" height="3.2" rx="1.4" fill="${U("steel")}" ${S}/>
      <path d="M21 39.8H27L25.6 42.6H22.4Z" fill="#5f7f9c" ${s(1.2)}/>`,
    house: () => `${shadow(24, 44.5, 17)}${house("happy")}`,
    homegarden: () => `${shadow(24, 44.5, 18)}<g transform="translate(9 4) scale(.82)">${house("joy")}</g>
      <path d="M8.5 42V31" stroke="${U("wood")}" stroke-width="3" stroke-linecap="round"/>
      <g fill="${U("leaf")}" ${S}><circle cx="8.5" cy="25" r="6.5"/><circle cx="5" cy="30" r="3.6"/><circle cx="12.5" cy="30" r="3.6"/></g>
      ${shine(6.5, 21.5, 2, 1)}<path d="M3 43.2H45" stroke="${U("leaf")}" stroke-width="2.4" stroke-linecap="round"/>`,
    bag: () => `${shadow(24, 44.5, 16)}
      <path d="M15 15L13 9L18 12L21 7L24 12L27 7L30 12L35 9L33 15Z" fill="${U("sun")}" ${s(1.2)}/>
      <path d="M17 18V12Q17 5.5 24 5.5Q31 5.5 31 12V18" fill="none" ${s(2.4)}/>
      <path d="M9 15H39L41.5 39.5Q41.7 42 39.2 42H8.8Q6.3 42 6.5 39.5Z" fill="${U("pink")}" ${S}/>
      <path d="M9 15H39L39.3 18.5H8.7Z" fill="#fff" opacity=".35"/>
      <circle cx="17" cy="18" r="1.3" fill="${INK}"/><circle cx="31" cy="18" r="1.3" fill="${INK}"/>
      ${face(24, 29.5, .95, "love")}${shine(12, 21, 2.4, 1.2, -60)}
      <path d="M38 23L44 25.5L42.5 30.5L36.8 28.5Z" fill="${U("sun")}" ${s(1.1)}/>${spark(42, 9, 3)}`,
    auto: () => `${shadow(24, 45, 17)}
      <path d="M8.5 18.5Q8.5 6.5 24 6.5Q39.5 6.5 39.5 18.5Z" fill="${U("night")}" ${S}/>
      <path d="M12 10.5Q24 5.5 36 10.5" stroke="#fff" stroke-width="1" opacity=".3" fill="none"/>
      <circle cx="5" cy="21" r="2" fill="${U("steel")}" ${s(1.1)}/><circle cx="43" cy="21" r="2" fill="${U("steel")}" ${s(1.1)}/>
      <path d="M6.5 21.5H8.5M39.5 21.5H41.5" stroke="${INK}" stroke-width="1.2"/>
      <g fill="#2b2f3a" ${S}><circle cx="10.5" cy="39.5" r="3.6"/><circle cx="37.5" cy="39.5" r="3.6"/><rect x="20" y="36" width="8" height="8.6" rx="3.4"/></g>
      <path d="M8 18.5H40V34Q40 38 36 38H12Q8 38 8 34Z" fill="${U("sun")}" ${S}/>
      <path d="M8.4 31H39.6V34Q39.6 37.6 36 37.6H12Q8.4 37.6 8.4 34Z" fill="${U("leaf")}"/>
      <path d="M8 31H40" stroke="${INK}" stroke-width="1.2"/>
      <path d="M12 18.5H36L34.5 23.5H13.5Z" fill="${U("glass")}" ${s(1.3)}/><path d="M15 19.8L18 19.8L17 22.4H15.4Z" fill="#fff" opacity=".8"/>
      ${face(24, 27, .72, "joy")}
      <circle class="lgi-glow" cx="24" cy="34.3" r="2.3" fill="#fff8c4" ${s(1.1)}/>${shine(12, 10.5, 2.2, 1, -30)}`,
    receipt: () => receipt(false),
    /* merchants (owner: "icons not emotional enough"; the expense rows were a wall of identical receipts) */
    giftcard: () => `${shadow(24, 44.5, 17)}
      <g transform="rotate(-8 24 26)">
        <rect x="4.5" y="13" width="39" height="26" rx="4.5" fill="${U("purple")}" ${S}/>
        <path d="M5.4 33.5H42.6" stroke="#fff" stroke-width="1" opacity=".3"/>
        <rect x="29" y="13.8" width="5.4" height="24.4" fill="${U("sun")}"/><path d="M29 13.8V38.2M34.4 13.8V38.2" stroke="${INK}" stroke-width="1"/>
        <text x="8.6" y="21" font-size="6" font-weight="900" fill="#fff" font-family="system-ui,sans-serif">₹</text>
        <path d="M9 35.6H15M17.4 35.6H23.4" stroke="#fff" stroke-width="1.5" stroke-linecap="round" opacity=".65"/>
        ${face(18, 26, 1.02, "joy")}${shine(11, 16.4, 3.2, 1.1, 0)}
        <g class="lgi-beat"><path d="M31.7 13.5C26 4.5 20 9.5 27 13.8ZM31.7 13.5C37.4 4.5 43.4 9.5 36.4 13.8Z" fill="${U("sun")}" ${s(1.3)}/>
          <circle cx="31.7" cy="13.6" r="2.5" fill="${U("orange")}" ${s(1.2)}/></g>
      </g>${spark(43.5, 6.5, 3)}${spark(4.5, 41, 2.2, "lgi-tw lgi-d2")}`,
    sofa: () => `${shadow(24, 44.5, 20)}
      <g fill="${U("wood")}" ${s(1.2)}><rect x="8" y="36.5" width="3.6" height="6" rx="1.2"/><rect x="36.4" y="36.5" width="3.6" height="6" rx="1.2"/></g>
      <path d="M8 31V17.5Q8 11.5 14 11.5H34Q40 11.5 40 17.5V31Z" fill="${U("teal")}" ${S}/>
      <path d="M11 14.5Q24 12.5 37 14.5" stroke="#fff" stroke-width="1.2" opacity=".4" fill="none" stroke-linecap="round"/>
      <rect x="11" y="18.5" width="9.5" height="9" rx="3.4" fill="${U("coral")}" ${s(1.2)}/><path d="M12.5 20.5L19 26M19 20.5L12.5 26" stroke="#fff" stroke-width=".8" opacity=".55"/>
      <rect x="6.5" y="27" width="35" height="9" rx="3.4" fill="${U("mint")}" ${S}/><path d="M24 27.8V35.2" stroke="#2aa67f" stroke-width="1.1"/>
      <rect x="2.5" y="21" width="8.4" height="16.5" rx="4.2" fill="${U("teal")}" ${S}/><rect x="37.1" y="21" width="8.4" height="16.5" rx="4.2" fill="${U("teal")}" ${S}/>
      ${face(29.5, 20.5, .95, "happy")}${shine(13, 15, 3, 1.1, -8)}${shine(5.4, 24, 1.4, .8, -60)}
      <g class="lgi-sway2"><path d="M41.3 21V9.5" stroke="${INK}" stroke-width="1.2" stroke-linecap="round"/>
        <path d="M41.3 3.5H47V9.8L44.2 11.8L41.3 9.8Z" fill="${U("sun")}" ${s(1.1)}/><text x="44.15" y="8.9" font-size="4.2" font-weight="900" text-anchor="middle" fill="#9a5b00" font-family="system-ui,sans-serif">₹</text></g>
      ${spark(4, 9, 2.6)}`,
    upi: () => `${shadow(24, 44.5, 20)}
      <path d="M13.5 14Q24 3.5 34.5 14" fill="none" stroke="${U("teal")}" stroke-width="1.7" stroke-dasharray="2.2 2.2" stroke-linecap="round"/>
      <path d="M31.4 12.4L34.8 14.4L31 15.6" fill="none" stroke="#11a39b" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>
      <path d="M2.5 43Q3 33.5 11.5 33Q20 33.5 20.5 43Z" fill="${U("sea")}" ${S}/><circle cx="11.5" cy="25" r="8" fill="#f2c6a0" ${S}/>
      <path d="M3.7 24C3.5 17.6 7.4 16 11.5 16S19.5 17.6 19.3 24C17.4 20.3 14.6 19.9 11.5 20.1S5.6 20.3 3.7 24Z" fill="#2a1a10" ${s(1.1)}/>
      ${face(11.5, 26.2, .72, "happy")}
      <path d="M27.5 43Q28 33.5 36.5 33Q45 33.5 45.5 43Z" fill="${U("pink")}" ${S}/><circle cx="36.5" cy="25" r="8" fill="#c98d63" ${S}/>
      <g fill="#24160c" ${s(1)}><circle cx="30.6" cy="20.4" r="2.8"/><circle cx="34.4" cy="17.9" r="3"/><circle cx="38.8" cy="17.9" r="3"/><circle cx="42.4" cy="20.8" r="2.7"/></g>
      ${face(36.5, 26.2, .72, "joy")}${shine(8, 20.5, 1.8, .9)}
      <g class="lgi-toss">${coin(24, 8.5, 5, "joy", false)}</g>
      <path class="lgi-rise lgi-d2" d="${heart(44.5, 11, 1.8)}" fill="#ff6f91" ${s(.9)}/>`,
    cab: () => `${shadow(24, 45, 20)}
      <path d="M1 17.5H5.5M.5 22.5H3.8" stroke="#9fd6f2" stroke-width="1.9" stroke-linecap="round"/>
      <rect x="17.5" y="3.6" width="13" height="5.6" rx="1.6" fill="${U("sun")}" ${s(1.2)}/>
      <text x="24" y="7.9" font-size="3.7" font-weight="900" text-anchor="middle" fill="${INK}" font-family="system-ui,sans-serif">TAXI</text>
      <path d="M10.5 22.5L15 11.6Q16 9.2 18.6 9.2H29.4Q32 9.2 33 11.6L37.5 22.5Z" fill="${U("sun")}" ${S}/>
      <path d="M14.6 21.6L17.8 13.4Q18.4 12.1 19.9 12.1H28.1Q29.6 12.1 30.2 13.4L33.4 21.6Z" fill="${U("glass")}" ${s(1.2)}/>
      <path d="M19.6 14.2H22.2L20.3 19.6H18.2Z" fill="#fff" opacity=".85"/>
      <g fill="#2b2f3a" ${S}><rect x="7.5" y="34.5" width="7.4" height="9" rx="2.6"/><rect x="33.1" y="34.5" width="7.4" height="9" rx="2.6"/></g>
      <path d="M4.5 27Q4.5 22 9.5 22H38.5Q43.5 22 43.5 27V35.5Q43.5 38 41 38H7Q4.5 38 4.5 35.5Z" fill="${U("sun")}" ${S}/>
      <path d="M8 35.2H40" stroke="${INK}" stroke-width="2.2" stroke-dasharray="2.3 2.3"/>
      <circle class="lgi-glow" cx="10" cy="28.2" r="3.1" fill="#fff8c4" ${s(1.1)}/><circle class="lgi-glow" cx="38" cy="28.2" r="3.1" fill="#fff8c4" ${s(1.1)}/>
      <path d="M3 23.5H6M42 23.5H45" stroke="${INK}" stroke-width="1.6" stroke-linecap="round"/>
      ${face(24, 27.6, .92, "joy")}${shine(11.5, 24.4, 2.4, .9, 0)}`,
    pharmacy: () => `${shadow(22, 44.5, 16)}
      <rect x="10.5" y="4.5" width="19" height="7.4" rx="2.2" fill="${U("white")}" ${S}/><path d="M14 5.6V10.8M17.6 5.6V10.8M21.2 5.6V10.8M24.8 5.6V10.8" stroke="#9fb3c4" stroke-width="1"/>
      <rect x="12.5" y="11.6" width="15" height="3.6" fill="${U("orange")}" ${s(1.2)}/>
      <rect x="6.5" y="14.6" width="27" height="28" rx="5.4" fill="${U("orange")}" ${S}/>
      <rect x="9.2" y="19.6" width="21.6" height="18" rx="2.8" fill="#fff" ${s(1.2)}/>
      <rect x="17.6" y="20.9" width="4.8" height="4.8" rx="1.1" fill="#e6f8ec"/><path d="M20 21.6V25M18.3 23.3H21.7" stroke="#22a447" stroke-width="1.8" stroke-linecap="round"/>
      ${face(20, 30.5, .9, "happy")}${shine(10, 17.6, 1.9, 1.2, -10)}
      <g class="lgi-sway2"><g transform="rotate(-38 39 31)"><rect x="33.4" y="28.2" width="11.4" height="5.6" rx="2.8" fill="#fff" ${s(1.3)}/>
        <path d="M39.1 28.2H42A2.8 2.8 0 0 1 42 33.8H39.1Z" fill="${U("red")}" ${s(1.3)}/><path d="M35.4 29.8H37.6" stroke="#fff" stroke-width=".9" opacity=".8"/></g></g>
      ${spark(41, 10, 2.8)}${spark(3.5, 9, 1.9, "lgi-tw lgi-d2")}`,
    sweets: () => `${shadow(24, 44.5, 19)}
      <path d="M3.5 33.5H44.5L40.8 41.4Q40.2 42.8 38.4 42.8H9.6Q7.8 42.8 7.2 41.4Z" fill="${U("pink")}" ${S}/>
      <path d="M8 37.6H40" stroke="#fff" stroke-width="1.1" opacity=".5" stroke-dasharray="1.6 2"/>
      <path d="M5.5 33.6Q7.5 31 9.5 33.6T13.5 33.6T17.5 33.6T21.5 33.6T25.5 33.6T29.5 33.6T33.5 33.6T37.5 33.6T42.5 33.6" fill="#fff" ${s(1)}/>
      ${[[13, 27.5, 6.6], [35, 27.5, 6.6]].map(([x, y, r]) => `<circle cx="${x}" cy="${y}" r="${r}" fill="${U("orange")}" ${S}/>
        <g fill="#c25a10" opacity=".5"><circle cx="${x - 2.5}" cy="${y - 1}" r=".8"/><circle cx="${x + 2}" cy="${y + 2.3}" r=".8"/><circle cx="${x + 2.6}" cy="${y - 2.4}" r=".7"/><circle cx="${x - 1}" cy="${y + 3}" r=".7"/></g>`).join("")}
      <circle cx="24" cy="18.5" r="9" fill="${U("corn")}" ${S}/>
      <g fill="#d38a00" opacity=".45"><circle cx="18.8" cy="16" r=".9"/><circle cx="29" cy="15" r=".9"/><circle cx="28.6" cy="23.2" r=".8"/><circle cx="19.6" cy="23.4" r=".8"/></g>
      <path d="M21.6 10.6L23.2 10M25.6 10.2L27 11" stroke="#6cbf5a" stroke-width="1.5" stroke-linecap="round"/>
      ${face(24, 19.2, .92, "love")}${shine(19.6, 13.6, 2.4, 1.2)}${shine(9.6, 24.5, 1.6, .8)}
      ${spark(40, 11, 2.8)}${spark(7.5, 13, 2, "lgi-tw lgi-d2")}${spark(24, 4.5, 1.7, "lgi-tw lgi-d3")}`,
    pizza: () => `${shadow(24, 45, 12)}
      <g class="lgi-steam" fill="none" stroke="#a9c7da" stroke-width="1.7" stroke-linecap="round"><path d="M17 7Q15.5 4.5 17 2.5"/><path d="M31 7Q29.5 4.5 31 2.5"/></g>
      <path d="M24 42.5L6.2 15Q24 6 41.8 15Z" fill="${U("corn")}" ${S}/>
      <path d="M36.6 23.2Q37.6 28.6 35.4 29.4Q33.6 30 34.4 25.6" fill="${U("corn")}" ${s(1.2)}/>
      <path d="M4 14.2Q24 2.6 44 14.2Q45 17.6 41.8 17.4Q24 8.4 6.2 17.4Q3 17.6 4 14.2Z" fill="${U("box")}" ${S}/>
      <path d="M9.5 12.6Q24 6 38.5 12.6" fill="none" stroke="#fff" stroke-width="1" opacity=".55" stroke-linecap="round"/>
      <g fill="${U("red")}" ${s(1.1)}><circle cx="13.6" cy="21.4" r="2.8"/><circle cx="34.2" cy="20.4" r="2.6"/><circle cx="24" cy="35.4" r="2.6"/></g>
      <g fill="#fff" opacity=".55"><circle cx="12.8" cy="20.5" r=".8"/><circle cx="33.4" cy="19.5" r=".7"/><circle cx="23.2" cy="34.5" r=".7"/></g>
      <path d="M17.5 30.5l1.6-.6M29.6 29.8l1.4.8M20 16.8l1.5.4" stroke="#3fae4f" stroke-width="1.5" stroke-linecap="round"/>
      ${face(24, 24, .82, "joy")}${shine(15, 16.5, 2.2, 1)}
      ${spark(41, 25, 2.2)}${spark(7.5, 26, 1.6, "lgi-tw lgi-d2")}`,
    plane: () => `${shadow(24, 45, 14)}
      <g fill="#fff" ${s(1.2)}><circle cx="10" cy="37" r="4.4"/><circle cx="16" cy="34.5" r="5.6"/><circle cx="22.5" cy="37.5" r="4"/></g>
      <path d="M6 41.2H25" stroke="#fff" stroke-width="3"/>
      <g transform="rotate(-18 25 22)">
        <path d="M22 18L18 11.5H22.5L28 18Z" fill="${U("sea")}" ${s(1.3)}/>
        <path d="M9.5 18.5L6 9.5H11L16.5 18.5Z" fill="${U("coral")}" ${S}/>
        <path d="M6 23.5Q6 18.5 12 18.5H37Q45 18.5 45 23.5Q45 28.5 37 28.5H12Q6 28.5 6 23.5Z" fill="${U("white")}" ${S}/>
        <path d="M8.5 25.6H38" stroke="#ff5a5f" stroke-width="1.5"/>
        <g fill="${U("sea")}"><circle cx="15" cy="22" r="1.3"/><circle cx="19.5" cy="22" r="1.3"/><circle cx="24" cy="22" r="1.3"/></g>
        ${face(37.5, 23, .55, "joy")}
        <path d="M20 25L14 36.5H19L28.5 25Z" fill="${U("sea")}" ${S}/>${shine(14, 19.8, 3, .9, 0)}
      </g>${spark(41, 37, 2.8)}${spark(5, 6, 2, "lgi-tw lgi-d2")}`,
    subs: () => `${shadow(24, 44.5, 13)}
      <path d="M10.1 16A16 16 0 0 1 37.9 16" fill="none" stroke="${U("teal")}" stroke-width="3.2" stroke-linecap="round"/>
      <path d="M34.2 14.6L39.8 12.2L39.6 18.6Z" fill="${U("teal")}" ${s(1.1)}/>
      <path d="M37.9 32A16 16 0 0 1 10.1 32" fill="none" stroke="${U("teal")}" stroke-width="3.2" stroke-linecap="round"/>
      <path d="M13.8 33.4L8.2 35.8L8.4 29.4Z" fill="${U("teal")}" ${s(1.1)}/>
      <path d="M20.5 16.5L17.5 11.5M27.5 16.5L30.5 11.5" ${s(1.4)}/><circle cx="17.3" cy="11.2" r="1.4" fill="${U("coral")}" ${s(1)}/><circle cx="30.7" cy="11.2" r="1.4" fill="${U("coral")}" ${s(1)}/>
      <rect x="13" y="16.5" width="22" height="16" rx="4" fill="${U("purple")}" ${S}/>
      <rect x="16" y="19.3" width="16" height="10.4" rx="2.6" fill="${U("glass")}" ${s(1.1)}/>
      ${face(24, 24.2, .6, "happy")}<path d="M18 32.5L16.5 35.5M30 32.5L31.5 35.5" ${s(1.4)}/>`,
    clapper: () => `${shadow(22, 44.5, 17)}
      <rect x="5" y="20" width="29" height="21" rx="3" fill="${U("plum")}" ${S}/>
      <rect x="5" y="20" width="29" height="5" fill="#fff" ${s(1.3)}/>
      <path d="M9 20L12 25M15.5 20L18.5 25M22 20L25 25M28.5 20L31.5 25" stroke="${INK}" stroke-width="2.4"/>
      <g transform="rotate(-17 5.5 19.5)"><rect x="5" y="14" width="29" height="5.5" rx="1" fill="#fff" ${s(1.3)}/>
        <path d="M9 14L12 19.5M15.5 14L18.5 19.5M22 14L25 19.5M28.5 14L31.5 19.5" stroke="${INK}" stroke-width="2.4"/></g>
      <circle cx="5.6" cy="19.6" r="1.4" fill="${U("steel")}" ${s(1)}/>
      ${face(19.5, 32.5, .82, "wow")}
      <circle class="lgi-pop" cx="39.5" cy="13" r="2.2" fill="#fff6d8" ${s(1)}/>
      <g fill="#fff6d8" ${s(1)}><circle cx="34.5" cy="24" r="2.6"/><circle cx="38.5" cy="22" r="2.8"/><circle cx="42.5" cy="24.2" r="2.4"/><circle cx="37" cy="19.6" r="2.2"/></g>
      <path d="M32.5 25.5H44.5L42.6 42H34.4Z" fill="#fff" ${S}/><path d="M35.5 25.8L36.6 41.8M39.6 25.8V41.8M43.2 25.8L41.6 41.8" stroke="#ff4757" stroke-width="2"/>
      ${shine(10, 29, 2.4, 1.1)}`,
    health: () => `${shadow(22, 44.5, 14)}
      <path d="${heart(21, 24, 11)}" fill="${U("red")}" ${S}/>${face(21, 23, .82, "happy")}${shine(13.5, 17, 3.4, 1.7, -40)}
      <circle cx="36.5" cy="11.5" r="7" fill="${U("white")}" ${S}/><path d="M36.5 7.5V15.5M32.5 11.5H40.5" stroke="#ff5a5f" stroke-width="2.8" stroke-linecap="round"/>
      <path d="M3 41H14L17 36L20.5 44L24 38.5H45" fill="none" stroke="${U("teal")}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>`,
    care: () => `${shadow(22, 44.5, 15)}
      <rect x="9" y="20.5" width="26" height="20.5" rx="6" fill="${U("pinkl")}" ${S}/>
      <rect x="7.5" y="13" width="29" height="8.5" rx="3.2" fill="${U("pink")}" ${S}/><path d="M11 15.5H33" stroke="#fff" stroke-width="1.2" opacity=".5" stroke-linecap="round"/>
      ${face(22, 31, .88, "calm")}${shine(13, 25, 2, 1.3, -10)}
      <circle cx="38.5" cy="34" r="6" fill="#d9fbb3" stroke="#22a447" stroke-width="1.8"/><circle cx="38.5" cy="34" r="3.6" fill="none" stroke="#9be15d" stroke-width="1" stroke-dasharray="1.2 1.4"/>
      ${spark(8, 8, 3.2)}${spark(40, 12, 2.4, "lgi-tw lgi-d2")}${spark(24, 6, 1.8, "lgi-tw lgi-d3")}`,
    books: () => `${shadow(24, 44.5, 18)}
      <rect x="6" y="32.5" width="35" height="8.5" rx="2" fill="${U("sea")}" ${S}/><rect x="36" y="34.2" width="3.4" height="5" fill="#fff"/>
      <g transform="rotate(-4 24 28)"><rect x="8.5" y="24.5" width="31" height="8" rx="2" fill="${U("coral")}" ${S}/>${face(21.5, 28.4, .58, "happy")}</g>
      <g transform="rotate(3 24 20)"><rect x="7" y="16.8" width="32" height="8" rx="2" fill="${U("sun")}" ${S}/><path d="M30 18.6V23" stroke="#e59400" stroke-width="1.4"/></g>
      <path d="M17 13.5V17.2Q24 19.8 31 17.2V13.5" fill="${U("night")}" ${s(1.3)}/>
      <path d="M24 5L39 10L24 15L9 10Z" fill="${U("night")}" ${S}/><path d="M24 10L36 12.5V19" fill="none" stroke="${U("sun")}" stroke-width="1.6" stroke-linecap="round"/>
      <circle cx="36" cy="20" r="1.6" fill="${U("sun")}" ${s(1)}/>`,
    gift: () => `${shadow(24, 44.5, 17)}
      <path d="M24 15.5C17 4.5 8.5 10 15 15.5ZM24 15.5C31 4.5 39.5 10 33 15.5Z" fill="${U("sun")}" ${S}/>
      <rect x="8" y="21" width="32" height="20.5" rx="3" fill="${U("coral")}" ${S}/>
      <rect x="6" y="15.5" width="36" height="7" rx="2.5" fill="${U("coral")}" ${S}/>
      <path d="M21 15.5H27V41.5H21Z" fill="${U("sun")}" ${s(1.2)}/>
      <circle cx="24" cy="15.5" r="2.6" fill="${U("sun")}" ${s(1.2)}/>
      ${face(24, 31, .82, "joy")}${shine(11.5, 18.2, 2, .8, 0)}${spark(42, 8, 2.8)}${spark(5, 33, 2, "lgi-tw lgi-d2")}`,
    givemoney: () => `${shadow(24, 44.5, 12)}
      <g class="lgi-flap"><path d="M13.5 22C7 16.5 3 18 1.5 21.5C5 21 6.5 22.5 4.5 25C8 25 9 26.5 8 28.5C11 28 13 27 14 26Z" fill="#fff" ${s(1.3)}/>
      <path d="M34.5 22C41 16.5 45 18 46.5 21.5C43 21 41.5 22.5 43.5 25C40 25 39 26.5 40 28.5C37 28 35 27 34 26Z" fill="#fff" ${s(1.3)}/></g>
      ${coin(24, 24, 11.5, "love", false)}
      <path class="lgi-rise" d="${heart(37, 7.5, 2.6)}" fill="#ff6f91" ${s(1)}/><path class="lgi-rise lgi-d2" d="${heart(10, 9, 1.8)}" fill="#ff6f91" ${s(.9)}/>`,
    invest: () => `${shadow(24, 44.5, 14)}
      <path d="M24 29V13" stroke="#22a447" stroke-width="2.4" stroke-linecap="round"/>
      <path d="M24 22Q13.5 22.5 11 13Q21.5 12.5 24 22Z" fill="${U("leaf")}" ${S}/><path d="M24 17Q33 17 36.5 8Q26 7 24 17Z" fill="${U("leaf")}" ${S}/>
      <path d="M14.5 17.5L20 20M29 13L33 10.5" stroke="#fff" stroke-width="1" opacity=".6" stroke-linecap="round"/>
      ${[38, 33.5, 29].map(y => `<rect x="12" y="${y - 3}" width="24" height="4.6" fill="#d99500" ${s(1.3)}/><ellipse cx="24" cy="${y - 3}" rx="12" ry="2.6" fill="${U("gold")}" ${s(1.3)}/>`).join("")}
      <path d="M12 41V38.5M36 41V38.5" stroke="${INK}" stroke-width="1.3"/><ellipse cx="24" cy="41" rx="12" ry="2.6" fill="none" stroke="${INK}" stroke-width="1.3"/>
      ${face(24, 33.5, .55, "joy", "#7a4500")}
      <path d="M38 30L43 25M43 25H39.4M43 25V28.6" fill="none" stroke="#1f86e0" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>${spark(8, 9, 2.6)}`,
    piggy: () => `${shadow(23, 44.5, 15)}
      <g class="lgi-drop">${coin(24, 6.5, 4.6, "happy", false)}</g>
      <path d="M8 22L9.5 15.5L15 19.5Z" fill="${U("pink")}" ${S}/>
      <g fill="${U("pink")}" ${S}><rect x="11" y="33" width="5" height="8" rx="2"/><rect x="28" y="33" width="5" height="8" rx="2"/></g>
      <path d="M8.5 28.5Q4 29 4.5 25.5Q5 23.5 6.5 25" fill="none" ${s(1.4)}/>
      <ellipse cx="23" cy="28" rx="15" ry="11" fill="${U("pink")}" ${S}/>
      <path d="M19 17.5H27" stroke="${INK}" stroke-width="2" stroke-linecap="round"/>
      ${face(29.5, 25, .62, "happy")}
      <ellipse cx="37.5" cy="29.5" rx="4" ry="3.4" fill="#ff9cc8" ${S}/><ellipse cx="36.3" cy="29.5" rx=".7" ry="1.1" fill="#8a1f3a"/><ellipse cx="38.7" cy="29.5" rx=".7" ry="1.1" fill="#8a1f3a"/>
      ${shine(14, 22, 3.6, 1.8, -25)}
      <path d="M41 12A6 6 0 1 0 41.5 19" fill="none" stroke="#1f86e0" stroke-width="2" stroke-linecap="round"/><path d="M41 9.2L41.3 13L37.8 12.4" fill="none" stroke="#1f86e0" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>`,
    planet: () => planet("coral", "teal", "wow"),
    briefcase: () => `${shadow(24, 44.5, 17)}
      <path d="M18 14V10Q18 7.5 20.5 7.5H27.5Q30 7.5 30 10V14" fill="none" ${s(2.4)}/>
      <rect x="5.5" y="14" width="37" height="27" rx="4.5" fill="${U("wood")}" ${S}/>
      <path d="M5.5 24Q24 29.5 42.5 24" fill="none" stroke="#5d3214" stroke-width="1.5"/>
      <rect x="20.5" y="22.5" width="7" height="5.5" rx="1.2" fill="${U("gold")}" ${s(1.2)}/>
      ${face(24, 34, .75, "joy")}${shine(11, 17.5, 3, 1.2, -10)}
      <g class="lgi-rise">${coin(40, 7.5, 5, "happy", false)}</g>${spark(6, 7, 2.4)}`,
    refund: () => `${shadow(24, 44.5, 12)}
      <path d="M39.5 17A16 16 0 0 0 8.5 17" fill="none" stroke="${U("teal")}" stroke-width="3" stroke-linecap="round"/>
      <path d="M5 13.4L8.6 19.6L12.4 14Z" fill="${U("teal")}" ${s(1.1)}/>
      ${coin(24, 27.5, 12, "wink")}${spark(41, 30, 2.8)}`,
    coin: () => `${shadow(24, 45, 13)}${coin(24, 23.5, 15.5, "joy")}${spark(42, 8, 3)}${spark(6, 38, 2.2, "lgi-tw lgi-d2")}`,
    moneywings: () => `${shadow(24, 44.5, 12)}
      <g class="lgi-flap"><path d="M10.5 22C5 16 1.5 17.5 1 21C4 20.5 5.5 22.5 3.5 24.5C7 24.5 8 26.5 7 28.5C9.5 28 11 27 11.5 26Z" fill="#fff" ${s(1.3)}/>
      <path d="M37.5 22C43 16 46.5 17.5 47 21C44 20.5 42.5 22.5 44.5 24.5C41 24.5 40 26.5 41 28.5C38.5 28 37 27 36.5 26Z" fill="#fff" ${s(1.3)}/></g>
      <g transform="rotate(-8 24 24)"><rect x="9" y="14.5" width="30" height="19" rx="3" fill="${U("note")}" ${S}/>
        <rect x="11.8" y="17.2" width="24.4" height="13.6" rx="2" fill="none" stroke="#1f8a4c" stroke-width="1" opacity=".6"/>
        <text x="14.8" y="22.5" font-size="5" font-weight="900" text-anchor="middle" fill="#1f8a4c" font-family="system-ui,sans-serif">₹</text>
        <ellipse cx="24" cy="24" rx="6.4" ry="5.6" fill="#effff3" ${s(1)}/>${face(24, 24, .6, "joy")}${shine(14, 17, 2.2, .9, 0)}</g>${spark(40, 38, 2.4)}`,
    parcel: () => `${shadow(24, 44.5, 16)}
      <path d="M24 6L41 13L24 20L7 13Z" fill="${U("boxl")}" ${S}/>
      <path d="M7 13L24 20V41.5L7 34.5Z" fill="${U("boxd")}" ${S}/><path d="M24 20L41 13V34.5L24 41.5Z" fill="${U("box")}" ${S}/>
      <path d="M15.5 9.5L32.5 16.5V37.8" fill="none" stroke="#f6dfb0" stroke-width="3.6"/>
      <path d="M15.5 9.5L32.5 16.5V37.8" fill="none" stroke="#e4c48a" stroke-width=".8" stroke-dasharray="1.6 1.6"/>
      ${face(15.5, 27, .74, "happy")}<path d="${heart(36.8, 26, 1.8)}" fill="#ff5a5f" ${s(.9)}/>${shine(20, 10.5, 3, 1, 22)}`,
    scooter: () => `${shadow(24, 45, 18)}
      <path d="M32 9.5C31 5 33.5 3 35.5 3C36 6 35.5 8 34.5 9.5Z" fill="${U("leaf")}" ${s(1.1)}/><circle cx="38.6" cy="8.2" r="2.6" fill="${U("red")}" ${s(1.1)}/>
      <rect x="29.5" y="9" width="13" height="11" rx="1.6" fill="${U("sun")}" ${S}/><path d="M29.8 12.3H42.2" stroke="#e59400" stroke-width="1.1"/>
      ${face(36, 15.8, .56, "joy")}
      <g fill="#2b2f3a" ${S}><circle cx="11" cy="37" r="5.4"/><circle cx="37" cy="37" r="5.4"/></g><circle cx="11" cy="37" r="2" fill="${U("steel")}"/><circle cx="37" cy="37" r="2" fill="${U("steel")}"/>
      <path d="M8.5 13L11 19" ${s(2.2)}/><path d="M6.5 12.5H11" stroke="${INK}" stroke-width="2.6" stroke-linecap="round"/>
      <path d="M9.5 19Q15.5 19 16.5 30.5L15 34H9.5Q7.5 26.5 9.5 19Z" fill="${U("coral")}" ${S}/>
      <rect x="14.5" y="30" width="16" height="4.2" rx="1.6" fill="${U("coral")}" ${s(1.3)}/>
      <path d="M27 34Q27 24.5 33 23.5H42.5Q44.5 28 42.5 34Z" fill="${U("coral")}" ${S}/>
      <rect x="29" y="20" width="12.5" height="3.6" rx="1.8" fill="#2b2f3a" ${s(1.2)}/>
      <circle cx="9.6" cy="21" r="1.7" fill="#fff8c4" ${s(1)}/>${shine(31, 26, 2.4, 1)}`,
    party: () => `<path d="M6 43L14 20.5L28.5 35Z" fill="${U("purple")}" ${S}/>
      <path d="M10.2 31.2L19.8 40.5M12.6 25.5L24.6 37.4" stroke="${U("sun")}" stroke-width="2.4"/>
      <path d="M6 43L14 20.5L28.5 35Z" fill="none" ${S}/>
      ${face(15, 35, .64, "ecstatic")}
      <g class="lgi-conf">
        <rect x="27" y="9" width="4" height="2.4" rx=".8" fill="#ff5a5f" transform="rotate(30 29 10)"/>
        <rect x="37" y="15" width="4" height="2.4" rx=".8" fill="#1f86e0" transform="rotate(-25 39 16)"/>
        <rect x="33" y="26" width="4" height="2.4" rx=".8" fill="#22a447" transform="rotate(60 35 27)"/>
        <circle cx="23" cy="12" r="1.6" fill="#ffb300"/><circle cx="41" cy="24" r="1.6" fill="#ec4899"/><circle cx="33" cy="6" r="1.4" fill="#7348ee"/>
      </g>
      <path d="M22 26Q24 18 30 19T36 12" fill="none" stroke="#ec4899" stroke-width="2" stroke-linecap="round"/>
      <path d="M25 31Q31 27 34 31T42 32" fill="none" stroke="#11a39b" stroke-width="2" stroke-linecap="round"/>
      ${spark(17, 8, 3.2)}${spark(44, 39, 2.4, "lgi-tw lgi-d2")}`,
    diya: () => `<circle class="lgi-glow" cx="24" cy="15" r="15" fill="${U("glow")}"/>
      <g class="lgi-flame"><path d="M24 3C28.5 9 30.5 13 28 17.5Q24 21 20 17.5C17.5 13 19.5 9 24 3Z" fill="${U("flame")}" ${s(1.2)}/>
      <path d="M24 10C25.8 13 26 15 24.8 16.8Q24 17.5 23.2 16.8C22 15 22.2 13 24 10Z" fill="#fff"/></g>
      <path d="M24 18.5V22" stroke="${INK}" stroke-width="1.4"/>
      <path d="M4 22.5Q9 22 13 24H35Q39.5 22 44 22.5Q42.5 38.5 24 38.5Q5.5 38.5 4 22.5Z" fill="${U("clay")}" ${S}/>
      <ellipse cx="24" cy="24" rx="11" ry="2.2" fill="#6b3410" ${s(1.1)}/>
      <g fill="#fff3c4">${[10, 14, 34, 38].map(x => `<circle cx="${x}" cy="27.5" r="1"/>`).join("")}</g>
      <path d="M9 30.5Q12 33 15 30.5M33 30.5Q36 33 39 30.5" fill="none" stroke="#ffd166" stroke-width="1.2" stroke-linecap="round"/>
      ${face(24, 30.5, .72, "happy")}<ellipse cx="24" cy="41" rx="7" ry="2.2" fill="${U("clay")}" ${s(1.2)}/>${shine(10, 25.5, 2.2, .9, 0)}`,
    island: () => `<circle cx="40" cy="9" r="4.4" fill="${U("sun")}" ${s(1.2)}/>
      <ellipse cx="24" cy="38.5" rx="21.5" ry="6" fill="${U("sea")}" ${S}/>
      <path d="M6 38Q9 36.5 12 38M36 39Q39 37.5 42 39" stroke="#fff" stroke-width="1.2" fill="none" opacity=".8" stroke-linecap="round"/>
      <ellipse cx="23" cy="35.5" rx="13" ry="4.4" fill="${U("sand")}" ${S}/>
      <path d="M21 35Q19 24 25 13.5" fill="none" stroke="${U("wood")}" stroke-width="3.2" stroke-linecap="round"/>
      <g fill="${U("leaf")}" ${s(1.3)}><path d="M25 13.5Q17 8 10 13Q18 11.5 25 13.5Z"/><path d="M25 13.5Q33 7 40 12.5Q32 11 25 13.5Z"/><path d="M25 13.5Q24 5 30 2Q27.5 8 25 13.5Z"/><path d="M25 13.5Q17 15 14.5 22Q20 15.5 25 13.5Z"/></g>
      <g fill="#7c4520"><circle cx="24" cy="15.5" r="1.5"/><circle cx="26.5" cy="15.8" r="1.4"/></g>
      ${face(30, 35.8, .42, "joy")}`,
    /* ---- the 3D world's own markers (labels over the island) ---- */
    umbrella: () => `${shadow(25, 44.5, 14)}
      <path d="M13 44Q24.5 37.5 37 44Z" fill="${U("sand")}" ${s(1.2)}/>
      <path d="M24 13L26 41.5" stroke="${INK}" stroke-width="4" stroke-linecap="round"/><path d="M24 13L26 41.5" stroke="${U("wood")}" stroke-width="2.2" stroke-linecap="round"/>
      <g class="lgi-sway2"><path d="M3.5 22Q5.5 6.5 24 4.6Q42.5 6.5 44.5 22Q41 19.4 37.6 22Q34.2 19 30.8 22Q27.4 19 24 22Q20.6 19 17.2 22Q13.8 19 10.4 22Q7 19.4 3.5 22Z" fill="${U("coral")}" ${S}/>
      <path d="M24 4.6Q14.6 8 10.4 22Q13.8 19 17.2 22Q18.4 10.5 24 4.6ZM24 4.6Q33.4 8 37.6 22Q34.2 19 30.8 22Q29.6 10.5 24 4.6Z" fill="${U("white")}" ${s(1.1)}/>
      <circle cx="24" cy="4.2" r="1.9" fill="${U("sun")}" ${s(1.1)}/>
      ${face(24, 14.5, .66, "joy")}${shine(12.5, 12, 3, 1.3, -40)}</g>${spark(43, 33, 2.6)}`,
    thali: () => `${shadow(24, 44.5, 19)}
      <g class="lgi-steam" fill="none" stroke="#9cc3dc" stroke-width="1.7" stroke-linecap="round"><path d="M14 15Q12.5 12 14 9.5T14 4.5"/><path d="M19 14Q17.5 11 19 8.5T19 4"/></g>
      <ellipse cx="24" cy="30" rx="21" ry="12" fill="${U("steel")}" ${S}/><ellipse cx="24" cy="29" rx="16.5" ry="8.6" fill="#f4f8fb" ${s(1)}/>
      <ellipse cx="15.5" cy="23.6" rx="5.6" ry="3.4" fill="${U("steel")}" ${s(1.2)}/><ellipse cx="15.5" cy="23" rx="4.4" ry="2.4" fill="${U("sun")}"/>
      <ellipse cx="33" cy="23.8" rx="5.4" ry="3.3" fill="${U("steel")}" ${s(1.2)}/><ellipse cx="33" cy="23.2" rx="4.2" ry="2.3" fill="${U("leaf")}"/><circle cx="31.6" cy="22.8" r=".8" fill="#ff8a3d"/><circle cx="34.4" cy="23.4" r=".7" fill="#fff"/>
      <ellipse cx="11.8" cy="31.4" rx="5" ry="3" fill="${U("boxl")}" ${s(1.1)}/><g fill="#b8732f" opacity=".7"><circle cx="10.5" cy="31" r=".7"/><circle cx="13.4" cy="32" r=".6"/></g>
      <path d="M18.5 35Q20.5 26.6 26.5 26.6Q32.5 26.6 34.5 35Q26.5 37.4 18.5 35Z" fill="#fffdf7" ${s(1.2)}/>
      <path d="M22 31.5h1.4M25.6 29.6h1.4M29.4 31.8h1.3" stroke="#e3dccb" stroke-width="1" stroke-linecap="round"/>
      ${face(26.5, 31.2, .5, "joy")}<path d="M36 33.5L39.5 31.5" stroke="#ff4d4d" stroke-width="2.2" stroke-linecap="round"/>${shine(9, 25.5, 2.6, 1.1, -25)}`,
    jar: () => `${shadow(24, 45, 14)}
      <g class="lgi-rise">${`<circle cx="33" cy="6" r="3" fill="${U("gold")}" ${s(1)}/>`}</g>
      <rect x="13" y="7" width="22" height="6" rx="2.2" fill="${U("wood")}" ${S}/><path d="M15 10H33" stroke="#5e3416" stroke-width=".9" opacity=".6"/>
      <path d="M11 13.5H37Q40 13.5 40 17.5V37Q40 43 34 43H14Q8 43 8 37V17.5Q8 13.5 11 13.5Z" fill="${U("glass")}" opacity=".9" ${S}/>
      <g ${s(.9)}><ellipse cx="16" cy="38" rx="4.5" ry="2" fill="${U("gold")}"/><ellipse cx="25" cy="39" rx="4.5" ry="2" fill="${U("gold")}"/><ellipse cx="32.5" cy="37.6" rx="4.2" ry="1.9" fill="${U("gold")}"/>
        <ellipse cx="20.5" cy="35" rx="4.4" ry="1.9" fill="${U("gold")}"/><ellipse cx="29" cy="34.4" rx="4.3" ry="1.9" fill="${U("gold")}"/><ellipse cx="24.5" cy="31.6" rx="4.2" ry="1.8" fill="${U("gold")}"/></g>
      <rect x="13.5" y="17" width="21" height="10" rx="3" fill="${U("sand")}" ${s(1.2)}/>${face(24, 21.6, .62, "happy")}
      <path d="M11.5 18V35" stroke="#fff" stroke-width="2.2" stroke-linecap="round" opacity=".75"/>${spark(41, 12, 2.4, "lgi-tw lgi-d2")}`,
    flag: () => `${shadow(19, 44.5, 12)}
      <path d="M9 44Q19 39 29 44Z" fill="${U("sand")}" ${s(1.1)}/>
      <rect x="9.3" y="4" width="3.6" height="39" rx="1.8" fill="${U("wood")}" ${S}/><path d="M9.6 15H12.6M9.6 27H12.6" stroke="#5e3416" stroke-width="1"/>
      <circle cx="11.1" cy="4" r="2.2" fill="${U("sun")}" ${s(1.1)}/>
      <g class="lgi-flut"><path d="M12.9 7Q20 4.2 27 7.6T42.5 7.2Q38.5 13.5 42.5 20.4Q35.5 23.6 27 20T12.9 21.5Z" fill="${U("coral")}" ${S}/>
      <path d="M13.5 18Q20 16.2 27 18.6T41.5 18" fill="none" stroke="#fff" stroke-width="1.5" opacity=".8" stroke-linecap="round"/>
      ${face(26.5, 12.6, .64, "joy")}${shine(18, 9.5, 2.6, 1.1, -10)}</g>`,
    chest: () => `<circle class="lgi-glow" cx="24" cy="19" r="17" fill="${U("glow")}"/>${shadow(24, 45, 18)}
      <path d="M8.5 21L10.5 8.5Q24 4 37.5 8.5L39.5 21Z" fill="${U("wood")}" ${S}/><path d="M21.5 5.5L22 21M26.5 5.5L26 21" stroke="${U("gold")}" stroke-width="2.2"/>
      <path d="M11 21Q14 15 18.5 17Q21 13.5 24.5 16Q28 13 31 16.5Q35 15 37 21Z" fill="${U("gold")}" ${s(1.1)}/>
      <g class="lgi-pop"><circle cx="19" cy="13" r="2.6" fill="${U("gold")}" ${s(.9)}/></g><g class="lgi-pop lgi-d2"><circle cx="30" cy="12" r="2.3" fill="${U("gold")}" ${s(.9)}/></g>
      <rect x="6.5" y="20.5" width="35" height="21.5" rx="3.4" fill="${U("clay")}" ${S}/>
      <path d="M12 20.8V41.8M36 20.8V41.8" stroke="${U("gold")}" stroke-width="3"/><path d="M6.8 25H41.2" stroke="#7c3a14" stroke-width="1" opacity=".5"/>
      <rect x="20.5" y="23" width="7" height="6.5" rx="1.6" fill="${U("gold")}" ${s(1.1)}/><circle cx="24" cy="25.6" r="1" fill="${INK}"/><path d="M24 26.2V28" stroke="${INK}" stroke-width="1"/>
      ${face(24, 35, .7, "wow")}${spark(42, 9, 2.8)}${spark(5, 12, 2, "lgi-tw lgi-d2")}${shine(10.5, 24, 1.6, 1, 0)}`,
    chai: () => `${shadow(24, 45, 12)}
      <g class="lgi-steam" fill="none" stroke="#a9c7da" stroke-width="2" stroke-linecap="round"><path d="M20 10Q18 7 20 4.5T20 0.5"/><path d="M27 10Q25 7 27 4.5T27 1"/></g>
      <path d="M12.5 12H35.5L32.4 40.6Q32 43 29.6 43H18.4Q16 43 15.6 40.6Z" fill="${U("glass")}" opacity=".85" ${S}/>
      <path d="M13.8 18.5H34.2L32.3 40.2Q32 42 29.7 42H18.3Q16 42 15.7 40.2Z" fill="${U("chai")}"/>
      <ellipse cx="24" cy="18.5" rx="10.2" ry="2.2" fill="#f6dcb4" ${s(1)}/>
      <path d="M15 24H33M15.6 31H32.4" stroke="#fff" stroke-width=".9" opacity=".35"/>
      ${face(24, 29.4, .74, "calm")}<path d="M15.4 13V38" stroke="#fff" stroke-width="2" opacity=".7" stroke-linecap="round"/>
      <rect x="34" y="31" width="9.5" height="12" rx="2" fill="${U("boxl")}" transform="rotate(14 38.7 37)" ${s(1)}/><g fill="#b8732f" opacity=".75" transform="rotate(14 38.7 37)"><circle cx="37" cy="34.5" r=".6"/><circle cx="40.5" cy="35.5" r=".6"/><circle cx="37.6" cy="39" r=".6"/><circle cx="40.8" cy="40" r=".6"/></g>`,
    corn: () => `${shadow(24, 45, 12)}
      <path d="M24 3.5C31.5 3.5 33.4 14 32.4 26C31.6 35.5 28 40.5 24 40.5S16.4 35.5 15.6 26C14.6 14 16.5 3.5 24 3.5Z" fill="${U("corn")}" ${S}/>
      <path d="M17 12Q24 14 31 12M16.2 18Q24 20 31.8 18M16 24.5Q24 26.5 32 24.5M16.6 31Q24 33 31.4 31M18.6 37Q24 38.6 29.4 37M20.5 5.5V39M27.5 5.5V39M24 4V40" fill="none" stroke="#d99a00" stroke-width=".8" opacity=".75"/>
      <g fill="#6b3a12" opacity=".5"><ellipse cx="19.5" cy="15" rx="1.5" ry="1"/><ellipse cx="29" cy="21.5" rx="1.6" ry="1"/><ellipse cx="21" cy="34" rx="1.4" ry=".9"/></g>
      ${face(24, 22, .74, "joy")}
      <path d="M24 44.5C14 41.5 9 31 11.5 17.5C15 28.5 19.5 35.5 24 38.5Z" fill="${U("leaf")}" ${S}/><path d="M24 44.5C34 41.5 39 31 36.5 17.5C33 28.5 28.5 35.5 24 38.5Z" fill="${U("leaf")}" ${S}/>
      ${shine(19.5, 9.5, 1.8, 1, -20)}${spark(40, 9, 2.6)}`,
    coconut: () => `${shadow(24, 45, 15)}
      <path d="M27 13L33 2.5" stroke="${INK}" stroke-width="3.6" stroke-linecap="round"/><path d="M27 13L33 2.5" stroke="#ff7aa8" stroke-width="2" stroke-linecap="round"/><path d="M29 9.5L30.5 7" stroke="#fff" stroke-width="2" />
      <path d="M24 9C36.5 9 42.5 19.5 41.4 29.5C40.4 38.5 33 43.5 24 43.5S7.6 38.5 6.6 29.5C5.5 19.5 11.5 9 24 9Z" fill="${U("leaf")}" ${S}/>
      <ellipse cx="24" cy="12.5" rx="7.5" ry="2.8" fill="#fff8e0" ${s(1.1)}/><ellipse cx="25.5" cy="12.4" rx="2" ry=".9" fill="#d8eecd"/>
      <path d="M12 22Q10.5 30 13.5 37" stroke="#147a35" stroke-width="1.2" fill="none" opacity=".5" stroke-linecap="round"/>
      ${face(24, 28, .86, "joy")}${shine(14.5, 17.5, 3.2, 1.6, -35)}<path class="lgi-beat" d="${heart(38, 8, 2.4)}" fill="#ff5a7a" ${s(.9)}/>`,
    crab: () => `${shadow(24, 45, 16)}
      <path d="M12 33L5 37M12.5 36.5L7 41.5M36 33L43 37M35.5 36.5L41 41.5" stroke="${INK}" stroke-width="2.6" stroke-linecap="round"/><path d="M12 33L5 37M12.5 36.5L7 41.5M36 33L43 37M35.5 36.5L41 41.5" stroke="#ff7b54" stroke-width="1.2" stroke-linecap="round"/>
      <g class="lgi-claw"><path d="M13.5 27Q9 24 8.5 19" fill="none" stroke="${INK}" stroke-width="3" stroke-linecap="round"/><path d="M13.5 27Q9 24 8.5 19" fill="none" stroke="#ff7b54" stroke-width="1.5" stroke-linecap="round"/><path d="M8.5 20C3.5 19 3 12 7.5 10L9 14L12 10.5C14 15 12.5 20 8.5 20Z" fill="${U("coral")}" ${s(1.2)}/></g>
      <g class="lgi-claw lgi-d2"><path d="M34.5 27Q39 24 39.5 19" fill="none" stroke="${INK}" stroke-width="3" stroke-linecap="round"/><path d="M34.5 27Q39 24 39.5 19" fill="none" stroke="#ff7b54" stroke-width="1.5" stroke-linecap="round"/><path d="M39.5 20C44.5 19 45 12 40.5 10L39 14L36 10.5C34 15 35.5 20 39.5 20Z" fill="${U("coral")}" ${s(1.2)}/></g>
      <ellipse cx="24" cy="31" rx="13.5" ry="9" fill="${U("coral")}" ${S}/>
      ${face(24, 31, .85, "happy")}${shine(18, 26, 3, 1.3, -15)}`,
    boat: () => `${shadow(24, 45, 16)}
      <path d="M3 41Q8 38.5 13 41T23 41T33 41T45 40.5" fill="none" stroke="${U("sea")}" stroke-width="3" stroke-linecap="round"/>
      <path d="M24 5V32" stroke="${INK}" stroke-width="2.2" stroke-linecap="round"/>
      <g class="lgi-flut"><path d="M24.5 5L30 6.8L24.5 8.6Z" fill="#ff5a5f" ${s(.8)}/></g>
      <path d="M25.6 8.5L39.5 30H25.6Z" fill="${U("white")}" ${S}/><path d="M25.8 21H34" stroke="#ff5a5f" stroke-width="2"/>
      <path d="M22.4 11.5V30H10Z" fill="${U("coral")}" ${S}/>
      <path d="M6.5 31.5H41.5L36.5 40.5Q35.8 41.5 34.5 41.5H13.5Q12.2 41.5 11.5 40.5Z" fill="${U("wood")}" ${S}/>
      ${face(24, 35.8, .62, "happy")}${shine(13, 33.5, 2, .9, 0)}`,
    note: () => `${shadow(22, 45, 11)}
      <path d="M27.5 33V7L39.5 4.5V12L31 14" fill="none" stroke="${INK}" stroke-width="5" stroke-linejoin="round" stroke-linecap="round"/><path d="M27.5 33V7L39.5 4.5V12L31 14" fill="none" stroke="${U("purple")}" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round"/>
      <ellipse cx="20" cy="34" rx="10" ry="7.6" fill="${U("purple")}" transform="rotate(-18 20 34)" ${S}/>
      ${face(19.5, 34, .7, "joy")}${shine(15, 30, 2.4, 1.1)}${spark(40, 22, 2.4)}`,
    sparkle: () => `${shadow(24, 45, 12)}
      <path d="M24 3Q27 18 44 23Q27 28 24 43Q21 28 4 23Q21 18 24 3Z" fill="${U("gold")}" ${S}/>
      ${face(24, 24, .72, "joy")}${shine(20, 13, 2, 1, -10)}${spark(40, 7, 2.6)}${spark(8, 38, 2, "lgi-tw lgi-d2")}`,
    love: () => `${shadow(24, 45, 13)}<path d="${heart(24, 24, 13)}" fill="${U("red")}" ${S}/>${face(24, 24, .86, "love")}${shine(16, 16, 3.2, 1.6, -40)}${spark(41, 8, 2.6)}`,
    mic: () => `${shadow(24, 45, 10)}
      <g class="lgi-rise" fill="none" stroke="${U("sea")}" stroke-width="2" stroke-linecap="round"><path d="M38 10Q41 15 38 20"/><path d="M41.5 7Q46 15 41.5 23"/></g>
      <path d="M13 22Q13 33 24 33Q35 33 35 22" fill="none" stroke="${INK}" stroke-width="2.2" stroke-linecap="round"/>
      <path d="M24 33V40M17 42.5H31" stroke="${INK}" stroke-width="2.6" stroke-linecap="round"/>
      <rect x="15.5" y="4" width="17" height="26" rx="8.5" fill="${U("coral")}" ${S}/>
      <path d="M15.8 13H32.2" stroke="${INK}" stroke-width="1.1"/><g fill="#fff" opacity=".55"><circle cx="20" cy="8.6" r=".9"/><circle cx="24" cy="7.6" r=".9"/><circle cx="28" cy="8.6" r=".9"/></g>
      ${face(24, 21, .68, "joy")}${shine(19.5, 17, 1.5, 3, 0)}`,
    plus: () => `${shadow(24, 45, 12)}
      <path d="M19 5.5H29Q31 5.5 31 7.5V17H40.5Q42.5 17 42.5 19V29Q42.5 31 40.5 31H31V40.5Q31 42.5 29 42.5H19Q17 42.5 17 40.5V31H7.5Q5.5 31 5.5 29V19Q5.5 17 7.5 17H17V7.5Q17 5.5 19 5.5Z" fill="${U("leaf")}" ${S}/>
      ${face(24, 24, .8, "joy")}${shine(20.5, 10.5, 1.6, 2.6, 0)}${spark(42, 7, 2.6)}`,
    sync: () => `<g class="lgi-spin">
      <path d="M8 22A16 16 0 0 1 36 12" fill="none" stroke="${U("sea")}" stroke-width="3.2" stroke-linecap="round" stroke-dasharray="1 5.5"/>
      <path d="M40 26A16 16 0 0 1 12 36" fill="none" stroke="${U("sea")}" stroke-width="3.2" stroke-linecap="round" stroke-dasharray="1 5.5"/>
      <g transform="rotate(-38 24 24)"><path d="M33 8.5C30 4 23.5 4.5 21 8.5C23.5 12.5 30 13 33 8.5Z" fill="${U("orange")}" ${s(1.2)}/><path d="M21.5 8.5L16.5 4.6V12.4Z" fill="${U("orange")}" ${s(1.2)}/><circle cx="29.5" cy="7.6" r="1.1" fill="${INK}"/><path d="M31 10Q32 10.6 32.6 9.6" fill="none" stroke="${INK}" stroke-width=".8"/></g>
      <g transform="rotate(142 24 24)"><path d="M33 8.5C30 4 23.5 4.5 21 8.5C23.5 12.5 30 13 33 8.5Z" fill="${U("teal")}" ${s(1.2)}/><path d="M21.5 8.5L16.5 4.6V12.4Z" fill="${U("teal")}" ${s(1.2)}/><circle cx="29.5" cy="7.6" r="1.1" fill="${INK}"/><path d="M31 10Q32 10.6 32.6 9.6" fill="none" stroke="${INK}" stroke-width=".8"/></g></g>
      <circle cx="24" cy="24" r="9" fill="${U("glass")}" ${S}/>${face(24, 24.4, .66, "happy")}${shine(20.5, 19.6, 2, 1)}`,
    send: () => `${shadow(26, 45, 12)}
      <path d="M4 30Q10 28 13 32M6 37Q11 35 15 38" fill="none" stroke="#9fd6f2" stroke-width="2" stroke-linecap="round" stroke-dasharray="2 3"/>
      <path d="M5 20L43 6L32 41L23.5 29.5Z" fill="${U("white")}" ${S}/><path d="M23.5 29.5L43 6L19 33Z" fill="#cfe4f2" ${s(1.2)}/><path d="M19 33L23.5 29.5L23 38Z" fill="#a9c5d8" ${s(1)}/>
      ${face(24, 20.5, .62, "happy")}${spark(43, 30, 2.4)}`,
    theme: () => `${shadow(24, 45, 13)}
      <g class="lgi-spin2" stroke="${INK}" stroke-width="2" stroke-linecap="round"><path d="M7 9.5L9.6 12M2.8 24H6.4M7 38.5L9.6 36M24 1.8V5.4M24 42.6V46.2"/></g>
      <path d="M24 7A17 17 0 0 0 24 41Z" fill="${U("sun")}" ${S}/><path d="M24 7A17 17 0 0 1 24 41Z" fill="${U("night")}" ${S}/>
      <g fill="#fff" opacity=".8"><circle cx="33" cy="12.5" r="1"/><circle cx="38" cy="30" r=".8"/><circle cx="29.5" cy="37" r=".9"/></g>
      ${face(16.2, 24, .62, "happy")}${face(32, 24, .62, "sleepy", "#fff4c2")}
      <text x="35.5" y="15" font-size="5" font-weight="900" fill="#fff" font-family="system-ui,sans-serif" class="lgi-rise">z</text>
      ${shine(15, 13, 2.6, 1.3)}`,
    close: () => `${shadow(24, 45, 11)}
      <path d="M12 8.5L24 20.5L36 8.5Q38.5 6 41 8.5L41.5 9Q44 11.5 41.5 14L29.5 26L41.5 38Q44 40.5 41.5 43L41 43.5Q38.5 46 36 43.5L24 31.5L12 43.5Q9.5 46 7 43.5L6.5 43Q4 40.5 6.5 38L18.5 26L6.5 14Q4 11.5 6.5 9L7 8.5Q9.5 6 12 8.5Z" fill="${U("coral")}" ${S}/>
      ${face(24, 25.5, .62, "wink")}${shine(10, 11, 1.6, 1, -45)}`,
    check: () => `${shadow(24, 45, 13)}<circle cx="24" cy="24" r="18" fill="${U("mint")}" ${S}/>
      ${face(24, 14.6, .78, "proud")}
      <path d="M13.5 26L21 33L35 19.5" fill="none" stroke="#fff" stroke-width="4.6" stroke-linecap="round" stroke-linejoin="round"/><path d="M13.5 26L21 33L35 19.5" fill="none" stroke="#118a5c" stroke-width="1.2" stroke-linecap="round" stroke-linejoin="round" opacity=".5" transform="translate(0 1.2)"/>
      ${shine(14, 12, 3, 1.4)}${spark(41, 7, 2.6)}`,
    arrow: () => `<path d="M6 42L12 36M4 34L9 29M14 44L19 39" stroke="#9fd6f2" stroke-width="2.2" stroke-linecap="round"/>
      <path d="M12.5 40.5Q9 37 12.5 33.5L27 19H19.5Q15.5 19 15.5 15V13.5Q15.5 9.5 19.5 9.5H38.5V28.5Q38.5 32.5 34.5 32.5H33Q29 32.5 29 28.5V21L14.5 35.5" fill="${U("coral")}" ${S}/>
      ${face(30.6, 15.4, .5, "joy")}${shine(22, 12.5, 2.4, 1, 0)}`,
    /* ---- statuses and empty states ---- */
    good: () => `<circle cx="24" cy="24" r="19" fill="${U("mint")}" ${S}/>${face(24, 24, 1.25, "joy")}${shine(16.5, 13.5, 3.6, 1.8)}<path class="lgi-rise" d="${heart(39, 8, 3)}" fill="#ff5a7a" ${s(1)}/>${spark(6, 8, 3.4)}${spark(43, 30, 2.6, "lgi-tw lgi-d2")}`,
    /* "to assign": a sunny face, curious, with a question in a bubble (it turns into "!" when you point at it) */
    ask: () => `<circle cx="24" cy="25" r="18.5" fill="${U("sun")}" ${S}/>${face(24, 26, 1.3, "worried")}${shine(16, 14, 3.6, 1.8)}`,   // "to assign": worried, sweating, until someone claims it
    bad: () => `<circle cx="24" cy="24" r="19" fill="${U("coral")}" ${S}/>${face(24, 25, 1.25, "worry")}${shine(16.5, 13.5, 3.6, 1.8)}`,
    warn: () => `<circle cx="24" cy="24" r="19" fill="${U("sun")}" ${S}/>${face(24, 25, 1.2, "wow")}${shine(16.5, 13.5, 3.6, 1.8)}
      <g class="lgi-beat"><path d="M40.5 2.5V10" stroke="${INK}" stroke-width="3.4" stroke-linecap="round"/><circle cx="40.5" cy="14.5" r="1.8" fill="${INK}"/></g>`,
    shell: () => `${shadow(24, 45, 16)}
      <text class="lgi-rise" x="38" y="10" font-size="8" font-weight="900" fill="#5aa8d6" font-family="system-ui,sans-serif">z</text><text class="lgi-rise lgi-d2" x="42.5" y="5" font-size="5.5" font-weight="900" fill="#5aa8d6" font-family="system-ui,sans-serif">z</text>
      <path d="M24 40L8.5 26Q6 14 15 9Q24 4.5 33 9Q42 14 39.5 26Z" fill="${U("pinkl")}" ${S}/>
      <path d="M24 40L13 14M24 40L19 9.5M24 40V8M24 40L29 9.5M24 40L35 14" stroke="#ec7fb0" stroke-width="1.2" fill="none" opacity=".7"/>
      <path d="M18 40.5Q24 37 30 40.5L28.5 43.5H19.5Z" fill="${U("pink")}" ${s(1.2)}/>
      ${face(24, 25, .78, "sleep")}${shine(14.5, 14.5, 2.6, 1.3)}`,
    loading: () => `${shadow(24, 45.5, 13)}<g class="lgi-spin">
      <circle cx="24" cy="23" r="18" fill="#fff" ${S}/>
      <path d="M24 5A18 18 0 0 1 41.4 18.4Q31 17 24 23Z" fill="${U("red")}"/><path d="M41.4 18.4A18 18 0 0 1 33 38.6Q29 30 24 23Z" fill="${U("sun")}"/>
      <path d="M33 38.6A18 18 0 0 1 12 36.3Q19 31 24 23Z" fill="${U("sea")}"/><path d="M12 36.3A18 18 0 0 1 8.4 14Q17 17 24 23Z" fill="${U("leaf")}"/>
      <circle cx="24" cy="23" r="18" fill="none" ${S}/></g>
      <circle cx="24" cy="23" r="7.6" fill="#fff" ${s(1.2)}/>${face(24, 23.4, .58, "happy")}${shine(16, 11, 4, 2)}`
  };
  /* Which emoji (as app.js, Nebula, the 3D labels and toasts print them) becomes which icon. Plain text glyphs that
     act as icons (✓ ✕ ↗ ♪) are drawn too. Anything pictographic that is not listed falls back to "sparkle", so no
     system emoji is ever shown in Lagoon (brief item 40, spec N-40). */
  const EMOJI = {
    "🍱": "bento", "🍜": "noodles", "🛒": "cart", "🧺": "basket", "💡": "bulb", "🏠": "house", "🏡": "homegarden", "🛍": "bag",
    "🛺": "auto", "🧾": "receipt", "✈": "plane", "🔁": "subs", "🎬": "clapper", "🩺": "health", "💈": "care", "📚": "books",
    "🎁": "gift", "🤝": "givemoney", "📈": "invest", "🔄": "piggy", "🪐": "planet", "💼": "briefcase", "↩": "refund",
    "🪙": "coin", "💸": "moneywings", "📦": "parcel", "🛵": "scooter", "🎉": "party", "🪔": "diya", "🏝": "island",
    "☂": "umbrella", "⛱": "umbrella", "🍽": "thali", "🫙": "jar", "🚩": "flag", "💰": "chest", "☕": "chai", "🌽": "corn",
    "🥥": "coconut", "🦀": "crab", "⛵": "boat", "🎤": "mic", "🎵": "note", "🎶": "note", "♪": "note", "♫": "note", "✨": "sparkle",
    "❤": "love", "💖": "love", "💕": "love", "✅": "check", "✔": "check", "✓": "check", "✕": "close", "✖": "close", "❌": "close",
    "↗": "arrow", "➜": "arrow", "⟲": "home", "⚠": "warn", "🎊": "party", "🥳": "party", "🏖": "island", "🌴": "island", "🍕": "pizza", "🍛": "thali"
  };
  const NAVFACE = { size: 28, face: "happy" };   // the nav: happy, at 28 px, and it blinks (CSS)
  const NAV = { overview: "home", inbox: "inbox", expenses: "list", people: "people", nebula: "orbit", recurring: "repeat", setup: "gear" };
  /* How each icon idles while it is on screen (a whole-icon transform, so the browser can composite it). */
  const MOTION = {
    umbrella: "sway", flag: "sway", island: "sway", home: "sway", homegarden: "sway", bulb: "sway", corn: "sway", diya: "sway", note: "sway",
    boat: "rock", auto: "rock", scooter: "rock", cart: "rock", basket: "rock",
    plane: "fly", send: "fly", moneywings: "fly", refund: "fly", arrow: "fly",
    coin: "flip", givemoney: "flip", sparkle: "flip", planet: "flip", orbit: "flip", repeat: "tilt",
    parcel: "tilt", inbox: "tilt", gift: "tilt", chest: "tilt", books: "tilt", bento: "tilt", jar: "tilt", thali: "tilt", house: "tilt",
    briefcase: "tilt", clapper: "tilt", list: "tilt", receipt: "tilt", subs: "tilt",
    love: "pulse", good: "pulse", ask: "tilt", bad: "pulse", warn: "pulse", check: "pulse", plus: "pulse", health: "pulse", piggy: "pulse",
    crab: "scuttle", people: "scuttle", party: "scuttle",
    gear: "wobble", close: "wobble", theme: "wobble", mic: "wobble", chai: "wobble", coconut: "wobble", care: "wobble",
    sync: "still", loading: "still", shell: "bob",
    noodles: "wobble", bag: "tilt", invest: "sway",
    giftcard: "flip", sofa: "rock", upi: "pulse", cab: "rock", pharmacy: "wobble", sweets: "tilt", pizza: "wobble"
  };
  const clean = t => (t || "").replace(/[️‍]/g, "").trim();
  /* A tiny burst (heart, star, glint) hidden in every icon; it pops out when the icon is hovered or tapped. */
  const burst = () => `<g class="lgi-burst" aria-hidden="true"><path class="lgi-b lgi-b1" d="${heart(7, 9, 2.8)}" fill="#ff5a7a" ${s(.9)}/>${spark(42, 5.5, 3, "lgi-b lgi-b2")}${spark(44.5, 31, 2.3, "lgi-b lgi-b3", "#c9f6ff")}</g>`;
  const cache = new Map();
  let seq = 0;
  /* golden-ratio stagger: neighbours never move in step. --lgi-d is the phase, --lgi-lt the idle loop's own tempo
     (3–6 s), so no two icons on a page breathe together. */
  const delay = () => { const n = seq++; return `--lgi-d:${(-((n * 0.618) % 1) * 6).toFixed(2)}s;--lgi-lt:${(3 + ((n * 0.382 + .5) % 1) * 3).toFixed(2)}s`; };
  /* icon(key, cls, style, mood, {size}): mood = the row's feeling (every face in the icon wears it, plus its sign
     from MOODFX); size = the px it is shown at, so small placements get bigger features (TIERS). The nav wears
     NAVFACE ("happy", with a blink in the CSS). */
  function icon(key, cls = "", d, mood, opt) {
    const f = ICONS[key]; if (!f) return "";
    const tier = mood ? (opt && opt.size && opt.size <= 30 ? "s" : "m") : tierOf(opt && opt.size);
    const fm = mood || (opt && opt.face) || null;
    const ck = key + "|" + (mood || "") + "|" + (fm || "") + "|" + tier;
    if (!cache.has(ck)) {
      const T = TIERS[tier]; FACEK = T[0]; FB = T[1]; KMIN = T[2]; MOODX = fm;
      try { cache.set(ck, f() + (mood && MOODFX[mood] ? MOODFX[mood]() : "") + burst()); } finally { MOODX = null; FACEK = 1; FB = TIERS.l[1]; KMIN = TIERS.l[2]; }
    }
    return `<svg class="lgi lgi-i-${key} lgi-m-${MOTION[key] || "bob"} ${cls}" style="${d || delay()}"${mood ? ` data-mood="${mood}"` : ""} viewBox="0 0 48 48" aria-hidden="true" focusable="false">${cache.get(ck)}</svg>`;
  }
  /* Every drawn icon must have an idle motion of its own (owner: "not every icon is animated"). */
  const missingMotion = () => Object.keys(ICONS).filter(k => !MOTION[k]);
  if (missingMotion().length) console.warn("lagoon-icons: no MOTION for", missingMotion().join(", "));

  /* ---------- which icon a list row gets, and how it feels ----------
     app.js gives every expense in a category the same emoji, so Woohoo, Furlenco, a UPI to a person and a sweet shop
     all came out as the same receipt. The row's own words decide instead: merchant name first, then the category
     printed under it, then the app's emoji. Ordered: the first match wins ("Swiggy Instamart" is groceries, not food). */
  const KW = [
    [/woohoo|gift ?card|voucher|gyftr|qwikcilver|pluxee|sodexo/i, "giftcard"],
    [/furlenco|rento?mojo|rentickle|cityfurnish|ava lifestyle|furniture|sofa|appliance|mattress|wakefit/i, "sofa"],
    [/pharm|medic(al|ine|os)|chemist|apollo|medplus|1mg|netmeds|drug ?store|wellness forever/i, "pharmacy"],
    [/sweet|mithai|namkeen|halwai|haldiram|sworga|swarga|bakery|bakes|\bcakes?\b|\bkanti\b|laddoo|ladoo|bikaner/i, "sweets"],
    [/\buber\b|\bola\b|rapido|\bcabs?\b|taxi|blusmart|\bmeru\b|namma yatri|quick ride/i, "cab"],
    [/instamart|zepto|blinkit|big ?basket|dunzo|jiomart|grofers|\bdmart\b|super ?market|hypermarket|\bmart\b|\bmrp\b|kirana|provision|ratnadeep|nature'?s basket|vegetable|fruits?\b|dairy|milk/i, "basket"],
    [/chai|\btea\b|coffee|starbucks|third wave|blue tokai|chaayos|\bccd\b/i, "chai"],
    [/domino|pizza|la pino|oven story|\bmojo\b/i, "pizza"],
    [/biryani|thali|\bdhaba\b|meals/i, "thali"],
    [/swiggy|zomato|eatsure|box8|faasos|restaurant|kitchen|\bcafe\b|food|\beats?\b/i, "bento"],
    [/amazon pay|cashback|refund|reversal/i, "refund"],
    [/amazon|flipkart|meesho|delivery|courier|dtdc|delhivery|blue ?dart|porter/i, "parcel"],
    [/myntra|ajio|nykaa|lifestyle|shoppers stop|westside|zara|h&m|decathlon|uniqlo|\bmall\b|fashion|apparel/i, "bag"],
    [/goibibo|cleartrip|make ?my ?trip|\bmmt\b|ixigo|irctc|indigo|air ?india|vistara|akasa|redbus|adani digital|yatra|flight|airport|hotel|oyo/i, "plane"],
    [/\bbmtc\b|metro|\bbus\b|\bauto\b|rickshaw|\bucv\b|parking|fastag|petrol|fuel/i, "auto"],
    [/netflix|spotify|hotstar|prime video|youtube|jiocinema|zee5|sonyliv|book ?my ?show|\bpvr\b|inox|movie|cinema/i, "clapper"],
    [/card bill|credit card|self transfer|to self/i, "moneywings"],
    [/\bjio\b|airtel|\bvi\b|vodafone|bsnl|recharge|tata ?play|fib(er|re)|broadband|hathway|\bdth\b|google one|icloud|subscription/i, "subs"],
    [/bescom|electric|\bpower\b|water|\bgas\b|indane|cylinder|\bbill\b/i, "bulb"],
    [/\brent\b|landlord|maintenance|society|nobroker/i, "house"],
    [/hospital|clinic|doctor|\bdr\.? |diagnostic|\blabs?\b|dental|health/i, "health"],
    [/salary|payroll|stipend/i, "briefcase"],
    [/zerodha|groww|mutual fund|\bsip\b|invest|kuvera|smallcase|\bppf\b|fixed deposit/i, "invest"],
    [/old debt|\bdebt\b|\bloan\b|\blent\b|borrow/i, "givemoney"],
    [/salon|barber|\bspa\b|urban company|parlou?r|grooming/i, "care"],
    [/gift|flowers|ferns|archies|donat|temple|charity/i, "gift"],
    [/book|stationery|course|udemy|coursera|school|college/i, "books"],
    [/party|celebrat|birthday/i, "party"]
  ];
  const CATKW = [[/money to people|from flatmates|money from people/i, "upi"], [/food|dining/i, "bento"], [/grocer/i, "basket"],
    [/utilit|bills/i, "bulb"], [/rent|home/i, "house"], [/shopping/i, "bag"], [/transport/i, "auto"], [/travel/i, "plane"],
    [/gift|donation/i, "gift"], [/health|medical/i, "health"], [/entertain/i, "clapper"], [/subscri/i, "subs"], [/salary|income/i, "briefcase"],
    [/refund|cashback/i, "refund"], [/invest/i, "invest"], [/self transfer/i, "moneywings"], [/personal care|beauty/i, "care"], [/education/i, "books"]];
  /* a UPI to a person ("Manoj S S", "Shri Trailokya Das") reads like a name: 1–4 plain words and no business words */
  const BIZ = /\b(ltd|limited|pvt|private|llp|inc|services?|stores?|market|mart|shop|enterprises?|traders?|trading|labs?|technolog\w*|india|digital|foods?|cafe|restaurant|hotel|bank|pay|agency|cent(re|er)|company|solutions|retail|products|online|hub|and|&)\b/i;
  const isName = m => /^[A-Za-z][A-Za-z .'-]{1,40}$/.test(m) && m.split(/\s+/).length <= 4 && !BIZ.test(m);
  function merchantKey(merchant, sub, key) {
    const m = (merchant || "").split("·")[0].replace(/^paid for\s+/i, "").trim();
    for (const [re, k] of KW) if (re.test(m)) return k;
    for (const [re, k] of CATKW) if (re.test(sub || "")) return k;
    if ((key === "receipt" || key === "givemoney") && m.split(/\s*\+\s*/).every(isName)) return "upi";
    return key;
  }
  /* The row's feeling (the expression set above): to assign / check amount / still owes = worried (sweat drop),
     duplicate = confused ("?"), ignored / not counted / combined = sleepy (z z), assigned / paid / settled / top
     merchant = proud (sparkle), refunds, money in and parties = excited (confetti), anything else = happy. */
  function rowLook(row, key) {
    const tEl = row.querySelector(".t, .exp-title"), sEl = row.querySelector(".s");
    const merchant = tEl ? tEl.textContent : "", sub = sEl ? sEl.textContent : "";
    const pills = Array.from(row.querySelectorAll(".pill")), ptxt = pills.map(p => p.textContent).join(" ");
    const h2 = row.closest(".card") && row.closest(".card").querySelector("h2");
    let mood = "happy";
    if (/to assign/i.test(ptxt)) mood = "worried";
    else if (/check amount/i.test(ptxt) || pills.some(p => p.classList.contains("warn") || p.classList.contains("bad"))) mood = "worried";
    else if (/duplicate/i.test(ptxt)) mood = "confused";
    else if (/ignored|not counted|not income|not spending/i.test(ptxt) || pills.some(p => /^\s*combined\s*$/i.test(p.textContent))) mood = "sleepy";
    else if (row.closest(".statement")) {
      // the row reads "₹84.98bal ₹7,753.98" (no word boundary before "bal"), so read the balance line itself:
      // still owes (balance > 0) = worried, paid or settled = proud
      const bal = Array.from(row.querySelectorAll(".right .s")).map(e => /^\s*bal\s*₹\s*(-?)([\d,]*\.?\d*)/i.exec(e.textContent)).find(Boolean);
      const owes = !!bal && !bal[1] && parseFloat(bal[2].replace(/,/g, "")) > 0;
      mood = (tEl && /good/.test(tEl.getAttribute("style") || "")) || /^paid/i.test(merchant.trim()) ? "proud" : owes ? "worried" : "happy";
    }
    else if (/\bassigned\b|paid by|settled/i.test(ptxt)) mood = "proud";
    else if (h2 && /top merchants/i.test(h2.textContent)) mood = "proud";
    else if (row.matches("[data-txn]") && /^\s*\+/.test((row.querySelector(".right") || {}).textContent || "")) mood = "excited";
    const k = merchantKey(merchant, sub, key);
    if ((k === "party" || k === "refund") && (mood === "happy" || mood === "proud")) mood = "excited";   // money back, a party: pure glee
    return { key: k, mood };
  }
  /* A standalone SVG string (gradients inlined) and a canvas, so the 3D plug-ins can paint the same drawn icons into
     textures instead of Unicode emoji: FSIcons.canvas("thali", 128).then(c => new THREE.CanvasTexture(c)). */
  function svgString(key, px = 96) {
    const f = ICONS[key] || ICONS.sparkle;
    const defs = Object.entries(RAMPS).map(([k, [a, b]]) => `<linearGradient id="lgi-${k}" x1="0" y1="0" x2=".35" y2="1"><stop offset="0" stop-color="${a}"/><stop offset="1" stop-color="${b}"/></linearGradient>`).join("") +
      `<radialGradient id="lgi-shd"><stop offset="0" stop-color="#062a3a" stop-opacity=".38"/><stop offset="1" stop-color="#062a3a" stop-opacity="0"/></radialGradient><radialGradient id="lgi-gloss"><stop offset="0" stop-color="#fff" stop-opacity=".95"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></radialGradient><radialGradient id="lgi-glow"><stop offset="0" stop-color="#ffe680" stop-opacity=".9"/><stop offset=".55" stop-color="#ffb84d" stop-opacity=".35"/><stop offset="1" stop-color="#ffb84d" stop-opacity="0"/></radialGradient>` + FACE_DEFS;
    return `<svg xmlns="http://www.w3.org/2000/svg" width="${px}" height="${px}" viewBox="-2 -2 52 52"><style>.lgi-f1,.lgi-burst{display:none}</style><defs>${defs}</defs>${f()}</svg>`;
  }
  const canvases = new Map();
  function canvas(key, px = 128) {
    const k = key + "@" + px;
    if (!canvases.has(k)) canvases.set(k, new Promise((res, rej) => {
      const img = new Image(); img.decoding = "async";
      img.onload = () => { const c = document.createElement("canvas"); c.width = c.height = px; c.getContext("2d").drawImage(img, 0, 0, px, px); res(c); };
      img.onerror = rej;
      img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svgString(key, px));
    }));
    return canvases.get(k);
  }
  const forEmoji = e => EMOJI[clean(e)] || null;

  /* ---------- the people ---------- */
  const SKIN = ["#c98d63", "#d9a27a", "#b97c55", "#e7b893", "#a86e48"];
  const hash = k => { let h = 7; for (const c of k) h = (h * 31 + c.charCodeAt(0)) >>> 0; return h; };
  /* Each look echoes the 3D characters in characters.js (same skin and hair), plus the thing the owner said they love. */
  const LOOKS = {
    lala: { skin: "#c98d63", hair: "#1b120c", style: "short", beard: true, shirt: "#ffd166", mood: "happy", prop: "popcorn", say: "movie night, popcorn in hand" },
    sam: { skin: "#e7b893", hair: "#2a1a10", style: "long", shirt: "#ffffff", robe: true, mood: "calm", prop: "mask", say: "face mask on, glowing" },
    mitthu: { skin: "#b97c55", hair: "#140d08", style: "curly", beard: true, shirt: "#ff6b6b", dots: true, mood: "joy", prop: "dance", say: "dancing, as always" },
    yash: { skin: "#d39a70", hair: "#22160e", style: "side", shirt: "#1f86e0", mood: "happy", prop: "heart", say: "with Meera's heart" },
    shivantika: { skin: "#e9bd98", hair: "#1e130b", style: "braid", shirt: "#ff4f9a", mood: "joy", prop: "jewel", say: "in a beautiful dress" }
  };
  function hairBack(st, h) {
    if (st === "long") return `<path d="M10.6 15C9 25 9.6 31 7.6 36H14C13 30.5 12.8 25.5 13.4 20ZM29.4 15C31 25 30.4 31 32.4 36H26C27 30.5 27.2 25.5 26.6 20Z" fill="${h}" ${s(1.1)}/>`;
    if (st === "braid") return `<path d="M27.5 20Q31.5 26 29.5 33" fill="none" stroke="${h}" stroke-width="3.4" stroke-linecap="round"/><circle cx="29.5" cy="34" r="1.3" fill="#ffd166"/>`;
    return "";
  }
  function hairTop(st, h) {
    if (st === "curly") return `<g fill="${h}" ${s(1.1)}>${[[12.4, 13.4, 3.2], [15.3, 10.2, 3.4], [20, 8.9, 3.7], [24.7, 10.2, 3.4], [27.6, 13.4, 3.2], [11.3, 16.8, 2.3], [28.7, 16.8, 2.3]].map(([x, y, r]) => `<circle cx="${x}" cy="${y}" r="${r}"/>`).join("")}</g>`;
    if (st === "side") return `<path d="M10.8 18C9.4 9.6 15 7.2 21 7.4C27.5 7.6 30.6 11.4 29.2 17C27 12.6 22 14.6 15.5 12.8C13.6 14 12 15.6 10.8 18Z" fill="${h}" ${s(1.1)}/>`;
    if (st === "long" || st === "braid") return `<path d="M10.8 18C10 9 14.5 7.5 20 7.5S30 9 29.2 18C28 14 24.5 12.2 20.6 11.6L20 13L19.4 11.6C15.5 12.2 12 14 10.8 18Z" fill="${h}" ${s(1.1)}/>`;
    return `<path d="M10.8 17.5C10 10 14 7.6 20 7.6S30 10 29.2 17.5C28 13.5 25.5 12.2 20 12.6C15 12.2 12 13.5 10.8 17.5Z" fill="${h}" ${s(1.1)}/>`;
  }
  function lookFor(p) {
    const key = ((p && p.name) || "?").toLowerCase().trim();
    return LOOKS[key] || { skin: SKIN[hash(key) % SKIN.length], hair: "#1d140d", style: hash(key + "h") % 2 ? "short" : "side",
      shirt: "#fbfdff", stripe: (p && p.color) || "#64748b", mood: "happy", prop: "wave", say: p && p.guest ? "dropping by, waving hello" : "waving hello", guest: true };
  }
  /* What someone is doing right now, as a cue on their avatar ("At home now" in the sidebar): a towel turban after
     Ravi's shower, Kabir's guitar, zzz for whoever's asleep, the laptop, the pan, the chai, the diya... The pose
     comes from life.js (the same day the treehouse acts out); the words decide where the pose is ambiguous. */
  function cueFor(key, L, act) {
    const pose = (act && act.pose) || "", text = (act && act.text) || "", girl = L.style === "long" || L.style === "braid";
    const c = { prop: L.prop, mood: L.mood, turban: false, towel: false };
    if (pose === "shower") { c.prop = "shower"; c.mood = "joy"; if (girl) c.turban = true; else c.towel = true; }
    else if (pose === "skincare") { c.prop = "mask"; c.mood = "calm"; c.turban = girl; }
    else if (pose === "sleep" || /asleep|sleeping|napping/i.test(text)) { c.prop = "zzz"; c.mood = "sleep"; }
    else if (pose === "eat" || /dinner|lunch|breakfast together|eating/i.test(text) && pose !== "cook") { c.prop = "plate"; c.mood = "joy"; }
    else if (pose === "guitar" || /guitar|jam/i.test(text) || (key === "mitthu" && /dance|host|chat|sit|lean|stand|sing/.test(pose))) { c.prop = "guitar"; c.mood = "joy"; }
    else if (pose === "sing") { c.prop = "mic"; c.mood = "joy"; }
    else if (pose === "drink") { c.prop = "glass"; c.mood = "grin"; }
    else if (pose === "movies") { c.prop = "popcorn"; c.mood = "wow"; }
    else if (pose === "dance") { c.prop = "dance"; c.mood = "joy"; }
    else if (pose === "laptop") { c.prop = "laptop"; c.mood = "happy"; }
    else if (pose === "cook") { c.prop = "pan"; c.mood = "joy"; }
    else if (pose === "watch") { c.prop = "popcorn"; c.mood = "wow"; }
    else if (pose === "lean" || pose === "sit") { c.prop = "cup"; c.mood = "calm"; }
    else if (pose === "pray") { c.prop = "diya"; c.mood = "calm"; }
    else if (pose === "tidy") { c.prop = "duster"; c.mood = "happy"; }
    else if (pose === "chores") { c.prop = "laundry"; c.mood = "happy"; }
    else if (pose === "pose") { c.prop = "camera"; c.mood = "wink"; }
    else if (pose === "chat") { c.prop = "chat"; c.mood = "grin"; }
    else if (pose === "stand") { c.prop = "snack"; c.mood = "wow"; }
    else if (pose === "away") { c.prop = "bag"; c.mood = "happy"; }
    else if (pose === "host") { c.prop = "wave"; c.mood = "joy"; }
    if (/with Meera|with Dev/i.test(text) && c.prop !== "zzz") c.prop = c.prop === "bag" ? "heart" : c.prop;
    return c;
  }
  /* the activity props, drawn into the 40 × 40 avatar (front of the body, or beside the head) */
  const CUE_ART = {
    shower: () => `<g class="lgi-drop"><path d="M5 6Q7 9.2 5 10.4Q3 9.2 5 6Z" fill="#8fe3ff" ${s(.7)}/></g><g class="lgi-drop lgi-d2"><path d="M35.5 9Q37.5 12.2 35.5 13.4Q33.5 12.2 35.5 9Z" fill="#8fe3ff" ${s(.7)}/></g>
      <g class="lgi-rise" fill="#fff" stroke="#8fd3f0" stroke-width=".7"><circle cx="33" cy="25" r="2.2"/><circle cx="36.4" cy="21.6" r="1.4"/><circle cx="6" cy="22" r="1.6"/></g>`,
    zzz: () => `<g fill="#1f6fd0" font-family="system-ui,sans-serif" font-weight="900" stroke="#fff" stroke-width="1.6" paint-order="stroke" stroke-linejoin="round"><text class="lgi-rise" x="28.6" y="13.4" font-size="10">z</text><text class="lgi-rise lgi-d2" x="32.8" y="8.2" font-size="8">z</text><text class="lgi-rise lgi-d3" x="35.6" y="4.2" font-size="6">z</text></g>
      <path d="M3 3.5A5 5 0 1 0 9.2 10.4A4 4 0 1 1 3 3.5Z" fill="#ffe27a" ${s(.9)}/>`,
    guitar: () => `<g class="lgi-strum"><path d="M8 26.5L23.5 35" stroke="#5b2f12" stroke-width="2.4" stroke-linecap="round"/><path d="M5.5 24.2L9.6 25.8L8.4 28.2L4.6 26.8Z" fill="#3a1d0a" ${s(.7)}/>
      <path d="M8 26.5L23.5 35" stroke="#e8d9b8" stroke-width=".5"/>
      <circle cx="25.6" cy="34.2" r="5.2" fill="${U("wood")}" ${s(1)}/><circle cx="30.6" cy="37.4" r="6.4" fill="${U("wood")}" ${s(1)}/><path d="M25.6 34.2Q28 34 30.6 37.4" stroke="#7c4520" stroke-width="2.4"/>
      <circle cx="27.6" cy="35.6" r="1.8" fill="#3a1d0a"/><path d="M31 39L33.6 40.4" stroke="#3a1d0a" stroke-width="1.4" stroke-linecap="round"/>${shine(31.5, 35, 1.6, .8)}</g>
      <g class="lgi-note"><path d="M33 13V7L37 6V11.4" fill="none" stroke="${INK}" stroke-width="1"/><ellipse cx="32.1" cy="13.2" rx="1.4" ry="1" fill="${INK}"/><ellipse cx="36.1" cy="11.6" rx="1.4" ry="1" fill="${INK}"/></g>`,
    laptop: () => `<path d="M9.5 30.5H30.5L32.5 39H7.5Z" fill="${U("steel")}" ${s(1)}/><path d="M6 39H34" stroke="${INK}" stroke-width="1.6" stroke-linecap="round"/>
      <rect class="lgi-glow" x="12" y="32" width="16" height="5" rx="1" fill="#8fe3ff"/><circle cx="20" cy="34.5" r="1.1" fill="#fff"/>`,
    pan: () => `<path d="M24 34.5H38.5" stroke="${INK}" stroke-width="2.4" stroke-linecap="round"/><ellipse cx="18" cy="34.5" rx="8.5" ry="3.6" fill="#3b3f46" ${s(1)}/>
      <ellipse cx="18" cy="33.8" rx="6.2" ry="2.2" fill="#ffd36b"/><circle cx="17" cy="33.6" r="1.4" fill="#fff"/><circle cx="17" cy="33.6" r=".7" fill="#ffb300"/>
      <g class="lgi-steam" fill="none" stroke="#fff" stroke-width="1.3" stroke-linecap="round" opacity=".9"><path d="M14 29Q12.5 26.5 14 24.5"/><path d="M21 29Q19.5 26 21 23.5"/></g>`,
    popcorn: () => `<g><circle class="lgi-pop" cx="31.5" cy="22.5" r="1.5" fill="#fff6d8" ${s(.7)}/><g fill="#fff6d8" ${s(.7)}><circle cx="28.7" cy="28.2" r="2"/><circle cx="32" cy="27" r="2.2"/><circle cx="35.1" cy="28.4" r="1.9"/></g>
      <path d="M27 29.3H37L35.5 39.3H28.5Z" fill="#fff" ${s(1)}/><path d="M29.7 29.5L30.4 39.1M32 29.5V39.1M34.3 29.5L33.6 39.1" stroke="#ff4757" stroke-width="1.4"/></g>`,
    cup: () => `<path d="M26.5 30.5H34L33 38.5Q30.3 40 27.5 38.5Z" fill="${U("white")}" ${s(1)}/><path d="M33.6 32.2Q36.6 32.4 35.8 35.2Q35 37 33.1 36.6" fill="none" stroke="${INK}" stroke-width="1"/>
      <ellipse cx="30.25" cy="31" rx="3.5" ry="1" fill="${U("chai")}"/><g class="lgi-steam" fill="none" stroke="#fff" stroke-width="1.2" stroke-linecap="round"><path d="M28.6 28Q27.4 26 28.6 24.2"/><path d="M31.8 28Q30.6 25.6 31.8 23.6"/></g>`,
    diya: () => `<path d="M24.5 35Q31 41.5 37.5 35Z" fill="${U("clay")}" ${s(1)}/><ellipse cx="31" cy="35" rx="6.5" ry="1.4" fill="#7c4520"/>
      <circle cx="31" cy="30.5" r="5" fill="${U("glow")}"/><path class="lgi-flame" d="M31 27Q33.2 30.6 31 33.4Q28.8 30.6 31 27Z" fill="${U("flame")}" ${s(.7)}/>`,
    duster: () => `<path d="M39 40L34.5 28" stroke="#7c4520" stroke-width="1.8" stroke-linecap="round"/><g class="lgi-flap"><path d="M34.5 28Q28.5 24 31.5 19.5Q35 22 36.5 19Q39 24.5 34.5 28Z" fill="${U("pink")}" ${s(.9)}/></g>
      ${spark(35, 13, 2.4)}${spark(6, 24, 1.8, "lgi-tw lgi-d2")}`,
    laundry: () => `<path d="M24 31.5H38L36.5 40H25.5Z" fill="${U("box")}" ${s(1)}/><path d="M25.5 34.5H36.8M26 37.3H36.3" stroke="#9c6128" stroke-width=".8"/>
      <path d="M25.5 31.5Q28 27.5 31 30Q33 27 36.5 31.5Z" fill="${U("sea")}" ${s(.8)}/><g class="lgi-rise" fill="#fff" stroke="#8fd3f0" stroke-width=".6"><circle cx="34" cy="25" r="1.6"/><circle cx="29" cy="23" r="1.1"/></g>`,
    camera: () => `<rect x="27.5" y="28" width="9" height="12" rx="2" fill="#2b3441" ${s(1)}/><circle cx="32" cy="31.5" r="1.6" fill="#8fe3ff" ${s(.6)}/>
      ${spark(35, 23, 3.2, "lgi-tw", "#fff")}${spark(6, 10, 1.8, "lgi-tw lgi-d2")}`,
    chat: () => `<g class="lgi-rise"><path d="M27.5 3.5H38.5Q40 3.5 40 5V10.5Q40 12 38.5 12H33L30.5 14.5V12H27.5Q26 12 26 10.5V5Q26 3.5 27.5 3.5Z" fill="#fff" ${s(.9)}/>
      <g fill="${INK}"><circle cx="29.8" cy="7.8" r=".95"/><circle cx="33" cy="7.8" r=".95"/><circle cx="36.2" cy="7.8" r=".95"/></g></g>`,
    snack: () => `<circle cx="31" cy="34" r="5" fill="${U("red")}" ${s(1)}/><path d="M31 29.4Q31.4 27 33 26" stroke="#7c4520" stroke-width="1.1" fill="none"/><path d="M31.5 28.6Q34.5 26.2 36 28.4Q33.6 30 31.5 28.6Z" fill="${U("leaf")}" ${s(.6)}/>${shine(29, 32, 1.4, .7)}`,
    plate: () => `<ellipse cx="20" cy="37" rx="13" ry="4.2" fill="${U("steel")}" ${s(1)}/><ellipse cx="20" cy="36.4" rx="9.5" ry="2.6" fill="#fff"/>
      <circle cx="15.5" cy="36" r="2.2" fill="${U("orange")}" ${s(.6)}/><circle cx="21" cy="35.4" r="2.2" fill="${U("leaf")}" ${s(.6)}/><ellipse cx="25.6" cy="36.6" rx="2.4" ry="1.4" fill="#fff6d8" ${s(.6)}/>
      <g class="lgi-steam" fill="none" stroke="#fff" stroke-width="1.1" stroke-linecap="round"><path d="M16 31.5Q14.8 29.6 16 28"/><path d="M22.4 31Q21.2 29 22.4 27.4"/></g>`,
    glass: () => `<path d="M27.5 27.5H35.5L34.3 39.5H28.7Z" fill="${U("glass")}" ${s(1)}/><path d="M28 31.5H35L34.3 39.5H28.7Z" fill="${U("sun")}" opacity=".9"/>
      <circle cx="30.5" cy="35" r=".7" fill="#fff"/><circle cx="32.6" cy="33" r=".55" fill="#fff"/><path d="M33.5 27.5L36.5 22.5" stroke="#ff5a5f" stroke-width="1.2" stroke-linecap="round"/>`,
    mic: () => `<path d="M30 40L32 30" stroke="${INK}" stroke-width="1.6" stroke-linecap="round"/><circle cx="32.6" cy="27.6" r="3.4" fill="${U("coral")}" ${s(1)}/>
      <g class="lgi-note"><path d="M34 14V8L38 7V12.4" fill="none" stroke="${INK}" stroke-width="1"/><ellipse cx="33.1" cy="14.2" rx="1.4" ry="1" fill="${INK}"/><ellipse cx="37.1" cy="12.6" rx="1.4" ry="1" fill="${INK}"/></g>`,
    bag: () => `<rect x="25.5" y="30" width="12" height="9.5" rx="2" fill="${U("orange")}" ${s(1)}/><path d="M28.5 30Q28.5 26.5 31.5 26.5Q34.5 26.5 34.5 30" fill="none" stroke="${INK}" stroke-width="1.2"/>`
  };
  /* held props are drawn for a 50 px avatar; at 30 px they grow about their own corner so they still read */
  const CUE_ZOOM = { cup: [38, 40, 1.4], popcorn: [38, 40, 1.3], pan: [10, 40, 1.25], laptop: [20, 40, 1.15], guitar: [22, 40, 1.15], diya: [38, 40, 1.4],
    plate: [20, 40, 1.15], glass: [38, 40, 1.35], mic: [38, 40, 1.25], laundry: [38, 40, 1.35], camera: [38, 40, 1.3], snack: [38, 40, 1.4], bag: [38, 40, 1.35], chat: [40, 0, 1.3], heart: [40, 40, 1.2] };
  const TURBAN = `<path d="M10.4 17.4C8.6 9.6 13.2 5.2 20 5.2S31.4 9.6 29.6 17.4C27.4 13.6 24.4 12.8 20 12.8S12.6 13.6 10.4 17.4Z" fill="${U("pinkl")}" ${s(1.1)}/>
      <path d="M12.4 13.8Q20 7.4 27.8 13.6M13.6 10.4Q20 5.6 26.4 10.2" fill="none" stroke="#f48fbf" stroke-width=".9" stroke-linecap="round"/>
      <path d="M16.6 6.4Q19.2 .6 25.6 4Q24 7.6 16.6 6.4Z" fill="${U("pinkl")}" ${s(1)}/><path d="M18.6 5.4Q21.4 2.8 24.2 4.2" fill="none" stroke="#f48fbf" stroke-width=".8"/>`;
  const TOWEL = `<path d="M10.5 30.5Q20 36.5 29.5 30.5L31 33.4Q20 39.6 9 33.4Z" fill="${U("white")}" ${s(1)}/><path d="M12 32.6Q20 37 28 32.6" stroke="#8fd3f0" stroke-width="1" fill="none"/>`;
  function avatarSVG(p, act) {
    const key = ((p && p.name) || "?").toLowerCase().trim(), color = (p && p.color) || "#64748b", L = Object.assign({}, lookFor(p));
    const cue = act ? cueFor(key, L, act) : null;
    if (cue) { L.prop = cue.prop; L.mood = cue.mood; }
    const sk = L.skin, dark = mix(sk, "#3b1d0e", .25);
    let body = `<path d="M5 41C5 32 11 28.6 20 28.6S35 32 35 41Z" fill="${L.shirt}" ${s(1.2)}/>`;
    if (L.robe) body += `<path d="M15.5 29.3L20 37L24.5 29.3" fill="none" stroke="#ffb6d8" stroke-width="2.2" stroke-linejoin="round"/>`;
    else body += `<path d="M16.5 29.2Q20 33 23.5 29.2" fill="${dark}" ${s(1)}/>`;
    if (L.dots) body += `<g fill="#fff" opacity=".9"><circle cx="11" cy="35" r="1.1"/><circle cx="15" cy="38.5" r="1"/><circle cx="27" cy="34" r="1.1"/><circle cx="30.5" cy="38" r="1"/><circle cx="23" cy="38.6" r=".9"/></g>`;
    if (L.stripe) body += `<path d="M6.2 35.5H33.8" stroke="${L.stripe}" stroke-width="2.4"/>`;
    if (cue && cue.towel) body += TOWEL;
    if (L.prop === "jewel") body += `<path d="M15.8 29.6Q20 34.5 24.2 29.6" fill="none" stroke="#ffd166" stroke-width="1.3"/><circle cx="20" cy="32.6" r="1.3" fill="#ff3d6e" ${s(.6)}/>`;
    const head = `<rect x="17.2" y="23" width="5.6" height="6.5" rx="2" fill="${dark}"/>
      ${cue && cue.turban ? "" : hairBack(L.style, L.hair)}
      <circle cx="11" cy="18.6" r="1.9" fill="${sk}" ${s(1)}/><circle cx="29" cy="18.6" r="1.9" fill="${sk}" ${s(1)}/>
      <circle cx="20" cy="17.6" r="9" fill="${sk}" ${s(1.2)}/>
      <path d="M13 21.5Q20 29 27.5 20.5Q24 26.6 18 26Q14.5 25 13 21.5Z" fill="${dark}" opacity=".28"/>
      ${L.prop === "mask" ? `<path d="M12.3 15.8Q20 11.5 27.7 15.8Q28.4 24 20 25.6Q11.6 24 12.3 15.8Z" fill="#a9ecc9" opacity=".92"/>` : ""}
      ${cue && cue.turban ? TURBAN : hairTop(L.style, L.hair)}
      ${L.prop === "mask" && !(cue && cue.turban) ? `<path d="M11.8 14.2Q20 7.6 28.2 14.2" fill="none" stroke="#fff" stroke-width="2.3" stroke-linecap="round"/><path d="M11.8 14.2Q20 7.6 28.2 14.2" fill="none" stroke="#ffb6d8" stroke-width=".8" stroke-dasharray="1 1.4"/>` : ""}
      ${L.beard ? `<path d="M12 19.5C12.4 26.8 16 28 20 28S27.6 26.8 28 19.5C26.4 24 23.6 24.8 20 24.8S13.6 24 12 19.5Z" fill="${L.hair}" opacity=".88"/>` : ""}
      ${L.prop === "jewel" ? `<circle cx="11" cy="21.2" r="1" fill="#ffd166" ${s(.5)}/><circle cx="29" cy="21.2" r="1" fill="#ffd166" ${s(.5)}/>` : ""}
      ${face(20, 19, .72, L.mood)}
      ${L.beard ? `<path d="M18 21.6Q20 23.3 22 21.6" fill="#fff" ${s(.7)}/>` : ""}
      ${shine(15.5, 12.5, 2.6, 1.3)}`;
    let extra = "";
    if (L.prop === "popcorn") extra = `<g class="lgi-hold"><circle class="lgi-pop" cx="32" cy="23" r="1.5" fill="#fff6d8" ${s(.7)}/>
        <g fill="#fff6d8" ${s(.7)}><circle cx="29.2" cy="28.4" r="2"/><circle cx="32.5" cy="27.2" r="2.2"/><circle cx="35.6" cy="28.6" r="1.9"/></g>
        <path d="M27.5 29.5H37.5L36 39.5H29Z" fill="#fff" ${s(1)}/><path d="M30.2 29.7L30.9 39.3M32.5 29.7V39.3M34.8 29.7L34.1 39.3" stroke="#ff4757" stroke-width="1.4"/></g>`;
    else if (L.prop === "mask") extra = `${spark(33.5, 8, 2.6, "lgi-tw")}${spark(6, 26, 2, "lgi-tw lgi-d2")}${spark(34.5, 25, 1.6, "lgi-tw lgi-d3")}
        <circle cx="5.5" cy="9" r="2.6" fill="#d9fbb3" stroke="#22a447" stroke-width=".9"/>`;
    else if (L.prop === "dance") extra = `<g class="lgi-notes"><g class="lgi-note"><path d="M31 12V5.5L35.5 4.5V10.5" fill="none" stroke="${INK}" stroke-width="1.1"/><ellipse cx="30" cy="12.2" rx="1.5" ry="1.1" fill="${INK}"/><ellipse cx="34.5" cy="10.8" rx="1.5" ry="1.1" fill="${INK}"/></g>
        <g class="lgi-note lgi-d2"><path d="M6.5 9.5V4.5" stroke="${INK}" stroke-width="1"/><ellipse cx="5.6" cy="9.8" rx="1.3" ry="1" fill="${INK}"/></g></g>
        ${spark(35, 30, 1.8, "lgi-tw lgi-d2", "#fff")}`;
    else if (L.prop === "heart") extra = `<g class="lgi-beat"><path d="${heart(31.5, 30.5, 4.4)}" fill="${U("red")}" ${s(1)}/>
        <text x="31.5" y="32" font-size="4.2" font-weight="900" text-anchor="middle" fill="#fff" font-family="system-ui,sans-serif">S</text></g>
        <path class="lgi-rise lgi-d2" d="${heart(35, 9, 1.8)}" fill="#ff6f91" ${s(.7)}/>`;
    else if (L.prop === "jewel") extra = `${spark(33, 9, 2.2, "lgi-tw")}${spark(7, 12, 1.6, "lgi-tw lgi-d2")}`;
    else if (CUE_ART[L.prop]) extra = CUE_ART[L.prop]();
    else extra = `<g class="lgi-wave"><path d="M30 41L31.5 32" stroke="${sk}" stroke-width="3.6" stroke-linecap="round"/>
        <path d="M29.6 31.5Q29.2 27.5 30.4 25.3Q31 24.6 31.6 25.6L31.9 28.3L32.4 24.4Q33.1 23.6 33.7 24.5L33.5 28.4L34.6 25.5Q35.4 24.9 35.8 25.9L34.9 29.2L36 27.6Q36.9 27.4 36.9 28.4Q35.8 32 33 33.4Q30.5 33.6 29.6 31.5Z" fill="${sk}" ${s(.9)}/></g>`;
    const Z = cue && CUE_ZOOM[L.prop];
    if (Z) extra = `<g transform="translate(${Z[0]} ${Z[1]}) scale(${Z[2]}) translate(${-Z[0]} ${-Z[1]})">${extra}</g>`;
    return `<svg class="lgi lgi-avs" style="${delay()}" viewBox="0 0 40 40" aria-hidden="true" focusable="false" preserveAspectRatio="xMidYMid slice">
      <rect width="40" height="40" fill="${pgrad(color)}"/><ellipse cx="13" cy="7" rx="14" ry="8" fill="${U("spot")}"/>
      <g class="lgi-ch lgi-p-${LOOKS[key] ? key : "guest"}">${body}${head}</g>${extra}</svg>`;
  }

  /* ---------- who is this avatar? (colour + initial, from the SPA's own people list) ---------- */
  function appState() { try { /* app.js keeps its state in a top-level const S (global lexical scope) */ return (0, eval)("typeof S !== 'undefined' ? S : undefined") || {}; } catch { return {}; } }
  function whoIs(el) {
    const letter = clean(el.textContent).slice(0, 1).toUpperCase();
    const bg = rgbToHex(el.style.backgroundColor || "");
    const app = appState(), list = (app.people || []).concat(app.me ? [app.me] : []).filter(x => x && x.name);
    let p = list.find(x => x.name[0].toUpperCase() === letter && bg && (x.color || "").toLowerCase() === bg);
    if (!p) {  // fall back to the name printed next to it (chips, rows, cards)
      const host = el.closest(".chip, .row, .li, .card, .who, button, a");
      const txt = host ? clean(host.textContent.replace(el.textContent, "")) : "";
      p = list.find(x => x.name[0].toUpperCase() === letter && txt.includes(x.name));
    }
    if (p && !p.color && bg) p = Object.assign({}, p, { color: bg });
    return p || { name: letter || "?", color: bg || "#64748b", guest: true };
  }

  /* ---------- idle motion: on screen only, with a budget ----------
     Every icon on screen is in the idle rotation (.lgi-on), but a page holds 40–60 of them and 74 endless CSS
     animations made the theme choppy (brief item 48). So, like a stage with one follow-spot (the same idea as the
     "attention budget" in game UI and the staggered idles of Lottie/Rive icon sets):
       spotlight (.lgi-spot)  at most SPOT_MAX icons at once play their full idle (whole-icon move + their detail:
                              steam, twinkle, wave...), a finite two-cycle performance, then hand the spot on to the
                              icon that has waited longest;
       calm      (.lgi-calm)  every other icon on screen blinks or breathes once now and then, on a slow stagger;
       act       (.lgi-act)   hovering, focusing or tapping always plays the full act, endlessly, until you leave.
     Visibility comes from one IntersectionObserver (no layout reads); one 600 ms timer does the casting and stops
     when nothing is on screen or the tab is hidden. Transform and opacity only. */
  const RM = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : { matches: false };
  const PHONE = window.matchMedia ? window.matchMedia("(max-width: 760px)") : { matches: false };
  const SPOT_MAX = () => PHONE.matches ? 4 : 8, SPOT_MS = 11000, CALM_MS = 1400, TICK = 600;
  const onScreen = new Set(), spot = new Map(), calm = new Map(), lastSpot = new WeakMap();
  let io = null, timer = 0, rr = 0;
  function unspot(el) { spot.delete(el); el.classList.remove("lgi-spot"); lastSpot.set(el, performance.now()); }
  function uncalm(el) { calm.delete(el); el.classList.remove("lgi-calm", "lgi-calm-b"); }
  function seen(el, on) {
    el.classList.toggle("lgi-on", on);
    if (on) onScreen.add(el); else { onScreen.delete(el); if (spot.has(el)) unspot(el); if (calm.has(el)) uncalm(el); }
    wake();
  }
  function tick() {
    if (!isOn() || document.hidden || !onScreen.size) { clearInterval(timer); timer = 0; return; }
    const now = performance.now();
    spot.forEach((t, el) => { if (now - t > SPOT_MS || !el.isConnected) unspot(el); });
    calm.forEach((t, el) => { if (now - t > CALM_MS || !el.isConnected) uncalm(el); });
    const free = [];
    onScreen.forEach(el => { if (!el.isConnected) onScreen.delete(el); else if (!spot.has(el) && !calm.has(el) && !el.classList.contains("lgi-act")) free.push(el); });
    // the spot goes to whoever has waited longest; the live avatars (Kabir dancing...) get a head start
    const wait = el => now - (lastSpot.get(el) || -1e9) + (el.classList.contains("lgi-avs") && el.closest(".lgi-anim") ? 6000 : 0);
    let n = Math.min(2, SPOT_MAX() - spot.size);       // at most two new performers per tick, so starts stagger
    if (n > 0 && free.length) {
      free.sort((a, b) => wait(b) - wait(a));
      while (n-- > 0 && free.length) { const el = free.shift(); spot.set(el, now); el.classList.add("lgi-spot"); }
    }
    // one or two quiet icons blink or breathe, in turn
    for (let i = 0; i < 2 && free.length; i++) {
      const el = free[(rr = (rr + 7) % free.length)]; free.splice(rr % free.length, 1);
      calm.set(el, now); el.classList.add("lgi-calm"); if ((rr & 1) === 0) el.classList.add("lgi-calm-b");
    }
  }
  function wake() { if (!timer && onScreen.size && !document.hidden && isOn() && !RM.matches) timer = setInterval(tick, TICK); }
  // a performer whose whole-icon idle finished hands the spot on straight away (details may end a beat later)
  // the idle loop is finite (CSS --lgi-li): when it ends, the icon rests a beat, then is re-armed from phase 0 by
  // swapping to its twin keyframes. Always moving while on screen, never an endless animation (brief item 48).
  const LOOPS = /^lgi-i(breathe|bob|sway|proud)2?$/;
  function rearm(el) {
    setTimeout(() => {
      if (!el.isConnected || !el.classList.contains("lgi-on") || document.hidden) return;
      el.classList.add("lgi-re"); el.classList.toggle("lgi-alt");
    }, 500 + Math.random() * 1800);
  }
  document.addEventListener("animationend", e => {
    const el = e.target;
    if (!el || !el.classList) return;
    if (el.classList.contains("lgi-spot") && spot.has(el)) unspot(el);
    else if (LOOPS.test(e.animationName) && el.classList.contains("lgi-on")) rearm(el);
  }, true);
  document.addEventListener("visibilitychange", () => {
    ROOT.classList.toggle("lgi-paused", document.hidden && isOn());   // pauses an act left running, too
    if (document.hidden) { spot.forEach((t, el) => unspot(el)); calm.forEach((t, el) => uncalm(el)); }
    else { wake(); onScreen.forEach(el => { el.classList.add("lgi-re"); el.classList.toggle("lgi-alt"); }); }   // loops that ended while hidden
  });
  function observe(svg) {
    if (svg.dataset.lgio) return;
    svg.dataset.lgio = "1";
    if (RM.matches) return;                       // reduced motion: nothing ever idles
    if (!io && "IntersectionObserver" in window)
      io = new IntersectionObserver(es => es.forEach(e => seen(e.target, e.isIntersecting)), { rootMargin: "24px" });
    if (io) io.observe(svg); else seen(svg, true);
  }
  function forget(node) {                         // nodes the SPA removed: stop observing so they can be collected
    if (!io || node.nodeType !== 1) return;
    const drop = x => { io.unobserve(x); onScreen.delete(x); spot.delete(x); calm.delete(x); delete x.dataset.lgio; };   // a node that is moved (removed, re-added) is observed again
    if (node.matches("svg.lgi")) drop(node);
    if (node.firstElementChild) node.querySelectorAll("svg.lgi[data-lgio]").forEach(drop);
  }

  /* ---------- hover / focus / tap: the richer reaction ---------- */
  /* One delegated listener instead of a :hover rule per host: the icon(s) inside whatever you point at get .lgi-act
     (face turns delighted, the icon boings, the burst pops). Touch gets the same for a moment after a tap. */
  const HOSTS = "a, button, summary, label, .li, .chip, .pill, .card.person, .pcard, .exp-head, .w3-badge, .w3-name, .world-chip, .prop-title, .lgi-av, .lgi-host, .lgi-emo, .lgi-empty, .empty, [data-open], [data-go], [data-incat]";
  let actHost = null, tapT = 0;
  const iconsIn = h => h ? (h.matches("svg.lgi") ? [h] : h.querySelectorAll("svg.lgi")) : [];
  function setAct(h, on) { if (h) iconsIn(h).forEach(x => x.classList.toggle("lgi-act", on)); }
  function hostOf(t) { return t && t.closest ? t.closest(HOSTS) : null; }
  function point(e) {
    if (!isOn()) return;
    const h = hostOf(e.target);
    if (h === actHost) return;
    setAct(actHost, false); actHost = h; setAct(h, true);
  }
  function tap(e) {
    if (!isOn()) return;
    const h = hostOf(e.target); if (!h) return;
    const list = iconsIn(h); if (!list.length) return;
    list.forEach(x => x.classList.remove("lgi-act"));
    void h.offsetWidth;                                     // one read per tap (not per frame) restarts the boing
    list.forEach(x => x.classList.add("lgi-act"));
    if (e.pointerType !== "mouse") { clearTimeout(tapT); tapT = setTimeout(() => { setAct(h, false); if (actHost === h) actHost = null; }, 1400); }
  }
  document.addEventListener("pointerover", point, { passive: true });
  document.addEventListener("pointerdown", tap, { passive: true, capture: true });
  document.addEventListener("focusin", point);
  document.addEventListener("pointerleave", () => { setAct(actHost, false); actHost = null; }, { passive: true });

  /* ---------- enhance / revert the SPA's DOM ---------- */
  const esc = t => String(t).replace(/[<&>"]/g, c => ({ "<": "&lt;", "&": "&amp;", ">": "&gt;", '"': "&quot;" })[c]);
  /* Avatars that act out their thing all the time while on screen (a few per page); every other avatar still
     breathes and blinks while visible and acts it out on hover / tap. */
  const LIVE = ".card.person .ico, .pcard .avatar, .avatar.lg, .who .avatar, .item-sum .avatar";
  function doAvatar(el) {
    if (el.dataset.lgiDone) return;
    const p = whoIs(el), L = lookFor(p);
    el.dataset.lgiDone = "av"; el.dataset.lgiTxt = el.textContent;
    el.classList.add("lgi-av");
    el.innerHTML = avatarSVG(p) + `<span class="lgi-sr">${esc(el.dataset.lgiTxt)}</span>`;
    if (!el.title) { el.title = `${p.name}: ${L.say}`; el.dataset.lgiTitle = "1"; }
    if (el.matches(LIVE)) el.classList.add("lgi-anim");
  }
  /* "At home now" (lagoon-ui.js draws a small stick figure per person, with the pose as a class): each figure gets a
     30 px twin of that person's avatar, acting out what they are doing now (towel turban, guitar, zzz...). The
     figure stays in the DOM, hidden, so lagoon-ui's redraw logic and Classic are untouched. */
  function doVigFig(fig) {
    if (fig.dataset.lgiDone) return;
    const a = fig.closest("a"), nm = a && a.querySelector("b"), sm = a && a.querySelector("small");
    if (!nm) return;
    const name = clean(nm.textContent), pose = ((fig.getAttribute("class") || "").match(/\bp-([a-z]+)/) || [])[1] || "stand";
    const app = appState(), list = (app.people || []).concat(app.me ? [app.me] : []);
    const known = list.find(x => x && x.name && x.name.toLowerCase() === name.toLowerCase());
    const L = lookFor({ name });
    const p = known || { name, color: L.guest ? "#64748b" : mix(L.shirt === "#ffffff" ? "#ffb6d8" : L.shirt, "#ffffff", .3) };
    const act = { pose, text: sm ? clean(sm.textContent) : "" };
    fig.dataset.lgiDone = "svg"; fig.classList.add("lgi-hide");
    fig.insertAdjacentHTML("afterend", `<span class="lgi-av lgi-vav lgi-anim lgi-twin lgi-cue-${cueFor(name.toLowerCase(), L, act).prop}" aria-hidden="true">${avatarSVG(p, act)}</span>`);
  }
  /* The phone's "at home" strip (lagoon-ui's .lg-mini marquee) gets the same faces, drawn still (the strip itself
     glides): not svg.lgi, so they are never observed, never idle and cost no animation. */
  function doMiniFig(fig) {
    if (fig.dataset.lgiDone) return;
    const sp = fig.parentElement, nm = sp && sp.querySelector("b"); if (!nm) return;
    const name = clean(nm.textContent), pose = ((fig.getAttribute("class") || "").match(/\bp-([a-z]+)/) || [])[1] || "stand";
    const app = appState(), list = (app.people || []).concat(app.me ? [app.me] : []);
    const L = lookFor({ name }), known = list.find(x => x && x.name && x.name.toLowerCase() === name.toLowerCase());
    const p = known || { name, color: L.guest ? "#64748b" : mix(L.shirt === "#ffffff" ? "#ffb6d8" : L.shirt, "#ffffff", .3) };
    const svg = avatarSVG(p, { pose, text: clean(sp.textContent.replace(nm.textContent, "")) }).replace('class="lgi lgi-avs"', 'class="lgi-avs lgi-still"');
    fig.dataset.lgiDone = "svg"; fig.classList.add("lgi-hide");
    fig.insertAdjacentHTML("afterend", `<span class="lgi-av lgi-mav lgi-twin" aria-hidden="true">${svg}</span>`);
  }
  function doEmojiBox(el, key) {
    el.dataset.lgiDone = "em"; el.dataset.lgiTxt = el.textContent;
    el.classList.add("lgi-host");
    const row = el.matches(".exp-icon") && el.closest(".li, .exp-head");
    let mood;
    if (row) { const r = rowLook(row, key); key = r.key; mood = r.mood; el.classList.add("lgi-row"); }
    el.innerHTML = icon(key, "", undefined, mood, { size: row ? 44 : el.matches(".exp-icon") ? 40 : 24 }) + `<span class="lgi-sr">${esc(el.dataset.lgiTxt)}</span>`;
  }
  /* Inline emoji and glyphs anywhere in text ("🎉 Party this week", "☂ ₹3.1L", "Done ✓", toasts, 3D tooltips). */
  const GLYPHS = Object.keys(EMOJI).sort((a, b) => b.length - a.length).map(k => k.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|");
  const EMO_RE = new RegExp(`(?:${GLYPHS}|\\p{Extended_Pictographic})[\\uFE0F\\u200D\\p{Extended_Pictographic}\\p{Emoji_Modifier}]*`, "gu");
  const SKIP = "script, style, textarea, select, option, input, svg, code, pre, [contenteditable], .lgi-sr, .lgi-emo, .lgi-host, .lgi-av, .lgi-empty";
  const LABEL = { check: "done", close: "close", arrow: "open", note: "music" };
  /* world3d rebuilds its 3D tooltip on every pointermove: an icon there gets a fixed phase and plays its idle at
     once and endlessly (.lgi-tip: it only exists while you point at the world, so it is an act, not a budget cost). */
  function emoSpan(raw, steady) {
    const c = clean(raw), key = EMOJI[c] || EMOJI[[...c][0]] || "sparkle";
    const sp = document.createElement("span");
    sp.className = "lgi-emo lgi-inl"; sp.dataset.lgiE = raw; sp.setAttribute("role", "img"); sp.setAttribute("aria-label", LABEL[key] || key);
    sp.innerHTML = steady ? icon(key, RM.matches ? "" : "lgi-on lgi-tip", "--lgi-d:0s", null, { size: 22 }) : icon(key, "", undefined, null, { size: 22 });
    return sp;
  }
  const KEEP = /^[\u00A9\u00AE\u2122\u2194-\u2196\u2198\u2199\u21AA\u2139\u24C2]$/;  // ©, ®, ™ and plain arrows stay text
  const hasEmo = t => { for (const m of t.matchAll(EMO_RE)) if (!KEEP.test(m[0])) return true; return false; };
  function walkText(root) {
    if (root.nodeType === 3) { if (root.parentElement) walkText(root.parentElement); return; }
    if (root.nodeType !== 1 || root.closest(SKIP)) return;
    const tw = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, { acceptNode: n => {
      return hasEmo(n.data) && !(n.parentElement && n.parentElement.closest(SKIP)) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_REJECT;
    } });
    const hits = []; let n; while ((n = tw.nextNode())) hits.push(n);
    hits.forEach(tn => {
      const steady = !!tn.parentElement.closest(".world-tip"), txt = tn.data, frag = document.createDocumentFragment(); let last = 0;
      EMO_RE.lastIndex = 0;
      for (const m of txt.matchAll(EMO_RE)) {
        if (KEEP.test(m[0])) continue;
        if (m.index > last) frag.appendChild(document.createTextNode(txt.slice(last, m.index)));
        frag.appendChild(emoSpan(m[0], steady)); last = m.index + m[0].length;
      }
      if (last < txt.length) frag.appendChild(document.createTextNode(txt.slice(last)));
      tn.parentNode.replaceChild(frag, tn);
    });
  }
  /* The app's own line icons (ICON.* in app.js: nav, Add, Sync, theme, mic, send) get their drawn twin. */
  const SVG_KEY = { home: "home", inbox: "inbox", list: "list", people: "people", orbit: "orbit", repeat: "repeat", gear: "gear", sync: "sync", plus: "plus", mic: "mic", send: "send", theme: "theme" };
  const sig = svg => Array.from(svg.querySelectorAll("*")).map(e => e.tagName.toLowerCase() + (e.getAttribute("d") || e.getAttribute("cx") || e.getAttribute("x") || "")).join("|");
  let sigs = null;
  function svgSigs() {
    if (sigs) return sigs;
    sigs = new Map();
    let ICON = null; try { ICON = (0, eval)("typeof ICON !== 'undefined' ? ICON : null"); } catch { /* app.js not loaded */ }
    if (!ICON) return sigs;
    const t = document.createElement("template");
    Object.entries(ICON).forEach(([k, html]) => { if (!SVG_KEY[k]) return; t.innerHTML = html; const sv = t.content.querySelector("svg"); if (sv) sigs.set(sig(sv), SVG_KEY[k]); });
    return sigs;
  }
  function doSvg(old) {
    if (old.dataset.lgiDone || old.classList.contains("lgi")) return;
    const key = svgSigs().get(sig(old)); if (!key) return;
    const nav = old.parentElement && old.parentElement.closest(".nav, .bottom-nav");
    old.dataset.lgiDone = "svg"; old.classList.add("lgi-hide");
    old.insertAdjacentHTML("afterend", nav ? icon(key, "lgi-nav lgi-twin", undefined, null, NAVFACE) : icon(key, "lgi-btn lgi-twin", undefined, null, { size: 24 }));
  }
  /* Glyph-only buttons ("✕") read as a drawn button icon, sized like one. */
  function doGlyphButton(b) {
    if (b.dataset.lgiDone || b.children.length !== 1) return;
    const sp = b.firstElementChild; if (!sp.classList.contains("lgi-emo") || clean(b.textContent)) return;
    b.dataset.lgiDone = "gbtn"; b.classList.add("lgi-gbtn");
  }
  /* Statuses: a little feeling in front of good / bad / warn pills (unless they already carry an icon). */
  const PILL = { good: "good", bad: "bad", warn: "warn" };
  function doPill(el) {
    if (el.dataset.lgiDone || el.querySelector(".lgi, svg")) return;
    const k = Object.keys(PILL).find(c => el.classList.contains(c)); if (!k) return;
    el.dataset.lgiDone = "pill";
    const key = k === "warn" && /to assign/i.test(el.textContent) ? "ask" : PILL[k];
    el.insertAdjacentHTML("afterbegin", `<span class="lgi-pill" aria-hidden="true">${icon(key, "", undefined, null, { size: 26 })}</span>`);
  }
  /* Empty states: a beach ball rolls while loading, a seashell naps when there is nothing here. */
  function doEmpty(el) {
    if (el.querySelector(":scope > .lgi-empty, .big")) return;
    const txt = clean(el.textContent); if (!txt) return;
    const key = /^(loading|checking)/i.test(txt) ? "loading" : "shell";
    el.insertAdjacentHTML("afterbegin", `<span class="lgi-empty" aria-hidden="true">${icon(key)}</span>`);
    el.classList.add("lgi-emp");
  }
  const ROOTS = ["app", "sheet-root", "chat-root", "toast"];
  function enhanceIn(r) {
    if (r.nodeType === 3) { walkText(r); return; }
    if (r.nodeType !== 1 || !r.isConnected || r.closest(".lgi, .lgi-sr")) return;
    const all = sel => { const l = Array.from(r.querySelectorAll(sel)); if (r.matches(sel)) l.unshift(r); return l; };
    all("span.avatar, .card.person .ico").forEach(doAvatar);
    all(".lg-vig li a > svg.lg-fig").forEach(doVigFig);
    all(".lg-mini-p > svg.lg-fig").forEach(doMiniFig);
    all("span:not([data-lgi-done]):not(.lgi-sr):not(.lgi-emo)").forEach(el => {
      if (el.children.length || el.closest("svg, .lgi-av")) return;
      const t = clean(el.textContent); if (!t || t.length > 3) return;
      const k = EMOJI[t]; if (k) doEmojiBox(el, k);
    });
    walkText(r);
    all("svg:not(.lgi):not([data-lgi-done])").forEach(doSvg);
    all("button").forEach(doGlyphButton);
    all(".pill").forEach(doPill);
    all(".empty").forEach(doEmpty);
    all("svg.lgi").forEach(observe);
  }
  function enhance() {
    if (!isOn()) return;
    sprite();
    ROOTS.map(id => document.getElementById(id)).filter(Boolean).forEach(enhanceIn);
  }
  function revert() {
    if (io) { io.disconnect(); io = null; }
    clearInterval(timer); timer = 0; onScreen.clear(); spot.clear(); calm.clear(); ROOT.classList.remove("lgi-paused");
    document.querySelectorAll("span.lgi-emo").forEach(sp => { const p = sp.parentNode; sp.replaceWith(document.createTextNode(sp.dataset.lgiE || "")); if (p) p.normalize(); });
    document.querySelectorAll(".lgi-twin, .lgi-pill, .lgi-empty").forEach(x => x.remove());
    document.querySelectorAll(".lgi-emp").forEach(x => x.classList.remove("lgi-emp"));
    document.querySelectorAll("[data-lgi-done]").forEach(el => {
      const kind = el.dataset.lgiDone;
      if (kind === "svg") el.classList.remove("lgi-hide");
      else if (kind === "gbtn") el.classList.remove("lgi-gbtn");
      else if (kind === "av" || kind === "em") { el.textContent = el.dataset.lgiTxt || ""; el.classList.remove("lgi-av", "lgi-host", "lgi-anim"); if (el.dataset.lgiTitle) el.removeAttribute("title"); }
      delete el.dataset.lgiDone; delete el.dataset.lgiTxt; delete el.dataset.lgiTitle;
    });
    const d = document.getElementById("lgi-defs"); if (d) d.remove(); personGrad.clear();
    actHost = null;
  }

  /* ---------- wiring ---------- */
  /* MutationObserver callbacks arrive batched, after app.js has written the page and before the browser paints, so
     icons replace emoji with no flash. Only the added nodes are visited (not the whole page), and nodes that left the
     page are un-observed. Our own edits re-trigger it once and find nothing new. */
  let busy = false, mo = null;
  function onMut(list) {
    if (busy || !isOn()) return;
    busy = true;
    try {
      sprite();
      const seen = new Set();
      list.forEach(m => {
        m.removedNodes.forEach(forget);
        if (m.type === "characterData") { if (m.target.parentElement) seen.add(m.target.parentElement); return; }
        m.addedNodes.forEach(n => seen.add(n.nodeType === 3 ? n.parentElement : n));
      });
      seen.forEach(n => { if (n && n.isConnected) enhanceIn(n); });
    } finally { busy = false; }
  }
  function sync() {
    if (isOn()) {
      if (!mo) {
        mo = new MutationObserver(onMut);
        ROOTS.forEach(id => { const el = document.getElementById(id); if (el) mo.observe(el, { childList: true, subtree: true, characterData: true }); });
      }
      busy = true; try { enhance(); } finally { busy = false; }
    } else { if (mo) { mo.disconnect(); mo = null; } revert(); }
  }
  new MutationObserver(sync).observe(ROOT, { attributes: true, attributeFilter: ["data-theme"] });
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", sync); else sync();

  window.FSIcons = { icon, avatar: avatarSVG, enhance, revert, keys: Object.keys(ICONS), emoji: EMOJI, forEmoji, svgString, canvas,
    merchantKey, missingMotion, moods: MOODS, budget: () => ({ onScreen: onScreen.size, spot: spot.size, calm: calm.size, max: SPOT_MAX() }) };
})();
