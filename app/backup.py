"""Backups (K08): consistent SQLite snapshots of the control DB and every tenant DB, streamed as one tar.gz
straight into an encrypted archive (chunked AES-256-GCM with scrypt, format below) and copied to OCI Object
Storage with rclone through an rclone `crypt` remote. Configured by env, see .env.example:

  BACKUP_PASSPHRASE  REQUIRED, at least 20 characters (NFKC-normalised); every archive is encrypted with it
  BACKUP_REMOTE      rclone crypt remote, e.g. "ocicrypt:"   (empty = keep local only; a non-crypt remote is refused)
  BACKUP_DIR         local folder for the archives (default DATA_DIR/backups); only ciphertext is written here
  BACKUP_KEEP_DAYS   delete remote and local archives older than this (default 30)
  BACKUP_INTERVAL_S  loop period (default 86400)
  RCLONE_CONFIG_*    the rclone remotes themselves (rclone reads them from the environment)

  python -m app.backup [--loop] [--restore ARCHIVE --to DIR [--allow-plaintext]]

Archive format v1 (flatsplit-<stamp>.tar.gz.enc), a STREAM-style chunked AEAD:
  header = "FSBK" | version 1 | kdf 1 (scrypt) | log2(N) | r | p | log2(chunk) | salt[16] | nonce_prefix[7]
           | check[16]        with check = HMAC-SHA256(check_key, all header fields before it)[:16]
  keys   = scrypt(NFKC(passphrase), salt, N=2^17, r=8, p=1) -> 64 bytes = enc_key[32] | check_key[32]
  chunks = AES-256-GCM(enc_key, nonce = prefix | counter u32 BE | last-chunk flag, <= 64 KiB, aad = header)
The flag makes truncation at a chunk boundary detectable, the counter stops reordering, the header is bound to
every chunk, and the check value tells a wrong passphrase apart from a damaged file. The only plaintext on disk
is the DB snapshots, in a 0700 temp dir next to the data that is removed in a finally block.
"""
import argparse
import errno
import hashlib
import hmac
import io
import logging
import os
import re
import shutil
import sqlite3
import struct
import subprocess
import tarfile
import tempfile
import time
import unicodedata
import zlib
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from . import config, logs

log = logging.getLogger("flatsplit.backup")

MIN_PASSPHRASE = 20
MAGIC, VERSION, KDF_SCRYPT = b"FSBK", 1, 1
SCRYPT_LOG2N, SCRYPT_R, SCRYPT_P = 17, 8, 1
CHUNK_LOG2 = 16
CHUNK, TAG = 1 << CHUNK_LOG2, 16
_FIELDS = struct.Struct(">4sBBBBBB16s7s")
HEADER_LEN = _FIELDS.size + 16
SCRYPT_MAXMEM = 160 << 20  # 128 MiB needed for N=2^17, r=8, p=1; refuse anything bigger
LEGACY_MAX = 128 << 20  # legacy archives are decrypted in memory
RESTORE_MAX_BYTES = 32 << 30  # default cap on the decompressed size of one restore (env RESTORE_MAX_BYTES)
TMP_PREFIX = ".backup-tmp-"
_STALE_S = 86400


class BackupConfigError(RuntimeError):
    """The backup setup would store plaintext; refuse instead of writing it."""


class BackupArchiveError(ValueError):
    """An archive cannot be read: wrong passphrase, truncated, tampered or an unknown format."""


class WrongPassphrase(BackupArchiveError):
    pass


class TruncatedArchive(BackupArchiveError):
    pass


class TamperedArchive(BackupArchiveError):
    pass


def normalize_passphrase(passphrase: str) -> str:
    return unicodedata.normalize("NFKC", passphrase or "")


def check_passphrase(passphrase: str) -> str:
    """NFKC-normalise and enforce the minimum length; returns the normalised passphrase."""
    pw = normalize_passphrase(passphrase)
    if len(pw.strip()) < MIN_PASSPHRASE:
        raise BackupConfigError(
            f"BACKUP_PASSPHRASE must be set and at least {MIN_PASSPHRASE} characters: refusing to write backups")
    return pw


def _scrypt(pw: bytes, salt: bytes, log2n: int, r: int, p: int, length: int) -> bytes:
    return hashlib.scrypt(pw, salt=salt, n=1 << log2n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=length)


def _derive(pw: str, salt: bytes, log2n: int, r: int, p: int):
    k = _scrypt(normalize_passphrase(pw).encode("utf-8"), salt, log2n, r, p, 64)
    return k[:32], k[32:]


def _nonce(prefix: bytes, n: int, last: bool) -> bytes:
    if n > 0xFFFFFFFF:
        raise OverflowError("archive too large for the chunk counter")
    return prefix + n.to_bytes(4, "big") + (b"\x01" if last else b"\x00")


class _Encryptor:
    """File-like sink: write() plaintext, finish() seals the last chunk. Writes ciphertext to `out`."""

    def __init__(self, out, passphrase: str):
        self.out = out
        salt, self.prefix = os.urandom(16), os.urandom(7)
        fields = _FIELDS.pack(MAGIC, VERSION, KDF_SCRYPT, SCRYPT_LOG2N, SCRYPT_R, SCRYPT_P, CHUNK_LOG2, salt,
                              self.prefix)
        enc_key, check_key = _derive(passphrase, salt, SCRYPT_LOG2N, SCRYPT_R, SCRYPT_P)
        self.header = fields + hmac.new(check_key, fields, "sha256").digest()[:16]
        self.aead, self.buf, self.n = AESGCM(enc_key), bytearray(), 0
        out.write(self.header)

    def _seal(self, chunk, last: bool):
        self.out.write(self.aead.encrypt(_nonce(self.prefix, self.n, last), bytes(chunk), self.header))
        self.n += 1

    def write(self, data) -> int:
        self.buf += data
        while len(self.buf) > CHUNK:  # always keep a tail: the final chunk is sealed by finish()
            self._seal(self.buf[:CHUNK], False)
            del self.buf[:CHUNK]
        return len(data)

    def finish(self):
        self._seal(self.buf, True)
        self.buf.clear()


def _read_exact(f, n: int) -> bytes:
    out = bytearray()
    while len(out) < n:
        b = f.read(n - len(out))
        if not b:
            break
        out += b
    return bytes(out)


class _Decryptor:
    """File-like source over a v1 archive: read() returns authenticated plaintext, finish() checks the end."""

    def __init__(self, f, passphrase: str):
        self.f = f
        hdr = _read_exact(f, HEADER_LEN)
        if len(hdr) < HEADER_LEN:
            raise TruncatedArchive("archive is truncated: the header is incomplete")
        magic, ver, kdf, log2n, r, p, clog2, salt, self.prefix = _FIELDS.unpack(hdr[:_FIELDS.size])
        if magic != MAGIC or ver != VERSION or kdf != KDF_SCRYPT:
            raise BackupArchiveError(f"unsupported archive format (version {ver}, kdf {kdf})")
        if (log2n, r, p, clog2) != (SCRYPT_LOG2N, SCRYPT_R, SCRYPT_P, CHUNK_LOG2):  # the file must not pick the cost
            raise BackupArchiveError("unsupported or tampered archive parameters in the header")
        enc_key, check_key = _derive(passphrase, salt, log2n, r, p)
        want = hmac.new(check_key, hdr[:_FIELDS.size], "sha256").digest()[:16]
        if not hmac.compare_digest(want, hdr[_FIELDS.size:]):
            raise WrongPassphrase("wrong backup passphrase (or the archive header is damaged)")
        self.header, self.aead = hdr, AESGCM(enc_key)
        self.ahead = _read_exact(f, CHUNK + TAG)
        self.buf, self.n, self.final = bytearray(), 0, False

    def _open(self, blk: bytes, last: bool):
        try:
            return self.aead.decrypt(_nonce(self.prefix, self.n, last), blk, self.header)
        except InvalidTag:
            return None

    def _advance(self) -> bool:
        if self.final:
            return False
        cur = self.ahead
        if not cur:
            raise TruncatedArchive("archive is truncated: it ends before the final chunk")
        self.ahead = _read_exact(self.f, CHUNK + TAG)
        last = not self.ahead
        pt = self._open(cur, last)
        if pt is None:
            if last and (len(cur) < CHUNK + TAG or self._open(cur, False) is not None):
                raise TruncatedArchive(f"archive is truncated or damaged at its end (chunk {self.n})")
            raise TamperedArchive(f"archive is corrupted or was tampered with (chunk {self.n})")
        self.final = last
        self.n += 1
        self.buf += pt
        return True

    def read(self, size: int = -1) -> bytes:
        while (size is None or size < 0 or len(self.buf) < size) and self._advance():
            pass
        size = len(self.buf) if size is None or size < 0 else min(size, len(self.buf))
        out = bytes(self.buf[:size])
        del self.buf[:size]
        return out

    def finish(self):
        """Authenticate the rest of the stream; raises unless the final chunk is reached."""
        while self._advance():
            self.buf.clear()


def encrypt_stream(src, dst, passphrase: str):
    """Encrypt the plaintext stream `src` into the binary stream `dst` (archive format v1)."""
    enc = _Encryptor(dst, check_passphrase(passphrase))
    shutil.copyfileobj(src, enc, CHUNK)
    enc.finish()


def decrypt_file(path: Path, passphrase: str) -> bytes:
    """Whole-file decrypt for small files and tests; restore() streams instead."""
    with open(path, "rb") as f:
        dec = _Decryptor(f, passphrase)
        data = dec.read()
        dec.finish()
        return data


def _legacy_decrypt(f, name: str, passphrase: str) -> bytes:
    """Pre-v1 archives: salt16 | nonce12 | one-shot AES-256-GCM over a tar.gz, scrypt N=2^15, raw passphrase.
    Read-only, in memory, so capped at LEGACY_MAX and only for *.enc files.
    TODO(2027-01): remove legacy support once the 30-day prune has rotated every pre-v1 archive out."""
    if not name.endswith(".enc"):
        raise BackupArchiveError("unknown archive format (not FSBK v1, not a legacy .enc archive)")
    size = os.fstat(f.fileno()).st_size
    if size > LEGACY_MAX:
        raise BackupArchiveError(f"legacy archive larger than {LEGACY_MAX >> 20} MiB: refusing to load it in memory")
    raw = f.read(LEGACY_MAX + 1)
    if len(raw) < 28 + TAG:
        raise TruncatedArchive("legacy archive is truncated")
    candidates = dict.fromkeys([passphrase or "", normalize_passphrase(passphrase)])  # raw first: how v0 derived
    for pw in candidates:
        key = _scrypt(pw.encode(), raw[:16], 15, 8, 1, 32)
        try:
            pt = AESGCM(key).decrypt(raw[16:28], raw[28:], None)
        except InvalidTag:
            continue
        if pt[:2] != b"\x1f\x8b":
            raise TamperedArchive("legacy archive does not contain a tar.gz")
        return pt
    raise BackupArchiveError("legacy archive: wrong passphrase, or the file is truncated or damaged")


def _snap(src: Path, dst: Path):
    """sqlite3's online backup API: a consistent copy even while the app writes (WAL)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=30)
    d = sqlite3.connect(dst)
    try:
        s.backup(d)
        ok = d.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        s.close()
        d.close()
    if ok != "ok":
        raise RuntimeError(f"integrity check failed for {src.name}: {ok}")


def databases(data_dir: Path):
    out = []
    if (data_dir / "control.sqlite").exists():
        out.append(data_dir / "control.sqlite")
    out += sorted((data_dir / "tenants").glob("*.db")) if (data_dir / "tenants").exists() else []
    return out


def _copy_extras(data_dir: Path, root: Path):
    """The non-database tenant state: tombstones of hard-deleted households (tenants/<id>.deleted, so a restore can
    never bring a deleted household back) and each household's mailbox tokens (tenants/<id>-tokens/). Regular files
    only: a symlink is never followed."""
    tenants = data_dir / "tenants"
    if not tenants.is_dir():
        return
    out = root / "tenants"
    for mark in sorted(tenants.glob("*.deleted")):
        if mark.is_file() and not mark.is_symlink():
            out.mkdir(mode=0o700, parents=True, exist_ok=True)
            (out / mark.name).touch(mode=0o600)
    for d in sorted(tenants.glob("*-tokens")):
        if not d.is_dir() or d.is_symlink():
            continue
        for f in sorted(d.rglob("*")):
            if f.is_symlink() or not f.is_file():
                continue
            dst = out / d.name / f.relative_to(d)
            dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(f, dst)
            os.chmod(dst, 0o600)


def _apply_tombstones(to: Path):
    """After a restore: a household with a .deleted tombstone stays deleted, whatever the archive brought back."""
    tenants = to / "tenants"
    if not tenants.is_dir():
        return
    for mark in tenants.glob("*.deleted"):
        tid = mark.name[:-len(".deleted")]
        for name in (f"{tid}.db", f"{tid}.db-wal", f"{tid}.db-shm", f"{tid}.lock"):
            (tenants / name).unlink(missing_ok=True)
        shutil.rmtree(tenants / f"{tid}-tokens", ignore_errors=True)


def _clean_stale(folder: Path, pattern: str):
    """Remove leftovers of a killed run (older than a day, so a concurrent run is never touched)."""
    cutoff = time.time() - _STALE_S
    for p in Path(folder).glob(pattern):
        try:
            if p.lstat().st_mtime < cutoff:
                shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
        except FileNotFoundError:
            pass


def snapshot(data_dir: Path = None, out_dir: Path = None, passphrase: str = None) -> Path:
    """Snapshot every DB and stream tar.gz -> encryption -> out_dir/flatsplit-<stamp>.tar.gz.enc (0600).
    Plaintext exists only as DB snapshots in a 0700 temp dir next to the data, removed in finally. A failed run
    leaves nothing in out_dir: the partial ciphertext is unlinked as well."""
    data_dir = Path(data_dir or config.DATA_DIR)
    out_dir = Path(out_dir or config.env("BACKUP_DIR", data_dir / "backups"))
    pw = check_passphrase(config.env("BACKUP_PASSPHRASE", "") if passphrase is None else passphrase)
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(out_dir, 0o700)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    archive = out_dir / f"flatsplit-{stamp}.tar.gz.enc"
    partial = out_dir / f".{archive.name}.partial"
    _clean_stale(data_dir, TMP_PREFIX + "*")
    tmp = Path(tempfile.mkdtemp(prefix=TMP_PREFIX, dir=data_dir))  # 0700; same volume as the data, not /tmp
    try:
        os.chmod(tmp, 0o700)
        root = tmp / stamp
        root.mkdir(mode=0o700)
        for db in databases(data_dir):
            _snap(db, root / db.relative_to(data_dir))
        _copy_extras(data_dir, root)
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            enc = _Encryptor(out, pw)
            with tarfile.open(fileobj=enc, mode="w|gz") as tar:
                tar.add(root, arcname=stamp)
            enc.finish()
            out.flush()
            os.fsync(out.fileno())
        os.replace(partial, archive)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return archive


def assert_crypt_remote(remote: str, run=subprocess.run):
    """Fail closed unless `remote` is an rclone remote of type crypt (checked with `rclone config show`)."""
    name, sep, _ = remote.partition(":")
    if not sep or not name or "," in name:
        raise BackupConfigError(f"BACKUP_REMOTE {remote!r} must name a configured rclone crypt remote, like 'ocicrypt:'")
    try:
        res = run(["rclone", "config", "show", name], check=True, capture_output=True, text=True, timeout=60)
        out = res.stdout or ""
    except Exception as e:
        raise BackupConfigError(f"cannot verify that rclone remote {name!r} is a crypt remote: {e}") from e
    kind = next((m.group(1).lower() for m in re.finditer(r"^\s*type\s*=\s*(\S+)", out, re.M)), None)
    if kind != "crypt":
        raise BackupConfigError(f"BACKUP_REMOTE {remote!r} is type {kind!r}, not crypt: refusing to upload plaintext")


def upload(archive: Path, remote: str, run=subprocess.run):
    if not remote:
        return False
    assert_crypt_remote(remote, run)
    run(["rclone", "copyto", str(archive), f"{remote}{archive.name}"], check=True, timeout=1800)
    return True


def prune(out_dir: Path, remote: str, keep_days: int, run=subprocess.run):
    out_dir = Path(out_dir)
    for f in out_dir.glob("flatsplit-*.tar.gz"):  # plaintext left by older versions: never keep it
        log.warning("deleting plaintext archive %s", f.name)
        f.unlink()
    _clean_stale(out_dir, ".flatsplit-*.partial")
    cutoff = time.time() - keep_days * 86400
    for f in out_dir.glob("flatsplit-*.tar.gz*"):
        if f.stat().st_mtime < cutoff:
            f.unlink()
    if remote:
        run(["rclone", "delete", "--min-age", f"{keep_days}d", "--include", "flatsplit-*.tar.gz*", remote],
            check=False, timeout=600)


def _need_pw(passphrase):
    pw = config.env("BACKUP_PASSPHRASE", "") if passphrase is None else passphrase
    if not pw:
        raise BackupConfigError("BACKUP_PASSPHRASE is needed to restore an encrypted archive")
    return pw


def _copy_capped(src, out, budget: list):
    while True:
        b = src.read(CHUNK)
        if not b:
            return
        budget[0] -= len(b)
        if budget[0] < 0:
            raise TamperedArchive("archive expands beyond the restore size cap (RESTORE_MAX_BYTES)")
        out.write(b)


def restore(archive: Path, to: Path, passphrase: str = None, allow_plaintext: bool = False,
            max_bytes: int = None) -> list:
    """Unpack an archive into `to` (control.sqlite + tenants/) for a restore drill. Files are staged in a 0700
    dir and moved into place (mode 0600) only after the whole archive authenticated. Refuses paths outside `to`,
    unencrypted tar.gz (unless allow_plaintext) and more than max_bytes of decompressed data."""
    archive, to = Path(archive), Path(to)
    to.mkdir(parents=True, exist_ok=True)
    _clean_stale(to, ".restore-*")
    budget = [int(max_bytes if max_bytes is not None else config.env("RESTORE_MAX_BYTES", RESTORE_MAX_BYTES))]
    restored = []
    with open(archive, "rb") as f:
        head = f.read(4)
        f.seek(0)
        if head == MAGIC:
            src = _Decryptor(f, _need_pw(passphrase))
        elif head[:2] == b"\x1f\x8b":  # unauthenticated plaintext; the rclone crypt remote returns the FSBK file
            if not allow_plaintext:
                raise TamperedArchive(f"{archive.name} is an unencrypted tar.gz, not an FSBK archive: refusing "
                                      "(pass --allow-plaintext only for a file you trust)")
            log.warning("restoring UNENCRYPTED, unauthenticated archive %s (--allow-plaintext)", archive.name)
            src = f
        else:
            src = io.BytesIO(_legacy_decrypt(f, archive.name, _need_pw(passphrase)))
        staging = Path(tempfile.mkdtemp(prefix=".restore-", dir=to))
        try:
            try:
                with tarfile.open(fileobj=src, mode="r|gz") as tar:
                    for m in tar:
                        if not m.isfile():
                            continue
                        rel = Path(*Path(m.name).parts[1:])
                        if not rel.parts or rel.is_absolute() or ".." in rel.parts:
                            raise TamperedArchive(f"unsafe path in archive: {m.name}")
                        dst = staging / rel
                        dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
                        with tar.extractfile(m) as s, os.fdopen(os.open(dst, flags, 0o600), "wb") as out:
                            _copy_capped(s, out, budget)
                        restored.append(rel)
                if isinstance(src, _Decryptor):
                    src.finish()
            except (tarfile.TarError, EOFError, zlib.error) as e:
                raise TruncatedArchive(f"archive is truncated or not a valid tar.gz: {e}") from e
            except (FileExistsError, NotADirectoryError, IsADirectoryError) as e:
                raise TamperedArchive(f"archive has duplicate or conflicting paths: {e}") from e
            except OSError as e:
                if e.errno == errno.ELOOP:
                    raise TamperedArchive(f"archive path conflicts with a link: {e}") from e
                raise
            for rel in restored:
                dst = to / rel
                dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.replace(staging / rel, dst)
                os.chmod(dst, 0o600)
            _apply_tombstones(to)
            restored = [r for r in restored if (to / r).exists()]
        finally:
            shutil.rmtree(staging, ignore_errors=True)
    return restored


def _row_counts(path: Path) -> dict:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {t: con.execute(f'SELECT count(*) FROM "{t}"').fetchone()[0] for t in tables}
    finally:
        con.close()


def restore_drill(archive: Path, passphrase: str = None, live_dir: Path = None, min_ratio: float = 0.5) -> dict:
    """Restore `archive` into a throw-away temp dir, then check every database: PRAGMA integrity_check must say ok,
    it must have tables, and (when live_dir is given) its total row count must be at least min_ratio of the live
    copy's (a backup that restores to an empty shell fails). Returns {"ok": bool, "dbs": {name: {...}}}; the temp
    dir is always removed."""
    report = {"ok": True, "dbs": {}}
    with tempfile.TemporaryDirectory(prefix="restore-drill-") as t:
        restored = restore(archive, Path(t), passphrase=passphrase)
        if not restored:
            return {"ok": False, "dbs": {}, "error": "archive is empty"}
        for rel in restored:
            if rel.suffix not in (".sqlite", ".db"):
                continue
            info = {"integrity": "?", "rows": 0, "problems": []}
            report["dbs"][str(rel)] = info
            try:
                con = sqlite3.connect(f"file:{Path(t) / rel}?mode=ro", uri=True)
                try:
                    info["integrity"] = con.execute("PRAGMA integrity_check").fetchone()[0]
                finally:
                    con.close()
                counts = _row_counts(Path(t) / rel)
            except sqlite3.Error as e:
                info["problems"].append(f"unreadable: {e}")
                continue
            info["rows"] = sum(counts.values())
            if info["integrity"] != "ok":
                info["problems"].append(f"integrity_check: {info['integrity']}")
            if not counts:
                info["problems"].append("no tables")
            live = Path(live_dir) / rel if live_dir else None
            if live and live.exists():
                try:
                    want = sum(_row_counts(live).values())
                except sqlite3.Error:
                    want = 0
                info["live_rows"] = want
                if want >= 20 and info["rows"] < want * min_ratio:
                    info["problems"].append(f"row count {info['rows']} is under {min_ratio:.0%} of live {want}")
        report["ok"] = bool(report["dbs"]) and not any(i["problems"] for i in report["dbs"].values())
    return report


def run_once(log=print):
    remote = config.env("BACKUP_REMOTE", "")
    keep = int(config.env("BACKUP_KEEP_DAYS", "30"))
    passphrase = check_passphrase(config.env("BACKUP_PASSPHRASE", ""))  # local archives are always encrypted
    if remote:
        assert_crypt_remote(remote)
    archive = snapshot(passphrase=passphrase)
    sent = upload(archive, remote)
    prune(archive.parent, remote, keep)
    log(f"backup: {archive.name} ({archive.stat().st_size} bytes){' uploaded' if sent else ' kept locally'}")
    return archive


def _alert_failed(text):
    try:
        from . import alerts
        alerts.send("backup-failed", f"FlatSplit: {text}")
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", action="store_true")
    ap.add_argument("--restore")
    ap.add_argument("--to")
    ap.add_argument("--drill", help="restore ARCHIVE into a temp dir and run integrity + row-count checks")
    ap.add_argument("--live", help="with --drill: compare row counts against this live data dir")
    ap.add_argument("--allow-plaintext", action="store_true",
                    help="also restore an unencrypted tar.gz (unauthenticated; only for a file you trust)")
    a = ap.parse_args()
    logs.setup("backup")
    if a.drill:
        try:
            rep = restore_drill(Path(a.drill), live_dir=Path(a.live) if a.live else None)
        except (BackupArchiveError, BackupConfigError) as e:
            raise SystemExit(f"restore drill failed: {e}")
        for name, i in rep["dbs"].items():
            log.info("drill %s integrity=%s rows=%s %s", name, i["integrity"], i["rows"], "; ".join(i["problems"]))
        print("restore drill:", "OK" if rep["ok"] else "FAILED", rep["dbs"])
        raise SystemExit(0 if rep["ok"] else 1)
    if a.restore:
        try:
            for p in restore(Path(a.restore), Path(a.to or "restore"), allow_plaintext=a.allow_plaintext):
                log.info("restored %s", p)
        except (BackupArchiveError, BackupConfigError) as e:
            raise SystemExit(f"restore failed: {e}")
        return
    while True:
        try:
            run_once()
        except BackupConfigError as e:
            log.error("backup refused: %s", e)
            _alert_failed(f"backup refused: {e}")
        except Exception as e:  # keep the loop alive; the next run tries again
            log.error("backup failed: %s", type(e).__name__)
            _alert_failed(f"backup failed: {type(e).__name__}")
        if not a.loop:
            break
        time.sleep(float(config.env("BACKUP_INTERVAL_S", "86400")))


if __name__ == "__main__":
    main()
