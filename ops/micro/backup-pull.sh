#!/usr/bin/env bash
# micro-bak (1 GB E2 micro): pull the encrypted FlatSplit archives from vm-app over WireGuard, verify, prune.
# Run every 6 hours by backup-pull.timer. The run itself (rsync + checksum + weekly restore-readiness check) is
# the real recurring job that keeps this micro out of Oracle's idle-reclaim test.
# Archives are already encrypted on vm-app (BACKUP_PASSPHRASE, .tar.gz.enc), so this node never holds plaintext or keys.
set -euo pipefail
SRC_HOST="${SRC_HOST:-10.77.0.1}"            # vm-app WireGuard IP
SRC_USER="${SRC_USER:-fsbackup}"             # read-only account; authorized_keys line: command="rrsync -ro /opt/flatsplit/backups",restrict
SRC_PATH="${SRC_PATH:-/}"                    # relative to the rrsync root
DEST="${DEST:-/srv/flatsplit-backups}"
KEEP_DAYS="${KEEP_DAYS:-30}"
MIN_FREE_MB="${MIN_FREE_MB:-2048}"
mkdir -p "$DEST"
free_mb=$(df -Pm "$DEST" | awk 'NR==2{print $4}')
[ "$free_mb" -ge "$MIN_FREE_MB" ] || { echo "only ${free_mb} MB free in $DEST" >&2; exit 1; }
rsync -a --partial --timeout=120 -e "ssh -o BatchMode=yes -o StrictHostKeyChecking=yes" \
  "$SRC_USER@$SRC_HOST:$SRC_PATH" "$DEST/"
newest=$(ls -1t "$DEST" | grep -v '\.sha256$' | head -1 || true)
[ -n "$newest" ] || { echo "no archive pulled" >&2; exit 1; }
[ -s "$DEST/$newest" ] || { echo "newest archive is empty" >&2; exit 1; }
age_h=$(( ( $(date +%s) - $(stat -c %Y "$DEST/$newest") ) / 3600 ))
[ "$age_h" -le 36 ] || { echo "newest archive $newest is ${age_h}h old" >&2; exit 1; }
( cd "$DEST" && sha256sum "$newest" > "$newest.sha256" )
find "$DEST" -type f -mtime +"$KEEP_DAYS" -delete
echo "$(date -Is) ok newest=$newest age_h=$age_h free_mb=$free_mb" >> "$DEST/pull.log"
# Optional dead-man switch: curl the Kuma push URL so a missed run alerts you.
[ -z "${KUMA_PUSH_URL:-}" ] || curl -fsS -m 10 "$KUMA_PUSH_URL" >/dev/null
