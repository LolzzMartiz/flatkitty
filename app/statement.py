"""Bank statement import: fills a gap when alert SMS/mail stopped. Reads an SBI "Account Statement" export
(net banking / YONO) saved as plain-text CSV, with the columns
Txn Date, Value Date, Description, Ref No./Cheque No., Debit, Credit, Balance (Balance is required). Anything that is
not plain text CSV (XLSX/zip, binary .xls, gzip, HTML, PDF) is refused in precheck: the user saves it as CSV first.
No third-party reader is needed.
Each row is booked like a UPI SMS (flat expense + personal txn, source 'sms') unless it is already in the ledger:
  1. same statement row imported before (stable key);
  2. same UPI reference as an SMS already stored, or as an expense/alert reference;
  3. the alert-vs-ledger rule money.find_existing_payment (debits);
  4. same direction + amount within one day of an existing non-manual txn, one statement row per existing txn."""
import csv
import hashlib
import io
import re
from datetime import datetime, time, timedelta

from . import extract, ledger, money

MAX_BYTES = 5 * 1024 * 1024
MAX_ROWS = 3000
GRID_ROWS = MAX_ROWS + 100  # rows the reader returns: the data rows plus room for the title lines above the header
MAX_COLS = 50
MAX_CELLS = 200_000  # cells in the reader (a real statement has well under 50k)
MAX_LINES = 100_000  # lines in a CSV statement
MAX_PAISE = 10 ** 11
XLSX_MSG = "Open the statement in Excel/Google Sheets and save it as CSV, then upload the CSV"
PDF_MSG = ("PDF statements are not read (they are usually password protected). In net banking or YONO choose "
           "Account Statement, download it, save it as CSV in Excel/Google Sheets, then upload the CSV.")


class StatementError(ValueError):
    pass


# ---------- file -> grid of text cells ----------

def _decode(raw):
    for enc in ("utf-8-sig", "cp1252"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
    return raw.decode("latin-1")


def _csv_grid(text):
    if text.count("\n") + text.count("\r") > MAX_LINES:  # refuse before any line list exists
        raise StatementError("The file has too many lines to be an account statement")
    head = "\n".join(text.split("\n", 40)[:40])
    delim = max(",\t;|", key=head.count)
    if text.count(delim) > MAX_CELLS:  # cheap refusal before the reader builds huge rows
        raise StatementError("The file has too many columns to be an account statement")
    out, cells = [], 0
    for r in csv.reader(io.StringIO(text), delimiter=delim):
        cells += len(r)
        if len(r) > MAX_COLS or cells > MAX_CELLS:
            raise StatementError("The file has too many columns to be an account statement")
        out.append(r)
        if len(out) >= GRID_ROWS:
            break
    return out


def precheck(raw):
    """Cheap format/size refusals; the endpoint runs these before it charges a throttle slot. Only plain text CSV passes."""
    if not raw:
        raise StatementError("The file is empty")
    if len(raw) > MAX_BYTES:
        raise StatementError("The file is too large (5 MB limit). Export a shorter date range.")
    if raw[:4] == b"%PDF":
        raise StatementError(PDF_MSG)
    if raw[:2] in (b"PK", b"\x1f\x8b") or raw[:4] == b"\xd0\xcf\x11\xe0" or b"\0" in raw:
        raise StatementError(XLSX_MSG)
    if _decode(raw[:4096]).lstrip("\ufeff \t\r\n\x0b\x0c").startswith("<"):
        raise StatementError(XLSX_MSG)


def read_grid(raw):
    precheck(raw)
    try:
        return _csv_grid(_decode(raw))
    except csv.Error:
        raise StatementError("Could not read that file as CSV (a cell is far too long). Re-export the statement.")


# ---------- grid -> rows ----------

DATE_FORMATS = ("%d %b %Y", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d %b %y", "%d-%b-%y", "%d/%m/%y", "%Y-%m-%d", "%d %B %Y")


def _date(s):
    s = (s or "").strip()
    if re.fullmatch(r"\d{5}(\.\d+)?", s):  # Excel serial day
        return (datetime(1899, 12, 30) + timedelta(days=int(float(s)))).date()
    s = re.sub(r"\s+", " ", s.split(" ")[0] if re.match(r"\d{4}-\d\d-\d\d", s) else s)
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            continue
    return None


def _paise(s):
    s = (s or "").strip()
    s = re.sub(r"(?i)\b(dr|cr)\b\.?", "", s).replace(",", "").replace("₹", "").strip()
    if s in ("", "-", "--"):
        return 0
    try:
        p = int(round(float(s) * 100))
    except (ValueError, OverflowError):
        return 0
    return p if 0 < p <= MAX_PAISE else 0  # negative, zero, nan, inf or absurd: the row is skipped


def _norm(h):
    return re.sub(r"[^a-z]", "", (h or "").lower())


def _header(grid):
    """(row index, {field: column}) of the statement's header row."""
    for i, row in enumerate(grid[:60]):
        names = [_norm(c) for c in row]
        m = {}
        for j, n in enumerate(names):
            if n in ("txndate", "transactiondate", "date") and "date" not in m:
                m["date"] = j
            elif n in ("description", "narration", "particulars", "transactiondescription"):
                m["desc"] = j
            elif n.startswith("refno") or n in ("chequeno", "reference", "refnochequeno"):
                m["ref"] = j
            elif n in ("balance", "closingbalance", "runningbalance", "balanceinr"):
                m["balance"] = j
            elif n in ("debit", "withdrawal", "withdrawals", "debitamount", "withdrawalamt"):
                m["debit"] = j
            elif n in ("credit", "deposit", "deposits", "creditamount", "depositamt"):
                m["credit"] = j
        if {"date", "desc", "debit", "credit"} <= set(m):
            if "balance" not in m:
                raise StatementError("This statement has no Balance column. Download the Account Statement with the "
                                     "Balance column included (SBI includes it by default) and upload that.")
            return i, m
    return None, None


UPI_RE = re.compile(r"UPI/(DR|CR)/(\d{12})(?:/([^/]*))?", re.I)


def parse_rows(grid):
    """-> list of dicts: date, desc, ref (UPI ref when present), payee, amount (paise), direction."""
    hi, m = _header(grid)
    if hi is None:
        raise StatementError("This does not look like an account statement (no Txn Date / Description / Debit / "
                             "Credit columns). For SBI open Account Statement, then save it as CSV and upload the CSV.")
    out = []
    body = [row for row in grid[hi + 1:] if any((c or "").strip() for c in row if isinstance(c, str)) or any(
        c not in (None, "") and not isinstance(c, str) for c in row)]
    if len(body) > MAX_ROWS:  # never drop rows silently and report success
        raise StatementError("This statement has too many rows, export a shorter date range")
    for row in body:
        get = lambda k: row[m[k]] if k in m and m[k] < len(row) else ""
        d = _date(get("date"))
        if not d:
            continue
        dr, cr = _paise(get("debit")), _paise(get("credit"))
        if bool(dr) == bool(cr):
            continue  # opening balance, a zero row, or nonsense
        desc = re.sub(r"\s+", " ", get("desc")).strip()
        u = UPI_RE.search(desc)
        payee = (u.group(3) if u and u.group(3) else "").strip()
        if not payee:
            payee = re.sub(r"^(TO|BY)\s+(TRANSFER|CASH)\s*-?\s*", "", desc, flags=re.I)
            payee = re.sub(r"^(TRANSFER (TO|FROM)|ATM WDL|ATM)\s*(\d+\s*)?-?\s*", "", payee, flags=re.I) or desc
        out.append({"date": d, "desc": desc, "ref": u.group(2) if u else "", "bank_ref": get("ref").strip(),
                    "payee": payee[:60], "amount": dr or cr, "direction": "out" if dr else "in",
                    "balance": _paise(get("balance")),
                    "upi": bool(u)})
    return out


# ---------- booking and de-duplication ----------

def row_key(r, nth=0):
    """Stable per statement row. A UPI row is keyed by its reference, direction and amount (one reference with two
    different amounts in a file keeps both rows). Any other row by date, amount, direction, balance after the row and
    the bank's own reference, never the description (it differs between export formats); nth separates fully
    identical rows."""
    base = f"{r['ref']}:{r['amount']}" if r["ref"] else hashlib.sha1(
        f"{r['date']}|{r['amount']}|{r['direction']}|{r['balance']}|{r['bank_ref']}|{nth}".encode(),
        usedforsecurity=False).hexdigest()[:16]  # dedupe key, not a security hash
    return f"stmt:{base}:{r['direction']}"


def _noon(d):
    return datetime.combine(d, time(12), tzinfo=ledger.APP_TZ)


# an expense reference is a UPI reference only when the expense came from an SMS or a bank (payment) alert: order and
# booking ids in email expenses are never UPI references, whatever their length
_UPI_EXPENSE = "(e.source='sms' OR e.kind='payment_alert')"


def _known_ref(con, tid):
    """The UPI reference a booked txn is known by, or ''. Only an SMS reference, a statement key, or a 12-digit
    reference on an SMS/bank-alert expense counts."""
    row = con.execute("SELECT t.msg_id, (SELECT refno FROM sms_messages WHERE txn_id=t.id AND refno<>'' LIMIT 1) sr,"
                      f" (SELECT e.ref FROM expenses e WHERE e.id=t.expense_id AND {_UPI_EXPENSE}) er"
                      " FROM txns t WHERE t.id=?", (tid,)).fetchone()
    if not row:
        return ""
    m = re.match(r"stmt:(\d{12}):", row["msg_id"] or "")
    er = row["er"] if re.fullmatch(r"\d{12}", row["er"] or "") else ""
    return row["sr"] or er or (m.group(1) if m else "")


def _ref_txns(con, ref, direction):
    """Txn ids already booked under this UPI reference in this direction and whether the reference is
    known for it. A booked txn of the other direction (a reversal credit against a known debit) does not make the row
    known, and neither does an SMS of the other direction stored without a txn."""
    ids, known = set(), False

    def seen(tid, d):
        if tid:
            row = con.execute("SELECT direction FROM txns WHERE id=?", (tid,)).fetchone()
            d = row[0] if row else d
        if d != direction:
            return False
        if tid:
            ids.add(tid)
        return True  # a reference stored without a txn is still known, in its own direction

    for r in con.execute("SELECT txn_id, direction FROM sms_messages WHERE refno=?", (ref,)):
        known = seen(r[0], r[1]) or known
    for r in con.execute(f"SELECT (SELECT id FROM txns WHERE expense_id=e.id LIMIT 1), 'out' FROM expenses e"
                         f" WHERE e.ref=? AND {_UPI_EXPENSE}", (ref,)):
        known = seen(r[0], r[1]) or known
    return ids, known


def _by_ref(con, r, key, claimed):
    """Pass 1: 'again' (same statement row), 'ref' (a payment already booked under this UPI reference) or None."""
    if con.execute("SELECT 1 FROM txns WHERE msg_id=? UNION SELECT 1 FROM expenses WHERE msg_id=?", (key, key)).fetchone():
        return "again"
    if r["ref"]:
        ids, known = _ref_txns(con, r["ref"], r["direction"])
        if known:
            claimed |= ids  # that payment is this row: no other row may reuse it
            return "ref"
    return None


def _by_rules(con, r, key, claimed):
    """Pass 2, after every UPI-reference hit has claimed its txn: amount/day rules. A txn already known by a UPI
    reference is never absorbed here unless it is this row's own reference (handled in pass 1)."""
    at = _noon(r["date"])

    def other_ref(tid):  # the candidate is a UPI payment this row is not
        k = _known_ref(con, tid)
        return bool(k and k != r["ref"])

    if r["direction"] == "out":
        rec = {"kind": "payment_alert", "merchant": extract.clean_merchant(r["payee"]) or "Bank debit",
               "total": r["amount"], "occurred_at": at.isoformat(timespec="minutes"), "ref": r["ref"] or None}
        t = money.find_existing_payment(con, rec, msg_id=key)
        if t and t["id"] not in claimed and not other_ref(t["id"]) and not str(
                con.execute("SELECT COALESCE(msg_id,'') FROM txns WHERE id=?", (t["id"],)).fetchone()[0]).startswith("stmt:"):
            claimed.add(t["id"])
            return "match"
    lo, hi = (r["date"] - timedelta(days=1)).isoformat(), (r["date"] + timedelta(days=2)).isoformat()
    for t in con.execute("SELECT id FROM txns WHERE direction=? AND amount=? AND source<>'manual'"
                         " AND status NOT IN ('excluded','duplicate') AND COALESCE(msg_id,'') NOT LIKE 'stmt:%'"
                         " AND occurred_at>=? AND occurred_at<?", (r["direction"], r["amount"], lo, hi)).fetchall():
        if t["id"] not in claimed and not other_ref(t["id"]):
            claimed.add(t["id"])
            return "match"
    return None


def _book(con, r, key, last4):
    at = _noon(r["date"]).isoformat(timespec="minutes")
    inst = f"SBI A/c •{last4}" if last4 else "SBI A/c"
    if r["direction"] == "out":
        payee = extract.clean_merchant(r["payee"]) or "Bank debit"
        rec = {"kind": "payment_alert", "merchant": payee, "occurred_at": at, "total": r["amount"],
               "payment_method": "UPI" if r["upi"] else "Bank", "instrument": inst, "parts": [],
               "parser": "rule:sbi_statement", "hint": r["desc"][:120], "ref": r["ref"] or None}
        skip = money.personal_only(con, rec)
        if skip:
            return money.record_money(con, skip["money"], msg_id=key, account="statement", source="sms")
        decided = money.prepare_spend(con, rec)
        eid = ledger.create_expense(con, rec, msg_id=key, account="statement", source="sms")
        return money.record_spend(con, eid, rec, decided=decided)
    name = extract._who(r["payee"]) or "Bank credit"
    m = {"direction": "in", "merchant": name, "total": r["amount"], "occurred_at": at,
         "payment_method": "UPI" if r["upi"] else "Bank", "instrument": inst, "summary": f"Credit from {name}",
         "hint": r["desc"][:120]}
    return money.record_money(con, m, msg_id=key, account="statement", source="sms")


def import_statement(con, filename, raw, last4=""):
    """-> {rows, added, duplicates, added_spend_paise, first, last}. The caller commits. last4, when given, only labels
    the booked instrument; it plays no part in de-duplication."""
    rows = parse_rows(read_grid(raw))
    claimed, added, dups, amt = set(), 0, 0, 0
    # a newest-first export is reversed, then rows are stably sorted by date: oldest first, and a day's rows keep their
    # chronological order so same-amount rows pair with alerts in order
    if len(rows) > 1 and rows[0]["date"] > rows[-1]["date"]:
        rows.reverse()
    seen, todo = {}, []
    rows_sorted = sorted(rows, key=lambda x: x["date"])
    for r in rows_sorted:
        sig = (r["date"], r["amount"], r["direction"], r["balance"], r["bank_ref"])
        seen[sig] = seen.get(sig, -1) + 1
        todo.append((r, row_key(r, seen[sig])))
    # pass 1: every row that is already booked or whose UPI reference is known claims its payment first, so a row
    # without that reference can never absorb it in pass 2
    rest = []
    for r, key in todo:
        if _by_ref(con, r, key, claimed):
            dups += 1
        else:
            rest.append((r, key))
    batch = set()
    for r, key in rest:
        if key in batch:  # the same UPI row twice in one file
            dups += 1
            continue
        batch.add(key)
        if _by_rules(con, r, key, claimed):
            dups += 1
            continue
        _book(con, r, key, last4)
        added += 1
        amt += r["amount"] if r["direction"] == "out" else 0
    ds = [r["date"].isoformat() for r in rows]
    return {"rows": len(rows), "added": added, "duplicates": dups, "added_spend_paise": amt,
            "first": min(ds) if ds else None, "last": max(ds) if ds else None}
