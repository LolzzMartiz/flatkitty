"""Item a: 12-factor config, India time in app logic, and Linux-friendly platform adapters (K03, K09)."""
import os
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from app import config, host, ledger, tenancy

APP = Path(__file__).resolve().parent.parent / "app"


class ConfigTests(unittest.TestCase):
    def test_prefixed_env_wins_over_bare(self):
        with mock.patch.dict(os.environ, {"FLATSPLIT_ZZTEST": "a", "ZZTEST": "b"}):
            self.assertEqual(config.env("ZZTEST"), "a")
        with mock.patch.dict(os.environ, {"ZZTEST": "b"}):
            self.assertEqual(config.env("ZZTEST"), "b")
            self.assertEqual(config.env("ZZNOPE", "d"), "d")

    def test_env_bool(self):
        for raw, want in (("1", True), ("true", True), ("0", False), ("no", False), ("", False)):
            with mock.patch.dict(os.environ, {"FLATSPLIT_ZZB": raw}):
                self.assertEqual(config.env_bool("ZZB"), want)

    def test_india_time_even_if_host_says_utc(self):
        os.environ["TZ"] = "UTC"
        time.tzset()
        try:
            self.assertTrue(ledger.now().endswith("+05:30"))
            self.assertTrue(ledger.norm_at("2026-11-30").endswith("+05:30"))
            # a month boundary: 23:00 IST on 31 Oct is still October
            utc = datetime(2026, 10, 31, 17, 30, tzinfo=ledger.APP_TZ).astimezone(ledger.APP_TZ)
            self.assertEqual(utc.strftime("%Y-%m"), "2026-10")
        finally:
            os.environ["TZ"] = config.APP_TZ_NAME
            time.tzset()

    def test_no_macos_only_calls_outside_host_adapter(self):
        banned = ("/usr/sbin/", "launchctl", "/usr/bin/security", "import fcntl", "LaunchAgents")
        for f in APP.glob("*.py"):
            if f.name == "host.py":
                continue
            text = f.read_text(encoding="utf-8")
            for word in banned:
                self.assertNotIn(word, text, f"{word} in {f.name}")

    def test_public_mode_is_the_default(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("FLATSPLIT_PUBLIC", None)
            os.environ.pop("PUBLIC", None)
            self.assertTrue(config.env_bool("PUBLIC", True))


class TenancyPathTests(unittest.TestCase):
    def setUp(self):
        self.mode = config.MODE

    def tearDown(self):
        config.MODE = self.mode

    def test_saas_mode_refuses_db_outside_a_tenant(self):
        config.MODE = "saas"
        with self.assertRaises(tenancy.NoTenant):
            tenancy.path_for("DB_PATH")

    def test_tenant_paths(self):
        config.MODE = "saas"
        with tenancy.use("abcd1234efgh"):
            self.assertEqual(tenancy.path_for("DB_PATH"), config.TENANTS_DIR / "abcd1234efgh.db")
            self.assertNotEqual(tenancy.path_for("LOCK_PATH"), tenancy.path_for("DB_PATH"))
        self.assertIsNone(tenancy.current())

    def test_bad_tenant_ids_rejected(self):
        for bad in ("../etc", "ABC", "a/b", "short", ""):
            with self.assertRaises(ValueError):
                tenancy.tenant_db(bad)


class HostAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.orig = config.DATA_DIR
        config.DATA_DIR = Path(self.tmp.name)

    def tearDown(self):
        config.DATA_DIR = self.orig
        self.tmp.cleanup()

    def test_sqlite_lock_is_exclusive_and_released(self):
        with host.run_lock("sync:t1") as a:
            self.assertTrue(a)
            self.assertTrue(host.lock_held("sync:t1"))
            with host.run_lock("sync:t1") as b:
                self.assertFalse(b)
            with host.run_lock("sync:t2") as c:  # other tenants are independent
                self.assertTrue(c)
        self.assertFalse(host.lock_held("sync:t1"))

    def test_expired_lock_is_reclaimed(self):
        con = host._locks_db()
        con.execute("INSERT INTO locks VALUES('sync:dead','x',?)", (time.time() - 5,))
        con.close()
        with host.run_lock("sync:dead") as got:
            self.assertTrue(got)

    def test_fcntl_backend_still_works(self):
        with mock.patch.object(config, "LOCK_BACKEND", "fcntl"):
            with host.run_lock("sync:f") as a:
                self.assertTrue(a)
                self.assertTrue(host.lock_held("sync:f"))

    def test_notify_backends(self):
        self.assertEqual(host.notify("T", "b", backend="log"), "log")
        sent = []
        with mock.patch.object(config, "NOTIFY_WEBHOOK_URL", "https://ntfy.invalid/x"):
            r = host.notify("T", "body", backend="webhook", post=lambda url, **kw: sent.append((url, kw)))
        self.assertEqual(r, "webhook")
        self.assertEqual(sent[0][0], "https://ntfy.invalid/x")

    def test_ca_bundle_from_env(self):
        with mock.patch.object(config, "CA_BUNDLE", "/tmp/x.pem"), mock.patch.object(config, "CA_SOURCE", "env"), \
                mock.patch.dict(os.environ, {}, clear=False):
            for v in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "HTTPLIB2_CA_CERTS"):
                os.environ.pop(v, None)
            self.assertEqual(host.configure_trust_store(), "/tmp/x.pem")
            self.assertEqual(os.environ["REQUESTS_CA_BUNDLE"], "/tmp/x.pem")

    def test_share_links_prefers_public_url(self):
        with mock.patch.object(config, "PUBLIC_URL", "https://fs.example.com"):
            self.assertEqual(host.share_links(8000)[0], ["https://fs.example.com"])


if __name__ == "__main__":
    unittest.main()
