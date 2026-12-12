# Micro nodes (layout C only)

Oracle may reclaim an Always Free instance that is idle (CPU, network and memory all under 20 percent for 7 days).
Each micro therefore runs a real recurring job, not a dummy loop.

| Node | Job | Recurs |
|---|---|---|
| micro-mon | Uptime Kuma probes of `/healthz`, TLS expiry and (layout B) the LLM `/health` | every 60 s |
| micro-bak | `backup-pull.sh`: rsync of the encrypted archives, size/age/checksum check, prune | every 6 h |

Check after a week: `oci` console shows CPU above the idle line, or confirm `pull.log` grows and Kuma shows checks.
A micro is 1/8 OCPU and 1 GB RAM: keep Kuma at about 150 MB and do not add other services. Both talk to vm-app over
WireGuard (`../wireguard/README.md`). Neither is a replacement for the Cloudflare R2 off-tenancy copy.

## micro-mon
```
docker compose -f docker-compose.kuma.yml up -d
ssh -L 3001:127.0.0.1:3001 micro-mon        # then http://127.0.0.1:3001, create the admin, add monitors
```
## micro-bak
On vm-app create user `fsbackup` and restrict it to read-only rsync of the backup directory in `authorized_keys`:
`command="rrsync -ro /opt/flatsplit/backups",restrict ssh-ed25519 AAAA...` (key generated on micro-bak, never copied).
On micro-bak:
```
sudo install -d /opt/flatsplit-micro /srv/flatsplit-backups
sudo install -m 755 backup-pull.sh /opt/flatsplit-micro/
sudo install -m 644 backup-pull.service backup-pull.timer /etc/systemd/system/
echo 'KUMA_PUSH_URL=http://10.77.0.3:3001/api/push/<token>?status=up' | sudo tee /etc/flatsplit-backup-pull.env
sudo systemctl daemon-reload && sudo systemctl enable --now backup-pull.timer
```
