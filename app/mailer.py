"""Outgoing mail: login codes and invites. MAIL_BACKEND=log writes the mail to the logs (development and the
first days on the VM); smtp sends through SMTP_HOST with STARTTLS (any transactional mail provider)."""
import logging
import smtplib
from email.message import EmailMessage

from . import config

log = logging.getLogger("flatsplit.mail")
outbox = []  # the last few mails in log mode, for tests and the local smoke test


def send(to, subject, body):
    if config.MAIL_BACKEND == "smtp" and config.SMTP_HOST:
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = config.MAIL_FROM, to, subject
        m.set_content(body)
        with smtplib.SMTP(config.SMTP_HOST, config.SMTP_PORT, timeout=20) as s:
            s.starttls()
            if config.SMTP_USER:
                s.login(config.SMTP_USER, config.SMTP_PASSWORD)
            s.send_message(m)
        return "smtp"
    outbox.append({"to": to, "subject": subject, "body": body})
    del outbox[:-20]
    # Never log the body: it carries sign-in codes and reset links. Tests and dev read `outbox`.
    log.warning("MAIL (log backend) not sent: subject=%s (body kept in memory only)", subject)
    return "log"
