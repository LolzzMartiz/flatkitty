"""Item f: backups round-trip, and the deploy files keep their safety properties (no Docker needed)."""
import re
import sqlite3
import types
import tempfile
import unittest
from pathlib import Path

from app import backup

ROOT = Path(__file__).resolve().parent.parent
PW = "correct horse battery staple 42"


class BackupTests(unittest.TestCase):
    def test_snapshot_upload_restore(self):
        with tempfile.TemporaryDirectory() as t:
            data = Path(t) / "data"
            (data / "tenants").mkdir(parents=True)
            for name in ("control.sqlite", "tenants/aaaa1111bbbb2222.db"):
                con = sqlite3.connect(data / name)
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("CREATE TABLE x(v)")
                con.execute("INSERT INTO x VALUES(?)", (name,))
                con.commit()
                con.close()
            archive = backup.snapshot(data, Path(t) / "out", passphrase=PW)
            self.assertEqual(archive.stat().st_mode & 0o077, 0)
            calls = []

            def fake(cmd, **kw):
                calls.append(cmd)
                return types.SimpleNamespace(stdout="[ocicrypt]\ntype = crypt\n")
            self.assertTrue(backup.upload(archive, "ocicrypt:", run=fake))
            self.assertEqual(calls[-1][:2], ["rclone", "copyto"])
            self.assertFalse(backup.upload(archive, ""))
            restored = backup.restore(archive, Path(t) / "restore", passphrase=PW)
            self.assertEqual(sorted(map(str, restored)), ["control.sqlite", "tenants/aaaa1111bbbb2222.db"])
            v = sqlite3.connect(Path(t) / "restore" / "tenants/aaaa1111bbbb2222.db").execute("SELECT v FROM x").fetchone()[0]
            self.assertEqual(v, "tenants/aaaa1111bbbb2222.db")


class DeployFileTests(unittest.TestCase):
    def test_dockerfile(self):
        d = (ROOT / "Dockerfile").read_text()
        self.assertIn("FROM python:3.12-slim", d)
        self.assertRegex(d, r"(?m)^USER app$")
        self.assertIn("HEALTHCHECK", d)
        self.assertNotIn("paddle", d)

    def test_compose_services_and_limits(self):
        c = (ROOT / "docker-compose.yml").read_text()
        for svc in ("web:", "worker:", "llm:", "caddy:", "backup:"):
            self.assertIn(f"\n  {svc}", c)
        self.assertIn('profiles: ["llm"]', c)
        limits = re.findall(r"mem_limit: (\d+)([mg])", c)
        total_mb = sum(int(n) * (1024 if u == "g" else 1) for n, u in limits)
        self.assertEqual(len(limits), 5)
        self.assertLess(total_mb, 9 * 1024)   # leaves room for the OS on a 12 GB A1

    def test_env_example_has_no_real_secrets(self):
        e = (ROOT / ".env.example").read_text()
        for key in ("SMTP_PASSWORD=", "RCLONE_CONFIG_OCI_SECRET_ACCESS_KEY=", "RCLONE_CONFIG_OCICRYPT_PASSWORD="):
            line = next(l for l in e.splitlines() if l.startswith(key))
            self.assertEqual(line.split("#")[0].strip(), key)

    def test_deploy_guide_covers_baseline(self):
        g = (ROOT / "DEPLOY.md").read_text()
        for word in ("ufw", "fail2ban", "PasswordAuthentication no", "unattended-upgrades", "docker compose up",
                     "Cloudflare", "setup token"):
            self.assertIn(word, g)


class PrivacyTests(unittest.TestCase):
    def test_policy_is_served_and_marked_draft(self):
        from fastapi.testclient import TestClient
        from app import server
        r = TestClient(server.app).get("/privacy")
        self.assertEqual(r.status_code, 200)
        self.assertIn("DRAFT FOR LEGAL REVIEW", r.text[:400])
        for must in ("Grievance", "processors", "Data Protection Board", "same server", "Erasure"):
            self.assertIn(must.lower(), r.text.lower())
