/* FlatSplit SaaS screens: sign in (password or emailed code), first-run setup, signup, and the household page
   (flatmates, forwarding address, devices). Loaded after app.js; uses its helpers ($, $$, api, esc, toast, avatar). */

const AUTH = { mode: "login", email: "", codeSent: false };

// ---- passkeys (WebAuthn, behind FEATURE_PASSKEY; the server sends boot.passkey) ----
const b64u = {
  dec: s => { s = s.replace(/-/g, "+").replace(/_/g, "/"); s += "=".repeat((4 - s.length % 4) % 4);
    return Uint8Array.from(atob(s), c => c.charCodeAt(0)).buffer; },
  enc: buf => btoa(String.fromCharCode(...new Uint8Array(buf))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""),
};
const passkeySupported = () => !!(window.PublicKeyCredential && navigator.credentials);
function pkCreationOptions(o) {
  return { ...o, challenge: b64u.dec(o.challenge), user: { ...o.user, id: b64u.dec(o.user.id) },
    excludeCredentials: (o.excludeCredentials || []).map(c => ({ ...c, id: b64u.dec(c.id) })) };
}
async function passkeyRegister(password, name, code) {
  const b = await api("/api/auth/passkey/register/begin", { method: "POST", body: { password: password || null, code: code || null } });
  const cred = await navigator.credentials.create({ publicKey: pkCreationOptions(b.options) });
  const r = cred.response;
  return api("/api/auth/passkey/register/finish", { method: "POST", body: { challenge_id: b.challenge_id, name, credential: {
    id: cred.id, rawId: b64u.enc(cred.rawId), type: cred.type, clientExtensionResults: cred.getClientExtensionResults(),
    response: { clientDataJSON: b64u.enc(r.clientDataJSON), attestationObject: b64u.enc(r.attestationObject),
      transports: r.getTransports ? r.getTransports() : [] } } } });
}
async function passkeyLogin() {
  const b = await api("/api/auth/passkey/login/begin", { method: "POST", body: {} });
  const o = b.options;
  const cred = await navigator.credentials.get({ publicKey: { ...o, challenge: b64u.dec(o.challenge),
    allowCredentials: (o.allowCredentials || []).map(c => ({ ...c, id: b64u.dec(c.id) })) } });
  const r = cred.response;
  return api("/api/auth/passkey/login/finish", { method: "POST", body: { challenge_id: b.challenge_id, credential: {
    id: cred.id, rawId: b64u.enc(cred.rawId), type: cred.type, clientExtensionResults: cred.getClientExtensionResults(),
    response: { clientDataJSON: b64u.enc(r.clientDataJSON), authenticatorData: b64u.enc(r.authenticatorData),
      signature: b64u.enc(r.signature), userHandle: r.userHandle ? b64u.enc(r.userHandle) : null } } } });
}

function viewAuth() {
  const b = S.boot || {};
  if (b.setup_required) AUTH.mode = "setup";
  else if (AUTH.mode === "setup") AUTH.mode = "login";
  const tabs = b.setup_required ? "" : `<div class="row" style="gap:6px;justify-content:center;margin:8px 0 14px">
      ${[["login", "Password"], ["otp", "Email code"], ...(b.signup_open ? [["signup", "New household"]] : [])]
        .map(([m, l]) => `<button class="btn sm ${AUTH.mode === m ? "primary" : ""}" data-auth-mode="${m}">${l}</button>`).join("")}</div>`;
  const field = (id, label, type = "text", extra = "") =>
    `<label class="faint small" for="${id}" style="display:block;text-align:left;margin-top:8px">${label}</label>
     <input class="input" id="${id}" type="${type}" ${extra} style="width:100%">`;
  let body = "";
  if (AUTH.mode === "setup") {
    body = `<p class="muted small">First run. Enter the setup token printed in the server logs, then create the owner account.</p>
      ${field("a-token", "Setup token", "text", 'autocomplete="off"')}
      ${field("a-name", "Your name", "text", 'autocomplete="name"')}
      ${field("a-household", "Household name (optional)")}
      ${field("a-email", "Email", "email", 'autocomplete="email"')}
      ${field("a-pass", "Password (10+ characters)", "password", 'autocomplete="new-password"')}
      <button class="btn primary" id="a-go" style="width:100%;margin-top:14px">Create account</button>`;
  } else if (AUTH.mode === "signup" && AUTH.codeSent) {
    body = `<p class="muted small">Enter the code we emailed to ${esc(AUTH.email)} to confirm it is yours.</p>
      <input type="hidden" id="a-email" value="${esc(AUTH.email)}">
      ${field("a-code", "6-digit code from your email", "text", 'inputmode="numeric" autocomplete="one-time-code" maxlength="6"')}
      <button class="btn primary" id="a-go" style="width:100%;margin-top:14px">Confirm and start</button>`;
  } else if (AUTH.mode === "signup") {
    body = `${field("a-name", "Your name", "text", 'autocomplete="name"')}
      ${field("a-household", "Household name (optional)")}
      ${field("a-email", "Email", "email", 'autocomplete="email"')}
      ${field("a-pass", "Password (10+ characters)", "password", 'autocomplete="new-password"')}
      <button class="btn primary" id="a-go" style="width:100%;margin-top:14px">Create household</button>`;
  } else if (AUTH.mode === "otp") {
    body = `${field("a-email", "Email", "email", `autocomplete="email" value="${esc(AUTH.email)}"`)}
      ${AUTH.codeSent ? field("a-code", "6-digit code from your email", "text", 'inputmode="numeric" autocomplete="one-time-code" maxlength="6"') : ""}
      <button class="btn primary" id="a-go" style="width:100%;margin-top:14px">${AUTH.codeSent ? "Sign in" : "Email me a code"}</button>`;
  } else {
    body = `${field("a-email", "Email", "email", `autocomplete="email" value="${esc(AUTH.email)}"`)}
      ${field("a-pass", "Password", "password", 'autocomplete="current-password"')}
      <button class="btn primary" id="a-go" style="width:100%;margin-top:14px">Log in</button>`;
  }
  $("#app").innerHTML = `<div class="login"><div class="card" style="max-width:380px">
    <span class="wordmark" style="font-size:30px">Flat<i></i>Split</span>
    <h2>${AUTH.mode === "setup" ? "Set up FlatSplit" : AUTH.mode === "signup" ? "Start a household" : "Welcome back"}</h2>
    ${tabs}<form id="a-form">${body}</form>
    ${b.passkey && passkeySupported() && !b.setup_required && AUTH.mode !== "signup"
      ? '<button class="btn" id="a-passkey" style="width:100%;margin-top:10px">Sign in with a passkey</button>' : ""}
    <p class="faint small" style="margin-top:12px"><a href="/privacy">Privacy policy (draft)</a></p></div></div>`;
  $$("[data-auth-mode]").forEach(x => x.onclick = () => { AUTH.mode = x.dataset.authMode; AUTH.codeSent = false; viewAuth(); });
  const val = id => ($("#" + id)?.value || "").trim();
  const go = async () => {
    try {
      AUTH.email = val("a-email");
      if (AUTH.mode === "setup") {
        await api("/api/auth/setup", { method: "POST", body: { setup_token: val("a-token"), name: val("a-name"),
          household: val("a-household") || null, email: AUTH.email, password: $("#a-pass").value } });
      } else if (AUTH.mode === "signup" && !AUTH.codeSent) {
        AUTH.pending = { name: val("a-name"), household: val("a-household") || null, password: $("#a-pass").value };
        await api("/api/auth/signup", { method: "POST", body: { ...AUTH.pending, email: AUTH.email } });
        AUTH.codeSent = true; toast("We emailed you a code to confirm your address."); return viewAuth();
      } else if (AUTH.mode === "signup") {
        // The account is unverified until the code arrives; sending the password again keeps it on the account.
        await api("/api/auth/otp/verify", { method: "POST", body: { ...AUTH.pending, email: AUTH.email, code: val("a-code") } });
        AUTH.pending = null;
      } else if (AUTH.mode === "otp" && !AUTH.codeSent) {
        await api("/api/auth/otp/request", { method: "POST", body: { email: AUTH.email } });
        AUTH.codeSent = true; toast("If this email can sign in, a code is on its way."); return viewAuth();
      } else if (AUTH.mode === "otp") {
        await api("/api/auth/otp/verify", { method: "POST", body: { email: AUTH.email, code: val("a-code") } });
      } else {
        await api("/api/auth/login", { method: "POST", body: { email: AUTH.email, password: $("#a-pass").value } });
      }
      AUTH.codeSent = false;
      await boot();
      if (S.me?.is_owner && AUTH.mode !== "login") location.hash = "#/setup";
    } catch (e) { toast(e.message, true); }
  };
  if ($("#a-passkey")) $("#a-passkey").onclick = async () => {
    try { await passkeyLogin(); await boot(); }
    catch (e) { toast(e.name === "NotAllowedError" ? "Passkey sign-in was cancelled." : e.message, true); }
  };
  $("#a-form").onsubmit = e => { e.preventDefault(); };  // set here, not inline: the CSP forbids inline handlers
  $("#a-go").onclick = go;
  $("#a-form").onkeydown = e => { if (e.key === "Enter") go(); };
}

async function viewSaasSetup() {
  shell("setup", "Household", "", `<div class="empty">Loading…</div>`);
  const pkOn = !!(S.boot || {}).passkey && passkeySupported();
  const [h, dev, pk] = await Promise.all([api("/api/household"), api("/api/auth/sessions"),
    pkOn ? api("/api/auth/passkey") : Promise.resolve({ passkeys: [] })]);
  const ppl = h.people || [];
  shell("setup", `Your <span class="c-purple">household</span>`, "", `<div class="stack">
    <div class="card"><h2>${esc(h.name || "Household")}</h2>
      <p class="muted small">Add everyone you split with. Give an email to invite them: they sign in with a code sent to it
        and see only their own balance.</p>
      <div class="list">${ppl.map(p => `<div class="li" style="cursor:default;${p.active ? "" : "opacity:.5"}">${avatar(p)}
        <div class="t" style="flex:1">${esc(p.name)}${p.is_owner ? ' <span class="faint small">(you)</span>' : ""}
          ${p.email ? `<div class="faint small">${esc(p.email)}</div>` : ""}</div>
        <button class="btn sm" data-rename="${p.id}">Rename</button>
        ${p.is_owner ? "" : `<button class="btn sm" data-active="${p.id}" data-on="${p.active ? 0 : 1}">${p.active ? "Remove" : "Restore"}</button>`}
      </div>`).join("")}</div>
      <div class="row wrap" style="gap:8px;margin-top:12px">
        <input class="input" id="np-name" placeholder="Name" style="flex:1;min-width:120px">
        <input class="input" id="np-email" type="email" placeholder="Email (optional, sends an invite)" style="flex:2;min-width:180px">
        <button class="btn primary" id="np-add">Add flatmate</button></div></div>
    <div class="card"><h2>Flatmate expenses</h2>
      <p class="muted small">Flatmates can add expenses they paid from their own page. Turn this on to review each one
        before it counts in balances.</p>
      <label class="row" style="gap:8px"><input type="checkbox" id="mea" ${h.member_expense_approval ? "checked" : ""}>
        Ask me to approve flatmates' expenses</label></div>
    <div class="card"><h2>Forward your receipts</h2>
      <p class="muted small">Forward order receipts and bank alerts to this private address (or set a mail filter to do it
        automatically). Anyone who has it can add expenses to this household, so keep it private; you can change it any time.</p>
      <div class="row wrap"><code class="share-url" id="inb-addr">${esc(h.inbound_address || "")}</code>
        <button class="btn sm" data-copy="inb-addr">Copy</button><button class="btn sm" id="inb-rotate">New address</button></div></div>
    ${pkOn ? `<div class="card"><h2>Passkeys</h2>
      <p class="muted small">Sign in with your fingerprint, face or device PIN instead of a password. Passwords and emailed
        codes keep working. Adding one asks for your password (or an emailed code) again. Changing your password removes all passkeys.</p>
      <div class="list">${pk.passkeys.map(k => `<div class="li" style="cursor:default"><div class="t" style="flex:1">
        ${esc(k.name || "Passkey")}${k.disabled ? ' <span class="pill bad">disabled</span>' : ""}
        <div class="faint small">Added ${esc((k.created || "").slice(0, 10))}${k.last_used ? ` · used ${esc(k.last_used.replace("T", " ").slice(0, 16))}` : ""}</div></div>
        <button class="btn sm" data-pk-del="${esc(k.id)}">Remove</button></div>`).join("") ||
        '<div class="faint small">No passkeys yet.</div>'}</div>
      <div class="row wrap" style="gap:8px;margin-top:10px">
        <input class="input" id="pk-name" placeholder="Name (e.g. MacBook)" style="flex:1;min-width:120px">
        ${dev.has_password ? '<input class="input" id="pk-pass" type="password" placeholder="Your password" autocomplete="current-password" style="flex:1;min-width:120px">'
          : '<input class="input" id="pk-code" inputmode="numeric" placeholder="Emailed code" autocomplete="one-time-code" style="flex:1;min-width:100px"><button class="btn sm" id="pk-send">Email me a code</button>'}
        <button class="btn primary" id="pk-add">Add a passkey</button></div></div>` : ""}
    <div class="card"><h2>Your devices</h2><p class="muted small">Signed in as ${esc(dev.email)}.</p>
      <div class="list">${dev.sessions.map(d => `<div class="li" style="cursor:default"><div class="t" style="flex:1">
        ${esc((d.user_agent || "Unknown device").slice(0, 60))}${d.current ? ' <span class="pill good">this device</span>' : ""}
        <div class="faint small">Last seen ${esc((d.last_seen || "").replace("T", " ").slice(0, 16))} · ${esc(d.ip || "")}</div></div>
        ${d.current ? "" : `<button class="btn sm" data-revoke="${esc(d.id)}">Sign out</button>`}</div>`).join("")}</div>
      <div class="row wrap" style="gap:8px;margin-top:10px"><button class="btn sm" id="rev-others">Sign out everywhere else</button>
        <button class="btn sm" id="logout">Log out</button></div></div>
  </div>`);
  const reload = () => viewSaasSetup();
  $("#mea").onchange = async ev => {
    try { await api("/api/setup/settings", { method: "POST", body: { member_expense_approval: ev.target.checked } });
      toast(ev.target.checked ? "Flatmate expenses now need your approval" : "Flatmate expenses count straight away"); }
    catch (e) { toast(e.message, true); ev.target.checked = !ev.target.checked; }
  };
  $("#np-add").onclick = async () => {
    try { await api("/api/people", { method: "POST", body: { name: $("#np-name").value, email: $("#np-email").value.trim() || null } });
      toast("Added"); S.boot = await api("/api/bootstrap"); S.people = S.boot.people; reload(); } catch (e) { toast(e.message, true); }
  };
  $$("[data-rename]").forEach(b => b.onclick = async () => {
    const p = ppl.find(x => x.id === +b.dataset.rename); const name = prompt("New name", p.name);
    if (!name) return;
    try { await api(`/api/people/${p.id}`, { method: "PATCH", body: { name } }); reload(); } catch (e) { toast(e.message, true); }
  });
  $$("[data-active]").forEach(b => b.onclick = async () => {
    try { await api(`/api/people/${b.dataset.active}`, { method: "PATCH", body: { active: b.dataset.on === "1" } }); reload(); }
    catch (e) { toast(e.message, true); }
  });
  if (pkOn) {
    $("#pk-add").onclick = async () => {
      try { await passkeyRegister($("#pk-pass") ? $("#pk-pass").value : null, $("#pk-name").value.trim() || "Passkey", $("#pk-code") ? $("#pk-code").value.trim() : null); toast("Passkey added"); reload(); }
      catch (e) { toast(e.name === "NotAllowedError" ? "Passkey setup was cancelled." : e.message, true); }
    };
    if ($("#pk-send")) $("#pk-send").onclick = async () => {
      try { await api("/api/auth/otp/request", { method: "POST", body: { email: dev.email } }); toast("Code sent. Check your email."); }
      catch (e) { toast(e.message, true); }
    };
    $$("[data-pk-del]").forEach(b => b.onclick = async () => {
      if (!confirm("Remove this passkey?")) return;
      try { await api(`/api/auth/passkey/${b.dataset.pkDel}`, { method: "DELETE" }); reload(); } catch (e) { toast(e.message, true); }
    });
  }
  $$("[data-revoke]").forEach(b => b.onclick = async () => { await api(`/api/auth/sessions/${b.dataset.revoke}`, { method: "DELETE" }); reload(); });
  $$("[data-copy]").forEach(b => b.onclick = () => navigator.clipboard?.writeText($("#" + b.dataset.copy).textContent).then(() => toast("Copied")));
  $("#inb-rotate").onclick = async () => { if (confirm("Make a new address? The old one stops working.")) { await api("/api/household/inbound/rotate", { method: "POST" }); reload(); } };
  $("#rev-others").onclick = async () => { const r = await api("/api/auth/sessions/revoke-others", { method: "POST" }); toast(`Signed out ${r.revoked} device(s)`); reload(); };
  $("#logout").onclick = async () => { await api("/api/auth/logout", { method: "POST" }); S.me = null; await boot(); };
}
