#!/bin/bash
# Runs on the VM every 30 s (systemd timer): reads the quick-tunnel hostname from cloudflared's metrics endpoint and,
# when it changed (or hourly), POSTs it signed to the edge Worker. Secret from /srv/flatsplit/.env, never printed.
set -uo pipefail
ENVF=/srv/flatsplit/.env; STATE=/srv/flatsplit/.edge-origin
get() { grep -E "^$1=" "$ENVF" | head -1 | cut -d= -f2- | tr -d '\r\n'; }
SECRET=$(get ORIGIN_UPDATE_SECRET); WORKER=$(get EDGE_WORKER_URL)
[ -n "$SECRET" ] && [ -n "$WORKER" ] || exit 0
CID=$(docker ps -q --filter label=com.docker.compose.project=flatsplit --filter label=com.docker.compose.service=cloudflared-quick | head -1)
[ -n "$CID" ] || exit 0
IP=$(docker inspect -f '{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}' "$CID" | awk '{print $1}')
HOST=$(curl -fsS --max-time 5 "http://$IP:2000/quicktunnel" | grep -oE '[a-z0-9-]+\.trycloudflare\.com' | head -1)
[ -n "$HOST" ] || exit 0
ORIGIN="https://$HOST"
LAST=$(cat "$STATE" 2>/dev/null || true); NOW=$(date +%s)
if [ "${LAST%% *}" = "$ORIGIN" ] && [ $((NOW - ${LAST##* })) -lt 3600 ]; then exit 0; fi
BODY="{\"origin\":\"$ORIGIN\"}"
SIG=$(printf '%s\n%s' "$NOW" "$BODY" | openssl dgst -sha256 -hmac "$SECRET" -hex | awk '{print $NF}')
CODE=$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 -X POST -H "X-Ts: $NOW" -H "X-Sig: $SIG" -H 'content-type: application/json' --data "$BODY" "$WORKER/__origin")
if [ "$CODE" = 200 ]; then umask 077; echo "$ORIGIN $NOW" > "$STATE"; logger -t edge-sync "origin updated to $HOST"; else logger -t edge-sync "update failed http=$CODE"; fi
