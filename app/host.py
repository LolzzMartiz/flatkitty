"""Platform adapters (K03). The single-user app was tied to macOS: an fcntl lock file, osascript notifications, a
trust bundle built from the System keychain and scutil/ipconfig for LAN links. Each is now a small pluggable
function whose default works on Linux and in containers; the macOS behaviour is kept behind an explicit setting.

- run_lock(name): LOCK_BACKEND=sqlite (default, a row in DATA_DIR/locks.sqlite, works across containers that share
  the data volume) or fcntl (a POSIX file lock, one host only).
- notify(title, body): NOTIFY_BACKEND=log (default) | webhook (POST to NOTIFY_WEBHOOK_URL, e.g. ntfy) | osascript.
- configure_trust_store(): CA_SOURCE=env (CA_BUNDLE path, for a corporate proxy) | macos-keychain.
- share_links(): PUBLIC_URL when set, else this host's outbound address.
"""
import json
import logging
import os
import socket
import sqlite3
import subprocess
import sys
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import config

log = logging.getLogger("flatsplit.host")
LOCK_TTL_S = int(os.environ.get("FLATSPLIT_LOCK_TTL_S", "3600"))  # a crashed holder's lock expires after this


# ---------- run lock ----------

def _locks_db():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DATA_DIR / "locks.sqlite", timeout=10, isolation_level=None)
    con.execute("CREATE TABLE IF NOT EXISTS locks(name TEXT PRIMARY KEY, holder TEXT, expires REAL)")
    return con


def _sqlite_acquire(name, holder):
    con = _locks_db()
    try:
        con.execute("BEGIN IMMEDIATE")
        con.execute("DELETE FROM locks WHERE name=? AND expires<?", (name, time.time()))
        cur = con.execute("INSERT OR IGNORE INTO locks VALUES(?,?,?)", (name, holder, time.time() + LOCK_TTL_S))
        con.execute("COMMIT")
        return cur.rowcount == 1
    finally:
        con.close()


def _sqlite_release(name, holder):
    con = _locks_db()
    try:
        con.execute("DELETE FROM locks WHERE name=? AND holder=?", (name, holder))
    finally:
        con.close()


def lock_held(name) -> bool:
    if config.LOCK_BACKEND == "fcntl":
        import fcntl
        path = Path(_lock_file(name))
        if not path.exists():
            return False
        with open(path, "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(f, fcntl.LOCK_UN)
                return False
            except BlockingIOError:
                return True
    con = _locks_db()
    try:
        return bool(con.execute("SELECT 1 FROM locks WHERE name=? AND expires>=?", (name, time.time())).fetchone())
    finally:
        con.close()


def _lock_file(name):
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    return config.DATA_DIR / (name.replace(":", "_").replace("/", "_") + ".lock")


@contextmanager
def run_lock(name):
    """Yields True when this caller holds the lock, False when someone else does (never blocks)."""
    if config.LOCK_BACKEND == "fcntl":
        import fcntl
        f = open(_lock_file(name), "w")
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            f.close()
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)
            f.close()
        return
    holder = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
    got = _sqlite_acquire(name, holder)
    try:
        yield got
    finally:
        if got:
            _sqlite_release(name, holder)


def tenant_lock_name(kind="sync"):
    from . import tenancy
    return f"{kind}:{tenancy.current() or 'single'}"


# ---------- notifications ----------

def notify(title, body, backend=None, runner=subprocess.run, post=None):
    backend = backend or config.NOTIFY_BACKEND
    if backend == "osascript" and sys.platform == "darwin":
        runner(["osascript", "-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)",
                "-e", "end run", title, body], capture_output=True, timeout=5, check=False)
        return "osascript"
    if backend == "webhook" and config.NOTIFY_WEBHOOK_URL:
        import requests
        (post or requests.post)(config.NOTIFY_WEBHOOK_URL, data=body.encode(), headers={"Title": title}, timeout=10)
        return "webhook"
    log.info("notify: %s: %s", title, body)
    return "log"


# ---------- TLS trust store ----------

def configure_trust_store():
    """CA_BUNDLE points requests/httplib2/ssl at a custom bundle (a corporate TLS proxy). CA_SOURCE=macos-keychain
    rebuilds one from certifi plus the macOS System keychain at each start (the old macOS behaviour)."""
    bundle = config.CA_BUNDLE
    if config.CA_SOURCE == "macos-keychain" and sys.platform == "darwin":
        bundle = _bundle_from_keychain() or bundle
    if not bundle:
        return None
    for var in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "HTTPLIB2_CA_CERTS"):
        os.environ.setdefault(var, str(bundle))
    try:
        import httplib2
        httplib2.CA_CERTS = os.environ["HTTPLIB2_CA_CERTS"]
    except (ImportError, RuntimeError):  # RuntimeError: httplib2 now loads lazily, so a bad bundle path is reported at Gmail use
        pass
    return bundle


def _bundle_from_keychain():
    try:
        import certifi
        extra = subprocess.run(["/usr/bin/security", "find-certificate", "-a", "-p", "/Library/Keychains/System.keychain"],
                               capture_output=True, text=True, timeout=10).stdout
        if "BEGIN CERTIFICATE" not in extra:
            return None
        config.SECRETS_DIR.mkdir(parents=True, exist_ok=True)
        out = config.SECRETS_DIR / "ca-bundle.pem"
        text = Path(certifi.where()).read_text() + "\n" + extra
        if not out.exists() or out.read_text() != text:
            out.write_text(text)
            out.chmod(0o600)
        return str(out)
    except Exception:
        return None


# ---------- share links ----------

def share_links(port):
    """Links a flatmate can open. On a server that is PUBLIC_URL; on a LAN box, the outbound interface address."""
    if config.PUBLIC_URL:
        return [config.PUBLIC_URL], ""
    ips = []
    try:  # the address of the interface that would reach the internet (no packet is sent)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        s.close()
        if not ip.startswith("127."):
            ips.append(f"http://{ip}:{port}")
    except OSError:
        pass
    return ips, ""


def dumps(obj):
    return json.dumps(obj, separators=(",", ":"))
