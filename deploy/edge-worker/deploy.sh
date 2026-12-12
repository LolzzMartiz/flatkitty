#!/bin/bash
# Deploy the FlatSplit edge Worker (free tier). Needs `wrangler login` once and ORIGIN_UPDATE_SECRET in
# /srv/flatsplit/.env on the VM (ops/deploy/edge-setup.sh generates it). Secret is read from stdin, never echoed.
#   CLOUDFLARE_ACCOUNT_ID=... deploy/edge-worker/deploy.sh <secret-file>
set -euo pipefail
cd "$(dirname "$0")"
export WRANGLER_SEND_METRICS=false CLOUDFLARE_ACCOUNT_ID="${CLOUDFLARE_ACCOUNT_ID:?set CLOUDFLARE_ACCOUNT_ID}"
for ca in "$HOME/.cache/safe-install/ca-bundle.pem"; do [ -s "$ca" ] && export NODE_EXTRA_CA_CERTS="$ca"; done
SECRET_FILE="${1:?usage: deploy.sh <file holding ORIGIN_UPDATE_SECRET>}"
if grep -q "^# KV_NAMESPACE_BLOCK" wrangler.toml; then
  ID="$(wrangler kv namespace create EDGE_KV 2>&1 | grep -oE '[0-9a-f]{32}' | head -1)"
  [ -n "$ID" ] || { echo "KV create failed" >&2; exit 1; }
  cp wrangler.toml "wrangler.toml.bak-$(date +%F)"
  python3 - "$ID" <<'PY'
import re, sys
s = open("wrangler.toml").read()
s = re.sub(r"^# KV_NAMESPACE_BLOCK.*$", '[[kv_namespaces]]\nbinding = "EDGE_KV"\nid = "%s"' % sys.argv[1], s, flags=re.M)
open("wrangler.toml", "w").write(s)
PY
fi
wrangler deploy 2>&1 | tail -5
tr -d '\r\n' < "$SECRET_FILE" | wrangler secret put ORIGIN_UPDATE_SECRET >/dev/null 2>&1 && echo "secret set"
