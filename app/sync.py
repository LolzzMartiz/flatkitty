"""Pull mail from every connected Gmail account and turn spends into expenses.

Two modes:
- regular sync: from the last checkpoint forward. Run by launchd on every network change and every
  30 minutes, and by the dashboard's "Sync now" button.
- import (backfill): any past date range, from the dashboard's "Import past emails". Emails already
  read are skipped, so re-running a range never double-counts.

A file lock makes overlapping runs exit immediately. Progress is written to the sync_runs row as it
goes, so the dashboard can show "Reading 37 / 120".

  python -m app.sync [--trigger manual|network|interval] [--force] [--from YYYY-MM-DD [--to YYYY-MM-DD]]
"""
import argparse
import gc
import logging
import socket
import sys
import time
import traceback
from datetime import datetime, timedelta

from . import ai, config, db, docs, extract, gmail_client, host, ingest_guard, ledger, lifecycle_wire, logs, money, questions

OVERLAP_MS = 24 * 3600 * 1000  # re-scan the last day each regular run; msg_id dedup makes it free
MAX_ATTEMPTS = 8               # a failed email is retried on later runs, waiting longer each time (10 min .. ~10 h)
MAX_BACKOFF_S = 1800           # after failed runs, the background sync waits up to 30 minutes between tries
# launchd's WatchPaths on /Library/Preferences/SystemConfiguration fires every ~2 minutes on macOS (Wi-Fi/VPN
# housekeeping), so a background run waits at least this long after the last run. StartInterval (30 min) still
# keeps mail fresh, and "Sync now" (manual, force) is never held back.
NETWORK_GAP_S = 600


def online():
    try:
        socket.create_connection(("gmail.googleapis.com", 443), timeout=4).close()
        return True
    except OSError:
        return False


def connected_accounts():
    if not config.TOKEN_DIR.exists():
        return []
    return sorted(p.stem for p in config.TOKEN_DIR.glob("*.json"))


def _day_ms(day: str) -> int:
    """Local midnight at the start of `day` (YYYY-MM-DD), in epoch ms."""
    return int(datetime.fromisoformat(day).astimezone().timestamp() * 1000)


def _observe_recurring(con, msg, rec, files, log):
    """Recurring payments read every email (mandates, statements, reminders) before it is stored or skipped. It never
    changes `rec`, and any failure, even importing the module, is logged and swallowed: it must not break the sync."""
    try:
        from . import recurring
        recurring.safe_observe(con, msg, rec, files=files, log=log)
    except Exception as e:
        log(f"recurring.observe skipped: {type(e).__name__}: {e}")


def _refresh_recurring(log):
    """After a run: pattern detection, payment matching, due dates and (opt-in) notifications. Never raises."""
    try:
        from . import recurring
        recurring.safe_refresh(log=log)
    except Exception as e:
        log(f"recurring.refresh skipped: {type(e).__name__}: {e}")


def _process(con, svc, email, mid, reader, floor_ms, stats, log):
    msg = None
    try:
        msg = gmail_client.get_message(svc, mid)
        if msg["internal_ms"] < floor_ms:
            # older than the start date: a retried error row stops being retried
            con.execute("UPDATE emails SET status='ignored', detail='before the start date' WHERE msg_id=? AND status='error'", (mid,))
            con.commit()
            return None
        files = lambda: docs.attachment_text(svc, msg)
        ingest(con, msg, mid, email, reader, files, stats, log)
        con.commit()
        return msg["internal_ms"]
    except Exception as e:  # keep going; failed messages are retried on later runs (see _retryable)
        stats["failed"] += 1
        con.rollback()
        # The AI reader being down isn't this email's fault: don't use up its tries.
        bump = 0 if (isinstance(reader, Exception) and e is reader) else 1
        when, sender, subject = ((extract._iso(msg["internal_ms"]), msg["sender"][:200], msg["subject"][:300])
                                 if msg else (None, None, None))
        con.execute("INSERT INTO emails(msg_id, account, status, detail, processed_at, received_at, sender, subject, attempts)"
                    " VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(msg_id) DO UPDATE SET status='error', detail=excluded.detail,"
                    " processed_at=excluded.processed_at, received_at=COALESCE(excluded.received_at, emails.received_at),"
                    " sender=COALESCE(excluded.sender, emails.sender), subject=COALESCE(excluded.subject, emails.subject),"
                    " attempts=COALESCE(emails.attempts,0)+?",
                    (mid, email, "error", f"{type(e).__name__}: {e}"[:300], ledger.now(), when, sender, subject, bump, bump))
        con.commit()
        log(f"{email}: {mid} failed: {e}")
        return None


def ingest(con, msg, mid, email, reader, files, stats, log):
    """Turn one fetched email into an expense, a personal-tracker record or a skip, and log it in `emails`. Shared by
    the Gmail sync and the inbound forwarding endpoint (app/inbound.py). Raises on transient errors; the caller
    rolls back and decides about retries. Returns the status written ('parsed' | 'review' | 'ignored' | 'duplicate' |
    'unverified'). Duplicates (same Message-ID, same content, or a twin bank alert) and mail that fails the sender
    authentication check (app/ingest_guard.py) are logged and never reach extraction or the ledger."""
    meta = ingest_guard.prepare(msg)
    dup = ingest_guard.find_duplicate(con, meta, mid)
    if dup:
        stats["ignored"] += 1
        _log_email(con, msg, mid, email, "duplicate", f"duplicate of {dup['msg_id']} ({dup['why']})", meta, keyed=False)
        return "duplicate"
    why = ingest_guard.untrusted(con, msg)
    if why:
        stats["ignored"] += 1
        _log_email(con, msg, mid, email, "unverified", why, meta, keyed=False)
        return "unverified"
    # A down AI reader is passed as the exception: extract() raises it for emails that need the AI, so they are
    # retried next run, while bank alerts and fixed-format bills still go through.
    rec = extract.extract(msg, reader, files)
    if "skip" not in rec or rec.get("money"):
        rec = money.personal_only(con, rec) or rec  # own card bill, self-transfer, ATM, investment: not a flat spend
        rec = questions.normalise_foreign(con, rec)  # a foreign-currency alert becomes rupees (stated, learned or approximate)
    _observe_recurring(con, msg, rec, files, log)
    eid = amount = merchant = None
    ai_ok = reader if isinstance(reader, dict) else None
    if "skip" in rec:
        status, detail, parser = "ignored", rec["skip"], ""
        stats["ignored"] += 1
        if rec.get("money"):  # money in, card bills, self-transfers: the personal tracker only
            money.record_money(con, rec["money"], mid, email, ai_ok, lc=rec.get("lifecycle"))
            amount, merchant, parser = rec["money"]["total"], rec["money"]["merchant"], rec["money"].get("parser", "")
            stats["money"] = stats.get("money", 0) + 1
        elif rec.get("lifecycle"):  # a cancel/change mail with no money of its own, quoting a booking id
            lifecycle_wire.on_skip(con, rec, mid, extract._iso(msg["internal_ms"]), msg.get("sender", ""))
    elif (twin := money.find_existing_payment(con, rec, mid)) and not money.ledger_will_link(con, twin):
        # a bank/card alert for a spend that is already in the ledger (order mail, same alert in another mailbox,
        # a rescan of old alerts): never a second expense or personal transaction
        money.absorb_alert(con, twin, rec)
        status, detail, parser = "ignored", f"same payment as txn #{twin['id']} ({twin['merchant']})", rec["parser"]
        amount, merchant = rec["total"], rec["merchant"]
        stats["ignored"] += 1
    else:
        # The personal category may need the local AI (slow): decide it before writing anything, so the database
        # isn't locked while the model thinks.
        decided = money.prepare_spend(con, rec, ai_ok)
        eid = ledger.create_expense(con, rec, msg_id=mid, account=email)
        held = questions.after_create(con, eid, rec)  # repeated tiny charges wait for the owner's answer, not To assign
        if not held and con.execute("SELECT status FROM expenses WHERE id=?", (eid,)).fetchone()[0] != "linked":
            # an alert the ledger linked to its order mail is the same payment: the order already has the personal transaction
            money.record_spend(con, eid, rec, ai_ok, decided=decided)
        lifecycle_wire.on_expense(con, eid, rec, mid)  # the charge a later cancel/refund links to
        status, detail, parser = ("review" if rec.get("review") else "parsed"), rec.get("note", ""), rec["parser"]
        amount, merchant = rec["total"], rec["merchant"]
        stats["created"] += 1
        stats["amount"] += rec["total"]
    _log_email(con, msg, mid, email, status, detail, meta, parser=parser, amount=amount, merchant=merchant, eid=eid,
               attachments=", ".join(rec.get("attachments", [])))
    return status


def _auth_label(msg):
    auth = msg.get("auth")
    if auth is None:
        return "mailbox"
    return ",".join(auth.get("verified") or []) or "none"


def _log_email(con, msg, mid, email, status, detail, meta, parser="", amount=None, merchant=None, eid=None,
               attachments="", keyed=True):
    """Write the emails row with its integrity columns. keyed=False (duplicates, unverified mail) leaves dedup_key and
    the twin keys empty, so these rows never block a later, genuine copy."""
    if keyed:  # a failed/held row may still carry this key from an earlier read: it must not block (or be replaced)
        con.execute("UPDATE emails SET dedup_key=NULL WHERE dedup_key=? AND msg_id<>?", (meta["dedup_key"], mid))
    con.execute("INSERT OR REPLACE INTO emails(msg_id, account, received_at, sender, subject, status, parser, detail,"
                " processed_at, amount, merchant, expense_id, attachments, has_attachments, rfc_msgid, dedup_key,"
                " content_hash, alert_ref_key, alert_card_key, internal_ms, auth)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, email, extract._iso(msg["internal_ms"]), msg["sender"][:200], msg["subject"][:300],
                 status, parser, (detail or "")[:300], ledger.now(), amount, merchant, eid, attachments,
                 len(msg.get("attachments", [])), meta["rfc_msgid"], meta["dedup_key"] if keyed else None,
                 meta["content_hash"], meta["alert_ref_key"] if keyed else None,
                 meta["alert_card_key"] if keyed else None, meta["internal_ms"], _auth_label(msg)))


def _retryable(con, email):
    """Emails of this account that failed before and are due another try. A regular sync only lists the last day of
    mail, so without this an email that failed (network, Gmail, the AI being down) was never read again."""
    out, now = [], datetime.now().astimezone()
    for r in con.execute("SELECT msg_id, attempts, processed_at FROM emails WHERE account=? AND status='error'", (email,)):
        n = r["attempts"] or 0
        if n >= MAX_ATTEMPTS:
            continue
        wait = timedelta(minutes=min(5 * 2 ** n, 720))
        try:
            due = not r["processed_at"] or datetime.fromisoformat(r["processed_at"]) + wait <= now
        except ValueError:
            due = True
        if due:
            out.append(r["msg_id"])
    return out


def forget_range(con, range_from, range_to):
    """Drop what an earlier import derived from emails in this range so it can be re-read with current
    rules. Anything you decided is kept and its email isn't re-read: orders you assigned, combined, split or
    ignored, the alerts matched to them, and personal transactions you settled, excluded, noted or re-categorised."""
    lo, hi = range_from, range_to + "~"
    kept_exp = {r[0]: r[1] for r in con.execute(
        "SELECT e.id, e.msg_id FROM expenses e WHERE e.source='email' AND e.msg_id IS NOT NULL AND"
        " (e.status IN ('assigned','merged','ignored') OR EXISTS"
        " (SELECT 1 FROM parts p JOIN allocations a ON a.part_id=p.id WHERE p.expense_id=e.id))")}
    keep = set(kept_exp.values())
    keep |= {r[0] for r in con.execute("SELECT msg_id FROM expenses WHERE status='linked' AND msg_id IS NOT NULL"
                                       " AND linked_to IN (SELECT value FROM json_each(?))",
                                       (__import__("json").dumps(list(kept_exp)),))}
    keep |= {r[0] for r in con.execute(
        "SELECT msg_id FROM txns WHERE msg_id IS NOT NULL AND (payment_id IS NOT NULL OR status='excluded'"
        " OR category_source IN ('manual','you') OR COALESCE(note_user,0)=1)")}
    # Belt and braces: a note typed while note_user wasn't tracked (e.g. after a rollback) is kept unless it is exactly ours.
    keep |= {r[0] for r in con.execute("SELECT msg_id, note FROM txns WHERE msg_id IS NOT NULL AND COALESCE(note,'')<>''")
             if not money.is_system_note(r[1])}
    drop = [r[0] for r in con.execute("SELECT msg_id FROM emails WHERE received_at BETWEEN ? AND ? OR (status='error')", (lo, hi))
            if r[0] not in keep]
    touched = set()  # lifecycles that had an event from a dropped mail: rebuilt below from what remains
    for mid in drop:
        for (lid,) in con.execute("SELECT DISTINCT lifecycle_id FROM lifecycle_events WHERE msg_id=?", (mid,)).fetchall():
            touched.add(lid)
        con.execute("DELETE FROM lifecycle_events WHERE msg_id=?", (mid,))
        con.execute("DELETE FROM txns WHERE msg_id=? AND (expense_id IS NULL OR expense_id IN"
                    " (SELECT id FROM expenses WHERE msg_id=?))", (mid, mid))
        for (eid,) in con.execute("SELECT id FROM expenses WHERE msg_id=?", (mid,)).fetchall():
            con.execute("UPDATE expenses SET linked_to=NULL, status='unassigned' WHERE linked_to=? AND status='linked'", (eid,))
            con.execute("DELETE FROM parts WHERE expense_id=?", (eid,))
            con.execute("DELETE FROM expenses WHERE id=?", (eid,))
        con.execute("DELETE FROM emails WHERE msg_id=?", (mid,))
    from . import lifecycle
    for lid in touched:
        if con.execute("SELECT 1 FROM lifecycle_events WHERE lifecycle_id=?", (lid,)).fetchone():
            lifecycle.recompute(con, lid, action="forget")
            continue
        for tb in ("lifecycle_refs", "lifecycle_adjustments", "lifecycle_audit", "lifecycle_alloc_base",
                   "lifecycle_expense_base", "lifecycle_part_base"):
            con.execute(f"DELETE FROM {tb} WHERE lifecycle_id=?", (lid,))
        con.execute("DELETE FROM lifecycle_reviews WHERE event_id NOT IN (SELECT id FROM lifecycle_events)")
        con.execute("DELETE FROM lifecycles WHERE id=?", (lid,))
    # a kept row that pointed at a dropped txn is no longer a duplicate/link of anything
    con.execute("UPDATE txns SET linked_to=NULL, status=CASE WHEN status='duplicate' THEN 'ok' ELSE status END"
                " WHERE linked_to IS NOT NULL AND linked_to NOT IN (SELECT id FROM txns)")
    con.commit()
    return len(drop), len(keep)


def _too_soon(con, trigger="manual"):
    """The background trigger fires on every network change. Wait min_sync_gap_seconds after the last run (at least
    NETWORK_GAP_S for the background trigger), and double the wait after each failed run in a row (up to 30
    minutes), so a broken network or TLS setup doesn't start a full sync every minute. "Needs reconnecting" isn't a
    failure of the run."""
    rows = con.execute("SELECT started, error FROM sync_runs ORDER BY id DESC LIMIT 8").fetchall()
    if not rows:
        return False
    fails = 0
    for r in rows:
        if r["error"] and "needs to be reconnected" not in r["error"]:
            fails += 1
        else:
            break
    gap = min(int(db.setting(con, "min_sync_gap_seconds")) * 2 ** fails, MAX_BACKOFF_S if fails else 10 ** 9)
    if trigger == "network":
        gap = max(gap, NETWORK_GAP_S)
    try:
        return (datetime.now().astimezone() - datetime.fromisoformat(rows[0]["started"])).total_seconds() < gap
    except ValueError:
        return False


def run(trigger="manual", force=False, log=print, range_from=None, range_to=None, reprocess=False, only=None, reread=False):
    """range_from/range_to (YYYY-MM-DD, inclusive) switch to import mode; reprocess re-reads that range.
    only: {account: [msg_id, ...]} reads exactly those messages (used by the audit's "read these too")."""
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    lock_cm = host.run_lock(host.tenant_lock_name())  # the lock first: overlapping triggers exit before touching the DB
    if not lock_cm.__enter__():
        lock_cm.__exit__(None, None, None)
        log("another sync is running")
        return {"skipped": "already running"}
    con = None
    run_id = None
    t0 = time.monotonic()  # stops while the machine sleeps, unlike started/finished: the run's real working time
    try:
        db.init()
        con = db.connect()
        backfill = bool(range_from) or bool(only)
        if not backfill and not force and _too_soon(con, trigger):
            return {"skipped": "synced moments ago"}
        if not online():
            log("offline, skipping")
            return {"skipped": "offline"}
        try:
            reader = ai.resolve(con)
        except RuntimeError as e:
            reader = e  # bank alerts still work; invoices wait until the AI reader is back
            log(f"AI reader unavailable: {e}")
        accounts = connected_accounts()
        for email in accounts:
            con.execute("INSERT OR IGNORE INTO accounts(email) VALUES(?)", (email,))
        con.commit()
        if reprocess and range_from:
            dropped, kept = forget_range(con, range_from, range_to or datetime.now().date().isoformat())
            log(f"re-reading {range_from}..{range_to}: cleared {dropped} emails, kept {kept} you already decided")
        started = ledger.now()
        run_id = con.execute("INSERT INTO sync_runs(started, trigger, range_from, range_to, phase, total, already, fetched, created, failed, ignored, amount) VALUES(?,?,?,?,?,0,0,0,0,0,0,0)",
                             (started, "import" if backfill else trigger, range_from, range_to, "listing")).lastrowid
        con.commit()

        # Phase 1: list candidate emails in every account (cheap), so the total is known up front.
        plan, err, already = [], None, 0
        for email in accounts:
            acct = con.execute("SELECT * FROM accounts WHERE email=?", (email,)).fetchone()
            try:
                svc = gmail_client.service(email)
            except gmail_client.RefreshError as e:
                con.execute("UPDATE accounts SET status='needs_reconnect', status_detail=? WHERE email=?", (str(e)[:300], email))
                con.commit()
                err = f"{email} needs to be reconnected"
                continue
            except Exception as e:  # network / TLS trouble refreshing the token: skip this account, keep the others
                err = f"{email}: {type(e).__name__}: {e}"
                con.execute("UPDATE accounts SET status='error', status_detail=? WHERE email=?", (str(e)[:300], email))
                con.commit()
                continue
            done = {r[0] for r in con.execute("SELECT msg_id FROM emails WHERE account=? AND status<>'error'", (email,))}
            if reread:  # Nebula re-scan: emails that were skipped may be read again (they created nothing)
                done = {r[0] for r in con.execute("SELECT msg_id FROM emails WHERE account=? AND status NOT IN ('error','ignored')"
                                                  " UNION SELECT msg_id FROM txns WHERE msg_id IS NOT NULL", (email,))}
            if only is not None:
                todo = [m for m in only.get(email, []) if m not in done]
                plan.append((email, svc, todo, 0))
                continue
            if backfill:
                floor_ms = _day_ms(range_from)
                before_ms = _day_ms((datetime.fromisoformat(range_to) + timedelta(days=1)).date().isoformat()) if range_to else None
                since_ms = floor_ms
            else:
                floor_ms = _day_ms(db.setting(con, "start_date"))
                before_ms = None
                since_ms = max(floor_ms, (acct["last_internal_ms"] or 0) - OVERLAP_MS)
            query = config.GMAIL_QUERY + (f" before:{before_ms // 1000}" if before_ms else "")
            try:
                ids = list(gmail_client.list_message_ids(svc, since_ms // 1000, query))
            except Exception as e:
                err = f"{email}: {type(e).__name__}: {e}"
                con.execute("UPDATE accounts SET status='error', status_detail=? WHERE email=?", (str(e)[:300], email))
                con.commit()  # don't hold the write lock through the next account's network calls
                continue
            todo = [m for m in ids if m not in done]
            already += len(ids) - len(todo)
            if not backfill:  # earlier failures, wherever they are in time
                todo += [m for m in _retryable(con, email) if m not in todo]
            plan.append((email, svc, todo, floor_ms))
        total = sum(len(t) for _, _, t, _ in plan)
        con.execute("UPDATE sync_runs SET total=?, already=?, phase='reading' WHERE id=?", (total, already, run_id))
        con.commit()

        # Phase 2: read and extract each new email, reporting progress as we go.
        stats = {"created": 0, "ignored": 0, "failed": 0, "amount": 0}
        processed = 0
        for email, svc, todo, floor_ms in plan:
            newest = con.execute("SELECT last_internal_ms FROM accounts WHERE email=?", (email,)).fetchone()[0] or 0
            for mid in todo:
                ms = _process(con, svc, email, mid, reader, floor_ms, stats, log)
                processed += 1
                if ms and not backfill:
                    newest = max(newest, ms)
                # Live total from the ledger, so an alert later merged with its invoice isn't counted twice.
                stats["amount"] = con.execute(
                    "SELECT COALESCE(SUM(e.total),0) FROM expenses e JOIN emails m ON m.msg_id=e.msg_id"
                    " WHERE m.processed_at>=? AND e.status NOT IN ('ignored','linked')", (started,)).fetchone()[0]
                con.execute("UPDATE sync_runs SET fetched=?, created=?, failed=?, ignored=?, amount=? WHERE id=?",
                            (processed, stats["created"], stats["failed"], stats["ignored"], stats["amount"], run_id))
                con.commit()
            if backfill:  # an import never moves the regular checkpoint backwards
                con.execute("UPDATE accounts SET last_sync=?, status='ok', status_detail=NULL WHERE email=?", (ledger.now(), email))
            else:
                con.execute("UPDATE accounts SET last_internal_ms=?, last_sync=?, status='ok', status_detail=NULL WHERE email=?",
                            (newest, ledger.now(), email))
            con.commit()
        con.execute("UPDATE sync_runs SET finished=?, error=?, phase='done' WHERE id=?", (ledger.now(), err, run_id))
        # Background runs that found nothing are only noise: keep the latest 200 rows of them.
        con.execute("DELETE FROM sync_runs WHERE trigger='network' AND COALESCE(total,0)=0 AND error IS NULL"
                    " AND id < (SELECT MAX(id) - 200 FROM sync_runs)")
        con.commit()
        result = {"total": total, "already": already, **stats, "error": err, "accounts": len(accounts),
                  "awake_s": round(time.monotonic() - t0, 1)}
        label = (f"import {range_from}..{range_to or 'now'}" if range_from else "re-read selected emails") if backfill else trigger
        log(f"[{label}] {result}")
        _refresh_recurring(log)
        return result
    except Exception as e:
        log(traceback.format_exc())
        if run_id and con:
            con.rollback()
            con.execute("UPDATE sync_runs SET finished=?, error=?, phase='done' WHERE id=?",
                        (ledger.now(), f"{type(e).__name__}: {e}"[:300], run_id))
            con.commit()
        return {"error": str(e)}
    finally:
        if con:
            con.close()
        if docs._ocr is not None:  # OCR models take ~1.5 GB; don't keep them in the web server between runs
            docs._ocr = None
            gc.collect()
        lock_cm.__exit__(None, None, None)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--trigger", default="manual")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--from", dest="range_from")
    ap.add_argument("--to", dest="range_to")
    ap.add_argument("--reprocess", action="store_true", help="re-read emails already imported in the range")
    ap.add_argument("--json", help="run() keyword arguments as JSON (used by the web server's child-process syncs)")
    ap.add_argument("--tenant", help="SaaS: the household (tenant id) to sync")
    a = ap.parse_args()
    if a.tenant:
        from . import tenancy
        tenancy.set_current(a.tenant)
    logs.setup("sync")
    out = lambda s: logging.getLogger("flatsplit.sync").info("%s", s)
    if a.json:
        import json
        r = run(log=out, **json.loads(a.json))
    else:
        r = run(a.trigger, a.force, log=out, range_from=a.range_from, range_to=a.range_to, reprocess=a.reprocess)
    sys.exit(1 if r.get("error") else 0)
