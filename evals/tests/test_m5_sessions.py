from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import uuid4

import pytest

from ave_hub.auth import Rejected
from ave_hub.duplex_sessions import Sessions


class Media:
    def __init__(self):
        self.created = []
        self.deleted = []
        self.fail = False

    async def open(self, session, deadline):
        self.created.append(session)
        if self.fail:
            raise OSError("Unavailable")
        return "fixture-grant"

    async def close(self, session):
        self.deleted.append(session)


def setup():
    now = 1900000000
    media = Media()
    state = SimpleNamespace(clock=lambda: now, settings=SimpleNamespace(
        livekit_wss_url="wss://voice.tail1234.ts.net"))
    session_store = Sessions(state, media)
    identity = SimpleNamespace(claims=SimpleNamespace(sub=uuid4(), login="owner", exp=now+600))
    return session_store, identity, media


async def test_retried_admission_reuses_grant_and_close_receipt():
    sessions, identity, media = setup()
    request = uuid4()
    grant = await sessions.open(identity, request)
    assert await sessions.open(identity, request) == grant
    assert media.created == [grant.session_id]
    await sessions.close(identity, grant.session_id)
    await sessions.close(identity, grant.session_id)
    assert media.deleted == [grant.session_id]


async def test_capacity_and_foreign_close():
    sessions, identity, media = setup()
    grant = await sessions.open(identity, uuid4())
    foreign = SimpleNamespace(claims=SimpleNamespace(sub=uuid4(), login="owner", exp=identity.claims.exp))
    with pytest.raises(Rejected) as err:
        await sessions.open(foreign, uuid4())
    assert err.value.status == 429
    with pytest.raises(Rejected) as err:
        await sessions.close(foreign, grant.session_id)
    assert err.value.status == 404
    assert not media.deleted
    await sessions.close(identity, grant.session_id)


async def test_partial_admission_rolls_back():
    sessions, identity, media = setup()
    media.fail = True
    with pytest.raises(Rejected) as err:
        await sessions.open(identity, uuid4())
    assert err.value.status == 503
    assert media.deleted == media.created
    media.fail = False
    await sessions.open(identity, uuid4())


async def test_http_admission_requires_scope_and_fresh_nonce(client_env, client):
    from dataclasses import replace

    from conftest import headers

    app, _, _, _, _ = client_env
    app.state.settings = replace(app.state.settings, livekit_wss_url="wss://voice.tail1234.ts.net")
    media = Media()
    app.state.duplex_sessions = Sessions(app.state, media)
    path = "/v1/client/duplex/sessions"
    body = {"v": 1, "request_id": str(uuid4())}
    denied = await client.post(path, json=body, headers=headers(
        client_env, claims={"scopes": ["client:voice"]}))
    assert denied.status_code == 403
    allowed = {"scopes": ["client:voice", "knowledge:read"]}
    auth = headers(client_env, claims=allowed)
    admitted = await client.post(path, json=body, headers=auth)
    assert admitted.status_code == 201
    assert admitted.headers["cache-control"] == "no-store"
    replay = await client.post(path, json=body, headers=auth)
    assert replay.status_code == 409 and replay.json()["error"] == "replay"
    retry = await client.post(path, json=body, headers=headers(client_env, claims=allowed))
    assert retry.json() == admitted.json()
    close = await client.delete(path + "/" + admitted.json()["session_id"],
                                headers=headers(client_env, claims=allowed))
    assert close.status_code == 204
    assert len(media.created) == len(media.deleted) == 1


async def test_legacy_client_with_approval_scope_can_receive_snapshot(client_env):
    from websockets.asyncio.client import connect

    from ave_hub.client_gateway import CHAT_SCOPES
    from conftest import headers
    from test_client_ws import receive
    from test_ws import gateway

    app = client_env[0]
    auth = headers(client_env, claims={"scopes": sorted(CHAT_SCOPES | {"approvals:write"})})
    async with gateway(app) as address:
        url = address.replace("/v1/nodes/ws", "/v1/client/ws")
        async with connect(url, additional_headers=auth) as socket:
            assert (await receive(socket))["type"] == "ready"
            assert (await receive(socket))["type"] == "devices.snapshot"
