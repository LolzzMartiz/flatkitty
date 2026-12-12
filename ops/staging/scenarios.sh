#!/usr/bin/env bash
# Wrapper: run the staging scenarios on the staging VM ($STAGING_HOST) from your workstation.
#   ops/staging/scenarios.sh [--reset] [a b c d e f g]
# Ships ops/staging to /srv/flatsplit-staging/release/ops/staging and runs scenarios.py there (it talks to 127.0.0.1:18000).
set -euo pipefail
cd "$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
SSH=(ssh -F "${SSH_CONFIG:-$HOME/.ssh/config}" -o BatchMode=yes "${STAGING_HOST:?set STAGING_HOST}")
"${SSH[@]}" 'mkdir -p /srv/flatsplit-staging/release/ops/staging'
tar -c -C ops/staging docker-compose.staging.yml replay.py scenarios.py | "${SSH[@]}" 'tar -x -C /srv/flatsplit-staging/release/ops/staging'
"${SSH[@]}" "cd /srv/flatsplit-staging/release && python3 ops/staging/scenarios.py $*"
