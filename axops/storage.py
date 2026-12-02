"""Crash-recoverable primary stream backed by the standard SQLite library."""
import hashlib
import json
import os
import platform
import sqlite3
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from . import DECODER, RULES, SCHEMA, UPSTREAM, VERSION
from .frames import DROP, Sample, parse
from .profile import Profile

DB = "capture.sqlite3"
PAGE = 4096
BATCH = 256
SCHEMA_SQL = """
CREATE TABLE samples (
    seq INTEGER PRIMARY KEY,
    elapsed_ns INTEGER NOT NULL,
    wall_ns INTEGER,
    kind TEXT NOT NULL,
    raw BLOB NOT NULL
);
CREATE INDEX samples_time ON samples(elapsed_ns, seq);
PRAGMA user_version=1;
"""


class StorageLimit(RuntimeError):
    pass


class IntegrityError(RuntimeError):
    pass


def json_bytes(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".axops-", delete=False) as file:
        name = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            name.replace(path)
        finally:
            if name.exists():
                name.unlink()


def write_json(path, data):
    atomic_write(path, json_bytes(data) + b"\n")


def file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path):
    with path.open(encoding="utf-8") as file:
        return json.load(file)


def create_db(path, max_bytes=None):
    db = sqlite3.connect(path)
    try:
        db.execute(f"PRAGMA page_size={PAGE}")
        db.execute("PRAGMA synchronous=FULL")
        db.executescript(SCHEMA_SQL)
        if max_bytes:
            db.execute(f"PRAGMA max_page_count={max_bytes // PAGE}")
    except BaseException:
        db.close()
        raise
    return db


def rows(db, start=None, end=None):
    cursor = db.execute(
        "SELECT elapsed_ns,wall_ns,kind,raw,seq FROM samples ORDER BY seq"
    ) if start is None else db.execute(
        "SELECT elapsed_ns,wall_ns,kind,raw,seq FROM samples "
        "WHERE elapsed_ns BETWEEN ? AND ? ORDER BY elapsed_ns,seq", (start, end)
    )
    for row in cursor:
        yield Sample(*row)


class CaptureWriter:
    def __init__(self, dest, profile, interfaces, mode, max_bytes, loss_observable):
        dest.mkdir(mode=0o700)
        self.dest = dest
        self.pending = []
        self.last_commit = time.monotonic_ns()
        self.status = "recording"
        self.meta = {
            "schema_version": SCHEMA, "software_version": VERSION, "decoder_version": DECODER,
            "rule_version": RULES, "upstream_commit": UPSTREAM, "session_id": str(uuid.uuid4()),
            "asset_id": profile.asset_id, "profile_revision": profile.data["revision"],
            "environment": {"platform": platform.platform(), "python": platform.python_version()},
            "interfaces": list(interfaces), "source": mode, "mode": "PASSIVE",
            "created_wall_ns": time.time_ns(), "start_ns": 0, "status": self.status,
            "loss_observable": loss_observable, "database_limit_bytes": max_bytes,
            "clock": {
                "elapsed_source": "host monotonic at pipe read" if mode == "socketcan"
                else "recorded wall time relative to first frame, clamped on regression",
                "wall_source": "candump absolute SocketCAN software timestamp" if mode == "socketcan"
                else "input candump timestamp",
                "wall_resolution_ns": 1000 if mode == "socketcan" else None,
                "elapsed_accuracy_ns": None,
            },
        }
        write_json(dest / "profile.json", profile.data)
        write_json(dest / "manifest.json", self.meta)
        self.db = create_db(dest / DB, max_bytes)
        self.count = 0
        self.last_end_ns = 0
        self.rejected = 0

    def append(self, sample):
        self.pending.append((sample.elapsed_ns, sample.wall_ns, sample.kind, sample.raw))
        if len(self.pending) >= BATCH or time.monotonic_ns() - self.last_commit >= 500_000_000:
            self.flush()

    def flush(self):
        if not self.pending:
            return
        try:
            with self.db:
                self.db.executemany("INSERT INTO samples(elapsed_ns,wall_ns,kind,raw) VALUES (?,?,?,?)",
                                    self.pending)
        except (sqlite3.Error, OSError) as exc:
            self.rejected += len(self.pending)
            self.pending.clear()
            if getattr(exc, "sqlite_errorname", None) == "SQLITE_FULL" or "database or disk is full" in str(exc):
                raise StorageLimit(f"SQLite capacity or filesystem limit reached: {exc}") from exc
            raise
        self.count += len(self.pending)
        self.last_end_ns = self.pending[-1][0]
        self.pending.clear()
        self.last_commit = time.monotonic_ns()

    def finish(self, status, detail=None):
        self.db.close()
        self.meta.update(status=status, stop_detail=detail, end_ns=self.last_end_ns,
                         sample_count=self.count, rejected_samples=self.rejected,
                         database_sha256=file_hash(self.dest / DB),
                         profile_sha256=file_hash(self.dest / "profile.json"))
        write_json(self.dest / "manifest.json", self.meta)


@contextmanager
def open_capture(folder, *, verify=True):
    meta = read_json(folder / "manifest.json")
    if meta.get("schema_version") != SCHEMA:
        raise IntegrityError("Unsupported capture schema version")
    if meta.get("bundle") and verify:
        check_bundle(folder)
    for name, key in ((DB, "database_sha256"), ("profile.json", "profile_sha256")):
        if verify and meta.get(key) and file_hash(folder / name) != meta[key]:
            raise IntegrityError(f"SHA-256 mismatch for {name}")
    profile = Profile(read_json(folder / "profile.json"))
    if (meta.get("asset_id") != profile.asset_id
            or meta.get("profile_revision") != profile.data["revision"]):
        raise IntegrityError("Capture manifest and profile disagree")
    db = sqlite3.connect((folder / DB).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version != SCHEMA:
            raise IntegrityError("Unsupported database schema version")
        if verify and db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise IntegrityError("SQLite quick_check failed")
        count, end = db.execute("SELECT count(*),max(elapsed_ns) FROM samples").fetchone()
        if verify and meta.get("sample_count") is not None and meta["sample_count"] != count:
            raise IntegrityError("Capture row count mismatch")
        if verify and end is not None and meta.get("end_ns", end) < end:
            raise IntegrityError("Capture extent is inconsistent")
        meta = {**meta, "read_sample_count": count, "end_ns": meta.get("end_ns", end or 0)}
        yield meta, profile, db
    finally:
        db.close()


def check_bundle(folder):
    names = {"manifest.json", "profile.json", DB, "events.jsonl", "findings.json", "summary.md"}
    checked = set()
    for line in (folder / "checksums.sha256").read_text(encoding="ascii").splitlines():
        expected, _, name = line.partition("  ")
        if name not in names or name in checked or file_hash(folder / name) != expected:
            raise IntegrityError(f"Bundle checksum mismatch: {name}")
        checked.add(name)
    if checked != names:
        raise IntegrityError("Incomplete bundle checksums")


def loss_scope(samples):
    affected = set()
    for sample in samples:
        if sample.kind == "drop":
            match = DROP.fullmatch(sample.raw)
            affected.add(match[2].decode("utf-8", "replace") if match else None)
        if sample.kind in {"clock_issue", "input_issue"}:
            affected.add(None)
        if sample.kind == "frame" and parse(sample.raw) is None:
            affected.add(None)
    return affected


def submit_mark(folder, label):
    inbox = folder / "marks"
    # File publication is atomic and preserves repeated marks.
    now = time.time_ns()
    message = {"label": label, "requested_wall_ns": now, "mark_id": str(uuid.uuid4())}
    write_json(inbox / f"{now:019d}-{message['mark_id']}.json", message)
    return message
