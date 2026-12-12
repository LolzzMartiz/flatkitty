/* Open questions for the household owner (app/questions.py). Owner-only: the API returns 403 for flatmates and the
   panel stays hidden. Each question has one button per option; answers are remembered so the same pattern settles
   itself next time. All text goes in via textContent. Reuses the held-mail panel's classes. */
(function () {
  "use strict";
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }
  async function api(path, method, body) {
    const r = await fetch(path, { method: method || "GET", credentials: "same-origin",
      headers: body ? { "Content-Type": "application/json" } : undefined, body: body ? JSON.stringify(body) : undefined });
    let data = null;
    try { data = await r.json(); } catch (e) { /* empty */ }
    if (!r.ok) throw new Error((data && data.detail) || String(r.status));
    return data;
  }
  function money(it) {
    if (it.missing) return "gone";
    let s = "Rs " + ((it.total || 0) / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    if (it.fx_minor) s = it.currency + " " + (it.fx_minor / 100).toFixed(2) + " (" + (it.approx ? "about " : "") + s + ")";
    return s;
  }
  function card(q, redraw) {
    const li = el("li", "hm-item");
    li.appendChild(el("div", "hm-what", q.title));
    li.appendChild(el("div", "hm-why", q.detail));
    (q.items || []).forEach((it) => li.appendChild(el("div", "hm-why",
      (it.merchant || "") + "  " + money(it) + "  " + String(it.occurred_at || "").replace("T", " ").slice(0, 16))));
    const err = el("div", "hm-err");
    let val = null;
    (q.options || []).forEach((o) => {
      if (o.needs_value) {
        val = el("input"); val.type = "number"; val.step = "0.01"; val.min = "0"; val.placeholder = "Rupees";
        val.setAttribute("aria-label", "Rupee amount"); li.appendChild(val);
      }
      const b = el("button", "hm-btn", (o.id === q.suggested ? "Suggested: " : "") + o.label); b.type = "button";
      b.addEventListener("click", async () => {
        const body = { option: o.id };
        if (o.needs_value) { if (!val || !val.value) { err.textContent = "Enter the rupee amount first."; return; } body.value = parseFloat(val.value); }
        b.disabled = true;
        try { await api("/api/questions/" + Number(q.id) + "/answer", "POST", body); redraw(); }
        catch (e) { b.disabled = false; err.textContent = e.message; }
      });
      li.appendChild(b);
    });
    li.appendChild(err);
    return li;
  }
  async function load() {
    let root = document.getElementById("questions-root");
    if (!root) {
      root = el("div"); root.id = "questions-root"; root.hidden = true;
      const anchor = document.getElementById("held-mail-root") || document.getElementById("lc-review-root");
      if (anchor) anchor.parentNode.insertBefore(root, anchor); else document.body.insertBefore(root, document.body.firstChild);
    }
    let d;
    try { d = await api("/api/questions"); } catch (e) { root.hidden = true; return; }
    const qs = d.questions || [];
    root.replaceChildren();
    root.hidden = !qs.length;
    if (!qs.length) return;
    const box = el("details", "hm"); box.open = true;
    box.appendChild(el("summary", "hm-head", "Questions about your spends (" + qs.length + ")"));
    const ul = el("ul", "hm-list");
    qs.forEach((q) => ul.appendChild(card(q, load)));
    box.appendChild(ul); root.appendChild(box);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", load); else load();
  window.fsQuestionsRefresh = load;
})();
