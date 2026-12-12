"""SQLite schema and connection helper. Money is stored in paise (integers) to avoid float drift."""
import os
import functools
import sqlite3
from contextlib import contextmanager

from . import config, tenancy

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS people(
    id INTEGER PRIMARY KEY, name TEXT UNIQUE, is_owner INT DEFAULT 0,
    pin_hash TEXT, color TEXT, active INT DEFAULT 1);
CREATE TABLE IF NOT EXISTS sessions(
    token TEXT PRIMARY KEY, person_id INT, created TEXT, expires TEXT);
CREATE TABLE IF NOT EXISTS login_failures(person_id INT, at TEXT);
CREATE TABLE IF NOT EXISTS accounts(
    email TEXT PRIMARY KEY, label TEXT, last_internal_ms INT DEFAULT 0,
    last_sync TEXT, status TEXT DEFAULT 'ok', status_detail TEXT);
CREATE TABLE IF NOT EXISTS emails(
    msg_id TEXT PRIMARY KEY, account TEXT, received_at TEXT, sender TEXT, subject TEXT,
    status TEXT, parser TEXT, detail TEXT, processed_at TEXT);
CREATE TABLE IF NOT EXISTS expenses(
    id INTEGER PRIMARY KEY, msg_id TEXT, account TEXT, source TEXT,  -- source: email | manual
    kind TEXT,                    -- invoice | payment_alert | manual
    merchant TEXT, category TEXT, occurred_at TEXT, total INT,
    status TEXT,                  -- unassigned | assigned | ignored | linked | review | merged
    linked_to INT, note TEXT, payment_method TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS parts(
    id INTEGER PRIMARY KEY, expense_id INT, label TEXT, amount INT, subtotal INT,
    items_json TEXT, position INT);
CREATE TABLE IF NOT EXISTS allocations(
    part_id INT, person_id INT, amount INT, PRIMARY KEY(part_id, person_id));
CREATE TABLE IF NOT EXISTS payments(
    id INTEGER PRIMARY KEY, person_id INT, amount INT, paid_on TEXT, note TEXT, created_at TEXT);
-- Lane M (D9): who changed which money row, when, and what it was before/after (JSON). Written by every money edit
-- and delete, so a flatmate can see why their balance moved after they had settled.
CREATE TABLE IF NOT EXISTS changes(
    id INTEGER PRIMARY KEY, at TEXT, person_id INT, entity TEXT, entity_id INT, action TEXT,
    before TEXT, after TEXT);
CREATE INDEX IF NOT EXISTS ix_changes_entity ON changes(entity, entity_id);
CREATE TABLE IF NOT EXISTS sync_runs(
    id INTEGER PRIMARY KEY, started TEXT, finished TEXT, trigger TEXT,
    fetched INT, created INT, failed INT, error TEXT);
-- Nebula: the owner's personal money map. Spends mirror an expense (expense_id; amount/date/merchant are read
-- from it, so edits stay in sync). Money in, self-transfers and card-bill payments only live here.
CREATE TABLE IF NOT EXISTS txns(
    id INTEGER PRIMARY KEY, msg_id TEXT, account TEXT, expense_id INT, direction TEXT,  -- out | in
    merchant TEXT, merchant_key TEXT, category TEXT, category_source TEXT,  -- you | manual | ai | memory | rule | flat
    occurred_at TEXT, amount INT, method TEXT, instrument TEXT, summary TEXT, note TEXT,
    status TEXT DEFAULT 'ok',     -- ok | excluded | duplicate
    linked_to INT, person_id INT, payment_id INT, source TEXT, created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS merchants(  -- what Nebula has learned about a payee, per direction ("out:raja idli centre")
    key TEXT PRIMARY KEY, display TEXT, category TEXT, source TEXT, is_person INT, person_id INT,
    seen INT DEFAULT 0, updated_at TEXT);
-- Questions the importer could not settle itself (app/questions.py): asked of the household owner, answers become learned rules.
CREATE TABLE IF NOT EXISTS questions(
    id INTEGER PRIMARY KEY, kind TEXT, dedupe_key TEXT, status TEXT DEFAULT 'open',  -- open | answered | dismissed
    title TEXT, detail TEXT, items TEXT, options TEXT, suggested TEXT, answer TEXT,
    created_at TEXT, answered_at TEXT, updated_at TEXT);
CREATE INDEX IF NOT EXISTS ix_questions_status ON questions(status, dedupe_key);
CREATE INDEX IF NOT EXISTS ix_txn_date ON txns(occurred_at);
CREATE INDEX IF NOT EXISTS ix_txn_exp ON txns(expense_id);
CREATE INDEX IF NOT EXISTS ix_txn_msg ON txns(msg_id);
CREATE INDEX IF NOT EXISTS ix_exp_status ON expenses(status);
CREATE INDEX IF NOT EXISTS ix_exp_date ON expenses(occurred_at);
CREATE INDEX IF NOT EXISTS ix_parts_exp ON parts(expense_id);
-- Recurring payments & subscriptions (see app/recurring.py). Amounts in paise, dates YYYY-MM-DD.
CREATE TABLE IF NOT EXISTS recurring(
    id INTEGER PRIMARY KEY, name TEXT, kind TEXT, category TEXT, status TEXT, source TEXT, confidence TEXT,
    cadence TEXT DEFAULT 'monthly', every_days INT, due_day INT, due_window_end INT, next_due TEXT,
    amount INT, amount_tolerance INT, pay_method TEXT, instrument TEXT, ref TEXT,
    started_on TEXT, ends_on TEXT, note TEXT, warning TEXT, remind_days INT DEFAULT 3,
    created_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS recurring_payees(
    recurring_id INT, merchant_key TEXT, label TEXT, active INT DEFAULT 1, since TEXT, until TEXT,
    PRIMARY KEY(recurring_id, merchant_key));
CREATE TABLE IF NOT EXISTS recurring_cycles(
    id INTEGER PRIMARY KEY, recurring_id INT, due_on TEXT, amount INT, min_due INT, status TEXT,
    paid_txn INT, paid_on TEXT, paid_amount INT, source_msg TEXT, note TEXT,
    UNIQUE(recurring_id, due_on));
CREATE TABLE IF NOT EXISTS recurring_signals(
    msg_id TEXT, recurring_id INT, kind TEXT, ref TEXT, amount INT, due_on TEXT, detail TEXT, at TEXT,
    PRIMARY KEY(msg_id, kind));
-- SaaS: forwarded emails waiting for the local model (app/inbound.py); the worker drains it.
CREATE TABLE IF NOT EXISTS inbound_queue(
    msg_id TEXT PRIMARY KEY, payload TEXT, received_at TEXT, status TEXT, attempts INT DEFAULT 0, detail TEXT);
CREATE INDEX IF NOT EXISTS ix_rec_cycles ON recurring_cycles(recurring_id, due_on);
CREATE INDEX IF NOT EXISTS ix_rec_signals ON recurring_signals(recurring_id);
-- SBI UPI text messages from the phone (app/sms.py): parsed fields + raw text of matching messages only.
CREATE TABLE IF NOT EXISTS sms_messages(
    id INTEGER PRIMARY KEY, dedup_key TEXT UNIQUE, sender TEXT, raw_text TEXT, kind TEXT, direction TEXT,
    amount INT, occurred_at TEXT, counterparty TEXT, account_last4 TEXT, refno TEXT, expense_id INT, txn_id INT,
    created_at TEXT);
"""
# Indexes on columns added by MIGRATIONS (created after the columns exist).
LATE_INDEXES = """
CREATE INDEX IF NOT EXISTS ix_exp_linked ON expenses(linked_to, status);
CREATE INDEX IF NOT EXISTS ix_exp_ref ON expenses(ref);
CREATE INDEX IF NOT EXISTS ix_txn_recurring ON txns(recurring_id);
-- Ingest integrity (app/ingest_guard.py). The UNIQUE index is per tenant (one database per household).
-- Any duplicate dedup_key left by an interrupted run is cleared first (only the key, never the row), so creating
-- the index can never fail on an existing database.
UPDATE emails SET dedup_key=NULL WHERE dedup_key IS NOT NULL AND rowid NOT IN
    (SELECT MIN(rowid) FROM emails WHERE dedup_key IS NOT NULL GROUP BY dedup_key);
CREATE UNIQUE INDEX IF NOT EXISTS ux_emails_dedup ON emails(dedup_key) WHERE dedup_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_emails_chash ON emails(content_hash);
CREATE INDEX IF NOT EXISTS ix_emails_alert_ref ON emails(alert_ref_key);
CREATE INDEX IF NOT EXISTS ix_emails_alert_card ON emails(alert_card_key);
-- Lane M (D10): a client-generated key makes a retried payment or manual expense return the first result.
CREATE UNIQUE INDEX IF NOT EXISTS ux_payments_key ON payments(client_key) WHERE client_key IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS ux_expenses_key ON expenses(client_key) WHERE client_key IS NOT NULL;
"""

_SYNC = config.env("SQLITE_SYNCHRONOUS", "NORMAL").upper()
if _SYNC not in ("OFF", "NORMAL", "FULL", "EXTRA"):
    _SYNC = "NORMAL"


def connect():
    tid = tenancy.current()
    if tid is not None and tenancy.is_deleted(tid):
        raise tenancy.NoTenant("this household was deleted")  # never re-create a purged tenant database
    path = config.DB_PATH  # follows the current tenant (app/tenancy.py); raises NoTenant outside one in SaaS mode
    try:  # the directory almost always exists: create it only when the open fails (saves a mkdir syscall per request)
        con = sqlite3.connect(path, timeout=30)
    except sqlite3.OperationalError:
        path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(path, timeout=30)
    con.row_factory = sqlite3.Row
    # Per-connection tuning (perf lane). WAL itself is persistent in the file (set in SCHEMA). synchronous=NORMAL is
    # crash-safe in WAL (a power cut can lose the last commits, never corrupt the file); FULL = old behaviour.
    con.execute("PRAGMA foreign_keys=ON")
    con.execute(f"PRAGMA synchronous={_SYNC}")
    con.execute("PRAGMA temp_store=MEMORY")
    con.execute("PRAGMA cache_size=-4096")      # 4 MB page cache per connection (default 2 MB), freed on close
    return con


@contextmanager
def tx():
    con = connect()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def on_key_race(replay):
    """Decorator for a handler that inserts a row under a client_key (D10). If a retry races the first request, the
    unique index raises IntegrityError after both selects missed: call replay(*args, **kwargs) (which re-selects by
    key and returns the existing row) instead of surfacing a 500. replay returns None when nothing matches, and the
    original error is re-raised."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            try:
                return fn(*a, **kw)
            except sqlite3.IntegrityError:
                out = replay(*a, **kw)
                if out is None:
                    raise
                return out
        return wrapper
    return deco


MIGRATIONS = {  # columns added after the first release: table -> [(column, type)]
    "sync_runs": [("total", "INT"), ("already", "INT"), ("ignored", "INT"), ("amount", "INT"),
                  ("range_from", "TEXT"), ("range_to", "TEXT"), ("phase", "TEXT")],
    "emails": [("amount", "INT"), ("merchant", "TEXT"), ("expense_id", "INT"), ("attachments", "TEXT"),
               ("has_attachments", "INT"), ("attempts", "INT"),  # attempts: failed reads so far (retry with backoff)
               # (app/ingest_guard.py): normalised RFC Message-ID, the per-tenant UNIQUE dedup key,
               # the content hash, bank-alert twin keys, the receive time in ms, and the trust verdict
               ("rfc_msgid", "TEXT"), ("dedup_key", "TEXT"), ("content_hash", "TEXT"), ("alert_ref_key", "TEXT"),
               ("alert_card_key", "TEXT"), ("internal_ms", "INT"), ("auth", "TEXT")],
    "expenses": [("paid_by", "INT"),  # NULL = the owner paid; a flatmate's id when they fronted it
                 ("ref", "TEXT"),     # order / booking / trip id read from the email, to spot copies of one order
                 ("client_key", "TEXT"),   # D10 idempotency key of a manual expense (unique per tenant)
                 ("currency", "TEXT"), ("fx_minor", "INT"),  # foreign card alert: its currency and amount (minor units)
                 ("approx", "INT DEFAULT 0"),                # 1 = total is an estimate in rupees until the owner confirms
                 ("question_id", "INT"),                     # set when held back by a question (0 = by a learned rule)
                 ("created_by", "INT"),
                 ("approved_snapshot", "TEXT")],             # JSON of the approved version while a member's re-edit is pending                     # the person who added a manual expense (NULL = owner/imports)
    # to_person (D1): who received the payment; NULL = the owner. client_key: D10 idempotency key.
    "payments": [("to_person", "INT"), ("client_key", "TEXT")],
    "people": [("guest", "INT DEFAULT 0"),   # one-off person added on an order; no login, not on every card
               ("email", "TEXT")],             # SaaS: a flatmate's login email (links to control.users)
    # paid_by: a flatmate who paid for just this cart (e.g. their own add-on order)
    # merged_from: the original cart a combined order copied, so Separate can hand splits back
    "parts": [("paid_by", "INT"), ("merged_from", "INT")],
    "txns": [("recurring_id", "INT"),  # the recurring item this payment was matched to (app/recurring.py)
             ("payee", "TEXT"),        # payee identity: full VPA, 'upi:<acct>', or a mandate's payee name
             ("mandate_ref", "TEXT"),  # NACH/ECS/e-mandate UMRN or mandate reference (matched by recurring)
             ("note_user", "INT DEFAULT 0")],  # 1 = the owner typed this note (a reprocess keeps it); system notes stay 0
    "recurring": [("seen", "INT DEFAULT 0"),  # 0 = show the "New" chip until the owner opens the item once
                  ("share_pct", "INT")],      # the owner's share of a shared bill such as rent, 1-100 (NULL = all)
    # opened_on: card statement date (payments count from here); estimated: 1 = due date guessed, no statement yet
    "recurring_cycles": [("opened_on", "TEXT"), ("estimated", "INT DEFAULT 0")],
    "recurring_signals": [("amount_rank", "INT")],  # how trustworthy the amount is (4 stated … 1 computed)
}


def _private_files():
    """The DB holds session hashes, PIN hashes and every transaction: owner-only on disk."""
    try:
        os.chmod(config.DB_PATH.parent, 0o700)
        for suffix in ("", "-wal", "-shm"):
            f = config.DB_PATH.with_name(config.DB_PATH.name + suffix)
            if f.exists():
                os.chmod(f, 0o600)
    except OSError:
        pass


def _once(con, key, fn):
    """Run a one-time data fix, remembered in settings, inside init's transaction."""
    if con.execute("SELECT 1 FROM settings WHERE key=?", (key,)).fetchone():
        return
    fn(con)
    con.execute("INSERT INTO settings VALUES(?, ?)", (key, "done"))


def _zone_suffix():
    from zoneinfo import ZoneInfo
    z = __import__("datetime").datetime.now(ZoneInfo(config.APP_TZ_NAME)).strftime("%z")  # +0530
    return z[:3] + ":" + z[3:]


def _data_fixes(con):
    from . import brain, money  # late import: they use db
    # Dates saved without a zone (the Edit sheet used to send '2026-10-28T23:21:00') crash comparisons with email
    # dates. Store them like email dates: local time with its zone, to the minute. Idempotent.
    for table in ("expenses", "txns"):
        con.execute(f"UPDATE {table} SET occurred_at=substr(occurred_at,1,16)||? WHERE length(occurred_at)=19"
                    f" AND substr(occurred_at,11,1)='T' AND occurred_at NOT LIKE '%+%' AND substr(occurred_at,17,1)=':'",
                    (_zone_suffix(),))
    # Session tokens are stored hashed from now on; old plaintext rows can't be matched, so everyone logs in once.
    _once(con, "fix_sessions_hashed_v1", lambda c: c.execute("DELETE FROM sessions"))
    _once(con, "fix_memory_priority_v1", brain.fix_memory)
    _once(con, "fix_generic_payee_keys_v1", brain.fix_generic_keys)
    money.fix_same_sender_duplicates(con)
    from . import ingest_guard
    _once(con, "fix_ingest_dedup_backfill_v1", ingest_guard.backfill)
    _once(con, "fix_local_zone_dates_v1", _fix_foreign_zones)
    _once(con, "fix_note_user_backfill_v1", money.backfill_note_user)


def _fix_foreign_zones(con):
    """Month totals bucket rows by the text of occurred_at, so a date stored with another zone ('...T19:00+00:00' is
    00:30 on the next day in India) lands in the wrong day or month. Rewrite such dates in local time, once."""
    from . import ledger
    from datetime import datetime
    for table in ("expenses", "txns"):
        for rid, at in con.execute(f"SELECT id, occurred_at FROM {table} WHERE occurred_at LIKE '%T%'").fetchall():
            try:
                d = datetime.fromisoformat(at)
            except (TypeError, ValueError):
                continue
            if d.tzinfo and d.utcoffset() != d.astimezone(ledger.local_tz()).utcoffset():
                con.execute(f"UPDATE {table} SET occurred_at=? WHERE id=?", (ledger.norm_at(at), rid))


def apply_schema(con):
    """Tables, added columns and late indexes. Idempotent: safe on every start and on an empty test database."""
    con.executescript(SCHEMA)
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, typ in cols:
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
    con.executescript(LATE_INDEXES)
    from . import lifecycle  # transaction lifecycles (booking -> cancel -> refund); no app imports, no cycle
    con.executescript(lifecycle.SCHEMA)


def init(owner_name=None, owner_email=None):
    """Create or upgrade the current tenant's database. No household is seeded (F02): the owner row is created from
    signup (owner_name), and flatmates are added in Setup. The legacy single-file mode gets a neutral "Owner"."""
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with tx() as con:
        apply_schema(con)
        for k, v in config.DEFAULT_SETTINGS.items():
            con.execute("INSERT OR IGNORE INTO settings VALUES(?,?)", (k, v))
        has_owner = con.execute("SELECT 1 FROM people WHERE is_owner=1").fetchone()
        if not has_owner and (owner_name or config.MODE == "single"):
            con.execute("INSERT INTO people(name, is_owner, color, email) VALUES(?,?,?,?)",
                        (owner_name or "Owner", 1, config.DEFAULT_COLORS[0], owner_email))
        _data_fixes(con)
        from . import money  # late import: money uses db
        money.backfill(con)
    _private_files()


def setting(con, key):
    row = con.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else config.DEFAULT_SETTINGS.get(key)


def rupees_to_paise(x) -> int:
    return int(round(float(x) * 100))
