/* Account and data rights: consent checkboxes on signup, and "Your data" actions (export, delete, cancel).
   Self-contained; loaded after saas.js. The server enforces everything: this file only collects the answers. */
(function () {
  const POLICY = "2026-12-05-draft";  // keep equal to account_api.POLICY_VERSION
  const j = (url, opt) => fetch(url, Object.assign({ credentials: "same-origin" }, opt));
  const post = (url, body, method = "POST") => j(url, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });

  // Signup: add the two checkboxes and send them with the request.
  function addConsent() {
    const go = document.getElementById("a-go");
    if (!go || document.getElementById("a-consent") || !document.getElementById("a-pass") || !document.getElementById("a-name")) return;
    const box = document.createElement("div");
    box.className = "faint small";
    box.style.cssText = "text-align:left;margin-top:12px";
    box.innerHTML = `<label style="display:block"><input type="checkbox" id="a-consent"> I accept the <a href="/privacy" target="_blank" rel="noopener">privacy policy</a></label>
      <label style="display:block;margin-top:4px"><input type="checkbox" id="a-adult"> I am 18 or older</label>`;
    go.parentNode.insertBefore(box, go);
  }
  const origFetch = window.fetch;
  window.fetch = function (url, opt) {  // add consent to the signup body only
    try {
      if (String(url).endsWith("/api/auth/signup") && opt && typeof opt.body === "string") {
        const b = JSON.parse(opt.body);
        b.consent = !!(document.getElementById("a-consent") || {}).checked;
        b.adult = !!(document.getElementById("a-adult") || {}).checked;
        b.policy_version = POLICY;
        opt = Object.assign({}, opt, { body: JSON.stringify(b) });
      }
    } catch (e) { /* send unchanged */ }
    return origFetch.call(this, url, opt);
  };

  // "Your data" card, shown on the household/setup page when signed in.
  async function dataCard() {
    if (document.getElementById("acct-card")) return;
    const host = document.querySelector("#view, main, body");
    const r = await j("/api/account/status");
    if (!r.ok || !host || !document.querySelector("[data-household-page], .household, #household")) return;
    const s = await r.json();
    const card = document.createElement("div");
    card.id = "acct-card";
    card.className = "card";
    card.style.marginTop = "16px";
    const pend = s.deletion ? `<p class="small">Deletion is scheduled for ${s.deletion.purge_after.slice(0, 10)} (${s.deletion.scope}).
        <button class="btn sm" id="acct-cancel">Cancel deletion</button></p>` : "";
    card.innerHTML = `<h3>Your data</h3>${pend}
      <p class="small muted">Download everything we hold about you, or delete it. Questions: <a href="mailto:${s.grievance_email}">${s.grievance_email}</a>.</p>
      <button class="btn sm" id="acct-export">Export my data</button>
      <button class="btn sm" id="acct-delete">${s.role === "owner" ? "Delete household" : "Delete my account"}</button>`;
    host.appendChild(card);
    card.querySelector("#acct-export").onclick = () => { location.href = "/api/account/export"; };
    const c = card.querySelector("#acct-cancel");
    if (c) c.onclick = async () => { await post("/api/account/delete", null, "DELETE"); card.remove(); dataCard(); };
    card.querySelector("#acct-delete").onclick = async () => {
      const email = prompt(`Deleting is permanent after 7 days (you can cancel before that). Type your email (${s.email}) to confirm.`);
      if (!email) return;
      const res = await post("/api/account/delete", { scope: s.role === "owner" ? "household" : "account", confirm_email: email });
      alert(res.ok ? "Deletion scheduled. Sign in and press Cancel within 7 days to stop it." : ((await res.json()).detail || "Failed"));
      card.remove(); dataCard();
    };
  }

  new MutationObserver(() => { addConsent(); dataCard(); }).observe(document.documentElement, { childList: true, subtree: true });
})();
