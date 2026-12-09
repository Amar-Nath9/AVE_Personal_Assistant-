"""SQLite WAL state and immutable outbound revisions."""
from datetime import datetime
from importlib.resources import files
import json
import os
import sqlite3

from ave_shared.knowledge import (ChunkUpsert, DELTA_LIMIT, FileTombstone, PROFILE,
                                  SparseWeights, SyncDeltaBatch, digest)

QUEUE_LIMIT = 512 * 1024**2
CACHE_LIMIT = 256 * 1024**2


class QueueFull(ValueError):
    pass


class Outbox:
    def __init__(self, directory, device):
        self.directory = directory
        self.device = device

    def __enter__(self):
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self.directory / "index.sqlite3"
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
        except FileExistsError:
            if path.is_symlink() or not path.is_file():
                raise ValueError("Unsafe index database") from None
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        try:
            self.db.execute("PRAGMA busy_timeout=5000")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            version = self.db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                schema = files(__package__).joinpath("001_index.sql").read_text(encoding="utf-8")
                self.db.executescript("BEGIN IMMEDIATE;\n" + schema + "\nCOMMIT;")
            elif version != 1:
                raise ValueError("Unknown index schema")
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                row = self.db.execute("SELECT device_id FROM identity").fetchone()
                if row and row[0] != str(self.device):
                    raise ValueError("Wrong index enrollment")
                if not row:
                    self.db.execute("INSERT INTO identity VALUES (?,1)", (str(self.device),))
            return self
        except BaseException:
            self.db.close()
            raise

    def __exit__(self, *args):
        self.db.close()

    def head(self):
        row = self.db.execute("SELECT seq,sha,body FROM outbox ORDER BY seq LIMIT 1").fetchone()
        return tuple(row) if row else None

    def acknowledge(self, seq, sha):
        with self.db:
            self.db.execute("DELETE FROM outbox WHERE seq=? AND sha=?", (seq, sha))

    def record(self, path, sha, mtime, chunks, encode):
        base = self.db.execute("SELECT * FROM files WHERE path=?", (path,)).fetchone()
        live = chunks is not None
        if not live:
            if not base or not base["live"]:
                return
            sha, mtime = base["raw_sha"], datetime.fromisoformat(base["mtime"])
        elif base and base["live"] and (sha, mtime.isoformat()) == (base["raw_sha"], base["mtime"]):
            return
        manifest = [digest(text.encode()) for text in chunks or ()]
        previous = set(json.loads(base["manifest"])) if base and base["live"] else set()
        records = []
        cache = []
        for key, text in dict(zip(manifest, chunks or (), strict=True)).items():
            if key in previous:
                continue
            hit = self.db.execute("SELECT encoded FROM embeddings WHERE profile=? AND sha=?",
                                  (PROFILE, key)).fetchone()
            if hit:
                dense, sparse = json.loads(hit[0])
                sparse = SparseWeights(**sparse)
            else:
                dense, sparse = encode(text)
                cache.append((PROFILE, key, json.dumps([dense, sparse.model_dump()]).encode()))
            records.append(ChunkUpsert(device_id=self.device, text=text, chunk_sha256=key, dense=dense, bm25=sparse))
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            seq = self.db.execute("SELECT next_seq FROM identity").fetchone()[0]
            tombstone = None if live else FileTombstone(device_id=self.device, path=path, file_sha256=sha)
            delta = SyncDeltaBatch(kind="delta", device_id=self.device, seq=seq, base_seq=base["seq"] if base else 0,
                                   path=path, profile=PROFILE, file_sha256=sha, modified_at=mtime,
                                   manifest=manifest, chunks=records, tombstone=tombstone)
            body = delta.model_dump_json().encode()
            queued = self.db.execute("SELECT coalesce(sum(length(body)),0) FROM outbox").fetchone()[0]
            if len(body) > DELTA_LIMIT or queued + len(body) > QUEUE_LIMIT:
                raise QueueFull("Outbound queue budget exceeded")
            self.db.executemany("INSERT OR IGNORE INTO embeddings VALUES (?,?,?)", cache)
            self.db.execute("INSERT INTO outbox VALUES (?,?,?)", (seq, digest(body), body))
            self.db.execute("""
                INSERT INTO files VALUES (?,?,?,?,?,?) ON CONFLICT(path) DO UPDATE SET seq=excluded.seq,
                raw_sha=excluded.raw_sha,mtime=excluded.mtime,live=excluded.live,manifest=excluded.manifest
                """, (path, seq, sha, mtime.isoformat(), int(live), json.dumps(manifest, separators=(",", ":"))))
            self.db.execute("UPDATE identity SET next_seq=?", (seq + 1,))
            if cache:
                self.db.execute("""
                    DELETE FROM embeddings WHERE rowid IN (
                        SELECT rowid FROM (SELECT rowid,sum(length(encoded)) OVER (ORDER BY rowid DESC) AS bytes
                        FROM embeddings) WHERE bytes>?)
                    """, (CACHE_LIMIT,))
