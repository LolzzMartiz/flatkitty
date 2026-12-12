"""Golden synthetic chains for app/lifecycle.py, one or more per pattern family in
an audit of real mail formats. Amounts in paise; all data is synthetic."""
import json
import sqlite3
from datetime import date

import pytest

from app import db, lifecycle as L
from app.lifecycle import Event

R = 100  # paise per rupee


@pytest.fixture
def con():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    db.apply_schema(c)
    L.ensure_schema(c)
    yield c
    c.close()


def ev(con, t, at, today=None, **kw):
    return L.ingest(con, Event(event_type=t, occurred_at=at, **kw), today=today or date(2026, 12, 5))


def lc(con, lid):
    return L.get(con, lid)


def expense(con, eid, total, shares):
    """An expense with one part split between people {person_id: paise}."""
    con.execute("INSERT INTO expenses(id, kind, merchant, total, status) VALUES(?, 'invoice', 'x', ?, 'assigned')",
                (eid, total))
    pid = con.execute("INSERT INTO parts(expense_id, label, amount) VALUES(?, 'cart', ?)", (eid, total)).lastrowid
    for person, amt in shares.items():
        con.execute("INSERT INTO allocations VALUES(?,?,?)", (pid, person, amt))
    return pid


def allocs(con, eid):
    return {r[0]: r[1] for r in con.execute("SELECT a.person_id, a.amount FROM allocations a JOIN parts p "
                                             "ON p.id=a.part_id WHERE p.expense_id=?", (eid,))}


# ---------- OTA travel (Cleartrip, MakeMyTrip/Goibibo, Flipkart travel) ----------

def test_01_cleartrip_cancelled_booking_nets_to_zero_while_refund_pending(con):
    """The known case: a cancelled ₹1,291 hotel voucher must stop counting at once."""
    a = ev(con, "booked", "2026-10-03T20:17", merchant="Cleartrip", amount=1291 * R, booking_ref="261003710416",
           expense_id=165, msg_id="m1")
    b = ev(con, "cancelled", "2026-10-03T23:59", merchant="Cleartrip", booking_ref="Trip ID 261003710416",
           msg_id="m2", today=date(2026, 10, 4))
    assert a.action == "created" and b.action == "linked" and b.method == "strong:booking_ref"
    x = lc(con, a.lifecycle_id)
    assert x["state"] == "refund_pending" and x["projected_net"] == 0 and x["net"] == 1291 * R
    assert x["expected_by"] == "2026-10-17"
    assert L.expense_net(con, 165) == 0


def test_02_cleartrip_cancel_then_refund_closes(con):
    a = ev(con, "booked", "2026-10-03T20:17", merchant="Cleartrip", amount=1291 * R, booking_ref="261003710416")
    ev(con, "cancelled", "2026-10-03T23:59", merchant="Cleartrip", booking_ref="261003710416")
    ev(con, "refunded", "2026-10-09T10:00", merchant="Cleartrip", amount=1291 * R, booking_ref="261003710416")
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"], x["projected_net"], x["pending"]) == ("refunded", 0, 0, 0)


def test_03_refund_never_arrives_is_flagged_then_cleared(con):
    a = ev(con, "booked", "2026-10-03T20:17", merchant="Cleartrip", amount=1291 * R, booking_ref="261003710416")
    ev(con, "cancelled", "2026-10-03T23:59", merchant="Cleartrip", booking_ref="261003710416",
       today=date(2026, 10, 4))
    assert L.sweep(con, today=date(2026, 10, 10)) == []
    assert L.sweep(con, today=date(2026, 10, 20)) == [a.lifecycle_id]
    x = lc(con, a.lifecycle_id)
    assert x["state"] == "refund_overdue" and x["flag"] == "refund_not_received"
    ev(con, "refunded", "2026-10-22T10:00", merchant="Cleartrip", amount=1291 * R, booking_ref="261003710416",
       today=date(2026, 10, 22))
    x = lc(con, a.lifecycle_id)
    assert x["state"] == "refunded" and x["flag"] is None


def test_04_reminder_and_invoice_copies_do_not_double_charge(con):
    """Flipkart re-sends trip details weeks later; Goibibo sends a voucher plus a tax invoice."""
    a = ev(con, "booked", "2026-10-10T09:00", merchant="Flipkart travel", amount=688 * R, booking_ref="261010979236")
    ev(con, "confirmed", "2026-11-03T09:00", merchant="Flipkart travel", amount=688 * R, booking_ref="261010979236")
    g = ev(con, "booked", "2026-10-31T09:00", merchant="Goibibo", amount=827 * R, booking_ref="GH73072280945582")
    ev(con, "confirmed", "2026-11-03T11:00", merchant="Goibibo", amount=827 * R + 2, booking_ref="GH73072280945582")
    assert lc(con, a.lifecycle_id)["charged"] == 688 * R
    assert lc(con, g.lifecycle_id)["charged"] == 827 * R


def test_05_voucher_and_card_alert_join_on_expense_with_rounding(con):
    a = ev(con, "booked", "2026-10-04T02:30", merchant="Cleartrip", amount=1531 * R, booking_ref="261004751006",
           expense_id=164)
    b = ev(con, "charged", "2026-10-04T03:57", merchant="Cleartrip", amount=153084, instrument="card:0134",
           source_kind="bank", expense_id=164)
    assert b.method == "strong:expense" and b.lifecycle_id == a.lifecycle_id
    x = lc(con, a.lifecycle_id)
    assert x["charged"] == 1531 * R and x["flag"] is None and x["instrument"] == "card:0134"


def test_06_goibibo_booking_refunded_by_makemytrip_credit_note(con):
    a = ev(con, "booked", "2026-10-19T09:00", merchant="Goibibo", amount=1255 * R, booking_ref="GOBUSAND35086BD735",
           instrument="card:0134")
    ev(con, "cancelled", "2026-11-02T09:00", merchant="Goibibo", booking_ref="GOBUSAND35086BD735", fee_withheld=255 * R)
    ev(con, "refunded", "2026-11-03T15:55", merchant="MakeMyTrip", amount=1000 * R, booking_ref="GOBUSAND35086BD735")
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"], x["projected_net"]) == ("refunded", 255 * R, 255 * R)


def test_07_booking_modified_to_cheaper_date_refunds_difference(con):
    a = ev(con, "booked", "2026-10-01T09:00", merchant="Cleartrip", amount=4000 * R, booking_ref="CT100001")
    ev(con, "modified", "2026-10-05T09:00", merchant="Cleartrip", amount=3500 * R, original_amount=4000 * R,
       booking_ref="CT100001", today=date(2026, 10, 5))
    x = lc(con, a.lifecycle_id)
    assert x["state"] == "refund_pending" and x["projected_net"] == 3500 * R
    ev(con, "refunded", "2026-10-09T09:00", merchant="Cleartrip", amount=500 * R, booking_ref="CT100001")
    x = lc(con, a.lifecycle_id)
    assert x["net"] == 3500 * R and x["pending"] == 0


# ---------- airlines, rail, bus, hotels ----------

def test_08_flight_cancelled_with_fee_kept_partial_refund(con):
    """₹5,000 flight cancelled, airline keeps ₹1,000: the expense nets to ₹1,000."""
    a = ev(con, "booked", "2026-11-01T09:00", merchant="IndiGo", amount=5000 * R, pnr="THNN5U", expense_id=500)
    ev(con, "cancelled", "2026-11-05T09:00", merchant="IndiGo", pnr="thnn5u", fee_withheld=1000 * R,
       today=date(2026, 11, 5))
    assert lc(con, a.lifecycle_id)["projected_net"] == 1000 * R
    ev(con, "refunded", "2026-11-10T09:00", merchant="IndiGo", amount=4000 * R, pnr="THNN5U")
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"], x["charged"], x["refunded"]) == ("refunded", 1000 * R, 5000 * R, 4000 * R)


def test_09_airline_cancels_refund_to_credit_shell_other_instrument(con):
    a = ev(con, "booked", "2026-11-01T09:00", merchant="Air India Express", amount=5000 * R, pnr="AB12CD",
           instrument="card:0134")
    ev(con, "cancelled", "2026-11-03T09:00", merchant="Air India Express", pnr="AB12CD")
    r = ev(con, "refunded", "2026-11-04T09:00", merchant="Air India Express", amount=5000 * R, pnr="AB12CD",
           instrument="creditshell:airindiaexpress")
    assert r.method == "strong:pnr"
    assert lc(con, a.lifecycle_id)["net"] == 0


def test_10_irctc_cancel_states_refund_amount(con):
    a = ev(con, "booked", "2026-11-01T09:00", merchant="IRCTC", amount=1900 * R, pnr="4512345678")
    ev(con, "cancelled", "2026-11-02T09:00", merchant="IRCTC", pnr="4512345678", amount=1700 * R,
       today=date(2026, 11, 2))
    x = lc(con, a.lifecycle_id)
    assert x["pending"] == 1700 * R and x["projected_net"] == 200 * R and x["expected_by"] == "2026-11-09"
    ev(con, "refunded", "2026-11-06T09:00", merchant="IRCTC", amount=1700 * R, pnr="4512345678")
    assert lc(con, a.lifecycle_id)["net"] == 200 * R


def test_11_bus_fare_difference_charged_on_modification(con):
    a = ev(con, "booked", "2026-11-01T09:00", merchant="redBus", amount=1155 * R, booking_ref="TIN99887766")
    ev(con, "modified", "2026-11-02T09:00", merchant="redBus", amount=1400 * R, original_amount=1155 * R,
       booking_ref="TIN99887766")
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["charged"], x["net"]) == ("modified", 1400 * R, 1400 * R)


def test_12_hotel_refund_initiated_with_date_then_credited(con):
    a = ev(con, "booked", "2026-10-31T09:00", merchant="Airbnb", amount=3000 * R, booking_ref="HMXYZ123")
    ev(con, "cancelled", "2026-11-01T09:00", merchant="Airbnb", booking_ref="HMXYZ123", today=date(2026, 11, 1))
    ev(con, "refund_initiated", "2026-11-01T10:00", merchant="Airbnb", amount=2500 * R, booking_ref="HMXYZ123",
       expected_by="2026-11-08", today=date(2026, 11, 1))
    x = lc(con, a.lifecycle_id)
    assert x["pending"] == 2500 * R and x["expected_by"] == "2026-11-08" and x["projected_net"] == 500 * R
    ev(con, "refunded", "2026-11-06T10:00", merchant="Airbnb", amount=2500 * R, booking_ref="HMXYZ123")
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"]) == ("refunded", 500 * R)
    actions = [r[0] for r in con.execute("SELECT action FROM lifecycle_audit WHERE lifecycle_id=?", (a.lifecycle_id,))]
    assert actions.count("adjustment") == 1 and "create" in actions


# ---------- e-commerce ----------

def test_13_amazon_one_item_returned_notice_plus_wallet_credit(con):
    """Merchant notice by order id, then the Amazon Pay credit with no id links on the item amount."""
    con.execute("INSERT INTO expenses(id, kind, merchant, total, status) VALUES(117,'invoice','Amazon',122800,'x')")
    for amt in (46000, 30000, 26800, 20000):
        con.execute("INSERT INTO parts(expense_id, label, amount) VALUES(117,'item',?)", (amt,))
    a = ev(con, "booked", "2026-10-01T10:08", merchant="Amazon", amount=122800, order_ref="407-7002251-6832334",
           expense_id=117, instrument="card:0134")
    ev(con, "refund_initiated", "2026-10-05T13:52", merchant="Amazon", amount=46000, order_ref="4077002251 6832334",
       today=date(2026, 10, 5))
    r = ev(con, "refunded", "2026-10-07T08:11", merchant="Amazon Pay India", merchant_family="ecommerce",
           amount=46000, instrument="wallet:amazonpay", source_kind="bank")
    assert r.action == "linked" and r.method == "fuzzy" and r.lifecycle_id == a.lifecycle_id
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"], x["pending"]) == ("partially_refunded", 76800, 0)


def test_14_one_refund_two_mails_counted_once(con):
    a = ev(con, "booked", "2026-10-01T10:00", merchant="Flipkart", amount=2000 * R, order_ref="OD12345678901234")
    ev(con, "refunded", "2026-10-05T10:00", merchant="Flipkart", amount=2000 * R, order_ref="OD12345678901234",
       source_kind="merchant")
    ev(con, "refunded", "2026-10-07T10:00", merchant="Flipkart", amount=2000 * R, order_ref="OD12345678901234",
       source_kind="bank", msg_id="bank1")
    x = lc(con, a.lifecycle_id)
    assert x["refunded"] == 2000 * R and x["net"] == 0 and x["flag"] is None


def test_15_multiple_partial_refunds_add_up(con):
    a = ev(con, "booked", "2026-10-01T10:00", merchant="Myntra", amount=2000 * R, order_ref="MYN100200300")
    ev(con, "refunded", "2026-10-04T10:00", merchant="Myntra", amount=300 * R, order_ref="MYN100200300", msg_id="r1")
    ev(con, "refunded", "2026-10-09T10:00", merchant="Myntra", amount=200 * R, order_ref="MYN100200300", msg_id="r2")
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"], x["refunded"]) == ("partially_refunded", 1500 * R, 500 * R)


def test_16_myntra_return_refund_to_wallet_different_instrument(con):
    a = ev(con, "booked", "2026-10-01T10:00", merchant="Myntra", amount=1499 * R, order_ref="MYN777",
           instrument="card:0134")
    ev(con, "cancelled", "2026-10-03T10:00", merchant="Myntra", order_ref="MYN777")
    ev(con, "refunded", "2026-10-03T12:00", merchant="Myntra", amount=1499 * R, order_ref="MYN777",
       instrument="wallet:myntra")
    assert lc(con, a.lifecycle_id)["net"] == 0


def test_17_over_refund_is_flagged(con):
    a = ev(con, "booked", "2026-10-01T10:00", merchant="Flipkart", amount=1000 * R, order_ref="OD99")
    ev(con, "refunded", "2026-10-05T10:00", merchant="Flipkart", amount=1200 * R, order_ref="OD99")
    x = lc(con, a.lifecycle_id)
    assert x["flag"] == "over_refund"


# ---------- food and quick commerce ----------

def test_18_swiggy_cancel_and_refund_in_one_mail(con):
    a = ev(con, "booked", "2026-12-02T14:00", merchant="Swiggy", amount=74 * R, order_ref="255166027191340")
    ev(con, "cancelled", "2026-12-02T14:55", merchant="Swiggy", order_ref="#255166027191340", msg_id="s1")
    ev(con, "refunded", "2026-12-02T14:55", merchant="Swiggy", amount=74 * R, order_ref="#255166027191340",
       msg_id="s1")
    dup = ev(con, "refunded", "2026-12-02T14:55", merchant="Swiggy", amount=74 * R, order_ref="255166027191340",
             msg_id="s1")
    assert dup.action == "duplicate"
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"]) == ("refunded", 0)


def test_19_swiggy_complaint_partial_refund_truncated_order_id(con):
    a = ev(con, "booked", "2026-10-16T19:50", merchant="Swiggy", amount=854 * R, order_ref="251130047122790",
           expense_id=52)
    r = ev(con, "refunded", "2026-10-17T14:32", merchant="Swiggy", amount=327 * R, order_ref="#2511300471227")
    assert r.method == "strong:order_ref:prefix"
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"]) == ("partially_refunded", 527 * R)


def test_20_payment_failed_then_retry_success_are_separate(con):
    f = ev(con, "failed", "2026-10-27T20:21", merchant="Swiggy", order_ref="252082113114008")
    ok = ev(con, "booked", "2026-10-27T20:22", merchant="Swiggy", amount=364 * R, order_ref="252082113199999")
    assert f.lifecycle_id != ok.lifecycle_id
    x = lc(con, f.lifecycle_id)
    assert (x["state"], x["net"], x["charged"]) == ("failed", 0, 0)
    assert lc(con, ok.lifecycle_id)["net"] == 364 * R


def test_21_instamart_item_out_of_stock_refund_to_same_card(con):
    a = ev(con, "booked", "2026-10-20T10:00", merchant="Swiggy Instamart", amount=291 * R, instrument="card:0134")
    r = ev(con, "refunded", "2026-10-20T18:00", merchant="Swiggy Instamart", amount=291 * R, instrument="card:0134")
    assert r.method == "fuzzy" and r.lifecycle_id == a.lifecycle_id
    assert lc(con, a.lifecycle_id)["net"] == 0


# ---------- payment rails: failure → auto-reversal ----------

def test_22_upi_failed_but_debited_auto_reversal_by_utr(con):
    f = ev(con, "failed", "2026-11-21T14:52", merchant="Razorpay", amount=500 * R, utr="432112345678",
           instrument="upi:hdfc", debited=True, today=date(2026, 11, 21))
    x = lc(con, f.lifecycle_id)
    assert (x["state"], x["net"], x["projected_net"], x["expected_by"]) == ("reversal_pending", 500 * R, 0,
                                                                          "2026-11-23")
    r = ev(con, "reversed", "2026-11-22T09:00", merchant="HDFC Bank", amount=500 * R, utr="432112345678",
           source_kind="bank")
    assert r.method == "strong:utr"
    x = lc(con, f.lifecycle_id)
    assert (x["state"], x["net"]) == ("reversed", 0)


def test_23_card_failed_debited_reversal_missing_is_overdue(con):
    f = ev(con, "failed", "2026-10-16T19:57", merchant="HDFC Bank", amount=1200 * R, instrument="card:3581",
           debited=True, today=date(2026, 10, 16))
    assert lc(con, f.lifecycle_id)["expected_by"] == "2026-10-23"
    assert L.sweep(con, today=date(2026, 10, 24)) == [f.lifecycle_id]
    assert lc(con, f.lifecycle_id)["flag"] == "refund_not_received"


# ---------- rides ----------

def test_24_ride_reservation_cancelled_with_fee(con):
    a = ev(con, "booked", "2026-10-27T21:00", merchant="Uber", booking_ref="UBRRES12345")
    ev(con, "cancelled", "2026-10-28T07:50", merchant="Uber", booking_ref="UBRRES12345", refund_expected=False)
    ev(con, "fee", "2026-10-28T07:51", merchant="Uber", amount=50 * R, booking_ref="UBRRES12345")
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"], x["fees"]) == ("cancelled", 50 * R, 50 * R)


def test_25_prepaid_ride_cancelled_refund_minus_fee(con):
    a = ev(con, "booked", "2026-10-28T08:00", merchant="Uber", amount=300 * R, booking_ref="UBR555")
    ev(con, "cancelled", "2026-10-28T08:05", merchant="Uber", booking_ref="UBR555", fee_withheld=50 * R)
    ev(con, "refunded", "2026-10-30T08:00", merchant="Uber", amount=250 * R, booking_ref="UBR555")
    assert lc(con, a.lifecycle_id)["net"] == 50 * R


def test_26_standalone_cancellation_fee_is_its_own_spend(con):
    r = ev(con, "fee", "2026-11-03T08:00", merchant="Rapido", amount=25 * R)
    assert r.action == "created" and lc(con, r.lifecycle_id)["net"] == 25 * R


# ---------- subscriptions ----------

def test_27_subscription_cancelled_without_refund_keeps_charge(con):
    a = ev(con, "charged", "2026-11-19T09:00", merchant="Furlenco", amount=811 * R, order_ref="FUR-SUB-1001")
    ev(con, "cancelled", "2026-11-25T09:00", merchant="Furlenco", order_ref="FUR-SUB-1001", refund_expected=False)
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"], x["pending"]) == ("cancelled", 811 * R, 0)


def test_28_subscription_cancelled_pro_rata_refund(con):
    a = ev(con, "charged", "2026-11-01T09:00", merchant="Netflix", amount=649 * R, order_ref="NFX-INV-77")
    ev(con, "cancelled", "2026-11-16T09:00", merchant="Netflix", order_ref="NFX-INV-77", amount=325 * R)
    ev(con, "refunded", "2026-11-18T09:00", merchant="Netflix", amount=325 * R, order_ref="NFX-INV-77")
    x = lc(con, a.lifecycle_id)
    assert (x["state"], x["net"]) == ("refunded", 324 * R)


# ---------- card spend → merchant refund credit, review and orphans ----------

def test_29_card_refund_credit_without_id_fuzzy_links(con):
    a = ev(con, "charged", "2026-11-10T12:00", merchant="Croma", merchant_family="ecommerce", amount=4999 * R,
           instrument="card:0134", source_kind="bank")
    r = ev(con, "refunded", "2026-11-14T12:00", merchant="CROMA RETAIL", merchant_family="ecommerce",
           amount=4999 * R, instrument="card:0134", source_kind="bank")
    assert r.action == "linked" and r.score >= L.AUTO_LINK
    assert lc(con, a.lifecycle_id)["net"] == 0


def test_30_ambiguous_twin_orders_go_to_review_then_accept(con):
    a = ev(con, "booked", "2026-11-10T12:00", merchant="Zomato", amount=250 * R, instrument="card:0134")
    b = ev(con, "booked", "2026-11-10T20:00", merchant="Zomato", amount=250 * R, instrument="card:0134")
    r = ev(con, "refunded", "2026-11-11T10:00", merchant="Zomato", amount=250 * R, instrument="card:0134")
    assert r.action == "review" and set(r.candidates) == {a.lifecycle_id, b.lifecycle_id}
    assert lc(con, a.lifecycle_id)["net"] == 250 * R and lc(con, b.lifecycle_id)["net"] == 250 * R  # untouched
    rv = next(x for x in L.open_reviews(con) if x["candidate_id"] == b.lifecycle_id)
    L.resolve_review(con, rv["id"], accept=True)
    assert lc(con, b.lifecycle_id)["net"] == 0 and lc(con, a.lifecycle_id)["net"] == 250 * R
    assert L.open_reviews(con) == []
    assert con.execute("SELECT 1 FROM lifecycle_audit WHERE action='link:review' AND actor='owner'").fetchone()


def test_31_low_confidence_partial_refund_is_reviewed_not_merged(con):
    a = ev(con, "booked", "2026-11-10T12:00", merchant="Blinkit", amount=900 * R, instrument="card:0134",
           expense_id=900)
    r = ev(con, "refunded", "2026-11-11T12:00", merchant="Blinkit", amount=120 * R, instrument="card:0134")
    assert r.action == "review" and r.score < L.AUTO_LINK
    assert lc(con, a.lifecycle_id)["refunded"] == 0 and L.expense_net(con, 900) == 900 * R


def test_32_orphan_credit_waits_for_review_and_can_be_merged(con):
    r = ev(con, "refunded", "2026-11-11T12:00", merchant="Myntra", amount=799 * R, order_ref="MYN-ORPHAN-1")
    assert r.action == "review" and r.method == "orphan"
    assert lc(con, r.lifecycle_id)["state"] == "orphan_credit"
    a = ev(con, "booked", "2026-11-05T12:00", merchant="Myntra", amount=799 * R, order_ref="MYN-OTHER-9")
    rv = L.open_reviews(con)[0]
    con.execute("UPDATE lifecycle_reviews SET candidate_id=? WHERE id=?", (a.lifecycle_id, rv["id"]))
    L.resolve_review(con, rv["id"], accept=True)
    assert lc(con, a.lifecycle_id)["net"] == 0 and lc(con, r.lifecycle_id)["state"] == "merged"


def test_33_same_id_on_two_lifecycles_is_ambiguous(con):
    ev(con, "booked", "2026-11-01T12:00", merchant="Cleartrip", amount=100 * R, booking_ref="DUPREF1")
    con.execute("INSERT INTO lifecycles(merchant_family, state, charged, opened_at) VALUES('ota','open',1,"
                "'2026-11-01T12:00')")
    con.execute("INSERT INTO lifecycle_refs VALUES(last_insert_rowid(),'booking_ref','DUPREF1')")
    r = ev(con, "refunded", "2026-11-02T12:00", merchant="Cleartrip", amount=100 * R, booking_ref="DUPREF1")
    assert r.action == "review" and len(r.candidates) == 2


# ---------- month close policy and allocations ----------

def test_34_refund_after_month_close_refund_month_policy(con):
    a = ev(con, "booked", "2026-10-28T12:00", merchant="Amazon", amount=1000 * R, order_ref="407-1-2")
    ev(con, "refunded", "2026-11-03T12:00", merchant="Amazon", amount=400 * R, order_ref="407-1-2")
    assert L.month_totals(con, "2026-10")["net"] == 1000 * R
    assert L.month_totals(con, "2026-11")["refund"] == -400 * R
    assert lc(con, a.lifecycle_id)["net"] == 600 * R


def test_35_refund_after_month_close_original_month_policy(con):
    con.execute("INSERT OR REPLACE INTO settings VALUES('lifecycle_refund_month_policy','original_month')")
    ev(con, "booked", "2026-10-28T12:00", merchant="Amazon", amount=1000 * R, order_ref="407-1-3")
    ev(con, "refunded", "2026-11-03T12:00", merchant="Amazon", amount=400 * R, order_ref="407-1-3")
    assert L.month_totals(con, "2026-10")["net"] == 600 * R
    assert L.month_totals(con, "2026-11").get("refund") is None


def test_36_allocations_scale_proportionally_and_audit(con):
    expense(con, 700, 900 * R, {1: 300 * R, 2: 300 * R, 3: 300 * R})
    a = ev(con, "booked", "2026-11-01T12:00", merchant="Zomato", amount=900 * R, order_ref="ZOM5551112223",
           expense_id=700)
    ev(con, "refunded", "2026-11-02T12:00", merchant="Zomato", amount=300 * R, order_ref="ZOM5551112223", msg_id="a")
    assert allocs(con, 700) == {1: 200 * R, 2: 200 * R, 3: 200 * R}
    ev(con, "refunded", "2026-11-03T12:00", merchant="Zomato", amount=100 * R + 1, order_ref="ZOM5551112223",
       msg_id="b")
    al = allocs(con, 700)
    assert sum(al.values()) == 500 * R - 1 and max(al.values()) - min(al.values()) <= 1
    ev(con, "refunded", "2026-11-04T12:00", merchant="Zomato", amount=500 * R - 1, order_ref="ZOM5551112223",
       msg_id="c")
    assert allocs(con, 700) == {1: 0, 2: 0, 3: 0} and lc(con, a.lifecycle_id)["net"] == 0
    rows = con.execute("SELECT before, after FROM lifecycle_audit WHERE action='allocations'").fetchall()
    assert len(rows) == 3 and json.loads(rows[0]["before"]) == {"1:1": 30000, "1:2": 30000, "1:3": 30000}


def test_37_cancel_projects_allocations_to_zero_immediately(con):
    expense(con, 701, 1291 * R, {1: 645 * R + 50, 2: 645 * R + 50})
    ev(con, "booked", "2026-10-03T20:17", merchant="Cleartrip", amount=1291 * R, booking_ref="261003710416",
       expense_id=701)
    ev(con, "cancelled", "2026-10-03T23:59", merchant="Cleartrip", booking_ref="261003710416",
       today=date(2026, 10, 4))
    assert allocs(con, 701) == {1: 0, 2: 0}


def test_38_cash_basis_setting_waits_for_the_money(con):
    con.execute("INSERT OR REPLACE INTO settings VALUES('lifecycle_net_basis','cash')")
    expense(con, 702, 1000 * R, {1: 500 * R, 2: 500 * R})
    ev(con, "booked", "2026-10-03T20:17", merchant="Cleartrip", amount=1000 * R, booking_ref="CTCASH1",
       expense_id=702)
    ev(con, "cancelled", "2026-10-04T09:00", merchant="Cleartrip", booking_ref="CTCASH1", today=date(2026, 10, 4))
    assert allocs(con, 702) == {1: 500 * R, 2: 500 * R} and L.expense_net(con, 702) == 1000 * R


def test_39_family_of_maps_observed_senders():
    assert [L.family_of(x) for x in ("Cleartrip Bookings", "MakeMyTrip", "rmt.flipkart.com", "IndiGo", "IRCTC",
                                     "busgst.in", "Swiggy Instamart", "Zomato", "Uber", "Rentickle", "Razorpay",
                                     "Amazon", "Amazon Pay India")] == [
        "ota", "ota", "ota", "airline", "rail", "bus", "quickcommerce", "food", "ride", "subscription", "payment",
        "ecommerce", "payment"]


def test_41_norm_ref_strips_labels_not_ids():
    assert L.norm_ref("Trip ID 261003710416") == "261003710416"
    assert L.norm_ref("PNR: thnn5u") == "THNN5U"
    assert L.norm_ref("ORDER1234") == "ORDER1234"
    assert L.norm_ref("#2511300471227") == "2511300471227"


def test_40_ingest_is_idempotent_on_msg_id(con):
    a = ev(con, "booked", "2026-11-01T12:00", merchant="Swiggy", amount=100 * R, order_ref="SW1234567890123",
           msg_id="same")
    b = ev(con, "booked", "2026-11-01T12:00", merchant="Swiggy", amount=100 * R, order_ref="SW1234567890123",
           msg_id="same")
    assert b.action == "duplicate" and b.lifecycle_id == a.lifecycle_id
    assert lc(con, a.lifecycle_id)["charged"] == 100 * R
