/* "Needs review": lifecycle links (booking -> cancel -> refund) the linker would not make alone. Owner-only;
   GET /api/lifecycle/reviews returns 403 for flatmates and the panel then stays hidden. Every value from mail is
   placed with textContent (no HTML parsing), so merchant names and reasons can't inject markup. */
(function () {
  "use strict";
  const rupees = (p) => (p == null ? "" : "₹" + (p / 100).toLocaleString("en-IN", { maximumFractionDigits: 2 }));
  const day = (iso) => (iso || "").slice(0, 10);
  const TYPE = { refunded: "Refund", refund_initiated: "Refund announced", reversed: "Reversal", cancelled: "Cancellation",
                 fee: "Fee", modified: "Change", failed: "Failed payment" };

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }

  async function api(path, opts) {
    const r = await fetch(path, Object.assign({ credentials: "same-origin" }, opts || {}));
    if (!r.ok) throw new Error(String(r.status));
    return r.json();
  }

  function row(rv, root) {
    const ev = rv.event || {}, cand = rv.candidate;
    const li = el("li", "lc-rv-item");
    li.appendChild(el("div", "lc-rv-what",
      `${TYPE[ev.event_type] || "Event"} · ${rupees(ev.amount)} · ${day(ev.occurred_at)}`));
    li.appendChild(el("div", "lc-rv-merchant", ev.merchant || ev.merchant_family || "Unknown merchant"));
    li.appendChild(el("div", "lc-rv-cand", cand
      ? `Belongs to ${cand.expense_merchant || cand.merchant || "booking"} (${rupees(cand.charged)}, ${day(cand.opened_at)})?`
      : "No matching charge found"));
    if (rv.reasons && rv.reasons.length) li.appendChild(el("div", "lc-rv-why", rv.reasons.join(", ")));
    const acts = el("div", "lc-rv-acts");
    const yes = el("button", "lc-rv-yes", cand ? "Yes, link" : "Keep as credit");
    const no = el("button", "lc-rv-no", cand ? "No" : "Dismiss");
    yes.type = no.type = "button";
    const go = (accept) => async () => {
      yes.disabled = no.disabled = true;
      try {
        const out = await api(`/api/lifecycle/reviews/${Number(rv.id)}/resolve`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ accept }) });
        draw(root, out.reviews || []);
      } catch (e) {
        yes.disabled = no.disabled = false;
      }
    };
    yes.addEventListener("click", go(true));
    no.addEventListener("click", go(false));
    acts.append(yes, no);
    li.appendChild(acts);
    return li;
  }

  function draw(root, list) {
    root.replaceChildren();
    root.hidden = !list.length;
    if (!list.length) return;
    const box = el("details", "lc-rv");
    box.appendChild(el("summary", "lc-rv-head", `Needs review (${list.length})`));
    const ul = el("ul", "lc-rv-list");
    list.forEach((rv) => ul.appendChild(row(rv, root)));
    box.appendChild(ul);
    root.appendChild(box);
  }

  async function load() {
    const root = document.getElementById("lc-review-root");
    if (!root) return;
    try {
      draw(root, (await api("/api/lifecycle/reviews")).reviews || []);
    } catch (e) {
      draw(root, []);  // signed out or not the owner: nothing to show
    }
  }

  window.lifecycleReviewRefresh = load;
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", load);
  else load();
})();
