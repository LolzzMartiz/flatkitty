# Deploying FlatSplit SaaS on an Oracle Cloud A1 VM

Target: one Ampere A1 VM (2 OCPU / 12 GB, Always Free), Ubuntu 24.04 arm64, Docker Compose, Caddy for TLS,
Cloudflare for DNS. About 45 minutes the first time. Commands run on the VM unless marked **(laptop)**.

## 0. Before you start

- An OCI account (upgrade to Pay-As-You-Go to avoid idle reclaim and capacity errors; set a budget alert at 1 INR).
- A domain on Cloudflare, for example `flatsplit.example.com`.
- An SSH key pair on your laptop: **(laptop)** `ssh-keygen -t ed25519 -C flatsplit-oci`.

## 0b. Choosing a layout

The same code and compose files run in three layouts. You pick one with env and compose files only.

| | A+ (default) | B | C |
|---|---|---|---|
| VMs | 1 x A1 2 OCPU / 12 GB | 2 x A1 1 OCPU / 6 GB | A+ plus 2 AMD micros (1 GB) |
| Where things run | web, worker, caddy, backup on core 0; llm on core 1 | VM1: web, worker, caddy; VM2: llama-server | as A+; micro-mon: Uptime Kuma; micro-bak: backup pull |
| `.env` | `LLM_MODE=local` | VM1 `LLM_MODE=remote`, `LLM_URL=http://10.77.0.2:8080/v1`, `LLM_API_KEY`; VM2 `WG_IP`, `LLM_API_KEY` | as A+ |
| Compose | `--profile llm` | VM1 no profile; VM2 `-f docker-compose.llm-node.yml` | as A+ |
| Needs WireGuard | no | yes | for the micros |

**Decision rule.** Start with A+. Splitting does not make the app faster; it only stops LLM CPU spikes from slowing
web requests, and A+ already gives that with `cpuset`. Move to B only if the day-1 load test fails the web p95 target
while the LLM runs under A+, and both A1 VMs exist, and
VM2 keeps the model resident so it is not idle-reclaimed. Add C when you want monitoring that survives the A1 going
down, and an off-VM backup copy. Never use k3s across nodes.

**The disk trap.** Every VM needs a boot volume of at least 47 GB, and the free allowance is 200 GB in total across all
of them. A1 + 2 micros is 3 boot volumes (about 150 GB, 50 GB left for data); 2 A1 + 2 micros would be 4 volumes (188 GB
at 47 GB, about 12 GB for data). **Never create 4 VMs.** Choose B or C, not B and C together.
If you later need data space, use block volumes inside the same 200 GB budget, not another VM.

**If the LLM is unreachable** (any layout): after `LLM_BREAKER_FAILS` consecutive failures (default 3) the app stops
calling it for `LLM_BREAKER_COOLDOWN` seconds (300) and unsure mail is saved as "Needs review"; rules keep working.
`LLM_MODE=off` does the same permanently. `LLM_CONNECT_TIMEOUT`, `LLM_TIMEOUT` and `LLM_HEALTH_TIMEOUT` set the limits.

### Layout A+ steps
1. Follow sections 1 to 8 with one A1 2/12 VM (boot volume 50 GB).
2. `.env`: `LLM_MODE=local`. Leave `WEB_CPUSET=0`, `LLM_CPUSET=1`, `LLM_THREADS=1`.
3. `make model && docker compose --profile llm up -d --build` (section 9). Check `docker inspect -f '{{.HostConfig.CpusetCpus}}' flatsplit-llm-1` prints `1`.

### Layout B steps
1. Create VM1 and VM2 (A1 1 OCPU / 6 GB each, boot volume 47 to 50 GB). Do sections 1 to 8 on VM1; on VM2 do 1 to 6 only.
2. Set up WireGuard on both (`ops/wireguard/README.md`): VM1 10.77.0.1, VM2 10.77.0.2.
3. VM2: `make model`; `.env` with `WG_IP=10.77.0.2`, `LLM_API_KEY=<long random>`; then
   `docker compose -f docker-compose.llm-node.yml up -d`. Confirm `ss -ltn | grep 8080` shows only 10.77.0.2.
   Open nothing public except 51820/udp.
4. VM1 `.env`: `LLM_MODE=remote`, `LLM_URL=http://10.77.0.2:8080/v1`, same `LLM_API_KEY`, `WEB_CPUSET=0`. Start without the llm profile.
5. From VM1: `curl -fsS http://10.77.0.2:8080/health`.

### Layout C steps
1. Do layout A+ first. Create the two micros (boot volumes included in the 200 GB; see the disk trap).
2. WireGuard to the micros (`ops/wireguard/README.md`; 10.77.0.3 micro-mon, 10.77.0.4 micro-bak).
3. micro-mon: Uptime Kuma. micro-bak: backup pull. Both in `ops/micro/README.md`. Each is a real recurring job, which is what keeps the micro from being reclaimed as idle.

## 1. Create the VM (OCI console)

1. Compute > Instances > Create. Image: Canonical Ubuntu 24.04 (aarch64). Shape: VM.Standard.A1.Flex, 2 OCPU, 12 GB.
2. Networking: a public subnet, assign a public IPv4. Paste your **public** SSH key.
3. Boot volume: 50 GB (the free allowance is 200 GB in total).
4. **REQUIRED before the first `docker compose up`:** Networking > VCN > Security List: ingress TCP 22 from your own
   IP only, and TCP 80 and 443 **only from Cloudflare's published ranges** (https://www.cloudflare.com/ips-v4 and
   https://www.cloudflare.com/ips-v6, one ingress rule per CIDR). Never 0.0.0.0/0 on 80 or 443. Remove any other
   ingress rule. Docker publishes ports around ufw, so this Security List is the lock that actually holds; do not
   start the stack (step 9) until it is in place, and confirm with `curl -m 5 http://<public-ip>/` from a non-Cloudflare
   host: it must time out.
5. Note the public IP.

## 2. First login and SSH hardening

**(laptop)** `ssh ubuntu@<public-ip>`

```bash
sudo apt-get update && sudo apt-get -y full-upgrade
sudo timedatectl set-timezone Asia/Kolkata          # logs in India time; the app uses IST regardless
# SSH: keys only, no root login
sudo tee /etc/ssh/sshd_config.d/10-hardening.conf >/dev/null <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
PubkeyAuthentication yes
MaxAuthTries 3
EOF
sudo sshd -t && sudo systemctl reload ssh
```

Keep the current session open and check a **new** SSH login works before closing it.

## 3. Automatic security updates

```bash
sudo apt-get install -y unattended-upgrades apt-listchanges
sudo dpkg-reconfigure -f noninteractive unattended-upgrades
# reboot for kernel updates at 04:00 IST when needed
echo 'Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:00";' | sudo tee /etc/apt/apt.conf.d/51auto-reboot
```

## 4. fail2ban

```bash
sudo apt-get install -y fail2ban
sudo tee /etc/fail2ban/jail.local >/dev/null <<'EOF'
[DEFAULT]
bantime = 1h
findtime = 10m
maxretry = 5
backend = systemd

[sshd]
enabled = true
EOF
sudo systemctl enable --now fail2ban && sudo fail2ban-client status sshd
```

Login and OTP abuse is rate-limited inside the app (per IP and per account); add a Cloudflare rate-limiting rule on
`/api/auth/*` as a second layer.

## 5. Firewall (ufw)

Oracle's Ubuntu images ship iptables rules of their own; ufw replaces them cleanly.

```bash
sudo apt-get install -y ufw
sudo ufw default deny incoming && sudo ufw default allow outgoing
sudo ufw allow from <your-ip>/32 to any port 22 proto tcp   # or: sudo ufw limit 22/tcp if your IP changes
# 80/443 only from Cloudflare's edge (list: https://www.cloudflare.com/ips/)
for r in $(curl -fsS https://www.cloudflare.com/ips-v4) $(curl -fsS https://www.cloudflare.com/ips-v6); do
  sudo ufw allow from "$r" to any port 80,443 proto tcp
done
sudo ufw enable && sudo ufw status numbered
```

Note: Docker publishes ports through its own iptables chain, which bypasses ufw. The Cloudflare-only OCI Security
List from step 1 is therefore mandatory, not optional; ufw here is a second layer. Optionally also add the rules to
Docker's `DOCKER-USER` chain, or install `ufw-docker` (`sudo ufw-docker allow caddy 443`).

## 6. Install Docker Engine and Compose

```bash
sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
echo "deb [arch=arm64 signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release; echo $VERSION_CODENAME) stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list
sudo apt-get update && sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo usermod -aG docker ubuntu && newgrp docker
docker run --rm hello-world && docker compose version
```

## 7. Get the code and configure

```bash
sudo mkdir -p /opt/flatsplit && sudo chown ubuntu: /opt/flatsplit && cd /opt/flatsplit
git clone <your-repo-url> .          # or: (laptop) rsync -a --exclude .venv --exclude data ./ ubuntu@<ip>:/opt/flatsplit/
cp .env.example .env && chmod 600 .env
nano .env                            # DOMAIN, ACME_EMAIL, PUBLIC_URL, INBOUND_*, SMTP_*, backup keys
```

Generate secrets: `openssl rand -hex 24` (INBOUND_SECRET), `rclone obscure '<passphrase>'` for the crypt
passwords (run rclone in a container if it is not installed: `docker run --rm rclone/rclone obscure '<pass>'`).
Set `BACKUP_PASSPHRASE` (at least 20 characters, e.g. `openssl rand -base64 30`): backups refuse to run
without it. Keep it in your password manager: without it the backups cannot be read.
The backup archive does not hold the SMS HMAC key or `google_client.json`: keep a separate off-VM copy of both.

## 8. DNS on Cloudflare

1. DNS > Add record: `A  flatsplit  <public-ip>`, Proxy status **Proxied** (orange cloud).
2. SSL/TLS > Overview: **Full (strict)**. Edge Certificates: Always Use HTTPS on, minimum TLS 1.2.
3. Inbound mail (P1): Email > Email Routing on `in.flatsplit.example.com` (or the apex), add a catch-all rule
   "Send to a Worker" pointing at `deploy/cf-email-worker.js` with vars `FLATSPLIT_URL` and secret `INBOUND_SECRET`.
   Optional var `AUTHSERV_ID` (default `mx.cloudflare.net`).
   - **Signed requests.** The worker signs every POST with HMAC-SHA256(`INBOUND_SECRET`) over a timestamp,
     a random nonce, the path, the SMTP envelope sender, Cloudflare's SPF/DKIM/DMARC verdict and the SHA-256 of the
     raw mail (headers `X-FS-Timestamp`, `X-FS-Nonce`, `X-FS-Envelope-From`, `X-FS-Auth`, `X-FS-Signature`). The server
     refuses a bad signature (401), a timestamp more than `INBOUND_SIG_MAX_SKEW` seconds off (default 300, so keep the
     VM clock on NTP) and any nonce it has already seen (409). The old `X-Inbound-Secret` header alone is no longer
     accepted: deploy the new worker and the new server together, with the same `INBOUND_SECRET`.
   - **Who may book money.** A bank alert is booked only when Cloudflare's verdict shows a DKIM, DMARC or SPF pass for
     a domain on that bank's allowlist (`app/ingest_guard.py` `BANK_SENDERS`; add domains with
     `INBOUND_BANK_DOMAINS="bank:domain1,domain2;bank2:domain3"` in `.env`). So households should forward bank alerts
     with a mail filter (auto-forward keeps the bank's DKIM signature), not by hand: a hand-forwarded bank alert, any
     mail without a passing verdict, and hand-forwards from an address that is not a household member are stored as
     "unverified" (`emails.status` and `inbound_queue.status = 'unverified'`, payload kept) and never auto-booked.
   - **Check after deploying.** Send a test mail to the household address, then look at `emails.auth` for that row
     (the verified domains) or the raw headers: the verdict must come from an `Authentication-Results` or
     `ARC-Authentication-Results` header with authserv-id `mx.cloudflare.net` **above** the first `Received:` line
     (the worker ignores anything below it, where a sender could plant one). If `emails.auth` reads `none` for
     genuine signed mail, set `AUTHSERV_ID` to the authserv-id Cloudflare actually uses.
   - **Dedup.** Mail is deduplicated per household on its RFC Message-ID (a content hash when it has none),
     so the same mail through two Gmail accounts, or through Gmail and forwarding, is booked once; repeated bank
     alerts (same bank, amount and UTR/reference, or same card within 2 minutes) are caught before extraction. The
     schema migration runs on start (`db.init`) and never deletes or re-statuses existing rows.

## 9. Start

Prerequisite: the Cloudflare-only 80/443 lock in the OCI Security List (step 1.4) is in place. Do not run the
command below without it.

```bash
cd /opt/flatsplit
docker compose up -d --build              # web, worker, caddy, backup (no LLM)
docker compose ps && docker compose logs --tail=50 web
make setup-token                          # prints the one-time first-run setup token
```

Open `https://flatsplit.example.com`, enter the setup token, create the owner account. The token stops working
once the first account exists.

With the local model (about 2 GB download, 2.5 to 4 GB RAM):

```bash
make model                                # downloads qwen2.5-3b-instruct-q4_k_m.gguf into ./models
docker compose --profile llm up -d
docker compose exec llm curl -fsS http://127.0.0.1:8080/health
```

Benchmark once on the VM before relying on it:
`docker run --rm -v $PWD/models:/models --entrypoint /app/llama-bench ghcr.io/ggml-org/llama.cpp:full -m /models/qwen2.5-3b-instruct-q4_k_m.gguf -t 2 -p 512 -n 128`.

## 10. Backups and a restore drill

```bash
make backup                               # snapshot all DBs, encrypt, upload to OCI (BACKUP_REMOTE)
docker compose run --rm backup rclone ls ocicrypt:      # see the archives (names decrypted locally)
make restore-drill                        # decrypt the newest archive into /tmp/restore and integrity-check it
```

Archives are `flatsplit-<stamp>.tar.gz.enc` in `/data/backups`, always encrypted with `BACKUP_PASSPHRASE`
(chunked AES-256-GCM, scrypt N=2^17; format in `app/backup.py`) before they touch the disk, and again by the
rclone crypt remote on upload. The plaintext DB snapshots live only in a 0700 temp dir under `/data` for the
length of the run. Restore checks every chunk: a wrong passphrase, a truncated file or a tampered file stops
with a clear error and writes nothing; restored DBs are mode 0600. Older plaintext `flatsplit-*.tar.gz` files
are deleted at the next run; old-format `.enc` archives still restore.

The `backup` service repeats every `BACKUP_INTERVAL_S` and prunes archives older than `BACKUP_KEEP_DAYS`. Also
take an OCI boot-volume backup monthly (5 free).

## 11. Updates

```bash
cd /opt/flatsplit && git pull
docker compose build --pull && docker compose up -d
docker image prune -f
```

## 12. Checks after every deploy

- `curl -fsS https://flatsplit.example.com/healthz` prints `ok`.
- Log in, add a flatmate, forward a receipt to the household address, see it in Expenses.
- `docker stats --no-stream` stays under the memory limits; `df -h` under 70 percent.
- Uptime Kuma (on a micro VM) probes `/healthz` and certificate expiry.
