"""Persist a reservation before invoking an irreversible local action."""
from contextlib import closing
from pathlib import Path
import sqlite3


class Ledger:
    def __init__(self, path):
        self.db = sqlite3.connect(path, isolation_level=None)
        try:
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.executescript(Path(__file__).with_name("002_operator.sql").read_text(encoding="utf-8"))
        except Exception:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.db.close()

    def receipt(self, effect, digest):
        with closing(self.db.execute("SELECT digest,state,outcome FROM effects WHERE effect_id=?", (str(effect),))) as cursor:
            row = cursor.fetchone()
        if row is None:
            return "absent", None
        if row[0] != digest or row[1] == "started":
            return "unknown", None
        return "applied", row[2]

    def start(self, effect, digest):
        return self.db.execute(
            "INSERT INTO effects(effect_id,digest,state) VALUES(?,?,'started') ON CONFLICT DO NOTHING",
            (str(effect), digest),
        ).rowcount == 1

    def finish(self, effect, digest, outcome):
        updated = self.db.execute(
            "UPDATE effects SET state='applied',outcome=? WHERE effect_id=? AND digest=? AND state='started'",
            (outcome, str(effect), digest),
        )
        if updated.rowcount != 1:
            raise ValueError("Missing matching effect reservation")
