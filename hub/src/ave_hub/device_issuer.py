"""Issue device grants over a constrained Unix-socket protocol."""

import asyncio
from collections import OrderedDict
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
from secrets import token_bytes
from time import monotonic
from uuid import UUID, uuid4

import asyncpg
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_private_key
import jwt
from pydantic import ValidationError

from ave_shared.client import decode
from ave_shared.pairing import PairProof, RefreshProof, b64, private_origin, proof_bytes, unb64
from .auth import Rejected
from .store import Store

PAIR = "/v1/auth/pair"
REFRESH = "/v1/auth/refresh"
ROLE_SCOPE = {"client": "client:chat", "node": "node:connect"}
LIMIT = 12288


def role_allowed(scopes, role):
    other = "node" if role == "client" else "client"
    return ROLE_SCOPE[role] in scopes and ROLE_SCOPE[other] not in scopes


async def create_invite(conn, device, role, origin):
    origin = private_origin(origin)
    secret = token_bytes(32)
    invite_id = uuid4()
    async with conn.transaction():
        row = await conn.fetchrow("SELECT scopes,revoked FROM devices WHERE device_id=$1 FOR UPDATE", device)
        if not row or row["revoked"] or await conn.fetchval(
            "SELECT 1 FROM device_keys WHERE device_id=$1", device
        ) or not role_allowed(row["scopes"], role):
            raise Rejected(403, "forbidden")
        await conn.execute("UPDATE pair_invites SET consumed_at=clock_timestamp() "
                           "WHERE device_id=$1 AND consumed_at IS NULL", device)
        expiry = await conn.fetchval(
            "INSERT INTO pair_invites(invite_id,device_id,role,secret_hash,expires_at) "
            "VALUES($1,$2,$3,$4,clock_timestamp()+interval '300 seconds') RETURNING expires_at",
            invite_id, device, role, sha256(secret).hexdigest())
    return dict(v=1, origin=origin, device_id=str(device), role=role, invite_id=str(invite_id),
                secret=b64(secret), expires_at=expiry.isoformat())


class Issuer:
    def __init__(self, pool, key, login, origin):
        self.pool, self.key, self.login = pool, key, login
        self.origin = private_origin(origin)
        self.attempts = OrderedDict()

    def rate_limit(self, device):
        minute = int(monotonic() // 60)
        # One trusted owner and per-device limits. Bound state even on invented IDs.
        for identifier, ceiling in ((self.login, 120), (device, 10)):
            period, count = self.attempts.get(identifier, (minute, 0))
            count = count if period == minute else 0
            if count >= ceiling:
                raise Rejected(429, "busy")
            self.attempts[identifier] = minute, count + 1
            self.attempts.move_to_end(identifier)
        if len(self.attempts) > 512:
            self.attempts.popitem(last=False)

    async def issue(self, *, path, timestamp, nonce, login, body):
        if login != self.login:
            raise Rejected(403, "forbidden")
        if path not in {PAIR, REFRESH} or type(timestamp) is not int or not 0 < timestamp < 10**12:
            raise Rejected(422, "invalid_request")
        try:
            raw_nonce = str(nonce)
            nonce = UUID(raw_nonce)
            if nonce.version != 4 or str(nonce) != raw_nonce:
                raise ValueError
            proof = decode(PairProof if path == PAIR else RefreshProof, json.dumps(body))
        except (ValueError, TypeError, ValidationError):
            raise Rejected(422, "invalid_request") from None
        self.rate_limit(proof.device_id)
        device = proof.device_id
        async with self.pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow("SELECT * FROM lock_issuer_device($1)", device)
            current = await conn.fetchval("SELECT clock_timestamp()")
            now = int(current.timestamp())
            if abs(now - timestamp) > 30:
                raise Rejected(401, "unauthenticated")
            if not row or row["revoked"] or row["login"] != login or not role_allowed(row["scopes"], proof.role):
                raise Rejected(403, "forbidden")
            known = await conn.fetchrow("SELECT * FROM device_keys WHERE device_id=$1", device)
            if isinstance(proof, PairProof):
                if known:
                    raise Rejected(409, "already_paired")
                invite = await conn.fetchrow(
                    "SELECT * FROM pair_invites WHERE invite_id=$1 AND device_id=$2 FOR UPDATE",
                    proof.invite_id, device)
                try:
                    valid = (invite and invite["role"] == proof.role and invite["consumed_at"] is None
                             and invite["expires_at"] > current
                             and compare_digest(invite["secret_hash"], sha256(unb64(proof.secret)).hexdigest()))
                except ValueError:
                    valid = False
                if not valid:
                    raise Rejected(401, "unauthenticated")
                key_data, key_id = proof.public_key, uuid4()
                scopes = sorted(set(row["scopes"]))
            else:
                if not known:
                    raise Rejected(401, "unauthenticated")
                if known["role"] != proof.role:
                    raise Rejected(403, "forbidden")
                key_data, key_id = b64(known["public_key"]), known["key_id"]
                scopes = sorted(set(row["scopes"]).intersection(known["scope_cap"]))
                if not role_allowed(scopes, proof.role):
                    raise Rejected(403, "forbidden")
            try:
                key = Ed25519PublicKey.from_public_bytes(unb64(key_data))
                key.verify(unb64(proof.signature), proof_bytes(path, self.origin, timestamp, nonce,
                                                               proof.model_dump(mode="json", exclude={"signature"})))
            except (InvalidSignature, ValueError):
                raise Rejected(401, "unauthenticated") from None
            if not await conn.fetchval(
                "INSERT INTO request_nonces VALUES($1,$2,to_timestamp($3)) ON CONFLICT DO NOTHING RETURNING true",
                device, nonce, float(timestamp + 31)
            ):
                raise Rejected(409, "replay")
            if isinstance(proof, PairProof):
                try:
                    await conn.execute("INSERT INTO device_keys VALUES($1,$2,$3,$4,$5,$6)",
                                       device, key_id, proof.role, unb64(key_data), scopes, current)
                except asyncpg.UniqueViolationError:
                    raise Rejected(409, "key_conflict") from None
                await conn.execute("UPDATE pair_invites SET consumed_at=$1 WHERE invite_id=$2",
                                   current, proof.invite_id)
            await Store.audit(conn, device, "auth.pair" if path == PAIR else "auth.refresh", row["status"], nonce)
            claims = dict(iss="ave-hub", aud="ave-api", sub=str(device), login=login, scopes=scopes,
                          iat=now, nbf=now, exp=now + 900, jti=str(uuid4()))
            return dict(device_id=str(device), key_id=str(key_id),
                        access_token=jwt.encode(claims, self.key, algorithm="EdDSA", headers={"kid": "online-1"}),
                        expires_at=datetime.fromtimestamp(now + 900, timezone.utc).isoformat())


async def serve():
    socket = Path(os.environ.get("AVE_ISSUER_SOCKET", "/run/ave-issuer/issuer.sock"))
    dsn = Path(os.environ["AVE_ISSUER_DSN_FILE"]).read_text().strip()
    key = load_pem_private_key(Path(os.environ["AVE_ISSUER_PRIVATE_KEY_FILE"]).read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("Expected Ed25519 issuer key")
    async with asyncpg.create_pool(dsn, min_size=1, max_size=4, command_timeout=5) as pool:
        issuer = Issuer(pool, key, os.environ["AVE_OWNER_LOGIN"], os.environ["AVE_PAIR_ORIGIN"])
        slots = asyncio.Semaphore(8)

        async def handle(reader, writer):
            try:
                async with slots, asyncio.timeout(7):
                    try:
                        envelope = json.loads(await reader.readline())
                        if not isinstance(envelope, dict) or set(envelope) != {"path", "timestamp", "nonce", "login", "body"}:
                            raise ValueError
                        response = {"grant": await issuer.issue(**envelope)}
                    except Rejected as error:
                        response = {"status": error.status, "error": error.code}
                    except (TypeError, ValueError):
                        response = {"status": 422, "error": "invalid_request"}
                    except (asyncpg.PostgresError, OSError):
                        response = {"status": 503, "error": "unavailable"}
                    writer.write(json.dumps(response, separators=(",", ":")).encode() + b"\n")
                    await writer.drain()
            except (OSError, TimeoutError):
                pass
            finally:
                writer.close()

        os.umask(0o077)
        if socket.is_socket():
            socket.unlink()
        async def prune():
            while True:
                try:
                    await pool.execute("SELECT prune_pair_invites()")
                except (asyncpg.PostgresError, OSError):
                    await asyncio.sleep(60)
                    continue
                await asyncio.sleep(86400)

        async with await asyncio.start_unix_server(handle, path=socket, limit=LIMIT) as server:
            cleanup = asyncio.create_task(prune())
            try:
                await server.serve_forever()
            finally:
                cleanup.cancel()
                await asyncio.gather(cleanup, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(serve())
