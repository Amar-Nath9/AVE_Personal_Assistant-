"""Wire models and the ASCII subset of RFC 8785 used by device proofs."""

import base64
from hashlib import sha256
import json
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BeforeValidator, Field, StringConstraints, UUID4

from .models import Contract, Timestamp

Role = Literal["client", "node"]
KeyBytes = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{43}$")]
Signature = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{86}$")]


def canonical_id(value):
    if isinstance(value, str) and str(UUID(value)) != value:
        raise ValueError("Expected canonical UUID")
    return value


WireId = Annotated[UUID4, BeforeValidator(canonical_id)]


class RefreshProof(Contract):
    device_id: WireId
    role: Role
    signature: Signature


class PairProof(RefreshProof):
    invite_id: WireId
    secret: KeyBytes
    public_key: KeyBytes


class Grant(Contract):
    device_id: UUID4
    key_id: UUID4
    access_token: Annotated[str, Field(min_length=1, max_length=4096)]
    expires_at: Timestamp


class Invitation(Contract):
    v: Literal[1]
    origin: str
    device_id: UUID4
    role: Role
    invite_id: WireId
    secret: KeyBytes
    expires_at: Timestamp


def private_origin(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.endswith(".ts.net")
            or parsed.netloc not in {parsed.hostname, f"{parsed.hostname}:443"}
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
            or not value.isascii()):
        raise ValueError("Expected a private Tailscale HTTPS origin")
    return f"https://{parsed.hostname}"


def b64(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def unb64(value: str) -> bytes:
    data = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if b64(data) != value:
        raise ValueError("Noncanonical base64url")
    return data


def proof_bytes(path: str, origin: str, timestamp: int, nonce: UUID, body: dict) -> bytes:
    # The closed proof models contain only ASCII strings and ASCII field names.
    canonical = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    digest = sha256(canonical.encode("utf-8")).hexdigest()
    return "\n".join(("AVE1", "POST", path, private_origin(origin), str(timestamp), str(nonce), digest)).encode()
