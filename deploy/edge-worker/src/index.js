// FlatSplit edge Worker. Public requests are reverse-proxied to the current quick-tunnel origin held in KV.
//   POST /__origin   X-Ts, X-Sig = hex HMAC-SHA256(ORIGIN_UPDATE_SECRET, `${ts}\n${body}`), body {"origin":"https://x.trycloudflare.com"}
// Proxied requests get X-FS-Client-IP (CF-Connecting-IP) and X-FS-Proxy-Auth (= hex HMAC(secret, "fs-proxy-auth-v1")),
// which Caddy only honours when the token matches. Client-supplied X-FS-* headers are dropped. Nothing is logged.
export const SKEW = 300;
const ORIGIN_RE = /^https:\/\/[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(-[a-z0-9]+)*\.trycloudflare\.com$/;
const enc = new TextEncoder();
const hex = (b) => [...new Uint8Array(b)].map((x) => x.toString(16).padStart(2, "0")).join("");

export async function hmacHex(secret, msg) {
  const k = await crypto.subtle.importKey("raw", enc.encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return hex(await crypto.subtle.sign("HMAC", k, enc.encode(msg)));
}
function safeEq(a, b) {
  if (typeof a !== "string" || typeof b !== "string" || a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}
const text = (status, body) => new Response(body, { status, headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store" } });

async function handleOrigin(request, env) {
  if (request.method !== "POST") return text(405, "method not allowed");
  if (!env.ORIGIN_UPDATE_SECRET) return text(503, "not configured");
  const raw = await request.text();
  if (raw.length > 512) return text(413, "too large");
  const ts = Number(request.headers.get("x-ts") || "");
  const now = Math.floor(Date.now() / 1000);
  if (!Number.isInteger(ts) || Math.abs(now - ts) > SKEW) return text(401, "bad timestamp");
  const want = await hmacHex(env.ORIGIN_UPDATE_SECRET, `${ts}\n${raw}`);
  if (!safeEq(want, (request.headers.get("x-sig") || "").toLowerCase())) return text(401, "bad signature");
  let origin;
  try { origin = JSON.parse(raw).origin; } catch { return text(400, "bad json"); }
  if (typeof origin !== "string" || !ORIGIN_RE.test(origin)) return text(400, "bad origin");
  const prev = await env.EDGE_KV.get("origin", "json");
  if (prev && prev.ts >= ts && prev.origin !== origin) return text(409, "stale update");   // replay of an older update
  await env.EDGE_KV.put("origin", JSON.stringify({ origin, ts }));
  cache.v = { origin, at: 0 };
  return text(200, "ok");
}

const cache = { v: null };   // per-isolate, short-lived; KV is the source of truth
async function currentOrigin(env, fresh = false) {
  const now = Date.now();
  if (!fresh && cache.v && now - cache.v.at < 20000 && cache.v.origin) return cache.v.origin;
  const rec = await env.EDGE_KV.get("origin", { type: "json", cacheTtl: 30 });
  cache.v = { origin: rec && rec.origin, at: now };
  return cache.v.origin || null;
}
export function _reset() { cache.v = null; }

async function proxy(request, env) {
  const url = new URL(request.url);
  let origin = await currentOrigin(env);
  if (!origin) return text(503, "FlatSplit is starting up. Try again in a minute.");
  const token = await hmacHex(env.ORIGIN_UPDATE_SECRET, "fs-proxy-auth-v1");
  const ip = request.headers.get("cf-connecting-ip") || "";
  const hasBody = !["GET", "HEAD"].includes(request.method);
  const mk = (o) => {
    const h = new Headers();
    for (const [k, v] of request.headers) {
      const l = k.toLowerCase();
      if (l.startsWith("cf-") || l.startsWith("x-fs-") || l === "host" || l === "x-forwarded-for" || l === "x-real-ip" ||
          l === "x-forwarded-proto" || l === "forwarded" || l === "true-client-ip") continue;
      h.set(k, v);
    }
    h.set("x-fs-client-ip", ip);
    h.set("x-fs-proxy-auth", token);
    return new Request(o + url.pathname + url.search, { method: request.method, headers: h, body: hasBody ? request.body : undefined, redirect: "manual" });
  };
  let resp;
  try {
    resp = await fetch(mk(origin));
  } catch {
    // origin may have just rotated: re-read KV once, then give up
    const again = await currentOrigin(env, true);
    if (!again || again === origin || hasBody) return text(502, "FlatSplit is restarting. Try again in a minute.");
    origin = again;
    try { resp = await fetch(mk(origin)); } catch { return text(502, "FlatSplit is restarting. Try again in a minute."); }
  }
  if (resp.status === 530 || resp.status === 1033) return text(502, "FlatSplit is restarting. Try again in a minute.");
  const h = new Headers(resp.headers);
  const loc = h.get("location");
  if (loc) {
    try {
      const l = new URL(loc, origin);
      if (l.host === new URL(origin).host) { l.protocol = url.protocol; l.host = url.host; h.set("location", l.toString()); }
    } catch { /* leave as is */ }
  }
  return new Response(resp.body, { status: resp.status, statusText: resp.statusText, headers: h });
}

export default {
  async fetch(request, env) {
    const u = new URL(request.url);
    if (u.protocol === "http:") { u.protocol = "https:"; return Response.redirect(u.toString(), 301); }
    const { pathname } = u;
    if (pathname === "/__origin") return handleOrigin(request, env);
    if (pathname.startsWith("/__")) return text(404, "not found");
    return proxy(request, env);
  },
};
