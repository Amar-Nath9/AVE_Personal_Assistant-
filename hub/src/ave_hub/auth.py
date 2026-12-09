"""Verify authentication and replay input before accessing the store."""

from dataclasses import dataclass
import json
import re
from uuid import UUID

import jwt
from pydantic import ValidationError

from ave_shared.models import DeviceClaims
from .settings import Settings


class Rejected(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code


@dataclass(frozen=True, slots=True)
class RequestIdentity:
    claims: DeviceClaims
    nonce: UUID
    timestamp: int

    def check_freshness(self, now: int) -> None:
        if abs(now - self.timestamp) > 30:
            raise Rejected(401, "unauthenticated")
        self.check_token(now)

    def check_token(self, now: int) -> None:
        claims = self.claims
        if (claims.nbf != claims.iat
                or not claims.iat <= now < claims.exp or claims.exp - claims.iat > 900):
            raise Rejected(401, "unauthenticated")


def authenticate(headers, settings: Settings, now: int) -> RequestIdentity:
    def one(name: str) -> str:
        values = headers.getlist(name)
        if len(values) != 1 or not values[0] or len(values[0]) > 4096:
            raise Rejected(401, "unauthenticated")
        return values[0]

    login = one("Tailscale-User-Login")
    authorization = one("Authorization")
    nonce_value = one("X-Request-Nonce")
    timestamp = one("X-Request-Timestamp")
    try:
        scheme, token = authorization.split(" ")
        if scheme.lower() != "bearer" or not re.fullmatch(r"[0-9]{1,12}", timestamp):
            raise ValueError
        nonce = UUID(nonce_value)
        if nonce.version != 4 or str(nonce) != nonce_value:
            raise ValueError
        payload = jwt.decode(token, settings.public_key, algorithms=["EdDSA"],
                             issuer="ave-hub", audience="ave-api",
                             options={"strict_aud": True, "verify_exp": False,
                                      "verify_nbf": False, "verify_iat": False})
        claims = DeviceClaims.model_validate_json(json.dumps(payload))
    except (ValueError, TypeError, jwt.PyJWTError, ValidationError):
        raise Rejected(401, "unauthenticated") from None
    identity = RequestIdentity(claims, nonce, int(timestamp))
    identity.check_freshness(now)
    if not login.isascii() or login != settings.owner_login or login != claims.login:
        raise Rejected(403, "forbidden")
    return identity
