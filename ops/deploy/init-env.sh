#!/usr/bin/env bash
# One-time: create /srv/flatsplit/.env (0600) on the app VM. Secrets are generated here; a copy is kept on this machine in
# ${SECRETS_DIR:-~/.flatsplit-ops/secrets}/<host>.env (0600) because restoring a backup needs BACKUP_PASSPHRASE. Values never print.
set -euo pipefail
HOST="${1:?usage: init-env.sh <host>  (SSH alias; config from \$SSH_CONFIG, default ~/.ssh/config)}"; S="${SECRETS_DIR:-$HOME/.flatsplit-ops/secrets}"; mkdir -p "$S"; chmod 700 "$S"; F="$S/$HOST.env"
if [ ! -f "$F" ]; then
  umask 077
  cat > "$F" <<ENV
FLATSPLIT_MODE=saas
DOMAIN=flatsplit.invalid
ACME_EMAIL=unused@invalid
PUBLIC_URL=https://flatsplit.invalid
FEATURE_SIGNUP=0
OPERATOR_EMAIL=
MAIL_BACKEND=log
INBOUND_DOMAIN=in.flatsplit.invalid
INBOUND_SECRET=$(openssl rand -hex 32)
LLM_PROVIDER=off
BACKUP_PASSPHRASE=$(openssl rand -base64 33 | tr -d '\n')
BACKUP_KEEP_DAYS=14
ALERT_COOLDOWN_S=21600
HEALTH_REQUIRE_BACKUP=1
TUNNEL_TOKEN=
TZ=Asia/Kolkata
ENV
fi
chmod 600 "$F"
grep -qE '^INBOUND_SECRET=.{64}$' "$F" && grep -qE '^BACKUP_PASSPHRASE=.{40,}$' "$F" || { echo "generated secrets look empty; aborting" >&2; exit 1; }
ssh -F "${SSH_CONFIG:-$HOME/.ssh/config}" -o BatchMode=yes -- "$HOST" 'umask 077; set -o noclobber; test ! -e /srv/flatsplit/.env || { echo "/srv/flatsplit/.env exists; not overwriting (edit it in place)" >&2; exit 1; }; cat > /srv/flatsplit/.env' < "$F"
echo "wrote /srv/flatsplit/.env on $HOST (copy: $F)"
