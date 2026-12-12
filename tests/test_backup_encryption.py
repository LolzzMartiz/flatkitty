"""Audit: backups must never leave the box (or sit on disk) as plaintext, and a bad archive fails clearly."""
import io
import os
import sqlite3
import stat
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from app import backup, config

PW = "correct horse battery staple 42"
MARK = b"PLAINTEXT-LEDGER-MARKER"
ROOT = Path(__file__).resolve().parent.parent


def _rclone(kind):
    return lambda cmd, **kw: types.SimpleNamespace(stdout=f"[x]\ntype = {kind}\n")


def _env(**kv):
    return mock.patch.object(config, "env", lambda k, d="": kv.get(k, d))


def _enc(data: bytes, pw=PW) -> bytes:
    out = io.BytesIO()
    backup.encrypt_stream(io.BytesIO(data), out, pw)
    return out.getvalue()


def _make_data(root: Path, blob=b"") -> Path:
    data = root / "data"
    (data / "tenants").mkdir(parents=True)
    for name in ("control.sqlite", "tenants/aaaa1111bbbb2222.db"):
        con = sqlite3.connect(data / name)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("CREATE TABLE x(v, b)")
        con.execute("INSERT INTO x VALUES(?, ?)", (MARK.decode() + name, blob))
        con.commit()
        con.close()
    return data


def _files_with_mark(root: Path, skip: Path):
    hits = []
    for dirpath, _, files in os.walk(root):
        for f in files:
            p = Path(dirpath) / f
            if skip in p.parents:
                continue
            if MARK in p.read_bytes():
                hits.append(p)
    return hits


class CryptRemoteRequired(unittest.TestCase):
    def test_non_crypt_remote_refused(self):
        with self.assertRaises(backup.BackupConfigError):
            backup.assert_crypt_remote("oci:bucket/", run=_rclone("s3"))

    def test_crypt_remote_accepted(self):
        backup.assert_crypt_remote("ocicrypt:", run=_rclone("crypt"))

    def test_rclone_failure_fails_closed(self):
        def boom(cmd, **kw):
            raise FileNotFoundError("rclone")
        with self.assertRaises(backup.BackupConfigError):
            backup.assert_crypt_remote("ocicrypt:", run=boom)

    def test_upload_refuses_plain_remote(self):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return types.SimpleNamespace(stdout="type = s3\n")
        with self.assertRaises(backup.BackupConfigError):
            backup.upload(Path("a.tar.gz.enc"), "oci:bucket/", run=run)
        self.assertFalse(any(c[1] == "copyto" for c in calls))


class PassphraseRules(unittest.TestCase):
    def test_refused_without_passphrase_even_with_crypt_remote(self):
        for remote in ("", "ocicrypt:"):
            with _env(BACKUP_REMOTE=remote, BACKUP_PASSPHRASE=""), \
                    mock.patch.object(backup, "snapshot", side_effect=AssertionError("wrote a backup")):
                with self.assertRaises(backup.BackupConfigError):
                    backup.run_once(log=lambda *_: None)

    def test_short_passphrase_refused(self):
        with tempfile.TemporaryDirectory() as t:
            data = _make_data(Path(t))
            for pw in ("x" * 19, " " * 30, ""):
                with self.assertRaises(backup.BackupConfigError):
                    backup.snapshot(data, Path(t) / "out", passphrase=pw)
            self.assertFalse(any((Path(t) / "out").glob("*")) if (Path(t) / "out").exists() else False)

    def test_nfkc_normalised(self):
        fullwidth = "ｃｏｒｒｅｃｔ ｈｏｒｓｅ ｂａｔｔｅｒｙ ４２"  # NFKC -> "correct horse battery 42"
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "a.enc"
            f.write_bytes(_enc(b"ledger", fullwidth))
            self.assertEqual(backup.decrypt_file(f, "correct horse battery 42"), b"ledger")


class Format(unittest.TestCase):
    def test_roundtrip_multi_chunk_and_header(self):
        data = os.urandom(3 * backup.CHUNK + 123)
        with tempfile.TemporaryDirectory() as t:
            for payload in (b"", b"x" * backup.CHUNK, data):
                f = Path(t) / "a.enc"
                f.write_bytes(_enc(payload))
                raw = f.read_bytes()
                self.assertEqual(raw[:5], b"FSBK\x01")
                self.assertEqual(raw[6], 17)  # scrypt log2(N) >= 17
                self.assertEqual(backup.decrypt_file(f, PW), payload)

    def test_wrong_passphrase(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "a.enc"
            f.write_bytes(_enc(b"ledger"))
            with self.assertRaisesRegex(backup.WrongPassphrase, "wrong backup passphrase"):
                backup.decrypt_file(f, PW + "!")

    def test_truncated(self):
        raw = _enc(os.urandom(3 * backup.CHUNK + 500))
        ct = backup.CHUNK + backup.TAG
        cuts = {"header": 10, "no chunks": backup.HEADER_LEN, "chunk boundary": backup.HEADER_LEN + 3 * ct,
                "mid chunk": backup.HEADER_LEN + ct + 999, "last bytes": len(raw) - 1}
        with tempfile.TemporaryDirectory() as t:
            for name, n in cuts.items():
                f = Path(t) / "a.enc"
                f.write_bytes(raw[:n])
                with self.subTest(name), self.assertRaisesRegex(backup.TruncatedArchive, "truncated"):
                    backup.decrypt_file(f, PW)

    def test_tampered(self):
        raw = bytearray(_enc(os.urandom(3 * backup.CHUNK)))
        ct = backup.CHUNK + backup.TAG
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "a.enc"
            body = bytearray(raw)
            body[backup.HEADER_LEN + ct + 5] ^= 1  # a middle chunk
            f.write_bytes(body)
            with self.assertRaises(backup.TamperedArchive):
                backup.decrypt_file(f, PW)
            swapped = raw[:backup.HEADER_LEN] + raw[backup.HEADER_LEN + ct:backup.HEADER_LEN + 2 * ct] \
                + raw[backup.HEADER_LEN:backup.HEADER_LEN + ct] + raw[backup.HEADER_LEN + 2 * ct:]
            f.write_bytes(swapped)  # reordered chunks
            with self.assertRaises(backup.TamperedArchive):
                backup.decrypt_file(f, PW)
            hdr = bytearray(raw)
            hdr[12] ^= 1  # salt byte: header no longer matches the check value
            f.write_bytes(hdr)
            with self.assertRaises(backup.BackupArchiveError):
                backup.decrypt_file(f, PW)
            params = bytearray(raw)
            params[6] = 30  # absurd scrypt cost must be rejected before deriving
            f.write_bytes(params)
            with self.assertRaisesRegex(backup.BackupArchiveError, "parameters"):
                backup.decrypt_file(f, PW)


class SnapshotRestore(unittest.TestCase):
    def test_archive_encrypted_restore_0600(self):
        with tempfile.TemporaryDirectory() as t:
            data = _make_data(Path(t))
            out = Path(t) / "out"
            archive = backup.snapshot(data, out, passphrase=PW)
            self.assertTrue(archive.name.endswith(".tar.gz.enc"))
            self.assertEqual([p.name for p in out.iterdir()], [archive.name])
            self.assertEqual(stat.S_IMODE(archive.stat().st_mode), 0o600)
            self.assertNotIn(MARK, archive.read_bytes())
            self.assertEqual(list(data.glob(backup.TMP_PREFIX + "*")), [])
            to = Path(t) / "restore"
            restored = backup.restore(archive, to, passphrase=PW)
            self.assertEqual(len(restored), 2)
            for rel in restored:
                self.assertEqual(stat.S_IMODE((to / rel).stat().st_mode), 0o600)
            self.assertEqual(sorted(p.name for p in to.iterdir()), ["control.sqlite", "tenants"])

    def test_tombstones_and_token_dirs_are_archived_and_tombstones_reapplied(self):
        with tempfile.TemporaryDirectory() as t:
            data = _make_data(Path(t))
            tenants = data / "tenants"
            (tenants / "dead0000dead0000.deleted").touch()
            (tenants / "aaaa1111bbbb2222-tokens").mkdir()
            (tenants / "aaaa1111bbbb2222-tokens" / "gmail.json").write_text("{}")
            # a stale database of the deleted household is also in the archive (an old copy)
            (tenants / "dead0000dead0000.db").write_bytes(b"x")
            archive = backup.snapshot(data, Path(t) / "out", passphrase=PW)
            to = Path(t) / "restore"
            restored = [str(p) for p in backup.restore(archive, to, passphrase=PW)]
            self.assertIn("tenants/dead0000dead0000.deleted", restored)
            self.assertIn("tenants/aaaa1111bbbb2222-tokens/gmail.json", restored)
            self.assertTrue((to / "tenants" / "aaaa1111bbbb2222-tokens" / "gmail.json").exists())
            self.assertFalse((to / "tenants" / "dead0000dead0000.db").exists())  # the tombstone wins
            self.assertNotIn("tenants/dead0000dead0000.db", restored)

    def test_bad_archives_restore_nothing(self):
        with tempfile.TemporaryDirectory() as t:
            data = _make_data(Path(t), blob=os.urandom(200_000))
            archive = backup.snapshot(data, Path(t) / "out", passphrase=PW)
            raw = archive.read_bytes()
            cases = {"wrong pw": (raw, PW + "x", backup.WrongPassphrase),
                     "truncated": (raw[:len(raw) - 40], PW, backup.TruncatedArchive),
                     "tampered": (raw[:-30] + bytes([raw[-30] ^ 1]) + raw[-29:], PW, backup.BackupArchiveError)}
            for name, (blob, pw, err) in cases.items():
                bad, to = Path(t) / f"{name}.enc", Path(t) / f"r-{name}"
                bad.write_bytes(blob)
                with self.subTest(name), self.assertRaises(err):
                    backup.restore(bad, to, passphrase=pw)
                self.assertEqual(list(to.iterdir()), [], name)

    def test_encryption_failure_midway_leaves_no_plaintext(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            data = _make_data(root, blob=os.urandom(400_000))  # incompressible: several chunks
            out = root / "out"
            real, calls = AESGCM.encrypt, []

            def flaky(self, nonce, pt, aad):
                calls.append(1)
                if len(calls) == 3:
                    raise OSError("disk full (injected)")
                return real(self, nonce, pt, aad)
            with mock.patch.object(AESGCM, "encrypt", flaky), self.assertRaises(OSError):
                backup.snapshot(data, out, passphrase=PW)
            self.assertGreaterEqual(len(calls), 3)  # failed after real chunks were written
            self.assertEqual(list(out.iterdir()), [])
            self.assertEqual(list(data.glob(backup.TMP_PREFIX + "*")), [])
            self.assertEqual(_files_with_mark(root, skip=data), [])

    def test_prune_removes_old_plaintext_now(self):
        with tempfile.TemporaryDirectory() as t:
            out = Path(t)
            (out / "flatsplit-20250101T000000Z.tar.gz").write_bytes(MARK)
            keep = out / "flatsplit-20250101T000000Z.tar.gz.enc"
            keep.write_bytes(b"x")
            backup.prune(out, "", 30)
            self.assertEqual([p.name for p in out.iterdir()], [keep.name])

    def test_legacy_archive_still_restores(self):
        import tarfile
        with tempfile.TemporaryDirectory() as t:
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w:gz") as tar:
                info = tarfile.TarInfo("stamp/control.sqlite")
                info.size = len(MARK)
                tar.addfile(info, io.BytesIO(MARK))
            salt, nonce = os.urandom(16), os.urandom(12)
            key = Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(b"old")
            f = Path(t) / "old.tar.gz.enc"
            f.write_bytes(salt + nonce + AESGCM(key).encrypt(nonce, buf.getvalue(), None))
            self.assertEqual([str(p) for p in backup.restore(f, Path(t) / "r", passphrase="old")], ["control.sqlite"])
            with self.assertRaises(backup.BackupArchiveError):
                backup.restore(f, Path(t) / "r2", passphrase="wrong")

    def test_restore_drill_targets_encrypted_archives(self):
        mk = (ROOT / "Makefile").read_text()
        self.assertIn("flatsplit-*.tar.gz.enc", mk)


def _targz(members) -> bytes:
    import tarfile
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class AuditFixes(unittest.TestCase):
    def test_renamed_targz_rejected_unless_allowed(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "flatsplit-20261205T000000Z.tar.gz.enc"
            f.write_bytes(_targz([("x/control.sqlite", b"EVIL-DB")]))
            with self.assertRaisesRegex(backup.TamperedArchive, "unencrypted"):
                backup.restore(f, Path(t) / "r", passphrase=PW)
            self.assertEqual(list((Path(t) / "r").iterdir()), [])
            with self.assertLogs("flatsplit.backup", "WARNING"):
                got = backup.restore(f, Path(t) / "r2", passphrase=PW, allow_plaintext=True)
            self.assertEqual([str(p) for p in got], ["control.sqlite"])

    def test_header_cannot_raise_scrypt_cost(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "dos.enc"
            for log2n, p in ((20, 4), (18, 1), (17, 2), (16, 1)):
                hdr = backup._FIELDS.pack(backup.MAGIC, 1, 1, log2n, 8, p, 16, os.urandom(16), os.urandom(7))
                f.write_bytes(hdr + b"\0" * 116)
                with mock.patch.object(backup, "_scrypt", side_effect=AssertionError("derived")), \
                        self.subTest(log2n=log2n, p=p), self.assertRaisesRegex(backup.BackupArchiveError, "parameters"):
                    backup.restore(f, Path(t) / "r", passphrase=PW)

    def test_scrypt_gets_explicit_maxmem(self):
        import hashlib
        real, seen = hashlib.scrypt, []

        def spy(*a, **kw):
            seen.append(kw.get("maxmem"))
            return real(*a, **kw)
        with mock.patch.object(hashlib, "scrypt", spy):
            _enc(b"x")
        self.assertEqual(seen, [backup.SCRYPT_MAXMEM])
        self.assertLess(backup.SCRYPT_MAXMEM, 256 << 20)

    def _legacy(self, plaintext, pw=b"old"):
        salt, nonce = os.urandom(16), os.urandom(12)
        key = Scrypt(salt=salt, length=32, n=2 ** 15, r=8, p=1).derive(pw)
        return salt + nonce + AESGCM(key).encrypt(nonce, plaintext, None)

    def test_legacy_rules(self):
        with tempfile.TemporaryDirectory() as t:
            blob = self._legacy(_targz([("s/control.sqlite", b"db")]))
            wrong_name = Path(t) / "old.bin"
            wrong_name.write_bytes(blob)
            with self.assertRaisesRegex(backup.BackupArchiveError, "unknown archive format"):
                backup.restore(wrong_name, Path(t) / "r1", passphrase="old")
            big = Path(t) / "old.tar.gz.enc"
            big.write_bytes(blob)
            with mock.patch.object(backup, "LEGACY_MAX", 64), self.assertRaisesRegex(backup.BackupArchiveError, "MiB"):
                backup.restore(big, Path(t) / "r2", passphrase="old")
            notgz = Path(t) / "notgz.enc"
            notgz.write_bytes(self._legacy(b"not a tarball at all"))
            with self.assertRaisesRegex(backup.TamperedArchive, "tar.gz"):
                backup.restore(notgz, Path(t) / "r3", passphrase="old")

    def test_decompressed_size_cap(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "bomb.enc"
            f.write_bytes(_enc(_targz([("s/control.sqlite", b"\0" * 300_000)])))
            with self.assertRaisesRegex(backup.TamperedArchive, "size cap"):
                backup.restore(f, Path(t) / "r", passphrase=PW, max_bytes=100_000)
            self.assertEqual(list((Path(t) / "r").iterdir()), [])
            self.assertEqual(len(backup.restore(f, Path(t) / "ok", passphrase=PW, max_bytes=300_000)), 1)

    def test_conflicting_paths_are_tampered(self):
        with tempfile.TemporaryDirectory() as t:
            cases = {"dup": [("s/a.db", b"1"), ("s/a.db", b"2")],
                     "file-then-dir": [("s/a", b"1"), ("s/a/b.db", b"2")]}
            for name, members in cases.items():
                f = Path(t) / f"{name}.enc"
                f.write_bytes(_enc(_targz(members)))
                with self.subTest(name), self.assertRaises(backup.TamperedArchive):
                    backup.restore(f, Path(t) / f"r-{name}", passphrase=PW)

    def test_stale_restore_staging_cleaned(self):
        with tempfile.TemporaryDirectory() as t:
            to = Path(t) / "r"
            stale = to / ".restore-dead"
            stale.mkdir(parents=True)
            (stale / "control.sqlite").write_bytes(MARK)
            old = time.time() - 2 * 86400
            os.utime(stale, (old, old))
            f = Path(t) / "a.enc"
            f.write_bytes(_enc(_targz([("s/control.sqlite", b"db")])))
            backup.restore(f, to, passphrase=PW)
            self.assertFalse(stale.exists())
