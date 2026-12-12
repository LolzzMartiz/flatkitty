"""Ops robustness: startup isolation + schema version + pre-migration snapshot, health/alerts, restore drill."""
import os
import sqlite3
import tarfile
import time
from pathlib import Path
from unittest import mock

from app import alerts, backup, config, control, health, migrate, opsstate, tenancy, worker
from tests.saas_fixture import SaasCase

PW = "correct horse battery staple 42"
GOOD, BAD = "aaaa1111bbbb2222", "cccc3333dddd4444"


class StartupIsolation(SaasCase):
    def _mk(self, tid, content=None):
        config.TENANTS_DIR.mkdir(parents=True, exist_ok=True)
        p = tenancy.tenant_db(tid)
        if content is None:
            with tenancy.use(tid):
                from app import db
                db.init()
        else:
            p.write_bytes(content)
        with control.tx() as c:
            c.execute("INSERT INTO tenants(id,name,created,inbound_token,status) VALUES(?,?,?,?, 'active')",
                      (tid, tid, "x", "tok" + tid))
        return p

    def test_broken_tenant_degraded_others_start(self):
        self._mk(GOOD)
        self._mk(BAD, b"this is not a sqlite database at all" * 50)
        ok, bad = migrate.migrate_all()
        self.assertEqual((ok, bad), ([GOOD], [BAD]))
        with control.tx() as c:
            st = dict(c.execute("SELECT id,status FROM tenants").fetchall())
        self.assertEqual(st[BAD], "degraded")
        self.assertEqual(st[GOOD], "active")
        self.assertEqual(opsstate.get_version(GOOD), (migrate.SCHEMA_VERSION, "ok"))
        self.assertEqual(migrate.active_tenant_ids(), [GOOD])

    def test_worker_skips_degraded_and_prepare_survives(self):
        self._mk(GOOD)
        self._mk(BAD, b"garbage" * 100)
        from app import server
        server.prepare()  # must not raise
        seen = []
        with mock.patch.object(worker.inbound, "drain_queue", side_effect=lambda **k: seen.append(tenancy.current()) or 0):
            worker.one_pass()
        self.assertEqual(seen, [GOOD])

    def test_snapshot_before_migration_once_per_version(self):
        p = self._mk(GOOD)
        with sqlite3.connect(p) as con:
            con.execute("INSERT INTO settings VALUES('marker','1')")
        migrate.migrate_all()
        snaps = list(migrate.snapshot_dir().glob(f"{GOOD}-*.db"))
        self.assertEqual(len(snaps), 1)
        self.assertEqual(sqlite3.connect(snaps[0]).execute("SELECT value FROM settings WHERE key='marker'").fetchone()[0], "1")
        migrate.migrate_all()  # same version: no new snapshot
        self.assertEqual(len(list(migrate.snapshot_dir().glob(f"{GOOD}-*.db"))), 1)
        with mock.patch.object(migrate, "SCHEMA_VERSION", migrate.SCHEMA_VERSION + 1):
            time.sleep(1.1)
            migrate.migrate_all()
        self.assertEqual(len(list(migrate.snapshot_dir().glob(f"{GOOD}-*.db"))), 2)

    def test_degraded_tenant_recovers_after_repair(self):
        p = self._mk(BAD, b"garbage" * 100)
        migrate.migrate_all()
        self.assertEqual(migrate.active_tenant_ids(), [])
        p.unlink()
        with tenancy.use(BAD):
            from app import db
            db.init()
        migrate.migrate_all()
        self.assertEqual(migrate.active_tenant_ids(), [BAD])


class Health(SaasCase):
    @mock.patch.dict(os.environ, {"HEALTH_DISK_MAX_PCT": "100"})  # the host disk's fill level is not under test
    def test_healthz_static_readyz_deep(self):
        c = self.client()
        self.assertEqual(c.get("/healthz").text, "ok")
        health._cache["r"] = None
        r = c.get("/readyz")
        self.assertEqual(r.status_code, 503)  # no worker heartbeat yet
        self.assertEqual(r.json(), {"ready": False})  # public callers get the bare flag only
        h = {"X-Health-Token": "s3cret-health"}
        with mock.patch.dict(os.environ, {"FLATSPLIT_HEALTH_TOKEN": "s3cret-health"}):
            self.assertEqual(c.get("/readyz", headers={"X-Health-Token": "wrong"}).json(), {"ready": False})
            self.assertFalse(c.get("/readyz", headers=h).json()["checks"]["worker"]["ok"])
            opsstate.beat("worker")
            self.assertEqual(c.get("/readyz").status_code, 503)  # cached for 10 s
            health._cache["r"] = None
            r = c.get("/readyz", headers=h)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(set(r.json()["checks"]), {"db", "worker", "queue", "backup", "disk"})

    def test_readyz_internal_caller_sees_detail_unless_forwarded(self):
        from types import SimpleNamespace as NS
        mk = lambda host, h=None: NS(client=NS(host=host), headers=h or {})
        self.assertTrue(health._privileged(mk("127.0.0.1")))
        self.assertTrue(health._privileged(mk("172.18.0.5")))
        self.assertFalse(health._privileged(mk("172.18.0.5", {"x-forwarded-for": "1.2.3.4"})))
        self.assertFalse(health._privileged(mk("8.8.8.8")))

    def test_worker_heartbeat_stale_and_cli(self):
        opsstate.beat("worker")
        self.assertEqual(health.main(["--worker"]), 0)
        with mock.patch.dict(os.environ, {"FLATSPLIT_HEALTH_WORKER_MAX_S": "-1"}):
            self.assertEqual(health.main(["--worker"]), 1)

    def test_queue_age_and_disk_and_backup(self):
        config.TENANTS_DIR.mkdir(parents=True, exist_ok=True)
        with tenancy.use(GOOD):
            from app import db
            db.init()
            with db.tx() as con:
                con.execute("INSERT INTO inbound_queue(msg_id,payload,received_at,status) VALUES('m','{}','2020-01-01T00:00:00+05:30','queued')")
        q = health.check_queue()
        self.assertTrue(q["stuck"])
        self.assertFalse(q["ok"])
        with mock.patch.dict(os.environ, {"FLATSPLIT_HEALTH_DISK_MAX_PCT": "0"}):
            self.assertTrue(health.check_disk()["over_limit"])
        self.assertTrue(health.check_backup()["ok"])  # no backups folder: not configured
        (config.DATA_DIR / "backups").mkdir()
        self.assertTrue(health.check_backup()["stale"])
        f = config.DATA_DIR / "backups" / "flatsplit-x.tar.gz.enc"
        f.write_bytes(b"x")
        self.assertTrue(health.check_backup()["ok"])
        os.utime(f, (1, 1))
        self.assertTrue(health.check_backup()["stale"])


class Alerts(SaasCase):
    def test_no_channel_no_send(self):
        self.assertFalse(alerts.send("k", "t"))

    def test_webhook_cooldown_and_conditions(self):
        posts = []
        with mock.patch.dict(os.environ, {"FLATSPLIT_ALERT_WEBHOOK_URL": "http://hook.invalid/x",
                                          "FLATSPLIT_HEALTH_DISK_MAX_PCT": "0"}):
            self.assertTrue(alerts.send("k", "t", post=lambda u, t: posts.append((u, t))))
            self.assertFalse(alerts.send("k", "t", post=lambda u, t: posts.append((u, t))))  # cooldown
            fired = alerts.check_and_alert(post=lambda u, t: posts.append((u, t)))
        self.assertIn("disk-full", fired)
        self.assertEqual(len(posts), 2)

    def test_email_channel_and_failed_webhook_never_raises(self):
        sent = []
        def boom(u, t):
            raise OSError("down")
        with mock.patch.dict(os.environ, {"FLATSPLIT_ALERT_WEBHOOK_URL": "http://h.invalid",
                                          "FLATSPLIT_ALERT_EMAIL_TO": "ops@example.com"}):
            self.assertTrue(alerts.send("e", "t", post=boom, mail=lambda *a: sent.append(a)))
        self.assertEqual(sent[0][0], "ops@example.com")

    def test_backup_failure_alerts(self):
        with mock.patch.object(alerts, "send") as s, mock.patch.object(backup, "run_once", side_effect=RuntimeError("x")):
            backup.main.__globals__["_alert_failed"]("backup failed: RuntimeError")
        self.assertEqual(s.call_args[0][0], "backup-failed")

    def test_worker_housekeeping_beats(self):
        worker.housekeeping()
        self.assertIsNotNone(opsstate.heartbeat_age("worker"))


class RestoreDrill(SaasCase):
    def _data(self, rows, name="d"):
        data = self.tmp / name
        (data / "tenants").mkdir(parents=True)
        for name in ("control.sqlite", f"tenants/{GOOD}.db"):
            con = sqlite3.connect(data / name)
            con.execute("CREATE TABLE x(v)")
            con.executemany("INSERT INTO x VALUES(?)", [(i,) for i in range(rows)])
            con.commit()
            con.close()
        return data

    def test_drill_ok_and_row_count_fail(self):
        data = self._data(30)
        arc = backup.snapshot(data, self.tmp / "out", passphrase=PW)
        with mock.patch.dict(os.environ, {"FLATSPLIT_BACKUP_PASSPHRASE": PW}):
            rep = backup.restore_drill(arc, live_dir=data)
            self.assertTrue(rep["ok"], rep)
            self.assertEqual(rep["dbs"]["control.sqlite"]["rows"], 30)
            big = self._data(30, "big")
            with sqlite3.connect(big / "control.sqlite") as con:  # live grew to 100 rows; backup has 30
                con.executemany("INSERT INTO x VALUES(?)", [(i,) for i in range(70)])
            rep = backup.restore_drill(arc, live_dir=big)
            self.assertFalse(rep["ok"])
            self.assertIn("row count", rep["dbs"]["control.sqlite"]["problems"][0])

    def test_drill_detects_empty_db_and_cleans_up(self):
        data = self._data(1)
        sqlite3.connect(data / "control.sqlite").execute("DROP TABLE x").connection.commit()
        arc = backup.snapshot(data, self.tmp / "out", passphrase=PW)
        before = set(Path(__import__("tempfile").gettempdir()).glob("restore-drill-*"))
        rep = backup.restore_drill(arc, passphrase=PW)
        self.assertFalse(rep["ok"])
        self.assertEqual(rep["dbs"]["control.sqlite"]["problems"], ["no tables"])
        self.assertEqual(set(Path(__import__("tempfile").gettempdir()).glob("restore-drill-*")), before)


class Compose(SaasCase):
    def test_worker_healthcheck_enabled(self):
        t = (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text()
        self.assertNotIn("disable: true", t)
        self.assertIn("app.health", t)


class PurgedTenant(SaasCase):
    def test_purged_tenant_db_not_recreated_and_snapshots_removed(self):
        from app import account_api, db, migrate
        config.TENANTS_DIR.mkdir(parents=True, exist_ok=True)
        with tenancy.use(GOOD):
            db.init()
        snap = migrate._snapshot(GOOD)
        self.assertEqual(snap.stat().st_mode & 0o777, 0o600)
        self.assertEqual(snap.parent.stat().st_mode & 0o777, 0o700)
        tenancy.mark_deleted(GOOD)
        account_api._remove_tenant_files(GOOD)
        self.assertFalse(snap.exists() or tenancy.tenant_db(GOOD).exists())
        with tenancy.use(GOOD):
            with self.assertRaises(tenancy.NoTenant):
                db.connect()
        self.assertFalse(tenancy.tenant_db(GOOD).exists())
