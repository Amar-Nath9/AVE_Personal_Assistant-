
from time import time
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import httpx
import jwt
import pytest

from ave_shared.pairing import b64, proof_bytes
from ave_hub.device_issuer import Issuer, create_invite
from ave_hub.auth import Rejected
from conftest import DDL, LOGIN

ORIGIN = "https://hub.example.ts.net"


@pytest.fixture
async def paired_env(operator_env):
    _, db, dsn, _, device = operator_env
    for ddl in sorted(DDL.parent.glob("00[5-7]*.sql")):
        await db.execute(ddl.read_text(encoding="utf-8"))
    device = uuid4()
    await db.execute("INSERT INTO devices(device_id,login,name,os,scopes) VALUES($1,$2,\'Paired laptop\',\'windows\',$3)",
                     device, LOGIN, ["node:heartbeat", "node:connect", "node:execute"])
    import asyncpg
    pool = await asyncpg.create_pool(dsn, server_settings={"role": "ave_issuer"})
    signing_key = Ed25519PrivateKey.generate()
    try:
        yield db, device, Issuer(pool, signing_key, LOGIN, ORIGIN)
    finally:
        await pool.close()


def signed(key, path, payload, *, nonce=None, timestamp=None):
    nonce = nonce or uuid4()
    timestamp = int(time()) if timestamp is None else timestamp
    return dict(path=path, timestamp=timestamp, nonce=nonce, login=LOGIN,
                body=payload | {"signature": b64(key.sign(proof_bytes(path, ORIGIN, timestamp, nonce, payload)))})


async def test_pair_refresh_replay_and_revocation(paired_env):
    db, device, issuer = paired_env
    key = Ed25519PrivateKey.generate()
    invite = await create_invite(db, device, "node", ORIGIN)
    payload = {"device_id": str(device), "role": "node"}
    pair = signed(key, "/v1/auth/pair", payload | {
        "invite_id": invite["invite_id"], "secret": invite["secret"],
        "public_key": b64(key.public_key().public_bytes_raw()),
    })
    initial = await issuer.issue(**pair)
    claims = jwt.decode(initial["access_token"], issuer.key.public_key(), algorithms=["EdDSA"], audience="ave-api")
    assert claims["exp"] - claims["iat"] == 900
    assert jwt.get_unverified_header(initial["access_token"])["kid"] == "online-1"
    refresh = signed(key, "/v1/auth/refresh", payload)
    assert (await issuer.issue(**refresh))["key_id"] == initial["key_id"]
    with pytest.raises(Rejected, match="replay"):
        await issuer.issue(**refresh)

    await db.execute("UPDATE devices SET revoked=true WHERE device_id=$1", device)
    assert await db.fetchval("SELECT revoked_at FROM devices WHERE device_id=$1", device)
    with pytest.raises(Rejected, match="forbidden"):
        await issuer.issue(**signed(key, "/v1/auth/refresh", payload))


async def test_refresh_route_rejects_duplicate_fields_before_rpc(env):
    app = env[0]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=ORIGIN) as client:
        response = await client.post("/v1/auth/refresh", content=b'{"role":"node","role":"client"}', headers={
            "Tailscale-User-Login": LOGIN, "X-Request-Nonce": str(uuid4()),
            "X-Request-Timestamp": str(int(time())),
        })
    assert response.status_code == 422


def test_proof_binds_path_origin_nonce_and_payload():
    key = Ed25519PrivateKey.generate()
    nonce = uuid4()
    body = {"device_id": str(uuid4()), "role": "node"}
    proof = proof_bytes("/v1/auth/refresh", ORIGIN, 100, nonce, body)
    assert proof.startswith(b"AVE1\nPOST\n/v1/auth/refresh\n")
    assert proof == proof_bytes("/v1/auth/refresh", ORIGIN, 100, nonce, dict(reversed(list(body.items()))))
    assert proof != proof_bytes("/v1/auth/pair", ORIGIN, 100, nonce, body)
    assert len(key.sign(proof)) == 64
