"""One alert channel. Env: ALERT_WEBHOOK_URL (POST JSON {"text": ...}, works for ntfy/Slack/Discord-style
hooks) and/or ALERT_EMAIL_TO (sent through app/mailer.py). send() is rate-limited per key (ALERT_COOLDOWN_S, default
6 h) and never raises. Checks: stuck queue, failed backup, disk over 85%."""
import json
import logging
import urllib.request

from . import config, opsstate

log = logging.getLogger("flatsplit.alerts")


def _post(url, text):
    req = urllib.request.Request(url, data=json.dumps({"text": text}).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req, timeout=10).close()


def send(key, text, post=None, mail=None):
    """Returns True if an alert was delivered through at least one channel."""
    url, to = config.env("ALERT_WEBHOOK_URL", ""), config.env("ALERT_EMAIL_TO", "")
    log.warning("ALERT %s: %s", key, text)
    if not (url or to):
        return False
    try:
        if not opsstate.should_alert(key, float(config.env("ALERT_COOLDOWN_S", "21600"))):
            return False
    except Exception:
        pass
    sent = False
    if url:
        try:
            (post or _post)(url, text)
            sent = True
        except Exception as e:
            log.error("alert webhook failed: %s", type(e).__name__)
    if to:
        try:
            if mail is None:
                from . import mailer
                mail = mailer.send
            mail(to, "FlatSplit alert", text)
            sent = True
        except Exception as e:
            log.error("alert email failed: %s", type(e).__name__)
    return sent


def check_and_alert(**kw):
    """Run the health checks and alert on the conditions. Returns the list of alert keys fired."""
    from . import health
    c = health.checks()["checks"]
    fired = []
    if c["queue"].get("stuck"):
        fired.append("queue-stuck")
        send("queue-stuck", f"FlatSplit: oldest queued mail is {c['queue']['oldest_age_s'] // 60} min old", **kw)
    if c["disk"].get("over_limit"):
        fired.append("disk-full")
        send("disk-full", f"FlatSplit: disk {c['disk']['used_pct']}% used", **kw)
    if c["backup"].get("stale"):
        fired.append("backup-stale")
        send("backup-stale", "FlatSplit: no recent successful backup", **kw)
    return fired
