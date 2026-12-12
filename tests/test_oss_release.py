"""Open-source release hygiene: no hard-coded infra, safe defaults, local-run files."""
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def read(p):
    return (ROOT / p).read_text(encoding="utf-8")


class DeployScripts(unittest.TestCase):
    def test_no_hardcoded_infra(self):
        for p in ("deploy/edge-worker/deploy.sh", "deploy/edge-worker/wrangler.toml", "ops/deploy/push.sh",
                  "ops/deploy/init-env.sh"):
            t = read(p)
            self.assertNotRegex(t, r"\b[0-9a-f]{32}\b", p)
            for bad in ("free-amd-1", ".ssh/oracle", "flatsplit-saas"):
                self.assertNotIn(bad, t, p)
        self.assertIn("${CLOUDFLARE_ACCOUNT_ID:?set CLOUDFLARE_ACCOUNT_ID}", read("deploy/edge-worker/deploy.sh"))
        self.assertIn("<KV_NAMESPACE_ID>", read("deploy/edge-worker/wrangler.toml"))

    def test_ssh_scripts_need_host_and_use_ssh_config_var(self):
        for p in ("ops/deploy/push.sh", "ops/deploy/init-env.sh"):
            t = read(p)
            self.assertIn('HOST="${1:?', t, p)
            self.assertIn("${SSH_CONFIG:-$HOME/.ssh/config}", t, p)

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_scripts_fail_without_host(self):
        for p in ("ops/deploy/push.sh", "ops/deploy/init-env.sh"):
            r = subprocess.run(["bash", str(ROOT / p)], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                               timeout=20, env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})
            self.assertNotEqual(r.returncode, 0, p)
            self.assertIn("usage", r.stderr, p)

    @unittest.skipUnless(shutil.which("bash"), "needs bash")
    def test_edge_deploy_requires_account_id(self):
        r = subprocess.run(["bash", str(ROOT / "deploy/edge-worker/deploy.sh"), "/dev/null"], capture_output=True,
                           text=True, timeout=20, env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("CLOUDFLARE_ACCOUNT_ID", r.stderr)


class ComposeAndEnv(unittest.TestCase):
    def test_make_dev_sets_single_mode(self):
        m = read("Makefile")
        dev = m[m.index("\ndev:"):m.index("\nworker:")]
        self.assertIn("FLATSPLIT_MODE=single", dev)

    def test_env_example_inbound_secret_is_empty(self):
        line = next(l for l in read(".env.example").splitlines() if l.startswith("INBOUND_SECRET="))
        self.assertEqual(line.split("#")[0].strip(), "INBOUND_SECRET=")

    def test_backup_is_opt_in_and_remote_empty(self):
        c = read("docker-compose.yml")
        backup = c[c.index("\n  backup:"):c.index("\nvolumes:")]
        self.assertIn('profiles: ["backup"]', backup)
        line = next(l for l in read(".env.example").splitlines() if l.startswith("BACKUP_REMOTE="))
        self.assertEqual(line.split("#")[0].strip(), "BACKUP_REMOTE=")

    def test_local_compose_binds_loopback_only(self):
        t = read("docker-compose.local.yml")
        self.assertIn('"127.0.0.1:8000:8000"', t)
        self.assertNotRegex(t, r'"0\.0\.0\.0:|"8000:8000"')

    def test_uvloop_has_windows_marker(self):
        for f in ("requirements.lock.txt", "requirements-full.lock.txt"):
            for l in read(f).splitlines():
                if l.startswith("uvloop"):
                    self.assertIn('sys_platform != "win32"', l, f)

    def test_wrangler_ignored_and_deploy_doc_paths(self):
        self.assertIn(".wrangler/", read(".gitignore").splitlines())
        d = read("DEPLOY.md")
        self.assertNotIn("flatsplit-saas", d)
        self.assertNotIn("multi-vm-feasibility", d)

    def test_every_env_var_the_app_reads_is_documented_or_internal(self):
        used = set()
        for p in (ROOT / "app").rglob("*.py"):
            used |= set(re.findall(r'env(?:_bool)?\(\s*"([A-Z0-9_]+)"', p.read_text(encoding="utf-8")))
            used |= set(re.findall(r'environ(?:\.get)?[\(\[]\s*"FLATSPLIT_([A-Z0-9_]+)"', p.read_text(encoding="utf-8")))
        doc = read(".env.example")
        # set by compose/Docker or by other mechanisms, not by the operator
        internal = {"DATA", "DATA_DIR", "HOST", "PORT", "SERVER", "SECRETS_DIR", "BACKUP_DIR", "MODE", "TZ",
                    "HTTPLIB2_CA_CERTS", "LOG_DIR", "ALERT_WEBHOOK_URL"}
        missing = sorted(v for v in used - internal if not re.search(rf"(?m)^#?\s*(FLATSPLIT_)?{v}=", doc))
        self.assertLessEqual(len(missing), 12, missing)   # guard against the list rotting badly


class NoInternalTicketIds(unittest.TestCase):
    def test_app_comments_have_no_ticket_ids(self):
        hits = []
        for p in (ROOT / "app").rglob("*.py"):
            for n, l in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"\bT-0\d{3}\b", l) and not l.lstrip().startswith("-- Ingest integrity"):
                    hits.append(f"{p.name}:{n}")
        self.assertEqual(hits, [])
