/* Island art (Overview, Lagoon themes): a tiny miniature island world drawn as inline SVG strings, seen from a 3/4
   angle. FSIsland.hero() is the background of the "Spent in <month>" tile; FSIsland.person(seed, colour) is each
   flatmate tile's own islet with its own little activity. Original art: palms, a hut, friendly round giants at work,
   little people, boats, birds and waves. Motion is CSS only (island-art.css): a few slow transform/opacity loops,
   paused off screen (FSIsland.watch → .isl-off), while scrolling (html.lg-scrolling), while the tab is hidden
   (html.isl-hidden) and for prefers-reduced-motion. No timers, no rAF, no canvas. */
(function () {
  "use strict";
  const INK = "#16324a";
  const K = (w = 1.4) => `stroke="${INK}" stroke-width="${w}" stroke-linejoin="round" stroke-linecap="round"`;
  // an animated group: transform-box is the view box (island-art.css), so the origin is in the SVG's own units
  const A = (cls, ox, oy, delay = 0) => `class="isl-a ${cls}" style="transform-origin:${ox}px ${oy}px;animation-delay:${delay}s"`;

  const hexOk = c => (typeof c === "string" && /^#[0-9a-fA-F]{6}$/.test(c.trim()) ? c.trim() : "#2f9ff0");
  const rgb = c => [1, 3, 5].map(i => parseInt(c.slice(i, i + 2), 16));
  const mix = (c, t, k) => "#" + rgb(c).map((v, i) => Math.round(v + (rgb(t)[i] - v) * k).toString(16).padStart(2, "0")).join("");

  /* ---------- small parts ---------- */
  const LEAF = "M0 0C8-10 22-11 34 1C23-4 10-3 0 0Z";
  function palm(x, y, h, lean, s, delay, anim = true) {
    const tx = x + lean, ty = y - h;
    const leaves = [[-62, 1, "#3fae5f"], [-24, 1, "#2f9e5b"], [14, 1, "#1f6b3a"], [-62, -1, "#2f9e5b"], [-24, -1, "#3fae5f"], [14, -1, "#1f6b3a"]]
      .map(([r, f, c]) => `<path d="${LEAF}" transform="translate(${tx} ${ty}) scale(${f * s} ${s}) rotate(${r})" fill="${c}" ${K(1.1)}/>`).join("");
    return `<path d="M${x} ${y}Q${x + lean * 0.15} ${y - h * 0.6} ${tx} ${ty}" fill="none" stroke="${INK}" stroke-width="${7.6 * s}" stroke-linecap="round"/>` +
      `<path d="M${x} ${y}Q${x + lean * 0.15} ${y - h * 0.6} ${tx} ${ty}" fill="none" stroke="#a8743f" stroke-width="${5 * s}" stroke-linecap="round" stroke-dasharray="${3 * s} ${2 * s}"/>` +
      `<g ${anim ? A("isl-sway", tx, ty, delay) : ""}>${leaves}` +
      `<circle cx="${tx - 3 * s}" cy="${ty + 3 * s}" r="${3.2 * s}" fill="#7a4a24" ${K(1)}/><circle cx="${tx + 3 * s}" cy="${ty + 4 * s}" r="${3.2 * s}" fill="#8b5a2b" ${K(1)}/></g>`;
  }
  // a little person standing (or sitting) with feet at (x, y)
  function tiny(x, y, shirt, s = 1, pose = "", skin = "#e9b48a") {
    const sit = pose === "sit", top = y - (sit ? 13 : 17) * s;
    const arm = pose === "wave" ? `<path d="M${x + 3 * s} ${top + 4 * s}L${x + 7 * s} ${top - 3 * s}" fill="none" ${K(1.6 * s)}/>` : "";
    const legs = sit ? `<path d="M${x - 2 * s} ${y - 3 * s}h${5 * s}M${x + 1 * s} ${y - 2 * s}h${5 * s}" fill="none" ${K(1.6 * s)}/>`
      : `<path d="M${x - 1.6 * s} ${y - 5 * s}V${y}M${x + 1.6 * s} ${y - 5 * s}V${y}" fill="none" ${K(1.6 * s)}/>`;
    return legs + arm + `<rect x="${x - 3.6 * s}" y="${top + 2 * s}" width="${7.2 * s}" height="${(sit ? 8 : 10) * s}" rx="${2.6 * s}" fill="${shirt}" ${K(1.1 * s)}/>` +
      `<circle cx="${x}" cy="${top - 1 * s}" r="${3.6 * s}" fill="${skin}" ${K(1.1 * s)}/>`;
  }
  // a friendly round giant: a soft dome body with a face, feet at (x, base)
  function giant(x, base, col, h, arms) {
    const w = h * 0.64, fy = base - h * 0.7;
    return `<ellipse cx="${x}" cy="${base + 2}" rx="${w * 0.6}" ry="5" fill="rgba(7,48,59,.18)"/>` +
      `<ellipse cx="${x - w * 0.2}" cy="${base}" rx="${w * 0.17}" ry="4.5" fill="${mix(col, "#16324a", 0.45)}" ${K()}/>` +
      `<ellipse cx="${x + w * 0.2}" cy="${base}" rx="${w * 0.17}" ry="4.5" fill="${mix(col, "#16324a", 0.45)}" ${K()}/>` +
      `<path d="M${x - w / 2} ${base - 3}C${x - w / 2} ${base - h * 0.72} ${x - w * 0.34} ${base - h} ${x} ${base - h}C${x + w * 0.34} ${base - h} ${x + w / 2} ${base - h * 0.72} ${x + w / 2} ${base - 3}Z" fill="${col}" ${K(1.6)}/>` +
      `<ellipse cx="${x}" cy="${base - h * 0.3}" rx="${w * 0.28}" ry="${h * 0.2}" fill="${mix(col, "#ffffff", 0.45)}"/>` +
      `<circle cx="${x - h * 0.1}" cy="${fy}" r="${h * 0.028}" fill="${INK}"/><circle cx="${x + h * 0.1}" cy="${fy}" r="${h * 0.028}" fill="${INK}"/>` +
      `<path d="M${x - h * 0.05} ${fy + h * 0.06}Q${x} ${fy + h * 0.1} ${x + h * 0.05} ${fy + h * 0.06}" fill="none" ${K(1.3)}/>` +
      `<ellipse cx="${x - h * 0.17}" cy="${fy + h * 0.05}" rx="${h * 0.04}" ry="${h * 0.025}" fill="#ff8fa3" opacity=".75"/>` +
      `<ellipse cx="${x + h * 0.17}" cy="${fy + h * 0.05}" rx="${h * 0.04}" ry="${h * 0.025}" fill="#ff8fa3" opacity=".75"/>` + (arms || "");
  }
  // an extruded 3/4 islet: water halo, foam, a sand band for the side, and the top
  function islet(top, dy, halo, foam) {
    return halo + `<path d="${top}" transform="translate(0 ${dy})" fill="#9a6b3c" ${K(1.5)}/>` +
      `<path d="${top}" transform="translate(0 ${dy * 0.6})" fill="#c99a5b"/>` + `<path d="${top}" transform="translate(0 ${dy * 0.3})" fill="#d9ad6c"/>` +
      foam + `<path d="${top}" fill="#f3dfb4" ${K(1.5)}/>`;
  }

  /* ---------- the hero: the island on the right, open sea on the left (text sits there) ---------- */
  function hero() {
    const top = "M455 236C452 200 520 180 604 180C694 178 786 196 788 236C790 274 722 296 622 296C522 296 458 274 455 236Z";
    const halo = `<ellipse cx="624" cy="262" rx="214" ry="84" fill="#63e3c6" opacity=".42"/><ellipse cx="624" cy="268" rx="176" ry="58" fill="#0b3c8f" opacity=".25"/>`;
    const foam = `<ellipse cx="622" cy="258" rx="180" ry="62" fill="none" stroke="#fff" stroke-width="2.4" stroke-dasharray="10 9" opacity=".7"/>`;
    const crate = `<g transform="translate(0 0)"><path d="M712 168l24-8 22 8-24 8z" fill="#e2b47a" ${K()}/><path d="M712 168v22l22 8v-22z" fill="#c98b4f" ${K()}/>` +
      `<path d="M734 176l24-8v22l-24 8z" fill="#a86d36" ${K()}/><path d="M712 179l22 8M738 186l18-6" fill="none" ${K(1)}/></g>`;
    const armsA = `<path d="M716 214Q712 198 718 184M756 214Q760 198 752 184" fill="none" ${K(5.4)}/><path d="M716 214Q712 198 718 184M756 214Q760 198 752 184" fill="none" stroke="#f2a68a" stroke-width="3.2" stroke-linecap="round"/>`;
    const armsB = `<path d="M560 222Q570 232 564 244" fill="none" ${K(5.4)}/><path d="M560 222Q570 232 564 244" fill="none" stroke="#c58bd8" stroke-width="3.2" stroke-linecap="round"/>` +
      `<g ${A("isl-tilt", 528, 214, -2)}><path d="M528 214Q516 214 510 220" fill="none" ${K(5.4)}/><path d="M528 214Q516 214 510 220" fill="none" stroke="#c58bd8" stroke-width="3.2" stroke-linecap="round"/>` +
      `<path d="M500 214h14v12h-14z" fill="#ffcf55" ${K(1.2)}/><path d="M500 218l-10-6" fill="none" ${K(2.2)}/>` +
      `<circle cx="488" cy="220" r="1.8" fill="#8fd8ff"/><circle cx="485" cy="226" r="1.6" fill="#8fd8ff"/><circle cx="490" cy="230" r="1.5" fill="#8fd8ff"/></g>`;
    const armsC = `<path d="M666 262Q676 256 684 252" fill="none" ${K(5.4)}/><path d="M666 262Q676 256 684 252" fill="none" stroke="#8ccbe8" stroke-width="3.2" stroke-linecap="round"/>` +
      `<path d="M682 254L728 214" fill="none" stroke="#7a4a24" stroke-width="2.4" stroke-linecap="round"/><path d="M728 214Q734 270 730 330" fill="none" stroke="#fff" stroke-width=".9" opacity=".85"/>`;
    return `<svg class="isl-svg isl-hero-svg" viewBox="0 0 800 400" preserveAspectRatio="xMaxYMid slice" aria-hidden="true" focusable="false">` +
      // far away: two hazy islets, a sailboat, waves (left half stays calm for the text)
      `<path d="M96 246q34-22 70-4q20-8 34 4z" fill="#0b3c8f" opacity=".22"/><path d="M300 128q22-14 46-2q12-6 22 2z" fill="#0b3c8f" opacity=".18"/>` +
      `<g ${A("isl-drift", 330, 196, -5)}><path d="M318 198h26l-4 6h-18z" fill="#fff" opacity=".8"/><path d="M331 196v-20l10 18z" fill="#fff" opacity=".8"/></g>` +
      `<g ${A("isl-waves", 400, 300, -3)} fill="none" stroke="#fff" stroke-width="2" stroke-linecap="round" opacity=".45">` +
      `<path d="M60 300q10-6 20 0t20 0"/><path d="M210 352q10-6 20 0t20 0"/><path d="M380 330q10-6 20 0t20 0"/><path d="M430 372q10-6 20 0t20 0"/><path d="M700 370q10-6 20 0t20 0"/><path d="M160 180q10-6 20 0"/></g>` +
      // birds
      `<g transform="translate(57 -41)"><g ${A("isl-glide", 620, 80, -4)} fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round"><path d="M560 82q6-6 12 0q6-6 12 0"/><path d="M600 64q5-5 10 0q5-5 10 0"/><path d="M630 90q4-4 8 0q4-4 8 0"/></g></g>` +
      `<g transform="translate(66 66) scale(.85)">` + islet(top, 22, halo, foam) +
      // grassy hill at the back
      `<path d="M500 226C514 196 572 182 640 188C708 192 748 206 760 228C710 240 560 242 500 226Z" fill="#3c9d4e" ${K(1.4)}/>` +
      `<path d="M506 220C520 194 576 184 640 190C704 194 742 206 754 222C706 232 566 234 506 220Z" fill="#7fd36b"/>` +
      `<circle cx="712" cy="206" r="11" fill="#2f9e5b" ${K(1.2)}/><circle cx="728" cy="203" r="9" fill="#3fae5f" ${K(1.2)}/><circle cx="528" cy="214" r="8" fill="#2f9e5b" ${K(1.2)}/>` +
      // the hut (3/4: front, side, two roof planes) with a flag
      `<g transform="translate(-50 -6)"><path d="M690 216v-26h30v26z" fill="#fffdf6" ${K()}/><path d="M720 216v-26l14-8v26z" fill="#e5d9bf" ${K()}/><path d="M700 216v-14h10v14z" fill="#a8743f" ${K(1.2)}/>` +
      `<path d="M684 192l21-20 21 18z" fill="#e4553e" ${K()}/><path d="M705 172l16-9 19 17-14 10z" fill="#c2362a" ${K()}/><path d="M722 164v-14l9 4-9 4" fill="#ffcf55" ${K(1.1)}/></g>` +
      // the garden
      `<path d="M470 246l40-10 32 10-40 11z" fill="#8a5a30" ${K(1.2)}/>` +
      `<path d="M484 246q2-7 4 0M496 243q2-7 4 0M508 240q2-7 4 0M494 251q2-7 4 0M506 248q2-7 4 0M518 245q2-7 4 0" fill="none" stroke="#3fae5f" stroke-width="2.2" stroke-linecap="round"/>` +
      palm(520, 222, 62, -14, 1, -1) + palm(598, 200, 80, 6, 1.15, -3.5) + palm(772, 244, 66, -18, 1, -6) +
      // the dock and a rowing boat
      `<path d="M466 262l-36 22 8 5 36-22z" fill="#c98b4f" ${K(1.2)}/><path d="M438 288v12M448 282v12" fill="none" ${K(1.6)}/>` +
      `<g ${A("isl-rock", 414, 318, -1)}><path d="M392 312h46l-8 10h-30z" fill="#e4553e" ${K()}/>${tiny(414, 314, "#ffcf55", 1, "sit")}<path d="M404 308l-14 12M424 308l14 12" fill="none" stroke="#7a4a24" stroke-width="2" stroke-linecap="round"/></g>` +
      // the campfire and two little people by it
      `<path d="M600 250l14 4M600 254l14-4" fill="none" stroke="#7a4a24" stroke-width="2.6" stroke-linecap="round"/>` +
      `<g ${A("isl-flick", 607, 250, -0.7)}><path d="M607 250c-6-4-3-10 0-14c3 4 6 10 0 14z" fill="#ff8a3d" ${K(1)}/><path d="M607 249c-3-2-2-5 0-7c2 2 3 5 0 7z" fill="#ffcf55"/></g>` +
      tiny(590, 256, "#2f9ff0", 1, "sit") + tiny(624, 256, "#9a5cf0", 1, "sit", "#a6714e") + tiny(628, 214, "#ffcf55", 1, "wave", "#c98d63") +
      // giant B waters the garden, giant C sits on the front edge fishing, giant A carries a crate along the beach
      giant(546, 262, "#c58bd8", 82, armsB) +
      `<g transform="translate(18 0)">${giant(650, 290, "#8ccbe8", 64, armsC)}</g>` +
      `<g ${A("isl-float", 748, 330, -2)}><circle cx="748" cy="331" r="4" fill="#e4553e" ${K(1.1)}/><path d="M744 331h8" stroke="#fff" stroke-width="1.6"/></g>` +
      `<g ${A("isl-walk", 736, 270, -4)}>${giant(736, 280, "#f2a68a", 92, armsA)}${crate}</g>` +
      `</g></svg>`;
  }

  /* ---------- a flatmate's islet: same world, one person, one activity (seven kinds) ---------- */
  const SKIN = ["#e9b48a", "#c98d63", "#a6714e", "#f2c29b", "#b9805a", "#dba27a", "#8d5a3b"];
  function person(seed, color) {
    const n = Number.isFinite(+seed) ? Math.trunc(+seed) : 0, v = ((n % 7) + 7) % 7;
    const c = hexOk(color), dark = mix(c, "#16324a", 0.35), light = mix(c, "#ffffff", 0.55), skin = SKIN[((n % 7) + 7) % 7];
    const top = "M58 92C56 80 80 74 106 74C134 74 156 80 156 92C156 103 134 110 106 110C80 110 58 104 58 92Z";
    const halo = `<ellipse cx="106" cy="98" rx="56" ry="19" fill="#63e3c6" opacity=".5"/>`;
    const foam = `<ellipse cx="106" cy="96" rx="50" ry="15" fill="none" stroke="#fff" stroke-width="1.6" stroke-dasharray="6 5" opacity=".8"/>`;
    const hut = (x, y) => `<path d="M${x} ${y}v-14h16v14z" fill="#fffdf6" ${K(1.1)}/><path d="M${x + 16} ${y}v-14l7-4v14z" fill="#e5d9bf" ${K(1.1)}/>` +
      `<path d="M${x - 3} ${y - 13}l11-11 11 10z" fill="${c}" ${K(1.1)}/><path d="M${x + 8} ${y - 24}l9-4 9 9-7 5z" fill="${dark}" ${K(1.1)}/><path d="M${x + 5} ${y}v-7h6v7z" fill="#a8743f"/>`;
    const shell = `<path d="M140 98q4-6 8 0z" fill="#ffb29e" ${K(.9)}/><path d="M70 92q3-5 7-1q-2 4-7 1z" fill="#84958f" ${K(.9)}/>`;
    const ripple = `<path d="M24 108q6-4 12 0M36 116q6-4 12 0" fill="none" stroke="#2f9ff0" stroke-width="1.4" stroke-linecap="round" opacity=".55"/>`;
    let back = "", act = "";
    if (v === 0) {        // reading in a hammock between two palms
      back = palm(76, 90, 42, 4, 0.7, -1, false) + palm(138, 90, 42, -4, 0.7, -2, false);
      act = `<g ${A("isl-swing", 109, 50, -1)}><path d="M80 52Q109 84 136 52" fill="none" ${K(1.2)}/><path d="M86 60Q109 82 130 60Q109 74 86 60Z" fill="${c}" ${K(1.2)}/>` +
        `<circle cx="96" cy="62" r="5.4" fill="${skin}" ${K(1.1)}/><path d="M104 60l10-4 2 8-10 3z" fill="#fffdf6" ${K(1)}/></g>`;
    } else if (v === 1) { // fishing from a tiny jetty
      back = hut(120, 86) + palm(146, 92, 36, -5, 0.6, -2, false);
      act = `<path d="M70 92l-26 6 3 4 26-6z" fill="#c98b4f" ${K(1.1)}/>` + tiny(62, 92, c, 1.5, "sit", skin) +
        `<path d="M68 76L34 50" fill="none" stroke="#7a4a24" stroke-width="2" stroke-linecap="round"/><path d="M34 50V100" stroke="#fff" stroke-width=".8"/>` +
        `<g ${A("isl-float", 34, 102, -1)}><circle cx="34" cy="102" r="3.4" fill="#e4553e" ${K(1)}/></g>`;
    } else if (v === 2) { // watering a veggie patch next to a small giant friend
      back = palm(144, 90, 40, -5, 0.65, -1, false);
      act = `<path d="M84 98l22-6 22 6-22 6z" fill="#8a5a30" ${K(1.1)}/><path d="M94 97q2-6 4 0M104 94q2-6 4 0M114 97q2-6 4 0M104 100q2-6 4 0" fill="none" stroke="#3fae5f" stroke-width="2" stroke-linecap="round"/>` +
        giant(136, 96, light, 40, "") + tiny(74, 96, c, 1.5, "", skin) +
        `<g ${A("isl-tilt", 80, 80, -1.5)}><path d="M80 80h9v8h-9z" fill="#ffcf55" ${K(1)}/><path d="M89 82l7 4" fill="none" ${K(1.6)}/><circle cx="98" cy="90" r="1.3" fill="#2f9ff0"/></g>`;
    } else if (v === 3) { // cooking at a little campfire
      back = palm(74, 90, 40, 4, 0.65, -1, false) + hut(128, 86);
      act = tiny(84, 96, c, 1.5, "", skin) + `<path d="M98 100l16 4M98 104l16-4" fill="none" stroke="#7a4a24" stroke-width="2.4" stroke-linecap="round"/>` +
        `<path d="M106 100c-6-4-3-10 0-14c3 4 6 10 0 14z" fill="#ff8a3d" ${K(.9)}/><path d="M98 86h16l-2 8h-12z" fill="${dark}" ${K(1.1)}/>` +
        `<g ${A("isl-smoke", 106, 80, -1)}><circle cx="106" cy="78" r="3" fill="#fff" opacity=".85"/><circle cx="110" cy="70" r="4" fill="#fff" opacity=".6"/><circle cx="106" cy="61" r="5" fill="#fff" opacity=".4"/></g>`;
    } else if (v === 4) { // sailing round the islet
      back = palm(128, 90, 46, -4, 0.75, -2, false) + hut(96, 88);
      act = `<g ${A("isl-rock", 40, 106, -1)}><path d="M20 102h40l-7 9h-26z" fill="#fffdf6" ${K(1.1)}/><path d="M40 102V64" fill="none" ${K(1.4)}/>` +
        `<path d="M41 66l20 30h-20z" fill="${c}" ${K(1.1)}/><path d="M39 70l-14 26h14z" fill="${light}" ${K(1.1)}/>` + tiny(30, 102, dark, 1.1, "sit", skin) + `</g>`;
    } else if (v === 5) { // flying a kite
      back = palm(146, 92, 44, -6, 0.7, -1, false);
      act = tiny(104, 96, c, 1.5, "wave", skin) + `<path d="M114 72Q100 40 70 26" fill="none" stroke="${INK}" stroke-width=".8"/>` +
        `<g ${A("isl-kite", 70, 26, -2)}><path d="M70 12l10 12-10 14-10-14z" fill="${c}" ${K(1.1)}/><path d="M70 12v26M60 24h20" stroke="${INK}" stroke-width=".8"/>` +
        `<path d="M70 38q-4 6 0 10t0 10" fill="none" stroke="${dark}" stroke-width="1.4" stroke-linecap="round"/></g>`;
    } else {              // painting at an easel under a palm
      back = palm(140, 92, 54, -8, 0.85, -2);
      act = `<path d="M100 98l6-26 6 26M106 72v26" fill="none" stroke="#7a4a24" stroke-width="1.8" stroke-linecap="round"/><path d="M96 70h20v16h-20z" fill="#fffdf6" ${K(1.1)}/>` +
        `<circle cx="102" cy="78" r="3" fill="${c}"/><path d="M106 82q4-6 8-2" fill="none" stroke="#3fae5f" stroke-width="1.6" stroke-linecap="round"/><circle cx="111" cy="74" r="2" fill="#ffcf55"/>` +
        tiny(84, 98, c, 1.5, "", skin);
    }
    return `<svg class="isl-svg isl-p-svg" viewBox="0 0 160 120" preserveAspectRatio="xMaxYMax meet" aria-hidden="true" focusable="false">` +
      ripple + islet(top, 9, halo, foam) + shell + back + act + `</svg>`;
  }

  /* ---------- pause when off screen / tab hidden ---------- */
  let io = null;
  function watch() {   // after each page draw: observe the scenes now on the page (the old ones are gone with their page)
    if (!("IntersectionObserver" in window)) return;
    if (io) io.disconnect();
    else io = new IntersectionObserver(es => es.forEach(e => e.target.classList.toggle("isl-off", !e.isIntersecting)), { rootMargin: "60px 0px" });
    document.querySelectorAll(".isl-scene").forEach(el => io.observe(el));
  }
  const hidden = () => document.documentElement.classList.toggle("isl-hidden", !!document.hidden);
  document.addEventListener("visibilitychange", hidden);
  hidden();

  window.FSIsland = { hero, person, watch };
})();
