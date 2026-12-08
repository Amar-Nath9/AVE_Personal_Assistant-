import asyncio
import time
from uuid import uuid4

import asyncpg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import httpx
import pytest

from conftest import headers, heartbeat
from ave_hub.app import create_app

PATH = "/v1/nodes/heartbeat"


@pytest.mark.parametrize("case", ["missing_header","duplicate_header","bad_signature","wrong_alg","iss","aud",
    "expired","future_iat","ttl","missing_claim","malformed_nonce","stale_timestamp","future_timestamp"])
async def test_bad_auth(case, env, client):
    now = int(time.time())
    invalid = {"iss":{"iss":"wrong"}, "aud":{"aud":"wrong"}, "expired":{"exp":now},
               "future_iat":{"iat":now+10,"nbf":now+10}, "ttl":{"exp":now+901}, "missing_claim":{"jti":None}}
    signer = Ed25519PrivateKey.generate() if case == "bad_signature" else None
    if case == "wrong_alg":
        signer = "test-key-for-hmac-only-32-bytes-long"
    h = headers(env, claims=invalid.get(case), signer=signer, algorithm="HS256" if case=="wrong_alg" else "EdDSA",
                offset={"stale_timestamp":-60,"future_timestamp":60}.get(case,0))
    if case == "missing_header":
        h.pop("Authorization")
    if case == "malformed_nonce":
        h["X-Request-Nonce"] = "bad"
    if case == "duplicate_header":
        h = [*h.items(), ("Authorization", h["Authorization"])]
    assert (await client.post(PATH, headers=h, json=heartbeat(env))).status_code == 401
    assert await env[1].fetchval("SELECT count(*) FROM request_nonces") == 0


@pytest.mark.parametrize(("offset","code"), [(-31,401),(-30,200),(30,200),(31,401)])
async def test_timestamp_window(env, client, offset, code, monkeypatch):
    now = int(time.time())
    monkeypatch.setattr(env[0].state, "clock", lambda: now)
    h = headers(env, claims={"iat":now,"nbf":now,"exp":now+120})
    h["X-Request-Timestamp"] = str(now + offset)
    assert (await client.post(PATH, headers=h, json=heartbeat(env))).status_code == code


@pytest.mark.parametrize("case", ["owner","unregistered","revoked","claim_scope","db_scope","body_device","body_os"])
async def test_identity_denied(case, env, client):
    if case == "revoked":
        await env[1].execute("UPDATE devices SET revoked=true")
    if case == "db_scope":
        await env[1].execute("UPDATE devices SET scopes='{}'")
    h = headers(env, login="other@example.test" if case=="owner" else "owner@example.test",
                claims={"sub":str(uuid4())} if case=="unregistered" else {"scopes":[]} if case=="claim_scope" else None)
    changes = {"device_id":str(uuid4())} if case=="body_device" else {"os":"linux"} if case=="body_os" else {}
    assert (await client.post(PATH,headers=h,json=heartbeat(env,**changes))).status_code == 403
    assert await env[1].fetchval("SELECT count(*) FROM request_nonces") == 0


@pytest.mark.parametrize("case", ["http_http","http_ws","after_restart"])
async def test_nonce_race(case, env, client):
    app, _, dsn, _, _ = env
    h = headers(env)
    async def send(target):
        return (await target.get("/v1/devices", headers=h)).status_code
    if case == "http_http":
        assert sorted(await asyncio.gather(send(client), send(client))) == [200,409]
    elif case == "http_ws":
        from test_ws import gateway
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus
        async with gateway(app) as endpoint:
            async def upgrade():
                try:
                    async with connect(endpoint, additional_headers=h):
                        return 101
                except InvalidStatus as error:
                    return error.response.status_code
            results = await asyncio.gather(send(client), upgrade())
            assert sorted(results) in ([200,409],[101,409])
    else:
        assert await send(client) == 200
        async with asyncpg.create_pool(dsn) as pool:
            replacement = create_app(app.state.settings, pool=pool)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=replacement),base_url="http://test") as fresh:
                assert await send(fresh) == 409
