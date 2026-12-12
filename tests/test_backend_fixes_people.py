"""Owner adding their own email must not demote them; changing a flatmate's email revokes the old address."""
from tests.test_member_expenses import MemberExpenseCase


class PeopleFixTests(MemberExpenseCase):
    def test_owner_cannot_add_own_email_as_flatmate(self):
        a = self.make_owner()
        r = a.post("/api/people", json={"name": "Me2", "email": "owner@example.com"})
        self.assertEqual(r.status_code, 409, r.text)
        self.assertTrue(a.get("/api/me").json()["is_owner"])
        self.assertEqual(len(a.get("/api/household").json()["people"]), 1)  # no stray person row

    def test_changing_email_drops_old_membership_and_sessions(self):
        a = self.make_owner()
        m = self.join(a, email="old@example.com")
        mid = m.get("/api/me").json()["id"]
        r = a.patch(f"/api/people/{mid}", json={"email": "new@example.com"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(m.get("/api/me").status_code, 401)  # old session is dead
        from app import control
        with control.tx() as c:
            u = control.get_user_by_email(c, "old@example.com")
            self.assertEqual(c.execute("SELECT COUNT(*) FROM memberships WHERE user_id=?", (u["id"],)).fetchone()[0], 0)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM invites WHERE email=?", ("new@example.com",)).fetchone()[0], 1)
