"""Statement over MAX_ROWS is refused, and a reversal SMS and the statement's refund row count once, in either order."""
import sqlite3

import pytest

from app import db, sms, statement
from tests.test_sms_ingest import DEBIT, REVERSAL, SENDER

HEAD = "Txn Date,Value Date,Description,Ref No./Cheque No.,Debit,Credit,Balance"
DR = '03 Dec 2026,03 Dec 2026,TRANSFER TO 4897000000001 -UPI/DR/612345678901/RAVI KUMAR/YESB/q1/UPI,TRANSFER,"845.50",,"100.00"'
CR = '04 Dec 2026,04 Dec 2026,TRANSFER FROM 4897000000001 -UPI/CR/612345678901/RAVI KUMAR/YESB/q1/UPI,TRANSFER,,"845.50","945.50"'


def _con():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    db.apply_schema(con)
    con.execute("INSERT INTO people(name, is_owner) VALUES('Owner A', 1)")
    return con


def _income(con):
    return con.execute("SELECT COALESCE(SUM(amount),0) FROM txns WHERE direction='in' AND status NOT IN ('excluded','duplicate')").fetchone()[0]


def _stmt(con):
    return statement.import_statement(con, "a.csv", (HEAD + "\n" + DR + "\n" + CR + "\n").encode())


def test_too_many_rows_is_an_error_not_a_silent_cut():
    rows = "\n".join(f'01 Dec 2026,x,POS SHOP,R{i},"{1 + i % 50}.00",,10' for i in range(statement.MAX_ROWS + 5))
    with pytest.raises(statement.StatementError, match="too many rows"):
        statement.import_statement(_con(), "a.csv", (HEAD + "\n" + rows + "\n").encode())


def test_exactly_max_rows_is_accepted():
    rows = "\n".join(f'01 Dec 2026,x,POS SHOP,R{i},"{1 + i % 50}.00",,10' for i in range(statement.MAX_ROWS))
    r = statement.import_statement(_con(), "a.csv", (HEAD + "\n" + rows + "\n").encode())
    assert r["rows"] == statement.MAX_ROWS


def test_statement_first_then_reversal_sms_counts_refund_once():
    con = _con()
    _stmt(con)
    income = _income(con)
    assert income == 84550
    assert sms.ingest(con, SENDER, REVERSAL) == "duplicate"
    assert _income(con) == income


def test_reversal_sms_first_then_statement_counts_refund_once():
    con = _con()
    sms.ingest(con, SENDER, DEBIT)
    assert sms.ingest(con, SENDER, REVERSAL) == "booked"
    income = _income(con)
    _stmt(con)
    assert _income(con) == income
    assert con.execute("SELECT COUNT(*) FROM expenses WHERE status<>'ignored'").fetchone()[0] == 0  # the spend stays cancelled
