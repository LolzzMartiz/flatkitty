// Cloudflare Email Worker: Email Routing catch-all for INBOUND_DOMAIN -> this worker -> FlatSplit /inbound/<token>.
// Settings (wrangler secrets / vars): FLATSPLIT_URL = https://your-domain, INBOUND_SECRET = same as the server's .env.
// Optional var AUTHSERV_ID (default "mx.cloudflare.net"): the authserv-id of Cloudflare's own Authentication-Results.
//
// Every request is signed: HMAC-SHA256 with INBOUND_SECRET over
//   "v1\n<ts>\n<nonce>\n<path>\n<envelope from>\n<auth results>\n<sha256(raw) hex>"
// The server refuses a bad signature, a timestamp more than 5 minutes off, and any nonce it has seen before.
// <auth results> is Cloudflare's verdict on SPF/DKIM/DMARC, taken only from the headers Cloudflare prepended
// (above the first Received: line), so an Authentication-Results header written by the sender is never used.
// If none is found the field is empty and the server treats the mail as unverified (fail closed).

const enc = new TextEncoder();

function hex(buf) {
  return [...new Uint8Array(buf)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function ascii(s) {
  return String(s || "").replace(/[^\x20-\x7e]/g, "?").slice(0, 2000);
}

// The top header block, unfolded, up to the first Received: line (the receiving MTA's own headers sit above it).
export function relayAuthResults(rawText, authservId) {
  const head = rawText.split(/\r?\n\r?\n/, 1)[0].replace(/\r?\n[ \t]+/g, " ");
  const want = (authservId || "mx.cloudflare.net").toLowerCase();
  for (const line of head.split(/\r?\n/)) {
    const m = /^([A-Za-z-]+):\s*(.*)$/.exec(line);
    if (!m) continue;
    const name = m[1].toLowerCase();
    if (name === "received") break;
    if (name === "authentication-results" || name === "arc-authentication-results") {
      const value = m[2].replace(/^i=\d+;\s*/, ""); // ARC: drop the instance tag, keep "authserv-id; ..."
      if (value.split(";")[0].trim().split(/\s+/)[0].toLowerCase() === want) return ascii(value);
    }
  }
  return "";
}

export async function sign(secret, parts) {
  const key = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", key, enc.encode(parts.join("\n"))));
}

export default {
  async email(message, env) {
    const token = (message.to || "").split("@")[0].split("+")[0].toLowerCase();
    if (!/^[0-9a-f]{24}$/.test(token)) {
      message.setReject("Unknown address");
      return;
    }
    const raw = await new Response(message.raw).arrayBuffer();
    const rawText = new TextDecoder().decode(raw.slice(0, 256 * 1024)); // headers are ASCII; the body is not used
    const path = `/inbound/${token}`;
    const ts = String(Math.floor(Date.now() / 1000));
    const nonce = hex(crypto.getRandomValues(new Uint8Array(16)).buffer);
    const envelope = ascii(message.from);
    const auth = relayAuthResults(rawText, env.AUTHSERV_ID);
    const bodyHash = hex(await crypto.subtle.digest("SHA-256", raw));
    const sig = await sign(env.INBOUND_SECRET, ["v1", ts, nonce, path, envelope, auth, bodyHash]);
    const r = await fetch(`${env.FLATSPLIT_URL}${path}`, {
      method: "POST",
      headers: {
        "Content-Type": "message/rfc822",
        "X-FS-Timestamp": ts,
        "X-FS-Nonce": nonce,
        "X-FS-Envelope-From": envelope,
        "X-FS-Auth": auth,
        "X-FS-Signature": sig,
      },
      body: raw,
    });
    if (r.status === 404) message.setReject("Unknown address");
    else if (r.status === 413) message.setReject("Message too large");
    else if (!r.ok) throw new Error(`FlatSplit answered ${r.status}`); // temporary failure: the sender retries
  },
};
