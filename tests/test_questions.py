"""Questions queue (2026-12-06), SaaS build: grouped near-identical card charges, foreign-currency amounts, learned
answers, Zomato order+alert 53 minutes apart, backfill consistency, and per-household isolation. Synthetic data only."""
import sqlite3
import unittest
from datetime import datetime

from app import brain, control, db, ledger, mailer, money, questions, sync, tenancy
from tests.saas_fixture import SaasCase

HDFC = "HDFC Bank InstaAlerts <alerts@hdfcbank.net>"


def _ms(iso):
    return int(datetime.fromisoformat(iso).timestamp() * 1000)


def _alert(gid, iso, amount="SGD 1.38", merchant="ORACLESINGAPORE", tail=""):
    d = f"{iso[8:10]}-{iso[5:7]}-{iso[:4]}"
    t = f"{amount} is debited from your HDFC Bank Credit Card ending 1111 towards {merchant} on {d}.{tail}"
    return {"id": gid, "internal_ms": _ms(iso), "sender": HDFC, "subject": "Transaction alert", "message_id": f"<{gid}@x>",
            "channel": "gmail", "text": t, "html": "", "attachments": [], "labels": []}


class QuestionsBase(unittest.TestCase):
    def setUp(self):
        self.con = sqlite3.connect(":memory:")
        self.con.row_factory = sqlite3.Row
        db.apply_schema(self.con)
        self.stats = {"created": 0, "ignored": 0, "failed": 0, "amount": 0}

    def ingest(self, msg):
        sync.ingest(self.con, msg, msg["id"], "a@x.com", {"model": "none"}, lambda: "", self.stats, lambda *a: None)
        self.con.commit()

    def oracle_three(self):
        for gid, iso in (("o1", "2026-12-02T10:32:00+05:30"), ("o2", "2026-12-02T10:35:00+05:30"), ("o3", "2026-12-05T11:00:00+05:30")):
            self.ingest(_alert(gid, iso))

    def live(self):
        return self.con.execute("SELECT * FROM expenses WHERE status IN ('unassigned','review') ORDER BY id").fetchall()

    def n(self, sql):
        return self.con.execute(sql).fetchone()[0]

    def dup_q(self):
        return [q for q in questions.list_questions(self.con) if q["kind"] == "possible_duplicate"]


class Cases(QuestionsBase):
    def test_oracle_three_alerts_become_one_grouped_question(self):
        self.oracle_three()
        live = self.live()
        self.assertEqual(len(live), 1)  # not three spends waiting for assignment
        self.assertEqual(self.n("SELECT COUNT(*) FROM txns"), 1)
        self.assertNotEqual(live[0]["total"], 138)  # SGD 1.38 is not Rs 1.38
        self.assertEqual((live[0]["currency"], live[0]["fx_minor"], live[0]["approx"]), ("SGD", 138, 1))
        self.assertEqual(self.n("SELECT COUNT(*) FROM expenses WHERE status='linked' AND question_id IS NOT NULL"), 2)
        dq = self.dup_q()
        self.assertEqual((len(dq), len(dq[0]["items"]), dq[0]["suggested"]), (1, 3, "hold"))
        fx = [q for q in questions.list_questions(self.con) if q["kind"] == "foreign_amount"]
        self.assertEqual(len(fx), 1)
        self.assertIn("SGD 1.38", fx[0]["title"])

    def test_hold_answer_learns_and_next_charge_resolves_itself(self):
        self.oracle_three()
        questions.answer(self.con, self.dup_q()[0]["id"], "hold")
        self.assertEqual((self.live(), self.n("SELECT COUNT(*) FROM txns")), ([], 0))
        self.assertEqual(questions.list_questions(self.con), [])
        self.assertEqual(brain.remembered(self.con, "dup:" + brain.key_for("ORACLESINGAPORE"))["category"], "hold")
        self.ingest(_alert("o4", "2026-12-07T09:00:00+05:30"))
        self.assertEqual((questions.list_questions(self.con), self.live()), ([], []))
        self.assertEqual(money.backfill(self.con), 0)

    def test_separate_answer_books_all_and_never_asks_again(self):
        self.oracle_three()
        questions.answer(self.con, self.dup_q()[0]["id"], "separate")
        self.assertEqual((len(self.live()), self.n("SELECT COUNT(*) FROM txns")), (3, 3))
        self.ingest(_alert("o4", "2026-12-07T09:00:00+05:30"))
        self.assertEqual((len(self.live()), self.dup_q()), (4, []))

    def test_dup_answer_keeps_first_only_and_cannot_be_answered_twice(self):
        self.oracle_three()
        qid = self.dup_q()[0]["id"]
        questions.answer(self.con, qid, "dup")
        self.assertEqual(len(self.live()), 1)
        with self.assertRaises(questions.AnswerError):
            questions.answer(self.con, qid, "dup")

    def test_foreign_answer_sets_inr_and_learns_rate(self):
        self.ingest(_alert("n1", "2026-12-02T10:32:00+05:30", "USD 12.00", "NETFLIX.COM"))
        q = questions.list_questions(self.con)[0]
        self.assertEqual((q["kind"], q["suggested"]), ("foreign_amount", "accept"))
        with self.assertRaises(questions.AnswerError):
            questions.answer(self.con, q["id"], "custom")
        questions.answer(self.con, q["id"], "custom", 1050.50)
        e = self.con.execute("SELECT * FROM expenses").fetchone()
        self.assertEqual((e["total"], e["approx"], e["status"]), (105050, 0, "unassigned"))
        self.assertEqual(self.n("SELECT amount FROM txns"), 105050)
        self.ingest(_alert("n2", "2026-12-20T10:32:00+05:30", "USD 10.00", "SPOTIFY.COM"))
        self.assertEqual(questions.list_questions(self.con), [])  # learned rate: no new question
        e2 = self.con.execute("SELECT * FROM expenses WHERE id=2").fetchone()
        self.assertEqual((e2["total"], e2["approx"]), (round(1000 * 1050.5 / 12), 1))

    def test_inr_stated_in_the_alert_needs_no_question(self):
        self.ingest(_alert("n1", "2026-12-02T10:32:00+05:30", "USD 12.00", "NETFLIX.COM", " Equivalent to INR 1,020.00."))
        e = self.con.execute("SELECT * FROM expenses").fetchone()
        self.assertEqual((e["total"], e["approx"], questions.list_questions(self.con)), (102000, 0, []))

    def test_zomato_order_and_card_alert_53_minutes_apart_are_one_spend(self):
        self.con.execute("INSERT INTO emails(msg_id, sender) VALUES('z-inv', 'Zomato <noreply@zomato.com>')")
        eid = ledger.create_expense(self.con, {"kind": "invoice", "merchant": "Zomato", "occurred_at": "2026-12-05T22:58:00+05:30",
                                               "total": 16692, "parts": [], "sender": "Zomato <noreply@zomato.com>"},
                                    msg_id="z-inv", account="a@x.com")
        money.record_spend(self.con, eid, {}, None, decided={"category": "Food", "category_source": "rule", "merchant_key": "out:zomato"})
        self.con.commit()
        self.ingest(_alert("z-al", "2026-12-05T23:51:00+05:30", "Rs.166.92", "ZOMATO"))
        self.assertEqual(self.n("SELECT COUNT(*) FROM txns WHERE status='ok'"), 1)
        self.assertEqual(self.n("SELECT COUNT(*) FROM expenses WHERE status<>'linked'"), 1)
        self.assertEqual(money.backfill(self.con), 0)  # the linked alert is intentionally txn-less
        self.assertEqual(self.n("SELECT COUNT(*) FROM txns"), 1)

    def test_backfill_mirrors_plain_expense_but_skips_linked_and_held(self):
        mk = lambda m, h: ledger.create_expense(self.con, {"kind": "invoice", "merchant": m, "occurred_at": f"2026-12-01T{h}:00+05:30",
                                                           "total": 5000, "parts": []})
        a, b, c = mk("Cafe", 10), mk("Cafe2", 11), mk("Cafe3", 12)
        self.con.execute("UPDATE expenses SET status='linked', linked_to=? WHERE id=?", (a, b))
        self.con.execute("UPDATE expenses SET status='ignored', question_id=7 WHERE id=?", (c,))
        self.assertEqual(money.backfill(self.con), 1)
        self.assertEqual([r[0] for r in self.con.execute("SELECT expense_id FROM txns")], [a])
        self.assertEqual(money.backfill(self.con), 0)


class Isolation(SaasCase):
    def _tid(self, email):
        with control.tx() as c:
            return c.execute("SELECT m.tenant_id FROM memberships m JOIN users u ON u.id=m.user_id WHERE u.email=?", (email,)).fetchone()[0]

    def _seed(self, tid, title):
        with tenancy.use(tid), db.tx() as con:
            return questions.open_question(con, "possible_duplicate", "dup:x", title, "d", [], questions.DUP_OPTIONS, "dup")[0]

    def test_each_household_only_sees_and_answers_its_own_questions(self):
        a = self.make_owner()
        b = self.make_owner("b@example.com", name="Owner B", household="Flat B", ip="10.0.0.2")
        qa = self._seed(self._tid("owner@example.com"), "Flat A question")
        self._seed(self._tid("b@example.com"), "Flat B question")
        self.assertEqual([q["title"] for q in a.get("/api/questions").json()["questions"]], ["Flat A question"])
        self.assertEqual([q["title"] for q in b.get("/api/questions").json()["questions"]], ["Flat B question"])
        # B answering A's id hits B's own table: B's question with the same number is B's, never A's
        r = a.post(f"/api/questions/{qa}/answer", json={"option": "separate"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(a.get("/api/questions").json()["open"], 0)
        self.assertEqual(b.get("/api/questions").json()["open"], 1)  # untouched
        self.assertEqual(b.post("/api/questions/9999/answer", json={"option": "dup"}).status_code, 404)

    def test_flatmate_and_anonymous_cannot_read_or_answer(self):
        owner = self.make_owner()
        qid = self._seed(self._tid("owner@example.com"), "Flat A question")
        owner.post("/api/people", json={"name": "Kiran", "email": "kiran@example.com"})
        k = self.client("10.7.0.3")
        k.post("/api/auth/otp/request", json={"email": "kiran@example.com"})
        k.post("/api/auth/otp/verify", json={"email": "kiran@example.com", "code": self.last_code("kiran@example.com")})
        self.assertEqual(k.get("/api/questions").status_code, 403)
        self.assertEqual(k.post(f"/api/questions/{qid}/answer", json={"option": "dup"}).status_code, 403)
        anon = self.client("10.0.0.9")
        self.assertEqual(anon.get("/api/questions").status_code, 401)
        self.assertEqual(anon.post(f"/api/questions/{qid}/answer", json={"option": "dup"}).status_code, 401)
        self.assertEqual(owner.get("/api/questions").json()["open"], 1)


if __name__ == "__main__":
    unittest.main()
