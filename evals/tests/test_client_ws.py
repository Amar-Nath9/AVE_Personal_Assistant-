import asyncio
import json
import time
from uuid import uuid4

import pytest
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from ave_hub.client_gateway import CHAT_SCOPES
from conftest import headers
from test_ws import gateway


@pytest.mark.parametrize("case,status", [
    ("ok", None), ("client:chat", 403), ("devices:read", 403), ("knowledge:read", 403),
    ("bad_signature", 401), ("revoked", 403), ("spoofed_login", 403),
])
async def test_upgrade(client_env, case, status):
    app, db, _, key, device = client_env
    scopes = sorted(CHAT_SCOPES - {case})
    if case == "revoked":
        await db.execute("UPDATE devices SET revoked=true WHERE device_id=$1", device)
    options = {"login": "wrong@example.test"} if case == "spoofed_login" else {}
    if case == "bad_signature":
        options["algorithm"] = "HS256"
        options["signer"] = "ephemeral-test-key-only-0123456789"
    h = headers(client_env, claims={"scopes": scopes}, **options)
    async with gateway(app) as node:
        endpoint = node.replace("/v1/nodes/ws", "/v1/client/ws")
        if status:
            with pytest.raises(InvalidStatus) as error:
                await connect(endpoint, additional_headers=h)
            assert error.value.response.status_code == status
            return
        async with connect(endpoint, additional_headers=h) as ws:
            ready = await receive(ws)
            assert ready["type"] == "ready"
            snapshot = await receive(ws)
            assert snapshot["payload"]["devices"][0]["status"] == "offline"
            assert await db.fetchval("SELECT connection_id FROM devices WHERE device_id=$1", device) is None
            with pytest.raises(InvalidStatus) as error:
                await connect(endpoint, additional_headers=h)
            assert error.value.response.status_code == 409


async def receive(ws):
    return json.loads(await asyncio.wait_for(ws.recv(), 5))


def request(query="search notes", nonce=None, timestamp=None):
    return json.dumps({"v": 1, "type": "chat.request", "payload": {
        "nonce": str(nonce or uuid4()), "timestamp": int(time.time()) if timestamp is None else timestamp,
        "request": {"request_id": str(uuid4()), "query": query},
    }})


@pytest.mark.parametrize("case,code", [(b"{}",1003), ("x"*8193,1009), ("{}",1007)])
async def test_invalid_frame(client_env, case, code):
    async with gateway(client_env[0]) as node, connect(
            node.replace("/v1/nodes/ws", "/v1/client/ws"),
            additional_headers=headers(client_env, claims={"scopes": sorted(CHAT_SCOPES)})) as ws:
        await receive(ws)
        await receive(ws)
        await ws.send(case)
        with pytest.raises(ConnectionClosed) as error:
            await receive(ws)
        assert error.value.rcvd.code == code


async def test_empty_search_nonce_and_presence_push(client_env):
    app, db, _, _, device = client_env
    async with gateway(app) as node, connect(node.replace("/v1/nodes/ws", "/v1/client/ws"),
            additional_headers=headers(client_env, claims={"scopes": sorted(CHAT_SCOPES)})) as ws:
        await receive(ws)
        await receive(ws)
        nonce = uuid4()
        await ws.send(request(nonce=nonce))
        token, done = await receive(ws), await receive(ws)
        assert token["payload"]["text"] == "No indexed evidence found."
        assert done["payload"]["kind"] == "done"
        await ws.send(request(nonce=nonce))
        assert (await receive(ws))["payload"]["code"] == "replay"
        await ws.send(request(timestamp=0))
        assert (await receive(ws))["payload"]["code"] == "unauthenticated"
        await db.execute("UPDATE devices SET status='sleeping' WHERE device_id=$1", device)
        assert (await receive(ws))["payload"]["devices"][0]["status"] == "sleeping"


async def test_slow_writer_overflow_signals_close():
    from types import SimpleNamespace

    from ave_hub.client_gateway import CloseSession, Session

    socket = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(store=None)))
    session = Session(socket, None)
    for _ in range(64):
        session.enqueue("test", None)
    with pytest.raises(CloseSession) as error:
        session.enqueue("test", None)
    assert error.value.code == 1013
    assert session.abort.is_set()
