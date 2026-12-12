"""T-0702: SBI statement import + de-duplication, and the source-silence detector. All data is SYNTHETIC."""
import io
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from app import db, ledger, money, silence, sms, statement

HEAD = "Txn Date,Value Date,Description,Ref No./Cheque No.,Debit,Credit,Balance"
ROWS = [
    "03 Dec 2026,03 Dec 2026,TRANSFER TO 4897000000001 -UPI/DR/612345678901/RAVI KUMAR/YESB/q123/UPI,TRANSFER,\"845.50\",,\"10,154.50\"",
    "04 Dec 2026,04 Dec 2026,TRANSFER FROM 4897000000002 -UPI/CR/677788899900/NEHA VERMA/HDFC/q9/UPI,TRANSFER,,\"1,500.00\",\"11,654.50\"",
    "05 Dec 2026,05 Dec 2026,ATM WDL 000123 TEST ROAD,ATM0001,2000.00,,9654.50",
    "05 Dec 2026,05 Dec 2026,UPI/DR/600011112222/CHAI POINT/SBIN/q5/UPI,UPI,20.00,,9634.50",
    "05 Dec 2026,05 Dec 2026,UPI/DR/600011112223/CHAI POINT/SBIN/q6/UPI,UPI,20.00,,9614.50",
]
CSV = "Account Name : TEST USER\nAccount Number : XXXX4417\n\n" + HEAD + "\n" + "\n".join(ROWS) + "\n"


def _con():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    db.apply_schema(con)
    con.execute("INSERT INTO people(name, is_owner) VALUES('Owner A', 1)")
    return con


def _count(con):
    return con.execute("SELECT count(*) FROM txns WHERE status<>'excluded'").fetchone()[0]


def test_csv_parse_and_book():
    con = _con()
    r = statement.import_statement(con, "a.csv", CSV.encode(), last4="4417")
    assert (r["rows"], r["added"], r["duplicates"]) == (5, 5, 0)
    assert r["first"] == "2026-12-03" and r["last"] == "2026-12-05"
    assert _count(con) == 5  # both chai rows kept: different UPI refs, same amount, same day
    assert con.execute("SELECT count(*) FROM txns WHERE direction='in' AND amount=150000").fetchone()[0] == 1


def test_reimport_is_idempotent():
    con = _con()
    statement.import_statement(con, "a.csv", CSV.encode())
    r = statement.import_statement(con, "a.csv", CSV.encode())
    assert (r["added"], r["duplicates"]) == (0, 5)
    assert _count(con) == 5


def test_dedupes_against_sms_same_ref():
    con = _con()
    tail = " If not u? call-1800000000 for other services-18000000-SBI"
    assert sms.ingest(con, "JM-SBIUPI", "Dear UPI user A/C X4417 debited by 845.50 on date 03Dec26 trf to Ravi Kumar "
                      "Refno 612345678901" + tail) == "booked"
    before = _count(con)
    r = statement.import_statement(con, "a.csv", CSV.encode())
    assert r["duplicates"] == 1 and r["added"] == 4
    assert _count(con) == before + 4


def test_upi_sms_never_absorbs_a_non_upi_row():
    con = _con()
    sms.ingest(con, "JM-SBIUPI", "Dear UPI user A/C X4417 debited by 20.00 on date 05Dec26 trf to Chai Point "
               "Refno 999900001111" + " If not u? call-1800000000 for other services-18000000-SBI")
    r = _imp(con, "05 Dec 2026,x,POS CHAI POINT,P1,20.00,,9634.50\n05 Dec 2026,x,POS CHAI POINT,P2,20.00,,9614.50")
    assert r["duplicates"] == 0 and r["added"] == 2 and _out(con) == (3, 6000)





def test_rejects_pdf_and_non_statements():
    con = _con()
    with pytest.raises(statement.StatementError, match="save it as CSV"):
        statement.import_statement(con, "s.pdf", b"%PDF-1.4 whatever")
    with pytest.raises(statement.StatementError, match="does not look"):
        statement.import_statement(con, "x.csv", b"a,b,c\n1,2,3\n")
    with pytest.raises(statement.StatementError):
        statement.import_statement(con, "x.csv", b"")


# ---------- silence ----------

NOW = datetime(2026, 12, 6, 12, 0, tzinfo=timezone.utc)


def _days_ago(*ds):
    return [NOW - timedelta(days=d) for d in ds]


def test_active_source_gone_silent():
    t = _days_ago(*range(4, 40, 1))  # daily until 4 days ago
    v = silence.analyse(t, NOW)
    assert v and v["silent_days"] == 4 and v["usual_gap_days"] == 1


def test_fresh_source_is_healthy():
    assert silence.analyse(_days_ago(*range(0, 30)), NOW) is None
    assert silence.analyse(_days_ago(*range(2, 30)), NOW) is None  # 2 days < 3


def test_slow_and_thin_sources_not_flagged():
    assert silence.analyse(_days_ago(10, 40, 70, 100, 130, 160), NOW) is None  # monthly source
    assert silence.analyse(_days_ago(9, 10, 11), NOW) is None  # too little history


def test_irregular_source_waits_for_its_own_cadence():
    t = _days_ago(5, 8, 11, 14, 17, 20, 23, 26)  # every 3 days: 5 days quiet is normal-ish (< 3x3)
    assert silence.analyse(t, NOW) is None
    assert silence.analyse(_days_ago(14, 17, 20, 23, 26, 29, 32), NOW)["silent_days"] == 14


def test_configurable_threshold():
    t = _days_ago(*range(5, 30))
    assert silence.analyse(t, NOW, limit_days=1) is not None
    assert silence.analyse(t, NOW, limit_days=6) is None


def test_silent_sources_from_db():
    con = _con()
    for d in range(4, 30):
        ts = (NOW - timedelta(days=d)).isoformat()
        con.execute("INSERT INTO sms_messages(dedup_key, sender, kind, created_at) VALUES(?,?,?,?)",
                    (f"k{d}", "JM-SBIUPI-S", "debit", ts))
    for d in range(0, 30):  # a second source that is alive
        con.execute("INSERT INTO emails(msg_id, sender, received_at, expense_id) VALUES(?,?,?,?)",
                    (f"m{d}", "HDFC Bank <alerts@hdfcbank.net>", (NOW - timedelta(days=d)).isoformat(), d + 1))
    out = silence.silent_sources(con, NOW)
    assert [v["source"] for v in out] == ["SMS SBIUPI"]
    assert "statement" in out[0]["message"]


# ---------- R2 audit regressions ----------
import inspect  # noqa: E402

from app import quota  # noqa: E402

TAIL = " If not u? call-1800000000 for other services-18000000-SBI"


def _imp(con, body):
    return statement.import_statement(con, "a.csv", (HEAD + "\n" + body + "\n").encode())


def _out(con):
    return con.execute("SELECT count(*), COALESCE(sum(amount),0) FROM txns WHERE status NOT IN('excluded','duplicate')"
                       " AND direction='out'").fetchone()[:]


def test_rows_capped_in_every_reader():
    assert statement.MAX_ROWS <= 3000
    n = statement.MAX_ROWS + 500
    cap = statement.MAX_ROWS + 100
    assert len(statement.read_grid(("a,b\n" * n).encode())) <= cap


def test_bad_amounts_are_skipped_not_booked():
    con = _con()
    body = "\n".join(f'01 Dec 2026,x,POS SHOP,R{i},"{a}",,10' for i, a in
                     enumerate(["-500.00", "inf", "1e400", "nan", "1e12", "0"]))
    r = _imp(con, body)
    assert r["added"] == 0 and _count(con) == 0


def test_csv_huge_field_is_a_statement_error_not_500():
    with pytest.raises(statement.StatementError):
        statement.read_grid(("a,b\n\"" + "x" * 200000 + "\",1\n").encode())


def test_noon_uses_app_timezone():
    from app import ledger
    con = _con()
    _imp(con, "05 Dec 2026,x,POS SHOP,R1,10.00,,5")
    at = datetime.fromisoformat(con.execute("SELECT occurred_at FROM txns").fetchone()[0])
    assert at.utcoffset() == datetime(2026, 12, 5, 12, tzinfo=ledger.APP_TZ).utcoffset() and at.hour == 12


def test_endpoint_is_threadpooled_and_throttled(monkeypatch):
    from app import server
    assert not inspect.iscoroutinefunction(server.statement_import)
    assert quota.THROTTLES["statement"] == (6, 3600)
    calls = []
    monkeypatch.setattr(server, "_STATEMENT_THROTTLE", lambda _=None: calls.append(1))

    class F:
        filename = "a.csv"
        file = io.BytesIO(b"")

    with pytest.raises(server.HTTPException):  # empty upload: refused before the throttle is charged
        server.statement_import(F(), None)
    assert calls == []

    class G(F):
        file = io.BytesIO((HEAD + "\n").encode())

    with _db_tx_stub(monkeypatch):
        server.statement_import(G(), None)
    assert calls == [1]


import contextlib  # noqa: E402


@contextlib.contextmanager
def _db_tx_stub(monkeypatch):
    from app import server
    con = _con()

    @contextlib.contextmanager
    def tx():
        yield con
    monkeypatch.setattr(server.db, "tx", tx)
    yield


TWO = ("05 Dec 2026,05 Dec 2026,UPI/DR/600011112222/CHAI POINT/SBIN/q5/UPI,UPI,20.00,,9634.50\n"
       "05 Dec 2026,05 Dec 2026,UPI/DR/600011112223/CHAI POINT/SBIN/q6/UPI,UPI,20.00,,9614.50")
SMS1 = "Dear UPI user A/C X4417 debited by 20.00 on date 05Dec26 trf to CHAI POINT Refno 600011112222" + TAIL
SMS2 = SMS1.replace("600011112222", "600011112223")


def test_statement_first_then_late_sms_does_not_double_count():
    con = _con()
    _imp(con, TWO)
    assert _out(con) == (2, 4000)
    assert sms.ingest(con, "VM-SBIUPI-S", SMS1) == "duplicate"
    assert sms.ingest(con, "VM-SBIUPI-S", SMS2) == "duplicate"
    assert _out(con) == (2, 4000)


def test_statement_credit_then_late_sms_credit_no_double_count():
    con = _con()
    statement.import_statement(con, "a.csv", CSV.encode())
    before = _count(con)
    cr = "Dear UPI user A/C X4417 credited by 1500.00 on date 04Dec26 from NEHA VERMA Refno 677788899900" + TAIL
    assert sms.ingest(con, "VM-SBIUPI-S", cr) == "duplicate"
    assert _count(con) == before


def test_non_upi_reimport_with_different_description_is_idempotent():
    con = _con()
    _imp(con, "05 Dec 2026,05 Dec 2026,ATM WDL 000123 TEST ROAD,ATM0001,2000.00,,9654.50")
    r = _imp(con, "05 Dec 2026,05 Dec 2026,ATM WDL 000123 TEST ROAD BLR,ATM0001,2000.00,,9654.50")
    assert r["added"] == 0 and _out(con) == (1, 200000)


def test_one_sms_two_statement_upi_refs_both_counted():
    con = _con()
    assert sms.ingest(con, "VM-SBIUPI-S", SMS1) == "booked"
    r = _imp(con, TWO)
    assert (r["added"], r["duplicates"]) == (1, 1) and _out(con) == (2, 4000)


def test_unrelated_alert_with_other_ref_does_not_swallow_row():
    con = _con()
    sms.ingest(con, "VM-SBIUPI-S", SMS1.replace("CHAI POINT", "AUTO DRIVER").replace("05Dec26", "04Dec26"))
    r = _imp(con, "05 Dec 2026,05 Dec 2026,UPI/DR/699999999999/GROCER/SBIN/q5/UPI,UPI,20.00,,9634.50")
    assert r["added"] == 1 and _out(con) == (2, 4000)


def test_ref_hit_claims_the_txn_so_second_row_cannot_reuse_it():
    con = _con()
    sms.ingest(con, "VM-SBIUPI-S", SMS1)
    r = _imp(con, "05 Dec 2026,x,UPI/DR/600011112222/CHAI POINT/SBIN/q5/UPI,UPI,20.00,,9634.50\n"
                  "05 Dec 2026,x,CASH WDL KIOSK,C1,20.00,,9614.50")
    assert (r["added"], r["duplicates"]) == (1, 1) and _out(con) == (2, 4000)


def test_non_upi_row_does_not_steal_sms_txn_from_its_upi_row():
    for first in ("04", "05"):  # the ATM row is listed before the UPI row (earlier day, or same day first)
        con = _con()
        sms.ingest(con, "VM-SBIUPI-S", SMS1.replace("20.00", "500.00"))
        r = _imp(con, f"{first} Dec 2026,x,ATM WDL 000123 TEST ROAD,ATM1,500.00,,9000\n"
                      "05 Dec 2026,x,UPI/DR/600011112222/CHAI POINT/SBIN/q/UPI,UPI,500.00,,8500")
        assert (r["added"], r["duplicates"]) == (1, 1), first
        assert _out(con) == (2, 100000), first


def test_balance_column_is_mapped_and_keys_rows():
    grid = statement.read_grid((HEAD + "\n05 Dec 2026,x,CASH WDL,C1,500.00,,9000.00\n").encode())
    assert statement._header(grid)[1]["balance"] == 6
    rows = statement.parse_rows(grid)
    assert rows[0]["balance"] == 900000
    other = dict(rows[0], balance=850000)
    assert statement.row_key(rows[0]) != statement.row_key(other)


def test_same_amount_same_day_non_upi_rows_kept_apart_by_balance():
    con = _con()
    r = _imp(con, "05 Dec 2026,x,CASH WDL KIOSK,C1,500.00,,9000.00\n05 Dec 2026,x,CASH WDL KIOSK,C1,500.00,,8500.00")
    assert r["added"] == 2
    keys = {x[0] for x in con.execute("SELECT msg_id FROM txns")}
    assert len(keys) == 2 and all("stmt:" in k for k in keys)
    assert _imp(con, "05 Dec 2026,x,CASH WDL KIOSK,C1,500.00,,8500.00\n05 Dec 2026,x,CASH WDL KIOSK,C1,500.00,,9000.00")["added"] == 0
    assert _out(con) == (2, 100000)
    # a different balance is a different transaction even with the same bank ref
    assert _imp(con, "05 Dec 2026,x,CASH WDL KIOSK,C1,500.00,,8000.00")["added"] == 1


# ---------- silence hardening ----------

def _sms_rows(con, days, sender="JM-SBIUPI-S"):
    for d in days:
        con.execute("INSERT INTO sms_messages(dedup_key, sender, kind, created_at) VALUES(?,?,?,?)",
                    (f"{sender}{d}", sender, "debit", (NOW - timedelta(days=d)).isoformat()))


def test_needs_six_distinct_days_over_two_weeks():
    burst = [NOW - timedelta(days=5, hours=h) for h in range(10)]  # 10 events, one day
    assert silence.analyse(burst, NOW) is None
    short = _days_ago(*range(4, 10))  # 6 distinct days but a 5-day span
    assert silence.analyse(short, NOW) is None
    assert silence.analyse(_days_ago(*range(4, 19)), NOW) is not None


def test_order_mail_senders_are_not_sources():
    con = _con()
    for d in range(4, 30):
        con.execute("INSERT INTO emails(msg_id, sender, received_at, expense_id) VALUES(?,?,?,?)",
                    (f"m{d}", "Swiggy <noreply@swiggy.in>", (NOW - timedelta(days=d)).isoformat(), d))
        con.execute("INSERT INTO emails(msg_id, sender, received_at, expense_id) VALUES(?,?,?,?)",
                    (f"b{d}", "SBI Alerts <alerts@sbi.co.in>", (NOW - timedelta(days=d)).isoformat(), d + 100))
    assert [v["source"] for v in silence.silent_sources(con, NOW)] == ["Email sbi.co.in"]


def test_statement_coverage_counts_as_activity():
    con = _con()
    _sms_rows(con, range(8, 40))
    assert [v["source"] for v in silence.silent_sources(con, NOW)] == ["SMS SBIUPI"]
    day = (NOW - timedelta(days=1)).strftime("%d %b %Y")
    _imp(con, f"{day},{day},UPI/DR/600011112222/CHAI POINT/SBIN/q5/UPI,UPI,20.00,,9634.50")
    assert silence.silent_sources(con, NOW) == []


def test_dismiss_hides_until_new_event():
    con = _con()
    _sms_rows(con, range(8, 40))
    assert silence.dismiss(con, "SMS SBIUPI")
    assert silence.silent_sources(con, NOW) == []
    _sms_rows(con, [6], sender="JM-SBIUPI-S")  # a new event arrives, then goes quiet again
    assert [v["source"] for v in silence.silent_sources(con, NOW)] == ["SMS SBIUPI"]
    assert not silence.dismiss(con, "SMS NOSUCH")


def test_poll_result_is_cached_ten_minutes():
    con = _con()
    silence.invalidate()
    _sms_rows(con, range(8, 40), sender="JM-SBIUPI-S")
    import time as _t
    n0 = _t.time()
    # cached path uses wall clock, so make the events relative to it
    con.execute("DELETE FROM sms_messages")
    for d in range(8, 40):
        con.execute("INSERT INTO sms_messages(dedup_key, sender, kind, created_at) VALUES(?,?,?,?)",
                    (f"c{d}", "JM-SBIUPI-S", "debit", (datetime.now(timezone.utc) - timedelta(days=d)).isoformat()))
    first = silence.silent_sources(con)
    assert len(first) == 1
    con.execute("DELETE FROM sms_messages")
    assert silence.silent_sources(con) == first  # served from cache
    silence.invalidate()
    assert silence.silent_sources(con) == []


# ---------- memory DoS ----------

def _peak_mb(fn):
    """Peak RSS growth (MB) of fn run in a fresh interpreter-free measure: tracemalloc-free, uses ru_maxrss delta."""
    import resource
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    try:
        fn()
    except statement.StatementError:
        pass
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return (after - before) / (1e6 if __import__("sys").platform == "darwin" else 1e3)





def test_csv_wide_rows_rejected():
    with pytest.raises(statement.StatementError):
        statement.read_grid(b"," * (statement.MAX_BYTES - 2))
    with pytest.raises(statement.StatementError):
        statement.read_grid((b"," * 100 + b"\n") * 3000)


def test_csv_many_lines_refused():
    with pytest.raises(statement.StatementError):
        statement.read_grid(b"a,b\n" + b"ab\n" * 200000)


_H = HEAD + "\n"
_DR = "05 Dec 2026,x,UPI/DR/600011112222/CHAI POINT/SBIN/q/UPI,UPI,500.00,,8500\n"
_CR = "06 Dec 2026,x,UPI/CR/600011112222/CHAI POINT/SBIN/q/UPI,UPI,,500.00,9000\n"
_TAIL = " If not u? call 1800111109. -SBI"


def _imp2(con, body, head=_H):
    r = statement.import_statement(con, "a.csv", (head + body).encode())
    return r["added"], r["duplicates"]


def _order(con, ref, kind="order"):
    rec = {"kind": kind, "merchant": "Swiggy", "occurred_at": "2026-12-05T12:30", "total": 50000, "payment_method": "UPI",
           "instrument": "", "parts": [], "parser": "t", "hint": "", "ref": ref}
    d = money.prepare_spend(con, rec)
    eid = ledger.create_expense(con, rec, msg_id="mail:" + str(ref), account="a@example.com", source="email")
    money.record_spend(con, eid, rec, decided=d)


def _active_out(con):
    return con.execute("SELECT count(*) FROM txns WHERE direction='out' AND status NOT IN ('excluded','duplicate')").fetchone()[0]


@pytest.mark.parametrize("kind", ["order", "payment_alert"])
@pytest.mark.parametrize("ref", ["ORD12345", None])
@pytest.mark.parametrize("row", [_DR.replace("CHAI POINT", "SWIGGY"), "05 Dec 2026,x,POS 123 SWIGGY,,500.00,,8500\n"])
def test_email_order_ref_is_not_a_upi_ref(kind, ref, row):
    con = _con()
    _order(con, ref, kind)
    assert _imp2(con, row) == (0, 1)
    assert _active_out(con) == 1


def test_reversal_credit_same_ref_booked_when_debit_known_from_sms():
    con = _con()
    sms.ingest(con, "VM-SBIUPI-S", "Dear UPI user A/C X4417 debited by 500.00 on date 05Dec26 trf to CHAI POINT Refno 600011112222." + _TAIL)
    assert _imp2(con, _DR + _CR) == (1, 1)
    assert sorted(r[0] for r in con.execute("SELECT direction FROM txns")) == ["in", "out"]


def test_reversal_credit_in_later_file_booked():
    con = _con()
    _imp2(con, _DR)
    assert _imp2(con, _CR) == (1, 0)
    assert _imp2(con, _DR + _CR) == (0, 2)


def test_xlsx_is_refused_before_any_parsing():
    msg = "Open the statement in Excel/Google Sheets and save it as CSV, then upload the CSV"
    with pytest.raises(statement.StatementError, match="save it as CSV"):
        statement.precheck(b"PK\x03\x04" + b"\0" * 100)
    with pytest.raises(statement.StatementError) as e:
        statement.import_statement(_con(), "a.xlsx", b"PK\x03\x04rest")
    assert str(e.value) == msg


def test_file_without_balance_column_is_refused():
    con = _con()
    head = "Txn Date,Value Date,Description,Ref No./Cheque No.,Debit,Credit\n"
    with pytest.raises(statement.StatementError, match="no Balance column"):
        statement.import_statement(con, "a.csv", (head + "05 Dec 2026,x,ATM WDL 1,A1,500.00,\n").encode())
    assert _count(con) == 0


def test_expense_order_id_12_digits_is_not_a_upi_ref():
    con = _con()
    _order(con, "123456789012", "order")
    assert _imp2(con, "05 Dec 2026,x,POS 123 SWIGGY,,500.00,,8500\n") == (0, 1)
    assert _active_out(con) == 1
    # the same 12 digits as a UPI reference on a statement row is still matched by amount/day, not by that id
    con2 = _con()
    _order(con2, "123456789012", "order")
    row = "05 Dec 2026,x,UPI/DR/123456789012/SWIGGY/SBIN/q/UPI,UPI,500.00,,8500\n"
    assert _imp2(con2, row) == (0, 1)
    assert _active_out(con2) == 1


@pytest.mark.parametrize("raw", [
    b"<html><table><tr><td>Txn Date</td></tr></table></html>",
    b"\xef\xbb\xbf  \n<table><tr><td>x</td></tr></table>",
    b"PK\x03\x04" + b"\0" * 50,
    b"\x1f\x8b\x08\x00" + b"x" * 50,
    b"\xd0\xcf\x11\xe0" + b"x" * 50,
    HEAD.encode() + b"\n05 Dec 2026,x,A\0B,,500.00,,8500\n",
])
def test_non_csv_is_refused_in_precheck(raw):
    msg = "Open the statement in Excel/Google Sheets and save it as CSV, then upload the CSV"
    with pytest.raises(statement.StatementError) as e:
        statement.precheck(raw)
    assert str(e.value) == msg
    with pytest.raises(statement.StatementError):
        statement.import_statement(_con(), "a.xls", raw)


def test_same_ref_same_direction_two_amounts_both_kept():
    con = _con()
    a = "05 Dec 2026,x,UPI/DR/600011112222/CHAI POINT/SBIN/q/UPI,UPI,500.00,,8500\n"
    b = "05 Dec 2026,x,UPI/DR/600011112222/CHAI POINT/SBIN/q/UPI,UPI,300.00,,8200\n"
    assert _imp2(con, a + b) == (2, 0)
    assert _out(con) == (2, 80000)
    assert _imp2(con, a + b) == (0, 2)  # re-import is idempotent


def test_sms_ref_without_txn_respects_direction():
    con = _con()
    con.execute("INSERT INTO sms_messages(dedup_key, kind, direction, amount, refno, txn_id) VALUES('k','debit','out',50000,'600011112222',NULL)")
    assert _imp2(con, _DR + _CR) == (1, 1)  # the debit is known, the credit is not











