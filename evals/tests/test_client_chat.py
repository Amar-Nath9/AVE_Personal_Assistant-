from ave_hub.chat_service import citation_for
from ave_shared.client import ChatCitation


def test_citation_preserves_freshness():
    import json
    from pathlib import Path

    from ave_shared.client import decode
    from ave_shared.knowledge import KnowledgeHit

    fixtures = Path(__file__).resolve().parents[2] / "shared/contracts/client_v1/examples.json"
    raw = next(x["raw"] for x in json.loads(fixtures.read_text()) if x["model"] == "ChatCitation")
    ref = decode(ChatCitation, raw)
    data = ref.model_dump()
    for source, target in (("excerpt", "text"), ("file_mtime", "modified_at"), ("hub_published_at", "synced_at")):
        data[target] = data.pop(source)
    hit = KnowledgeHit(**(data | {"score": 1.0}))
    assert citation_for(hit) == ref


import asyncio
import os

import pytest

from ave_hub.client_gateway import CHAT_SCOPES
from conftest import headers
from test_client_ws import receive, request
from test_sync import snapshot
from test_ws import gateway


@pytest.mark.parametrize("change", ["unchanged", "retired", "revoked"])
async def test_qdrant_chat_and_midstream_change(client_env, client, change):
    from dataclasses import replace
    from uuid import uuid4

    from qdrant_client import AsyncQdrantClient
    from websockets.asyncio.client import connect

    from ave_hub.projection import Projection
    from ave_shared.knowledge import SparseWeights, digest

    url = os.getenv("AVE_TEST_QDRANT_URL")
    if not url:
        pytest.skip("Set AVE_TEST_QDRANT_URL to a disposable Qdrant server")
    app, db, _, _, device = client_env
    collection = "client_test_" + uuid4().hex
    qdrant = AsyncQdrantClient(url=url, check_compatibility=False, timeout=5)
    projection = Projection(app.state.store.pool, qdrant, app.state.settings.owner_login, collection)
    app.state.projection = projection
    app.state.settings = replace(app.state.settings, preview_enabled=True)
    app.state.encode_query = lambda _: ([1.] + [0.]*383, SparseWeights(indices=[7], values=[1.]))
    proceed = asyncio.Event()
    query_headers = headers(client_env, claims={"scopes": sorted(CHAT_SCOPES | {"approvals:write"})})
    text = "Indexed notes from a sleeping device"
    chunk = dict(device_id=str(device), chunk_sha256=digest(text.encode()), text=text,
                 dense=[1.] + [0.]*383, bm25=dict(indices=[7], values=[1.]))

    async def model(_, query, citations):
        assert query == "search notes"
        assert citations[0].excerpt == text
        assert citations[0].source_status == "sleeping"
        yield "first "
        await proceed.wait()
        yield "second"

    try:
        await projection.initialize()
        await db.execute("UPDATE devices SET status='sleeping' WHERE device_id=$1", device)
        accepted = await client.post("/v1/sync/deltas", json=snapshot(
            device, chunks=[chunk], manifest=[chunk["chunk_sha256"]]),
            headers=headers(client_env, claims={"scopes":["sync:write"]}))
        assert accepted.status_code == 202, accepted.text
        await projection.project(await db.fetchrow("SELECT * FROM sync_pending"))
        app.state.chat_tokens = model
        async with gateway(app) as node, connect(node.replace("/v1/nodes/ws", "/v1/client/ws"),
                                                additional_headers=query_headers) as ws:
            assert (await receive(ws))["type"] == "ready"
            assert (await receive(ws))["payload"]["devices"][0]["status"] == "sleeping"
            await ws.send(request())
            assert (await receive(ws))["payload"]["text"] == "first "
            if change == "retired":
                await db.execute("UPDATE knowledge_files SET live=false")
            elif change == "revoked":
                await db.execute("UPDATE devices SET revoked=true WHERE device_id=$1", device)
            else:
                async def post(path, body):
                    return await client.post(path, json=body,
                        headers=headers(client_env, claims={"scopes":["approvals:write","approvals:preview"]}))

                preview = await post("/v1/dev/approvals/preview", {"target_device_id":str(device)})
                assert preview.status_code == 201, preview.text
                card = preview.json()
                body = {field: card[field] for field in
                        ("approval_id","job_id","target_device_id","approver_device_id","action_sha256")}
                body.update(decision_id=str(uuid4()), decision="approve")
                approval = await post(f"/v1/approvals/{card['approval_id']}/decide", body)
                assert approval.status_code == 200, approval.text
                assert approval.json()["card"]["state"] == "approved"
            proceed.set()
            result = await receive(ws)
            while result["type"] == "approval.card":
                result = await receive(ws)
            if change == "unchanged":
                assert result["payload"]["text"] == "second"
                result = await receive(ws)
                while result["type"] == "approval.card":
                    result = await receive(ws)
                assert result["payload"]["kind"] == "done"
                citation, = result["payload"]["citations"]
                assert citation["source_status"] == "sleeping" and citation["hub_published_at"].endswith("Z")
            else:
                assert result["type"] == "error" and result["payload"]["code"] == "interrupted"
    finally:
        if await qdrant.collection_exists(collection):
            await qdrant.delete_collection(collection)
        await qdrant.close()



async def test_warm_local_model_sends_no_chat_content(monkeypatch):
    import json
    from types import SimpleNamespace

    import httpx

    from ave_hub import chat_service

    observed = []

    def handle(request):
        observed.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json={"done": True})

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(chat_service.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=transport, **kwargs))
    await chat_service.warm_local_model(SimpleNamespace(ollama_url="http://ollama:11434",
                                                       chat_model="qwen3:1.7b"))
    assert observed == [("http://ollama:11434/api/chat",
                         {"model": "qwen3:1.7b", "messages": [], "stream": False})]


async def test_ollama_first_token_arrives_before_response_ends(monkeypatch):
    import asyncio
    from contextlib import aclosing
    from types import SimpleNamespace

    import httpx

    from ave_hub import chat_service

    resume = asyncio.Event()

    class Content(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'{"message":{"content":"early"},"done":false}\n'
            await resume.wait()
            yield b'{"done":true}\n'

    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda _: httpx.Response(200, stream=Content()))
    monkeypatch.setattr(chat_service.httpx, "AsyncClient",
                        lambda **kwargs: real_client(transport=transport, **kwargs))
    settings = SimpleNamespace(ollama_url="http://ollama:11434", chat_model="qwen3:1.7b")
    async with aclosing(chat_service.ollama_tokens(settings, "question", [])) as tokens:
        assert await asyncio.wait_for(anext(tokens), 0.5) == "early"
        resume.set()
        assert [token async for token in tokens] == []
