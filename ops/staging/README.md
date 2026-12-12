# Staging harness (a staging VM, compose project `fsstaging`)

A throw-away copy of the SaaS stack plus a dummy mail/SMS replayer, so deployment behaviour can be proved without
touching production. Synthetic data only: fake names, amounts, refs; nothing comes from real mailboxes.

## Layout on the VM
- `/srv/flatsplit-staging/release`  repo checkout (`git archive <sha>`), `.env` -> `../.env` (0600, fresh secrets via openssl)
- `/srv/flatsplit-staging/data` and `/backups`  bind mounts (owned by uid 10001); NOT `/srv/flatsplit-backups` (prod pull target)
- web published on `127.0.0.1:18000` only. No caddy, no tunnel, no public port.
- extra .env keys vs production: `PUBLIC=0` (plain-http cookies), `INBOUND_PER_HOUR`, `QUOTA_MAILS_PER_DAY`, `QUOTA_BYTES_PER_DAY`
  raised so the load test is not stopped by per-household quotas; auth/SMS rate limits stay at production defaults.

## Bring up
    # image from the prod VM (tag = the pushed sha12), loaded over a pipe
    ssh $PROD_HOST 'docker save flatsplit:<sha> flatsplit-backup:<sha> | gzip -1' | ssh $STAGING_HOST 'gunzip | docker load'
    git archive <sha> | ssh $STAGING_HOST 'tar -x -C /srv/flatsplit-staging/release'   # plus ops/staging/ from the branch
    # in /srv/flatsplit-staging/release, STAGING_TAG=<sha> in ../.env:
    docker compose -p fsstaging -f docker-compose.yml -f docker-compose.micro.yml -f ops/staging/docker-compose.staging.yml \
        up -d web worker backup
    # stop, keep volumes:  ... down      (never use -v unless you want to lose staging data)

## replay.py (dummy relay)
    python3 ops/staging/replay.py gen  --households 3 --n 50 --out /tmp/fx     # .eml + .sms.json + manifest.json
    INBOUND_SECRET=... python3 ops/staging/replay.py send --target http://127.0.0.1:18000 --config hh.json --n 50 --rate 5 --dup
    python3 ops/staging/replay.py sample --out ops/staging/fixtures/sample      # regenerate the committed samples
Mails are signed exactly like deploy/cf-email-worker.js (X-FS-* HMAC headers, nonce, relay Authentication-Results), so bank
alerts pass the ingest guard. Kinds: HDFC card, SBI card, HDFC UPI, Zomato / Domino's / EatSure orders, SBI UPI texts (HMAC
`X-Signature`). Output: per-status counts, p50/p95/p99/max latency, throughput; `--verbose` prints every request.
`fixtures/sample/` is a committed example set (1 household, 12 mails, 3 SMS); the scenarios generate their own.

## scenarios (a-g)
    ops/staging/scenarios.sh --reset            # wipes staging data, first-run setup, then all scenarios
    ops/staging/scenarios.sh e                  # a single scenario
a setup/login/logout/rate limit - b 3 households x ~50 mails + cross-household isolation + relay signature checks -
c duplicate replay, order mail + card alert dedup - d SMS HMAC/replay - e 25 users + 5 mails/s for 2 min, docker stats peaks -
f container restarts under load - g encrypted backup, restore into a scratch container, row-count comparison.
The load generator runs on the same 2-vCPU VM as the app, so latencies are pessimistic. Households B and C are created
by a test-only `docker exec` (MAIL_BACKEND=log sends no codes). The scenarios refuse to run against anything but 127.0.0.1:18000.
