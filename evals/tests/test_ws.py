import asyncio
from contextlib import asynccontextmanager
import json
import socket
import time
from uuid import uuid4

import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from conftest import headers, heartbeat


@asynccontextmanager
async def gateway(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error", ws="websockets-sansio"))
        port = sock.getsockname()[1]
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        task.result()
                        raise RuntimeError("Uvicorn did not start")
                    await asyncio.sleep(.01)
            yield f"ws://127.0.0.1:{port}/v1/nodes/ws"
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 5)


def frame(env, **changes):
    return json.dumps(dict(nonce=str(uuid4()), timestamp=int(time.time()), heartbeat=heartbeat(env)) | changes)


async def ready(ws):
    packet = json.loads(await asyncio.wait_for(ws.recv(),5))
    assert packet["type"] == "ready"
    return packet["connection_id"]


async def eventually(check):
    async with asyncio.timeout(5):
        while not await check():
            await asyncio.sleep(.03)


@pytest.mark.parametrize("case", ["ok","bad_jwt","replay"])
async def test_upgrade(env, client, case):
    h = headers(env, claims={"exp":0} if case=="bad_jwt" else None)
    if case == "replay":
        assert (await client.get("/v1/devices",headers=h)).status_code == 200
    async with gateway(env[0]) as endpoint:
        if case == "ok":
            async with connect(endpoint,additional_headers=h) as ws:
                await ready(ws)
        else:
            with pytest.raises(InvalidStatus) as exc:
                await connect(endpoint,additional_headers=h)
            assert exc.value.response.status_code == {"bad_jwt":401,"replay":409}[case]


@pytest.mark.parametrize(("case","code"), [("ok",None),("binary",1003),("oversize",1009),("bad_json",1007),
    ("stale_ts",1008),("duplicate_nonce",1008),("wrong_device",1008)])
async def test_frame(env, case, code):
    h = headers(env)
    message = {"binary":b"{}", "oversize":"x"*16385, "bad_json":"{",
               "stale_ts":frame(env,timestamp=0), "duplicate_nonce":frame(env,nonce=h["X-Request-Nonce"]),
               "wrong_device":frame(env,heartbeat=heartbeat(env,device_id=str(uuid4())))}.get(case,frame(env))
    async with gateway(env[0]) as endpoint, connect(endpoint,additional_headers=h) as ws:
        await ready(ws)
        await ws.send(message)
        if code:
            with pytest.raises(ConnectionClosed) as exc:
                await asyncio.wait_for(ws.recv(),5)
            assert exc.value.rcvd.code == code
        else:
            assert json.loads(await asyncio.wait_for(ws.recv(),5)) == {"type":"ack","status":"online"}


@pytest.mark.parametrize("case", ["idle_expired","revoked"])
async def test_expiry(env, case):
    now = int(time.time())
    h = headers(env, claims={"exp":now+2} if case=="idle_expired" else None)
    async with gateway(env[0]) as endpoint, connect(endpoint,additional_headers=h) as ws:
        await ready(ws)
        if case == "revoked":
            await env[1].execute("UPDATE devices SET revoked=true")
            await env[0].state.sweeper.tick()
        with pytest.raises(ConnectionClosed) as exc:
            await asyncio.wait_for(ws.recv(),5)
        assert exc.value.rcvd.code == 1008


@pytest.mark.parametrize("case", ["clean","transport_loss","sleep_then_close"])
async def test_disconnect(env, case):
    async with gateway(env[0]) as endpoint, connect(endpoint,additional_headers=headers(env)) as ws:
        await ready(ws)
        if case == "sleep_then_close":
            await ws.send(frame(env,heartbeat=heartbeat(env,status="sleeping")))
            await asyncio.wait_for(ws.recv(),5)
        if case == "transport_loss":
            ws.transport.abort()
        else:
            await ws.close()
        async def closed():
            return await env[1].fetchval("SELECT count(*) FROM audit_logs WHERE event='ws.close'") == 1
        await eventually(closed)
        assert await env[1].fetchval("SELECT status FROM devices") == ("sleeping" if case=="sleep_then_close" else "offline")
        assert await env[1].fetchval("SELECT connection_id FROM devices") is None


@pytest.mark.parametrize("case", ["old_close","old_frame"])
async def test_reconnect(env, case):
    async with gateway(env[0]) as endpoint, connect(endpoint,additional_headers=headers(env)) as old:
        await ready(old)
        async with connect(endpoint,additional_headers=headers(env)) as current:
            connection_id = await ready(current)
            if case == "old_frame":
                try:
                    await old.send(frame(env))
                    await asyncio.wait_for(old.recv(),5)
                except ConnectionClosed as error:
                    assert error.rcvd.code == 1008
                else:
                    pytest.fail("Superseded socket accepted a frame")
            await old.close()
            assert str(await env[1].fetchval("SELECT connection_id FROM devices")) == connection_id
            assert await env[1].fetchval("SELECT status FROM devices") == "online"


@pytest.mark.parametrize("case", ["44","45","299","300","repeat","restart"])
async def test_sweep(env, case):
    import asyncpg

    from ave_hub.store import Store

    age = int(case) if case.isdigit() else 46
    sleeping = age >= 299
    await env[1].execute("UPDATE devices SET status=$1,last_seen_at=now()-$2*interval '1 second',connection_id=$3",
                         "sleeping" if sleeping else "online", float(age), uuid4())
    store = env[0].state.store
    if case == "restart":
        async with asyncpg.create_pool(env[2]) as pool:
            await Store(pool).sweep()
    else:
        await store.sweep()
        if case == "repeat":
            await store.sweep()
    expired = age not in {44,299}
    assert await env[1].fetchval("SELECT count(*) FROM audit_logs WHERE event='presence.expire'") == int(expired)
    assert (await env[1].fetchval("SELECT connection_id FROM devices") is None) == expired
