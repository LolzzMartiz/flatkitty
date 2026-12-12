"""Logging setup: stdlib logging, one place.

SaaS mode (or FLATSPLIT_LOG_FORMAT=json): JSON lines on stdout (Docker collects them), plus an optional rotating file
when FLATSPLIT_LOG_FILE=1 (created 0600 in LOG_DIR). Single mode: plain text on stderr.
Every record carries `tenant` (the current household id, or null). A filter masks OTP codes, bearer tokens and
anything after "body=" so an email body or one-time code can't reach a log line even if a caller passes one by mistake.
Callers should still never log bodies or codes.
"""
import json
import logging
import logging.handlers
import os
import re
import sys
from datetime import datetime, timezone

from . import config

_REDACT = [
    (re.compile(r"(?i)\b(otp|code|pin|passcode|password|token|secret)(\s*[=:]\s*|\s+is\s+)\S+"), r"\1\2[redacted]"),
    (re.compile(r"(?i)\bbearer\s+\S+"), "Bearer [redacted]"),
    (re.compile(r"(?is)\b(body|text|html)=.*"), r"\1=[redacted]"),
    (re.compile(r"(?<!\d)\d{6}(?!\d)"), "[6-digit]"),
]


def scrub(s: str) -> str:
    for rx, rep in _REDACT:
        s = rx.sub(rep, s)
    return s


class TenantFilter(logging.Filter):
    def filter(self, record):
        from . import tenancy
        record.tenant = tenancy.current()
        record.msg = scrub(record.getMessage())
        record.args = ()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record):
        d = {"ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
             "level": record.levelname, "logger": record.name, "tenant": getattr(record, "tenant", None),
             "msg": record.getMessage()}
        if record.exc_info:
            d["exc"] = scrub(self.formatException(record.exc_info))
        return json.dumps(d, ensure_ascii=False)


def _file_handler(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    os.close(fd)
    os.chmod(path, 0o600)
    h = logging.handlers.RotatingFileHandler(path, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
    return h


def setup(name="app", level=None):
    """Idempotent: safe to call from every entry point."""
    root = logging.getLogger()
    if getattr(root, "_flatsplit_logging", False):
        return root
    fmt_json = config.env("LOG_FORMAT", "json" if config.MODE == "saas" else "text") == "json"
    root.setLevel((level or config.env("LOG_LEVEL", "INFO")).upper())
    handlers = [logging.StreamHandler(sys.stdout if fmt_json else sys.stderr)]
    if config.env("LOG_FILE", "0") in ("1", "true", "yes"):
        handlers.append(_file_handler(config.LOG_DIR / f"{name}.log"))
    f = JsonFormatter() if fmt_json else logging.Formatter("%(asctime)s %(levelname)s [%(tenant)s] %(name)s: %(message)s")
    for h in handlers:
        h.setFormatter(f)
        h.addFilter(TenantFilter())
        root.addHandler(h)
    root._flatsplit_logging = True
    return root
