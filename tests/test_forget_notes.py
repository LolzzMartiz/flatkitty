"""A reprocess keeps what the owner decided (a note they typed) and drops what the code wrote itself."""
import tempfile
import unittest

from tests.golden import run


def _feed(db, sync, msgs, stats):
    for m in msgs:
        with db.tx() as con:
            sync.ingest(con, m, m["id"], "golden@example.test", None, None, stats, lambda *a: None)


class ForgetKeepsUserNotes(unittest.TestCase):
    def test_user_note_survives_system_notes_do_not(self):
        from app import config, sync
        saved = config.DB_PATH
        try:
            with tempfile.TemporaryDirectory() as tmp:
                db = run._db(tmp)
                stats = {"created": 0, "ignored": 0, "amount": 0}
                mails = [run.to_msg(m, i) for i, m in enumerate([
                    {"sender": "Swiggy <noreply@swiggy.in>", "subject": "Refund initiated for your order", "date": "2026-12-05T10:00+05:30",
                     "text": "We have initiated a refund of Rs 212.00 for your order #18273645 to your original payment method."},
                    {"sender": "HDFC Bank InstaAlerts <alerts@hdfcbank.net>", "subject": "Account credited", "date": "2026-12-05T11:00+05:30",
                     "text": "Dear Customer, Rs.212.00 has been credited to your account 2222 by VPA swiggyrefund@icici SWIGGY on 05-12-26. UPI ref 433611220001."},
                    {"sender": "HDFC Bank InstaAlerts <alerts@hdfcbank.net>", "subject": "Account credited", "date": "2026-12-05T12:00+05:30",
                     "text": "Dear Customer, Rs.500.00 has been credited to your account 2222 by VPA friend@okaxis RAHUL NAIR on 05-12-26. UPI ref 433611220009."},
                ])]
                _feed(db, sync, mails, stats)
                with db.tx() as con:
                    self.assertTrue(any(r["note"] == "Same refund as an earlier notice"
                                        for r in con.execute("SELECT note FROM txns")))
                    rid = con.execute("SELECT id FROM txns WHERE msg_id=?", (mails[2]["id"],)).fetchone()[0]
                    con.execute("UPDATE txns SET note='lent for the trip', note_user=1 WHERE id=?", (rid,))
                    n_before = con.execute("SELECT COUNT(*) FROM txns").fetchone()[0]
                with db.tx() as con:
                    sync.forget_range(con, "2000-01-01", "2999-12-31")
                    left = [r["note"] for r in con.execute("SELECT note FROM txns")]
                    self.assertEqual(left, ["lent for the trip"])  # system notes are gone, the owner's stays
                _feed(db, sync, [m for m in mails if m["id"] != mails[2]["id"]], stats)  # its mail is not read again
                with db.tx() as con:
                    self.assertEqual(con.execute("SELECT COUNT(*) FROM txns").fetchone()[0], n_before)
                    self.assertEqual(con.execute("SELECT note FROM txns WHERE id=?", (rid,)).fetchone()[0], "lent for the trip")
                    dangling = con.execute("SELECT COUNT(*) FROM txns WHERE linked_to IS NOT NULL AND linked_to NOT IN"
                                           " (SELECT id FROM txns)").fetchone()[0]
                    self.assertEqual(dangling, 0)
        finally:
            config.DB_PATH = saved


if __name__ == "__main__":
    unittest.main()


class BackfillExactShapes(unittest.TestCase):
    """R2 audit 2026-12-06: owner notes that merely start like a system note must stay owner notes."""
    def test_owner_notes_that_look_like_system_prefixes(self):
        from app import money
        for owner in ("In lieu of November rent", "Charged in error, he paid back", "Cancels flat expense later?",
                      "Refund applied to flat expense - check", "lent for the trip"):
            self.assertFalse(money.is_system_note(owner), owner)
        for system in ("In USD 12.50, not rupees", "Charged in SGD 1.38; check the rupee amount",
                       "Refund applied to flat expense #12", "Cancels flat expense #3", money.NOTE_SAME_REFUND):
            self.assertTrue(money.is_system_note(system), system)

    def test_backfill_on_old_db_marks_owner_notes(self):
        import sqlite3
        from app import money
        con = sqlite3.connect(":memory:")
        con.execute("CREATE TABLE txns (id INTEGER PRIMARY KEY, note TEXT, note_user INT DEFAULT 0)")
        notes = ["In lieu of November rent", "Charged in error, he paid back", "In USD 12.50, not rupees", ""]
        con.executemany("INSERT INTO txns(note) VALUES (?)", [(n,) for n in notes])
        money.backfill_note_user(con)
        got = [r[0] for r in con.execute("SELECT note_user FROM txns ORDER BY id")]
        self.assertEqual(got, [1, 1, 0, 0])
