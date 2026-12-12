"""Unit and API tests for app/recurring_api.py and sync hook safety."""

from __future__ import annotations

import base64
import datetime
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config, db, host, docs, gmail_client, ledger, recurring, recurring_api, server, sync


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


class FakeGmailService:
    """Strict read-only stub for googleapiclient Gmail service."""

    _FORBIDDEN = frozenset(
        {
            "modify",
            "trash",
            "untrash",
            "send",
            "insert",
            "batchModify",
            "batchDelete",
            "delete",
            "attachments",
            "update",
            "patch",
        }
    )

    def __init__(self, messages: list[dict]) -> None:
        # Each message: {id, internal_ms, sender, subject, text}
        self._messages = list(messages)
        self._by_id = {m["id"]: m for m in self._messages}
        self.calls: list[tuple] = []

    def __getattr__(self, name: str):
        if name in self._FORBIDDEN:
            raise AssertionError(f"Forbidden Gmail API call: {name}")
        raise AttributeError(name)

    def users(self):
        return _FakeUsers(self)


class _FakeUsers:
    def __init__(self, root: FakeGmailService) -> None:
        self._root = root

    def __getattr__(self, name: str):
        if name in FakeGmailService._FORBIDDEN:
            raise AssertionError(f"Forbidden Gmail API call: {name}")
        raise AttributeError(name)

    def messages(self):
        return _FakeMessages(self._root)


class _FakeMessages:
    def __init__(self, root: FakeGmailService) -> None:
        self._root = root

    def __getattr__(self, name: str):
        if name in FakeGmailService._FORBIDDEN:
            raise AssertionError(f"Forbidden Gmail API call: {name}")
        raise AttributeError(name)

    def list(self, userId: str = "me", q: str = "", maxResults: int = 500):
        self._root.calls.append(("list", userId, q, maxResults))
        return _FakeListRequest(self._root, offset=0, page_size=100)

    def list_next(self, prev_req, prev_resp):
        self._root.calls.append(("list_next", prev_req._offset))
        next_offset = prev_req._offset + prev_req._page_size
        if next_offset >= len(self._root._messages):
            return None
        return _FakeListRequest(self._root, offset=next_offset, page_size=prev_req._page_size)

    def get(self, userId: str = "me", id: str = "", format: str = "full"):
        self._root.calls.append(("get", userId, id, format))
        return _FakeGetRequest(self._root, id)


class _FakeListRequest:
    def __init__(self, root: FakeGmailService, offset: int, page_size: int) -> None:
        self._root = root
        self._offset = offset
        self._page_size = page_size

    def execute(self, num_retries: int = 3):
        chunk = self._root._messages[self._offset : self._offset + self._page_size]
        resp: dict = {"messages": [{"id": m["id"]} for m in chunk]}
        if self._offset + self._page_size < len(self._root._messages):
            resp["nextPageToken"] = f"tok-{self._offset + self._page_size}"
        return resp


class _FakeGetRequest:
    def __init__(self, root: FakeGmailService, msg_id: str) -> None:
        self._root = root
        self._msg_id = msg_id

    def execute(self, num_retries: int = 3):
        m = self._root._by_id[self._msg_id]
        return {
            "id": m["id"],
            "internalDate": str(m["internal_ms"]),
            "payload": {
                "headers": [
                    {"name": "From", "value": m["sender"]},
                    {"name": "Subject", "value": m["subject"]},
                ],
                "mimeType": "text/plain",
                "body": {"data": _b64url(m["text"])},
            },
            "labelIds": [],
        }


class RecurringApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = Path(tempfile.mkdtemp(prefix="flatsplit_rec_api_"))
        cls._orig_data_dir = config.DATA_DIR
        cls._orig_db_path = config.DB_PATH
        cls._orig_lock_path = config.LOCK_PATH

        config.DATA_DIR = cls._tmpdir
        config.DB_PATH = cls._tmpdir / "flatsplit.sqlite"
        config.LOCK_PATH = cls._tmpdir / "sync.lock"
        db.init()

        cls.locked = False
        cls.app = FastAPI()
        cls.app.include_router(
            recurring_api.make_router(server.owner, lambda: cls.locked)
        )

        with db.tx() as con:
            owner_row = con.execute(
                "SELECT id FROM people WHERE is_owner=1 AND active=1"
            ).fetchone()
            assert owner_row is not None
            cls.owner_id = int(owner_row["id"])

            member_row = con.execute(
                "SELECT id FROM people WHERE is_owner=0 AND active=1"
            ).fetchone()
            if member_row is None:
                cur = con.execute(
                    "INSERT INTO people(name, is_owner, color, active) VALUES('MemberTwo', 0, '#123456', 1)"
                )
                cls.member_id = int(cur.lastrowid)
            else:
                cls.member_id = int(member_row["id"])

            expires = (
                datetime.datetime.now().astimezone() + datetime.timedelta(days=10)
            ).isoformat(timespec="seconds")
            created = ledger.now()
            cls.owner_tok = "owner-secret-token-001"
            cls.member_tok = "member-secret-token-002"
            con.execute(
                "INSERT INTO sessions(token, person_id, created, expires) VALUES(?,?,?,?)",
                (server._tok_hash(cls.owner_tok), cls.owner_id, created, expires),
            )
            con.execute(
                "INSERT INTO sessions(token, person_id, created, expires) VALUES(?,?,?,?)",
                (server._tok_hash(cls.member_tok), cls.member_id, created, expires),
            )

        cls.owner_client = TestClient(cls.app, cookies={"fs_session": cls.owner_tok})
        cls.member_client = TestClient(cls.app, cookies={"fs_session": cls.member_tok})
        cls.anon_client = TestClient(cls.app)

    @classmethod
    def tearDownClass(cls) -> None:
        config.DATA_DIR = cls._orig_data_dir
        config.__dict__.pop("DB_PATH", None)  # back to the tenant-aware config.__getattr__
        config.__dict__.pop("LOCK_PATH", None)
        shutil.rmtree(cls._tmpdir, ignore_errors=True)

    def setUp(self) -> None:
        self.__class__.locked = False
        with recurring_api._job_lock:
            recurring_api._job.update(
                {
                    "running": False,
                    "started": None,
                    "finished": None,
                    "read": 0,
                    "signals": 0,
                    "error": None,
                }
            )
        with db.tx() as con:
            con.execute("DELETE FROM recurring_signals")
            con.execute("DELETE FROM recurring_cycles")
            con.execute("DELETE FROM recurring_payees")
            con.execute("DELETE FROM recurring")
            con.execute("DELETE FROM txns")
            con.execute("DELETE FROM settings WHERE key='recurring_backfill_v1'")

    def test_01_auth_owner_only(self) -> None:
        endpoints = [
            ("GET", "/api/recurring", None),
            ("GET", "/api/recurring/summary", None),
            ("GET", "/api/recurring/job", None),
            ("GET", "/api/recurring/1", None),
            ("POST", "/api/recurring", {"name": "Test", "due_day": 5}),
            ("PATCH", "/api/recurring/1", {"name": "Test2"}),
            ("POST", "/api/recurring/1/payees", {"merchant_key": "payee one"}),
            ("POST", "/api/recurring/1/merge", {"other_id": 2}),
            ("POST", "/api/recurring/1/cycles/2026-12-01", {"status": "paid"}),
            ("DELETE", "/api/recurring/1", None),
            ("POST", "/api/recurring/rescan", None),
        ]
        for method, path, payload in endpoints:
            res_anon = self.anon_client.request(method, path, json=payload)
            self.assertEqual(res_anon.status_code, 401, f"anon {method} {path}")

            res_member = self.member_client.request(method, path, json=payload)
            self.assertEqual(res_member.status_code, 403, f"member {method} {path}")

    def test_02_validation(self) -> None:
        r0 = self.owner_client.post(
            "/api/recurring", json={"name": "Gym", "cadence": "monthly", "due_day": 0}
        )
        self.assertEqual(r0.status_code, 422)

        r32 = self.owner_client.post(
            "/api/recurring", json={"name": "Gym", "cadence": "monthly", "due_day": 32}
        )
        self.assertEqual(r32.status_code, 422)

        r_kind = self.owner_client.post(
            "/api/recurring", json={"name": "Gym", "kind": "x", "due_day": 10}
        )
        self.assertEqual(r_kind.status_code, 422)

        r_days = self.owner_client.post(
            "/api/recurring", json={"name": "Prepaid", "cadence": "days"}
        )
        self.assertEqual(r_days.status_code, 400)

        r_mon = self.owner_client.post(
            "/api/recurring", json={"name": "Rent", "cadence": "monthly"}
        )
        self.assertEqual(r_mon.status_code, 400)

        r_status = self.owner_client.get("/api/recurring?status=bogus")
        self.assertEqual(r_status.status_code, 400)

        created = self.owner_client.post(
            "/api/recurring",
            json={"name": "Water", "kind": "utility", "cadence": "monthly", "due_day": 10},
        ).json()
        item_id = created["id"]

        r_bad_due = self.owner_client.post(
            f"/api/recurring/{item_id}/cycles/not-a-date", json={"status": "paid"}
        )
        self.assertEqual(r_bad_due.status_code, 400)

        self.assertEqual(self.owner_client.get("/api/recurring/999999").status_code, 404)
        self.assertEqual(
            self.owner_client.patch("/api/recurring/999999", json={"name": "X"}).status_code,
            404,
        )
        self.assertEqual(
            self.owner_client.delete("/api/recurring/999999").status_code, 404
        )

    def test_03_create_list_detail_and_seen(self) -> None:
        res = self.owner_client.post(
            "/api/recurring",
            json={
                "name": "Rent",
                "kind": "rent",
                "amount": 40000.0,
                "cadence": "monthly",
                "due_day": 1,
                "due_window_end": 5,
                "payees": ["Landlord One"],
            },
        )
        self.assertEqual(res.status_code, 200)
        created = res.json()
        self.assertEqual(created["amount"], 4000000)
        self.assertEqual(created["status"], "active")
        self.assertEqual(created["source"], "manual")
        self.assertEqual(len(created["payees"]), 1)
        self.assertEqual(created["payees"][0]["merchant_key"], "out:landlord one")

        listed = self.owner_client.get("/api/recurring").json()["items"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["id"], created["id"])

        with db.tx() as con:
            con.execute("UPDATE recurring SET seen=0 WHERE id=?", (created["id"],))

        detail = self.owner_client.get(f"/api/recurring/{created['id']}").json()
        self.assertEqual(detail["seen"], 1)
        self.assertFalse(detail["is_new"])

    def test_04_persistence_across_refresh(self) -> None:
        today = datetime.date.today()
        today_str = today.isoformat()
        created = self.owner_client.post(
            "/api/recurring",
            json={
                "name": "Old Rent",
                "kind": "rent",
                "amount": 25000.0,
                "cadence": "monthly",
                "due_day": 5,
                "payees": ["First Landlord"],
            },
        ).json()
        item_id = created["id"]

        # Rename & change category
        p1 = self.owner_client.patch(
            f"/api/recurring/{item_id}",
            json={"name": "Flat Rent", "category": "Bills & Utilities"},
        )
        self.assertEqual(p1.status_code, 200)

        # Replace payee
        p2 = self.owner_client.post(
            f"/api/recurring/{item_id}/payees",
            json={"merchant_key": "Second Landlord", "replace": True},
        )
        self.assertEqual(p2.status_code, 200)
        payees_map = {p["merchant_key"]: p for p in p2.json()["payees"]}
        self.assertEqual(payees_map["out:first landlord"]["active"], 0)
        self.assertEqual(payees_map["out:first landlord"]["until"], today_str)
        self.assertEqual(payees_map["out:second landlord"]["active"], 1)
        self.assertIsNone(payees_map["out:second landlord"]["until"])

        # Mark current cycle paid without txn_id
        cur_due = p2.json()["current_cycle"]["due_on"]
        c_manual = self.owner_client.post(
            f"/api/recurring/{item_id}/cycles/{cur_due}",
            json={"status": "paid", "force": True},
        )
        self.assertEqual(c_manual.status_code, 200)
        self.assertEqual(c_manual.json()["status"], "paid")
        self.assertTrue(c_manual.json()["note"].startswith("Paid outside the app"))

        # Second item marked paid with txn_id
        item2 = self.owner_client.post(
            "/api/recurring",
            json={
                "name": "Broadband",
                "kind": "utility",
                "amount": 999.0,
                "cadence": "monthly",
                "due_day": 12,
            },
        ).json()
        item2_id = item2["id"]
        due2 = item2["current_cycle"]["due_on"]
        with db.tx() as con:
            cur = con.execute(
                """INSERT INTO txns(
                       direction, merchant, merchant_key, category, occurred_at, amount, status
                   ) VALUES('out', 'Fiber Co', 'out:fiber co', 'Bills & Utilities', ?, 99900, 'ok')""",
                (f"{today_str}T10:00:00+05:30",),
            )
            txn_id = int(cur.lastrowid)

        c_txn = self.owner_client.post(
            f"/api/recurring/{item2_id}/cycles/{due2}",
            json={"status": "paid", "txn_id": txn_id},
        )
        self.assertEqual(c_txn.status_code, 200)
        self.assertEqual(c_txn.json()["paid_txn"], txn_id)

        # Pause item 1, end item 2
        self.assertEqual(
            self.owner_client.patch(
                f"/api/recurring/{item_id}", json={"status": "paused"}
            ).status_code,
            200,
        )
        self.assertEqual(
            self.owner_client.patch(
                f"/api/recurring/{item2_id}", json={"status": "ended"}
            ).status_code,
            200,
        )

        # Re-run engine refresh and verify all state persists
        with db.tx() as con:
            recurring.refresh(con, today=today, notify=False)
            d1 = recurring.item_detail(con, item_id, today=today)
            d2 = recurring.item_detail(con, item2_id, today=today)
            assert d1 is not None and d2 is not None
            self.assertEqual(d1["name"], "Flat Rent")
            self.assertEqual(d1["category"], "Bills & Utilities")
            self.assertEqual(d1["status"], "paused")
            d1_payees = {p["merchant_key"]: p for p in d1["payees"]}
            self.assertEqual(d1_payees["out:first landlord"]["until"], today_str)
            self.assertEqual(d1_payees["out:second landlord"]["active"], 1)
            cyc1_map = {c["due_on"]: c for c in d1["cycles"]}
            self.assertEqual(cyc1_map[cur_due]["status"], "paid")

            self.assertEqual(d2["status"], "ended")
            cyc2_map = {c["due_on"]: c for c in d2["cycles"]}
            self.assertEqual(cyc2_map[due2]["status"], "paid")
            self.assertEqual(cyc2_map[due2]["paid_txn"], txn_id)

    def test_05_dismiss_stays_dismissed_across_refresh(self) -> None:
        today = datetime.date.today()
        m2 = today.replace(day=2)
        m1 = recurring.add_months(m2, -1, day=2)

        with db.tx() as con:
            for dt in (m1, m2):
                con.execute(
                    """INSERT INTO txns(
                           direction, merchant, merchant_key, category, occurred_at, amount, status
                       ) VALUES('out', 'Person Alpha', 'out:person alpha', 'Money to People', ?, 1200000, 'ok')""",
                    (f"{dt.isoformat()}T09:00:00+05:30",),
                )
            recurring.refresh(con, today=today, notify=False)

        listed = self.owner_client.get("/api/recurring?status=suggested").json()["items"]
        self.assertEqual(len(listed), 1)
        sug_id = listed[0]["id"]

        res = self.owner_client.patch(
            f"/api/recurring/{sug_id}", json={"status": "dismissed"}
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["status"], "dismissed")

        with db.tx() as con:
            recurring.refresh(con, today=today, notify=False)
            still_suggested = recurring.list_items(
                con, statuses=("suggested",), today=today
            )
            self.assertEqual(still_suggested, [])
            row = con.execute("SELECT status FROM recurring WHERE id=?", (sug_id,)).fetchone()
            self.assertEqual(row["status"], "dismissed")

    def test_06_confirm_suggestion(self) -> None:
        today = datetime.date.today()
        now = ledger.now()
        old_created = (today - datetime.timedelta(days=120)).isoformat()
        with db.tx() as con:
            cur = con.execute(
                """INSERT INTO recurring(
                       name, kind, category, status, source, confidence, cadence,
                       due_day, due_window_end, amount, amount_tolerance, ref,
                       created_at, updated_at, seen
                   ) VALUES('Rent', 'rent', 'Rent & Home', 'suggested', 'pattern', 'medium',
                            'monthly', 1, 5, 4000000, 400000, 'pattern:bucket:rent', ?, ?, 0)""",
                (old_created, now),
            )
            sug_id = int(cur.lastrowid)

        # R6: a rent suggestion needs a payee before it can be accepted
        res = self.owner_client.patch(
            f"/api/recurring/{sug_id}", json={"status": "active"}
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("pay rent to", res.json()["detail"])
        with db.tx() as con:
            st = con.execute("SELECT status FROM recurring WHERE id=?", (sug_id,)).fetchone()["status"]
        self.assertEqual(st, "suggested")

        res = self.owner_client.patch(
            f"/api/recurring/{sug_id}",
            json={"status": "active", "payee": "synthetic.landlord@upi", "amount": 30000.0, "share_pct": 50},
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["status"], "active")
        self.assertEqual(data["share_pct"], 50)
        self.assertEqual(data["amount"], 3000000)
        self.assertEqual(
            [p["merchant_key"] for p in data["payees"] if p["active"]], ["out:synthetic.landlord@upi"]
        )
        self.assertEqual(self.owner_client.get("/api/recurring/summary").json()["month_total"], 1500000)
        # Due on the 1st with a window to the 5th: from the 1st to the 5th this month's cycle is still open (not
        # overdue), so next_due stays on this month's 1st; after the 5th it moves to next month's 1st.
        if today.day <= 5:
            expected_next = today.replace(day=1).isoformat()
        else:
            expected_next = recurring.next_monthly(1, today).isoformat()
        self.assertEqual(data["next_due"], expected_next)

        detail = self.owner_client.get(f"/api/recurring/{sug_id}").json()
        overdue_cycles = [c for c in detail["cycles"] if c["status"] == "overdue"]
        self.assertEqual(overdue_cycles, [])

    def test_07_merge_items_and_self_merge_error(self) -> None:
        today = datetime.date.today()
        a = self.owner_client.post(
            "/api/recurring",
            json={
                "name": "Rental Primary",
                "kind": "subscription",
                "amount": 1500.0,
                "cadence": "monthly",
                "due_day": 15,
                "payees": ["Vendor One"],
            },
        ).json()
        b = self.owner_client.post(
            "/api/recurring",
            json={
                "name": "Rental Duplicate",
                "kind": "subscription",
                "amount": 1500.0,
                "cadence": "monthly",
                "due_day": 15,
                "payees": ["Vendor Two"],
            },
        ).json()

        self.assertEqual(
            self.owner_client.post(
                f"/api/recurring/{a['id']}/merge", json={"other_id": a["id"]}
            ).status_code,
            400,
        )

        with db.tx() as con:
            cur = con.execute(
                """INSERT INTO txns(
                       direction, merchant, merchant_key, category, occurred_at, amount, status, recurring_id
                   ) VALUES('out', 'Vendor Two', 'out:vendor two', 'Rent & Home', ?, 150000, 'ok', ?)""",
                (f"{today.isoformat()}T11:00:00+05:30", b["id"]),
            )
            txn_id = int(cur.lastrowid)

        merged_res = self.owner_client.post(
            f"/api/recurring/{a['id']}/merge", json={"other_id": b["id"]}
        )
        self.assertEqual(merged_res.status_code, 200)
        merged = merged_res.json()
        payee_keys = {p["merchant_key"] for p in merged["payees"]}
        self.assertIn("out:vendor one", payee_keys)
        self.assertIn("out:vendor two", payee_keys)

        with db.tx() as con:
            other_row = con.execute(
                "SELECT status, note FROM recurring WHERE id=?", (b["id"],)
            ).fetchone()
            self.assertEqual(other_row["status"], "dismissed")
            self.assertEqual(other_row["note"], f"Merged into #{a['id']}")
            txn_row = con.execute(
                "SELECT recurring_id FROM txns WHERE id=?", (txn_id,)
            ).fetchone()
            self.assertEqual(txn_row["recurring_id"], a["id"])

    def test_08_delete_manual_vs_email(self) -> None:
        man = self.owner_client.post(
            "/api/recurring",
            json={"name": "Manual Sub", "cadence": "monthly", "due_day": 8},
        ).json()
        del_man = self.owner_client.delete(f"/api/recurring/{man['id']}")
        self.assertEqual(del_man.status_code, 200)
        self.assertEqual(del_man.json(), {"ok": True, "deleted": True})
        self.assertEqual(
            self.owner_client.get(f"/api/recurring/{man['id']}").status_code, 404
        )

        now = ledger.now()
        with db.tx() as con:
            cur = con.execute(
                """INSERT INTO recurring(
                       name, kind, category, status, source, confidence, cadence, due_day,
                       created_at, updated_at, seen
                   ) VALUES('Email Sub', 'subscription', 'Rent & Home', 'active', 'email',
                            'high', 'monthly', 10, ?, ?, 1)""",
                (now, now),
            )
            email_id = int(cur.lastrowid)

        del_email = self.owner_client.delete(f"/api/recurring/{email_id}")
        self.assertEqual(del_email.status_code, 200)
        self.assertEqual(del_email.json(), {"ok": True, "deleted": False})
        after = self.owner_client.get(f"/api/recurring/{email_id}").json()
        self.assertEqual(after["status"], "ended")

    def test_09_rescan_lock_conflict_and_background_job(self) -> None:
        self.__class__.locked = True
        r_busy = self.owner_client.post("/api/recurring/rescan")
        self.assertEqual(r_busy.status_code, 409)

        self.__class__.locked = False
        with mock.patch.object(sync, "connected_accounts", return_value=[]):
            r_ok = self.owner_client.post("/api/recurring/rescan")
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.json(), {"started": True})

            deadline = time.monotonic() + 5.0
            job_state = None
            while time.monotonic() < deadline:
                job_state = self.owner_client.get("/api/recurring/job").json()
                if not job_state["running"] and job_state["finished"] is not None:
                    break
                time.sleep(0.02)
            assert job_state is not None
            self.assertFalse(job_state["running"])
            self.assertIsNotNone(job_state["finished"])
            self.assertIsNone(job_state["error"])

    def test_10_backfill_caps_rate_limits_oldest_first_and_idempotent(self) -> None:
        fixtures_path = Path(__file__).parent / "fixtures" / "recurring" / "emails.json"
        cases = json.loads(fixtures_path.read_text(encoding="utf-8"))["cases"]
        by_name = {c["name"]: c for c in cases}

        cred_case = by_name["cred_sbi_statement"]
        rentickle_case = by_name["rentickle_order"]

        # Build 250 messages: two real fixture messages placed near the end (newer timestamps)
        # and 248 older filler messages so we verify 200 cap, oldest-first ordering, and rate limiting.
        base_ms = 1790000000000
        msgs: list[dict] = []
        for idx in range(248):
            msgs.append(
                {
                    "id": f"m-{idx:04d}",
                    "internal_ms": base_ms + idx * 1000,
                    "sender": "Noise",
                    "subject": "Nothing",
                    "text": "Unrelated text",
                }
            )
        # Put the two fixture messages in the first 200 listed ids, out of chronological order
        msgs[5] = {
            "id": "m-newer-rentickle",
            "internal_ms": base_ms + 900_000,
            "sender": rentickle_case["sender"],
            "subject": rentickle_case["subject"],
            "text": rentickle_case["text"],
        }
        msgs[10] = {
            "id": "m-older-cred",
            "internal_ms": base_ms + 500_000,
            "sender": cred_case["sender"],
            "subject": cred_case["subject"],
            "text": cred_case["text"],
        }

        fake_svc = FakeGmailService(msgs)
        sleeps: list[float] = []
        now_t = [100.0]

        def fake_clock() -> float:
            return now_t[0]

        def fake_sleep(dt: float) -> None:
            sleeps.append(dt)
            now_t[0] += dt

        observed_order: list[str] = []
        orig_safe_observe = recurring.safe_observe

        def spy_observe(con, msg, rec=None, files=None, log=print, today=None):
            observed_order.append(msg["id"])
            return orig_safe_observe(con, msg, rec=rec, files=files, log=log, today=today)

        with mock.patch.object(recurring, "safe_observe", side_effect=spy_observe):
            with db.tx() as con:
                res1 = recurring_api.backfill(
                    con,
                    fake_svc,
                    start_date="2026-09-01",
                    max_msgs=200,
                    per_sec=4.0,
                    sleep=fake_sleep,
                    clock=fake_clock,
                )

        get_calls = [c for c in fake_svc.calls if c[0] == "get"]
        self.assertLessEqual(len(get_calls), 200)
        self.assertEqual(res1["listed"], 200)
        self.assertEqual(res1["read"], 200)
        self.assertEqual(res1["signals"], 2)

        # Rate-limit spacing >= 0.25 s on every read after the first
        self.assertEqual(len(sleeps), 199)
        for s in sleeps:
            self.assertGreaterEqual(s, 0.25 - 1e-9)

        # Oldest-first observe order
        self.assertLess(
            observed_order.index("m-older-cred"),
            observed_order.index("m-newer-rentickle"),
        )

        # Items were created from the fixture signals
        with db.tx() as con:
            items = con.execute("SELECT name, kind, ref, amount FROM recurring").fetchall()
            refs = {r["ref"]: dict(r) for r in items}
            self.assertIn("5511", refs)
            self.assertEqual(refs["5511"]["kind"], "card_bill")
            self.assertIn("700200300", refs)
            self.assertEqual(refs["700200300"]["amount"], 182203)

        # Second run skips already-observed signal message IDs
        fake_svc_2 = FakeGmailService(msgs[:20])
        with db.tx() as con:
            res2 = recurring_api.backfill(
                con,
                fake_svc_2,
                start_date="2026-09-01",
                max_msgs=200,
                per_sec=4.0,
                sleep=lambda _: None,
                clock=lambda: 0.0,
            )
        get_calls_2 = [c[2] for c in fake_svc_2.calls if c[0] == "get"]
        self.assertNotIn("m-older-cred", get_calls_2)
        self.assertNotIn("m-newer-rentickle", get_calls_2)
        self.assertEqual(res2["skipped"], 2)

    def test_11_backfill_all_done_flag_and_lock_handling(self) -> None:
        msgs = [
            {
                "id": "m-bk-1",
                "internal_ms": 1791000000000,
                "sender": "Furlenco",
                "subject": "Your subscription is renewed",
                "text": "Hi Asha, your subscription is renewed for 14 Dec 2026 - 13 Jan 2027. Amount paid ₹925.50.",
            }
        ]
        fake_svc = FakeGmailService(msgs)

        with mock.patch.object(sync, "connected_accounts", return_value=["acct-one"]), mock.patch.object(
            gmail_client, "service", return_value=fake_svc
        ):
            r1 = recurring_api.backfill_all(force=False, max_msgs=200)
            self.assertEqual(r1["read"], 1)
            self.assertEqual(r1["signals"], 1)
            self.assertIsNone(r1["error"])

            with db.tx() as con:
                self.assertEqual(db.setting(con, "recurring_backfill_v1"), "done")

            # Second call without force skips immediately
            r2 = recurring_api.backfill_all(force=False, max_msgs=200)
            self.assertEqual(r2, {"skipped": "done"})

        # When sync.lock is held, backfill_all returns {"skipped": "sync running"}
        with host.run_lock(host.tenant_lock_name()) as got:
            self.assertTrue(got)
            r3 = recurring_api.backfill_all(force=True, max_msgs=200)
            self.assertEqual(r3, {"skipped": "sync running"})

    def test_12_sync_hook_safety(self) -> None:
        logged: list[str] = []
        msg = {"id": "msg-err-1", "internal_ms": 1791000000000, "sender": "X", "subject": "Y"}
        rec = {"skip": "not a spend", "marker": 42}

        with db.tx() as con, mock.patch.object(
            recurring, "safe_observe", side_effect=RuntimeError("boom")
        ):
            sync._observe_recurring(con, msg, rec, None, logged.append)

        self.assertEqual(len(logged), 1)
        self.assertIn("RuntimeError", logged[0])
        self.assertEqual(rec, {"skip": "not a spend", "marker": 42})


    def test_13_job_not_stuck_after_early_skip(self) -> None:
        """A background start that is skipped (sync lock held) must not leave the job marked running."""
        with host.run_lock(host.tenant_lock_name()) as got:
            self.assertTrue(got)
            self.assertTrue(recurring_api.start_backfill(force=True, log=lambda _m: None))
            for _ in range(100):
                if not recurring_api._job["running"]:
                    break
                time.sleep(0.05)
        self.assertFalse(recurring_api._job["running"])
        self.assertIn("sync running", recurring_api._job["error"] or "")

    def test_14_notify_toggle_round_trip(self) -> None:
        """The opt-in notification setting defaults off, is owner-only, and keeps start_date untouched."""
        full = TestClient(server.app, cookies={"fs_session": self.owner_tok})
        member = TestClient(server.app, cookies={"fs_session": self.member_tok})
        with db.tx() as con:
            start_before = db.setting(con, "start_date")
        self.assertIs(self.owner_client.get("/api/recurring/summary").json()["notify"], False)
        self.assertEqual(member.post("/api/setup/settings", json={"recurring_notify": True}).status_code, 403)
        self.assertEqual(full.post("/api/setup/settings", json={"recurring_notify": True}).status_code, 200)
        self.assertIs(self.owner_client.get("/api/recurring/summary").json()["notify"], True)
        self.assertEqual(full.post("/api/setup/settings", json={"recurring_notify": False}).status_code, 200)
        self.assertIs(self.owner_client.get("/api/recurring/summary").json()["notify"], False)
        with db.tx() as con:
            self.assertEqual(db.setting(con, "start_date"), start_before)


    def _mk_item(self, name: str = "Synthetic Gym", payee: str = "Synth Gym Co", amount: float = 1500.0) -> int:
        r = self.owner_client.post(
            "/api/recurring",
            json={"name": name, "kind": "subscription", "amount": amount, "cadence": "monthly",
                  "due_day": 10, "payees": [payee]},
        )
        self.assertEqual(r.status_code, 200)
        return int(r.json()["id"])

    def test_15_manual_mark_refuses_future_cycle_unless_forced(self) -> None:
        """R2: a cycle due well ahead can't be marked paid by accident; a forced mark is recorded."""
        item_id = self._mk_item()
        future = (datetime.date.today() + datetime.timedelta(days=20)).isoformat()
        r = self.owner_client.post(f"/api/recurring/{item_id}/cycles/{future}", json={"status": "paid"})
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["detail"]["error"], "too_early")
        with db.tx() as con:
            row = con.execute(
                "SELECT status FROM recurring_cycles WHERE recurring_id=? AND due_on=?", (item_id, future)
            ).fetchone()
        self.assertNotEqual(row["status"] if row else None, "paid")

        r2 = self.owner_client.post(
            f"/api/recurring/{item_id}/cycles/{future}", json={"status": "paid", "force": True}
        )
        self.assertEqual(r2.status_code, 200)
        body = r2.json()
        self.assertEqual(body["status"], "paid")
        self.assertIn("forced early mark", body["note"])
        self.assertEqual(body["paid_on"], future)  # due date, never the click date

    def test_16_manual_mark_dates_from_txn_then_due_never_click(self) -> None:
        """R2: no txn given -> paid_on is the likely payment's date, else the due date; picked date wins."""
        item_id = self._mk_item()
        today = datetime.date.today()
        due = (today - datetime.timedelta(days=12)).isoformat()
        paid_day = (today - datetime.timedelta(days=14)).isoformat()
        with db.tx() as con:
            con.execute(
                """INSERT INTO txns(direction, merchant, merchant_key, category, occurred_at, amount, status)
                   VALUES('out', 'Synth Gym Co', 'out:synth gym co', 'Other', ?, 150000, 'ok')""",
                (f"{paid_day}T09:00:00+05:30",),
            )
            con.execute(  # matched by the engine on refresh otherwise; keep it unmatched for this test
                "UPDATE txns SET recurring_id=999999"
            )
        cands = self.owner_client.get(f"/api/recurring/{item_id}/cycles/{due}/candidates").json()
        self.assertEqual(cands["candidates"], [])  # linked to another item -> not a candidate
        with db.tx() as con:
            con.execute("UPDATE txns SET recurring_id=NULL")
            con.execute("DELETE FROM recurring_cycles WHERE recurring_id=?", (item_id,))
        cands = self.owner_client.get(f"/api/recurring/{item_id}/cycles/{due}/candidates").json()
        self.assertEqual(len(cands["candidates"]), 1)
        self.assertEqual(cands["candidates"][0]["date"], paid_day)
        self.assertIsNone(cands["too_early_days"])

        with db.tx() as con:  # cycle exists but txn stays free (simulate an engine miss)
            con.execute(
                "INSERT OR IGNORE INTO recurring_cycles(recurring_id, due_on, amount, status) VALUES(?,?,150000,'overdue')",
                (item_id, due),
            )
        with mock.patch.object(recurring, "refresh_item"):
            r = self.owner_client.post(f"/api/recurring/{item_id}/cycles/{due}", json={"status": "paid"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["paid_on"], paid_day)
        self.assertNotEqual(r.json()["paid_on"], today.isoformat())

        # No candidate -> due date
        due2 = (today - datetime.timedelta(days=60)).isoformat()
        r2 = self.owner_client.post(f"/api/recurring/{item_id}/cycles/{due2}", json={"status": "paid"})
        self.assertEqual(r2.json()["paid_on"], due2)
        self.assertIn("due date", r2.json()["note"])

        # Explicit date wins; a future date is refused
        due3 = (today - datetime.timedelta(days=90)).isoformat()
        picked = (today - datetime.timedelta(days=88)).isoformat()
        r3 = self.owner_client.post(
            f"/api/recurring/{item_id}/cycles/{due3}", json={"status": "paid", "paid_on": picked}
        )
        self.assertEqual(r3.json()["paid_on"], picked)
        tomorrow = (today + datetime.timedelta(days=1)).isoformat()
        r4 = self.owner_client.post(
            f"/api/recurring/{item_id}/cycles/{due3}", json={"status": "paid", "paid_on": tomorrow}
        )
        self.assertEqual(r4.status_code, 400)


if __name__ == "__main__":
    unittest.main()

