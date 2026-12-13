"""Opt-in directional clipboard parcel codec. The caller owns the UI gesture."""
import base64
from datetime import timedelta
import json
import re
import unicodedata
from uuid import uuid4

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from ave_shared.operator_v2 import ClipboardEnvelope
from .operator_ledger import Ledger


def approved_phrase(text, catalog):
    value = unicodedata.normalize("NFC", text)
    if (value not in catalog or not 1 <= len(value.encode()) <= 128
            or any(c.isnumeric() or unicodedata.category(c).startswith("C") for c in value)
            or re.search(r"https?[:/]|otp|password|secret|token|credential|passcode|api.?key|bearer", value, re.I)):
        raise ValueError("Clipboard phrase is not eligible")
    return value


def associated_data(envelope):
    return json.dumps(envelope.model_dump(mode="json", exclude={"ciphertext"}),
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


class ClipboardPair:
    def __init__(self, path, key_id, key, source, peer, catalog):
        if len(key) != 32 or source == peer:
            raise ValueError("Invalid directional clipboard pairing")
        self.ledger = Ledger(path)
        self.db = self.ledger.db
        self.key_id, self.source, self.peer = key_id, source, peer
        self.aead = AESGCM(key)
        self.catalog = frozenset(catalog)
        self.db.execute("INSERT INTO clipboard_counters VALUES(?,0,0) ON CONFLICT DO NOTHING", (str(key_id),))

    def close(self):
        self.db.close()

    @staticmethod
    def nonce(sequence):
        return sequence.to_bytes(12, "big")

    def seal(self, text, now, *, confirmed):
        if confirmed is not True:
            raise ValueError("Explicit share required")
        data = approved_phrase(text, self.catalog).encode()
        cursor = self.db.execute("""
            UPDATE clipboard_counters SET sent=sent+1 WHERE key_id=? AND sent<9223372036854775807 RETURNING sent
        """, (str(self.key_id),))
        try:
            record = cursor.fetchone()
        finally:
            cursor.close()
        if record is None:
            raise ValueError("Clipboard pairing exhausted")
        envelope = ClipboardEnvelope(v=1, id=uuid4(), key_id=self.key_id, src=self.source, dst=self.peer,
                                     seq=record[0], issued_at=now.replace(microsecond=0),
                                     expires_at=now.replace(microsecond=0)+timedelta(seconds=30),
                                     ciphertext="A"*22)
        encrypted = self.aead.encrypt(self.nonce(envelope.seq), data, associated_data(envelope))
        return envelope.model_copy(update={"ciphertext": base64.urlsafe_b64encode(encrypted).decode().rstrip("=")})

    def open(self, envelope, now, *, confirmed):
        if (confirmed is not True or (envelope.key_id, envelope.src, envelope.dst) != (self.key_id, self.source, self.peer)
                or not envelope.issued_at <= now < envelope.expires_at):
            raise ValueError("Clipboard parcel unavailable")
        encoded = envelope.ciphertext
        try:
            data = self.aead.decrypt(self.nonce(envelope.seq),
                                     base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)),
                                     associated_data(envelope))
            text = approved_phrase(data.decode(), self.catalog)
        except (InvalidTag, UnicodeError) as error:
            raise ValueError("Invalid clipboard parcel") from error
        accepted = self.db.execute("""
            UPDATE clipboard_counters SET received=? WHERE key_id=? AND received<?
        """, (envelope.seq, str(self.key_id), envelope.seq))
        if accepted.rowcount != 1:
            raise ValueError("Clipboard replay")
        return text
