#!/usr/bin/env bash
# Push a commit of this repo to an Oracle micro and (re)start the micro stack, with health gate and rollback.
#   ops/deploy/push.sh <host> [sha]     host is required (an alias in $SSH_CONFIG, default ~/.ssh/config); sha defaults to HEAD. The SHA is what was tested: it is archived exactly.
# Releases: /srv/flatsplit/releases/<sha>; /srv/flatsplit/current -> live release. Images are tagged per SHA
# (flatsplit:<sha>) so rollback needs no rebuild. Data, backups and .env (0600) stay in /srv/flatsplit.
# No host ports; public edge is the Cloudflare Tunnel (profile "tunnel", TUNNEL_TOKEN) or, with QUICK_TUNNEL=1, a quick
# tunnel (profile "quicktunnel") behind the edge Worker (deploy/edge-worker; fs-edge-sync timer keeps its origin current).
set -euo pipefail
HOST="${1:?usage: push.sh <host> [sha]  (SSH alias; config from \$SSH_CONFIG, default ~/.ssh/config)}"
cd "$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
SHA="${2:-$(git rev-parse --short=12 HEAD)}"
[[ $SHA =~ ^[0-9a-f]{12}$ ]] || { echo "bad sha: $SHA" >&2; exit 2; }
git cat-file -e "$SHA^{commit}" || { echo "unknown commit $SHA" >&2; exit 2; }
SSH=(ssh -F "${SSH_CONFIG:-$HOME/.ssh/config}" -o BatchMode=yes -o ConnectTimeout=15 -- "$HOST")
echo "== push $SHA to $HOST"
"${SSH[@]}" "test -f /srv/flatsplit/.env || { echo 'missing /srv/flatsplit/.env (run ops/deploy/init-env.sh)' >&2; exit 1; }
  mkdir -p /srv/flatsplit/releases/$SHA"
git archive --format=tar "$SHA" | "${SSH[@]}" "tar -x -C /srv/flatsplit/releases/$SHA"
"${SSH[@]}" bash -s "$SHA" <<'REMOTE'
set -uo pipefail
exec 9>/srv/flatsplit/.deploy.lock; flock -n 9 || { echo "another deploy is running" >&2; exit 1; }
SHA=$1; R=/srv/flatsplit/releases/$SHA
PREV=$(readlink /srv/flatsplit/current 2>/dev/null || true); PSHA=${PREV##*/}
PROF=""; grep -qE '^TUNNEL_TOKEN=.+' /srv/flatsplit/.env && PROF="--profile tunnel"
SVCS="web worker caddy backup"; [ -n "$PROF" ] && SVCS="$SVCS cloudflared"
if grep -qE '^QUICK_TUNNEL=1' /srv/flatsplit/.env; then PROF="$PROF --profile quicktunnel"; SVCS="$SVCS cloudflared-quick"; fi
dc() { (cd "$1" && ln -sf /srv/flatsplit/.env .env && docker compose -p flatsplit -f docker-compose.yml -f docker-compose.micro.yml $PROF "${@:2}"); }
healthy() {
  for i in $(seq 1 30); do
    s=$(docker inspect -f '{{.State.Health.Status}}' flatsplit-web-1 2>/dev/null || echo none)
    if [ "$s" = healthy ] && docker exec flatsplit-caddy-1 wget -qO- http://127.0.0.1:80/healthz >/dev/null 2>&1; then return 0; fi
    sleep 4; done; echo "web health: $s" >&2; return 1; }
echo "-- build"
dc "$R" build --pull web backup 2>&1 | tail -3 || { echo "build failed; nothing changed" >&2; exit 1; }
docker tag flatsplit:latest "flatsplit:$SHA"; docker tag flatsplit-backup:latest "flatsplit-backup:$SHA"
echo "-- up"; dc "$R" up -d --remove-orphans $SVCS 2>&1 | tail -6 || true   # an unhealthy web must still reach the rollback
if healthy; then
  ln -sfn "$R" /srv/flatsplit/current; echo "-- LIVE $SHA"
  grep -qE '^QUICK_TUNNEL=1' /srv/flatsplit/.env && { "$R/deploy/edge-worker/install-sync.sh" >/dev/null 2>&1 || echo "(edge-sync install skipped: sudo?)" >&2; }
  keep=$(ls -1dt /srv/flatsplit/releases/* | head -5 | xargs -n1 basename)
  ls -1dt /srv/flatsplit/releases/* | tail -n +6 | xargs -r rm -rf
  for t in $(docker images --format '{{.Repository}}:{{.Tag}}' | grep -E '^flatsplit(-backup)?:[0-9a-f]{12}$'); do
    echo "$keep" | grep -qx "${t##*:}" || docker rmi "$t" >/dev/null 2>&1 || true; done
  dc "$R" ps --format 'table {{.Service}}\t{{.Status}}'; free -m | sed -n 2,3p; exit 0
fi
echo "-- health failed for $SHA; rolling back to ${PSHA:-nothing}" >&2
dc "$R" logs --tail 40 web >&2 || true
[ -n "$PREV" ] || exit 1
docker tag "flatsplit:$PSHA" flatsplit:latest && docker tag "flatsplit-backup:$PSHA" flatsplit-backup:latest
dc "$PREV" up -d --remove-orphans $SVCS 2>&1 | tail -6 || true
if healthy; then echo "-- rolled back to $PSHA (healthy)" >&2; else echo "-- ROLLBACK UNHEALTHY: manual fix needed" >&2; fi
exit 1
REMOTE
