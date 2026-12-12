"""Shared setup for the SaaS suites: a temp DATA_DIR, SaaS mode on, plain-http cookies, a fresh control DB."""
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from fastapi.testclient import TestClient

from app import config, control, mailer, server


class SaasCase(unittest.TestCase):
    ip_limit = 1000
    acct_limit = 5

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="fs_saas_"))
        config.__dict__.pop("DB_PATH", None)
        config.__dict__.pop("LOCK_PATH", None)
        self.patches = [
            mock.patch.object(config, "DATA_DIR", self.tmp),
            mock.patch.object(config, "CONTROL_DB_PATH", self.tmp / "control.sqlite"),
            mock.patch.object(config, "TENANTS_DIR", self.tmp / "tenants"),
            mock.patch.object(config, "MODE", "saas"),
            mock.patch.object(config, "PUBLIC", False),
            mock.patch.object(config, "FEATURE_SIGNUP", True),
            mock.patch.object(config, "TRUST_PROXY", True),
            mock.patch.object(config, "RATE_IP_PER_MIN", self.ip_limit),
            mock.patch.object(config, "RATE_ACCOUNT_PER_HOUR", self.acct_limit),
            mock.patch.object(config, "LLM_PROVIDER", "off"),
            mock.patch.object(config, "MAIL_BACKEND", "log"),
            mock.patch.object(server, "SAAS", True),
        ]
        for p in self.patches:
            p.start()
        mailer.outbox.clear()
        control.init()
        self.setup_token = control.ensure_setup_token(log=lambda *_: None)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def client(self, ip="10.0.0.1"):
        return TestClient(server.app, headers={"X-Real-IP": ip})

    def make_owner(self, email="owner@example.com", password="correct horse battery", name="Owner A",
                   household="Flat A", ip="10.0.0.1"):
        c = self.client(ip)
        if self.setup_token:
            r = c.post("/api/auth/setup", json={"setup_token": self.setup_token, "email": email, "password": password,
                                                "name": name, "household": household})
            self.setup_token = None
        else:
            r = c.post("/api/auth/signup", json={"email": email, "password": password, "name": name,
                                                 "household": household})
            self.assertEqual(r.status_code, 200, r.text)
            r = c.post("/api/auth/otp/verify", json={"email": email, "code": self.last_code(email),
                                                     "password": password, "name": name, "household": household})
        self.assertEqual(r.status_code, 200, r.text)
        return c

    def last_code(self, to):
        for m in reversed(mailer.outbox):
            if m["to"] == to and "code is" in m["body"]:
                return m["body"].split("code is ")[1][:6]
        return None
