#!/bin/bash
# Run on the VM (from a release dir): installs the edge-sync script + systemd timer. Idempotent.
set -euo pipefail
D="$(cd "$(dirname "$0")" && pwd)"
sudo install -m 0755 "$D/sync-origin.sh" /usr/local/sbin/fs-edge-sync
sudo tee /etc/systemd/system/fs-edge-sync.service >/dev/null <<'U'
[Unit]
Description=Push the FlatSplit quick-tunnel origin to the edge Worker
[Service]
Type=oneshot
ExecStart=/usr/local/sbin/fs-edge-sync
U
sudo tee /etc/systemd/system/fs-edge-sync.timer >/dev/null <<'U'
[Unit]
Description=FlatSplit edge origin sync
[Timer]
OnBootSec=30s
OnUnitActiveSec=30s
AccuracySec=5s
[Install]
WantedBy=timers.target
U
sudo systemctl daemon-reload
sudo systemctl enable --now fs-edge-sync.timer >/dev/null
