"""Background worker (replaces the two macOS launch agents, K03). One process, one job at a time (K04):

- every WORKER_POLL_S: for each household in turn, read up to WORKER_BATCH queued forwarded emails with the local
  model (round-robin, so one household's import can't starve the others);
- every SYNC_INTERVAL_S, only with FEATURE_GMAIL=1: the Gmail sync of each household;
- every LIFECYCLE_SWEEP_S (daily): lifecycle.sweep() per household, so a refund that is not back by its expected
  date turns refund_overdue (flag refund_not_received) even when no new mail arrives.

  python -m app.worker [--once]
"""
import argparse
import logging
import signal
import time

from . import alerts, config, db, inbound, ledger, lifecycle, logs, migrate, opsstate, tenancy

log = logging.getLogger("flatsplit.worker")
POLL_S = float(config.env("WORKER_POLL_S", "15"))
BATCH = int(config.env("WORKER_BATCH", "5"))
SYNC_INTERVAL_S = float(config.env("SYNC_INTERVAL_S", "1800"))
SWEEP_INTERVAL_S = float(config.env("LIFECYCLE_SWEEP_S", "86400"))
_stop = False


def _say(s):
    log.info("%s", s)


def sweep_due(tid, last_sweep, say=_say):
    """Run the daily lifecycle sweep for the current tenant when due. Returns the overdue lifecycle ids or None."""
    if time.monotonic() - last_sweep.get(tid, -1e18) < SWEEP_INTERVAL_S:
        return None
    last_sweep[tid] = time.monotonic()
    try:
        with db.tx() as con:
            overdue = lifecycle.sweep(con)
        if overdue:
            say(f"{tid}: {len(overdue)} refund(s) overdue")
        return overdue
    except Exception as e:  # one tenant's trouble never stops the others
        say(f"{tid}: lifecycle sweep failed: {type(e).__name__}: {e}")
        return None


def one_pass(last_sync=None, say=_say, last_sweep=None):
    """One round over every tenant. Returns the number of emails read."""
    n = 0
    last_sync = last_sync if last_sync is not None else {}
    last_sweep = last_sweep if last_sweep is not None else {}
    for tid in migrate.active_tenant_ids():
        with tenancy.use(tid):
            try:
                n += inbound.drain_queue(max_items=BATCH, log=say)
            except Exception as e:  # one tenant's trouble never stops the others
                say(f"{tid}: queue failed: {type(e).__name__}: {e}")
            if config.FEATURE_GMAIL and time.monotonic() - last_sync.get(tid, -1e9) >= SYNC_INTERVAL_S:
                last_sync[tid] = time.monotonic()
                try:
                    from . import sync
                    sync.run(trigger="interval", log=say)
                except Exception as e:
                    say(f"{tid}: sync failed: {type(e).__name__}: {e}")
            sweep_due(tid, last_sweep, say)
    return n


def housekeeping(say=_say):
    """After every pass: write the heartbeat (the compose healthcheck and /readyz read it), then alert on a stuck
    queue, a stale backup or a full disk (rate-limited, see app/alerts.py). Never raises."""
    try:
        opsstate.beat("worker")
        alerts.check_and_alert()
    except Exception as e:
        say(f"housekeeping failed: {type(e).__name__}: {e}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    logs.setup("worker")
    migrate.migrate_all()  # isolated per tenant: a broken one is marked degraded and skipped

    def stop(*_):
        global _stop
        _stop = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    last, swept = {}, {}
    _say(f"started (poll {POLL_S:.0f}s, batch {BATCH}, gmail {'on' if config.FEATURE_GMAIL else 'off'})")
    while not _stop:
        one_pass(last, last_sweep=swept)
        housekeeping()
        if a.once:
            break
        for _ in range(int(POLL_S * 10)):
            if _stop:
                break
            time.sleep(0.1)
    _say("stopped")


if __name__ == "__main__":
    main()
