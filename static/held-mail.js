/* Forwarding setup + held mail. Owner-only: the APIs return 403 for flatmates and the panel stays hidden.
   Shows Gmail's forwarding-confirmation code and link (the owner clicks the link; nothing is fetched automatically),
   and mail held as unverified with Approve (book once) / Discard. All mail-derived text goes in via textContent. */
(function () {
  "use strict";
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = String(text);
    return n;
  }
  async function api(path, method) {
    const r = await fetch(path, { method: method || "GET", credentials: "same-origin" });
    let data = null;
    try { data = await r.json(); } catch (e) { /* empty */ }
    if (!r.ok) throw new Error((data && data.detail) || String(r.status));
    return data;
  }
  const safeLink = (u) => { try { const x = new URL(u); return x.protocol === "https:" && /(^|\.)google\.com$/.test(x.hostname) ? x.href : ""; } catch (e) { return ""; } };

  function confirmation(c, redraw) {
    const li = el("li", "hm-item");
    li.appendChild(el("div", "hm-what", "Gmail wants you to confirm forwarding" + (c.requester ? " for " + c.requester : "")));
    if (c.code) li.appendChild(el("div", "hm-code", "Confirmation code: " + c.code));
    const href = safeLink(c.link);
    if (href) {
      const a = el("a", "hm-link", "Open Google's confirmation page");
      a.href = href; a.target = "_blank"; a.rel = "noopener noreferrer";
      li.appendChild(a);
    }
    if (!c.relay_verified) li.appendChild(el("div", "hm-warn", "The relay could not verify this came from Google. Only continue if you just asked Gmail to forward."));
    const done = el("button", "hm-btn", "Done"); done.type = "button";
    done.addEventListener("click", async () => { done.disabled = true; try { await api("/api/forwarding/confirmations/" + Number(c.id) + "/dismiss", "POST"); } catch (e) { /* keep */ } redraw(); });
    li.appendChild(done);
    return li;
  }

  function held(h, redraw, err) {
    const li = el("li", "hm-item");
    li.appendChild(el("div", "hm-what", (h.subject || "(no subject)") + " from " + (h.sender || "unknown")));
    li.appendChild(el("div", "hm-why", h.reason || "held, sender not verified"));
    const ok = el("button", "hm-btn", "Approve (book once)"), no = el("button", "hm-btn", "Discard");
    ok.type = no.type = "button";
    const go = (verb) => async () => {
      ok.disabled = no.disabled = true;
      try { await api("/api/held-mail/" + encodeURIComponent(h.msg_id) + "/" + verb, "POST"); } catch (e) { err.textContent = e.message; }
      redraw();
    };
    ok.addEventListener("click", go("approve")); no.addEventListener("click", go("discard"));
    li.append(ok, no);
    return li;
  }

  async function load() {
    let root = document.getElementById("held-mail-root");
    if (!root) {
      root = el("div"); root.id = "held-mail-root"; root.hidden = true;
      const anchor = document.getElementById("lc-review-root");
      (anchor ? anchor.parentNode : document.body).insertBefore(root, anchor);
    }
    let conf, hm;
    try { [conf, hm] = await Promise.all([api("/api/forwarding/confirmations"), api("/api/held-mail")]); }
    catch (e) { root.hidden = true; return; }
    const cs = conf.confirmations || [], hs = hm.held || [];
    root.replaceChildren();
    root.hidden = !(cs.length || hs.length);
    if (root.hidden) return;
    const box = el("details", "hm"); box.open = cs.length > 0;
    box.appendChild(el("summary", "hm-head", "Forwarding setup" + (cs.length ? " (action needed)" : "") + " and held mail (" + hs.length + ")"));
    const err = el("div", "hm-err"); box.appendChild(err);
    const ul = el("ul", "hm-list");
    cs.forEach((c) => ul.appendChild(confirmation(c, load)));
    hs.forEach((h) => ul.appendChild(held(h, load, err)));
    box.appendChild(ul); root.appendChild(box);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", load); else load();
  window.fsHeldMailRefresh = load;
})();
