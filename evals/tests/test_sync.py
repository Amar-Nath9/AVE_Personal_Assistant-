import json
from uuid import uuid4

import pytest

from ave_hub.projection import point_id, version_id
from ave_shared.knowledge import digest
from conftest import headers


def test_revision_and_device_isolation():
    first, second = uuid4(), uuid4()
    sha = "0" * 64
    assert len({point_id(version_id(device, seq), sha) for device in (first, second) for seq in (1, 2)}) == 4


def snapshot(device, **overrides):
    return dict(kind="delta", device_id=str(device), seq=1, base_seq=0, path="docs/a.txt",
                profile="bge384-bm25-en-v1", file_sha256="a" * 64, modified_at="2026-01-01T00:00:00Z",
                manifest=[], chunks=[], tombstone=None) | overrides


@pytest.mark.parametrize("case", ["claim_missing", "db_missing", "wrong_device", "revoked"])
async def test_scope(knowledge_env, client, case):
    _, db, _, _, device = knowledge_env
    if case == "revoked":
        await db.execute("UPDATE devices SET revoked=true WHERE device_id=$1", device)
    if case == "db_missing":
        await db.execute("UPDATE devices SET scopes='{}' WHERE device_id=$1", device)
    scopes = [] if case == "claim_missing" else ["sync:write"]
    response = await client.post("/v1/sync/deltas", json=snapshot(uuid4() if case == "wrong_device" else device),
                                 headers=headers(knowledge_env, claims={"scopes": scopes}))
    assert response.status_code == 403
    assert await db.fetchval("SELECT count(*) FROM sync_pending") == 0


async def test_receipt_and_tombstone(knowledge_env, client):
    from ave_hub.projection import Projection
    from ave_shared.knowledge import SyncDeltaBatch

    app, db, _, _, device = knowledge_env
    projection = Projection(app.state.store.pool, None, app.state.settings.owner_login)

    async def post(payload):
        return await client.post("/v1/sync/deltas", content=payload,
                                 headers=headers(knowledge_env, claims={"scopes": ["sync:write"]}))

    def probe(seq, payload):
        return (
            '{"kind":"probe","device_id":"%s","seq":%d,"body_sha256":"%s"}' % (device, seq, digest(payload))
        ).encode()

    initial = SyncDeltaBatch.model_validate_json(json.dumps(snapshot(device))).model_dump_json().encode()
    assert (await post(probe(1, initial))).json()["state"] == "missing"
    assert (await post(initial)).status_code == 202
    assert (await post(probe(1, initial))).json()["state"] == "queued"
    assert await db.fetchval("SELECT count(*) FROM knowledge_files") == 0
    await projection.project(await db.fetchrow("SELECT * FROM sync_pending"))
    applied = await post(probe(1, initial))
    assert applied.json()["state"] == "applied"
    assert (await post(initial)).json() == applied.json()

    deleted = SyncDeltaBatch.model_validate_json(json.dumps(snapshot(
        device, seq=2, base_seq=1, tombstone=dict(device_id=str(device), path="docs/a.txt", file_sha256="a"*64),
    ))).model_dump_json().encode()
    assert (await post(deleted)).status_code == 202
    assert await db.fetchval("SELECT live FROM knowledge_files")
    await projection.project(await db.fetchrow("SELECT * FROM sync_pending"))
    assert not await db.fetchval("SELECT live FROM knowledge_files")
    assert await db.fetchval("SELECT count(*) FROM knowledge_gc") == 1


async def test_atomic_swap_real_qdrant(knowledge_env, client, monkeypatch):
    import os

    from qdrant_client import AsyncQdrantClient
    from ave_hub.projection import Projection
    from ave_shared.knowledge import SparseWeights

    url = os.getenv("AVE_TEST_QDRANT_URL")
    if not url:
        pytest.skip("Set AVE_TEST_QDRANT_URL to an isolated real Qdrant server")
    app, db, _, _, device = knowledge_env
    collection = "ave_test_" + uuid4().hex
    qdrant = AsyncQdrantClient(url=url, check_compatibility=False, timeout=5)
    projection = Projection(app.state.store.pool, qdrant, app.state.settings.owner_login, collection)
    app.state.projection = projection
    app.state.encode_query = lambda _: ([1.] + [0.] * 383, SparseWeights(indices=[7], values=[1.]))

    async def post(content):
        response = await client.post("/v1/sync/deltas", json=content,
                                     headers=headers(knowledge_env, claims={"scopes": ["sync:write"]}))
        assert response.status_code == 202, response.text
        return await db.fetchrow("SELECT * FROM sync_pending")

    async def lookup():
        response = await client.post("/v1/knowledge/search", json={"query": "revision", "limit": 1},
                                     headers=headers(knowledge_env, claims={"scopes": ["knowledge:read"]}))
        assert response.status_code == 200, response.text
        return response.json()["hits"]

    def contents(texts):
        return [dict(device_id=str(device), chunk_sha256=digest(value.encode()), text=value,
                     dense=[1.] + [0.] * 383, bm25=dict(indices=[7], values=[1.])) for value in texts]

    try:
        await projection.initialize()
        old = contents(["old dense winner", "old balanced result", "old revision"])
        old[0]["bm25"] = dict(indices=[], values=[])
        old[1]["dense"][:2] = [0.8, 0.6]
        old[2]["dense"][:2] = [0.6, 0.8]
        old[2]["bm25"]["values"] = [2.]
        pending = await post(snapshot(device, chunks=old, manifest=[chunk["chunk_sha256"] for chunk in old]))
        await projection.project(pending)
        assert (await lookup())[0]["text"] == "old revision"

        new = contents([f"new revision {i}" for i in range(33)])
        pending = await post(snapshot(device, seq=2, base_seq=1, chunks=new,
                                      manifest=[chunk["chunk_sha256"] for chunk in new]))
        upsert = qdrant.upsert

        async def interrupted(collection_name, points, **kwargs):
            if len(points) == 1:
                raise TimeoutError
            return await upsert(collection_name, points, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(qdrant, "upsert", interrupted)
            with pytest.raises(TimeoutError):
                await projection.project(pending)
        assert await db.fetchval("SELECT seq FROM knowledge_files") == 1
        assert (await lookup())[0]["text"] == "old revision"

        await projection.project(pending)
        hit, = await lookup()
        assert hit["text"].startswith("new revision")
        assert hit["revision"] == 2 and hit["source_status"] == "offline"
        await projection.collect(await db.fetchrow("SELECT * FROM knowledge_gc"))
        assert (await qdrant.count(collection, exact=True)).count == 33
    finally:
        if await qdrant.collection_exists(collection):
            await qdrant.delete_collection(collection)
        await qdrant.close()
