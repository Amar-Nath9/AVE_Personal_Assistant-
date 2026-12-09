from types import SimpleNamespace
from uuid import uuid4

import pytest
from qdrant_client import models
from ave_hub.search import path_parts
from ave_shared.knowledge import SparseWeights
from conftest import headers


def test_prefix_boundary():
    assert path_parts("docs/work/a.txt") == ["docs", "docs/work", "docs/work/a.txt"]
    assert "docs/work" not in path_parts("docs/workshop/a.txt")


@pytest.mark.parametrize("status", ["online", "sleeping", "offline"])
async def test_source(knowledge_env, client, status):
    app, db, _, _, device = knowledge_env
    version = uuid4()
    await db.execute("UPDATE devices SET status=$2 WHERE device_id=$1", device, status)
    await db.execute("""
        INSERT INTO knowledge_files VALUES($1,'docs/note.txt',1,$2,true,$3,'2026-01-01T00:00:00Z',
                                           '2026-02-01T00:00:00Z',ARRAY[$3]::text[])
        """, device, version, "a"*64)

    class Vector:
        async def query_points(self, collection, **kwargs):
            assert kwargs["query"].fusion == models.Fusion.RRF
            assert [leg.using for leg in kwargs["prefetch"]] == ["dense", "bm25"]
            for leg in kwargs["prefetch"]:
                assert leg.filter == kwargs["query_filter"]
            return SimpleNamespace(points=[SimpleNamespace(id=uuid4(), score=0.5, payload={
                "version_id": str(version), "device_id": str(device), "path": "docs/note.txt",
                "text": "offline evidence", "profile": "bge384-bm25-en-v1", "chunk_sha256": "a"*64,
                "chunk_index": 0,
            })])

    app.state.projection = SimpleNamespace(ready=True, client=Vector(), collection="test")
    app.state.encode_query = lambda _: ([1.] * 384, SparseWeights(indices=[1], values=[1.]))
    response = await client.post("/v1/knowledge/search", json={"query": "evidence", "path_prefix": "docs"},
                                 headers=headers(knowledge_env, claims={"scopes": ["knowledge:read"]}))
    assert response.status_code == 200, response.text
    hit, = response.json()["hits"]
    assert hit["source_status"] == status
    assert hit["modified_at"].startswith("2026-01-01")
    assert hit["synced_at"].startswith("2026-02-01")


@pytest.mark.parametrize("case", ["claim", "database", "foreign", "replay"])
async def test_search_auth(knowledge_env, client, case):
    _, db, _, _, device = knowledge_env
    request = {"query": "evidence"}
    nonce = uuid4()
    if case == "database":
        await db.execute("UPDATE devices SET scopes='{}' WHERE device_id=$1", device)
    if case == "foreign":
        foreign = uuid4()
        await db.execute(
            "INSERT INTO devices(device_id,login,name,os,scopes) VALUES($1,'foreign@example.test','Other','linux','{}')",
            foreign,
        )
        request["device_id"] = str(foreign)
    auth = headers(knowledge_env, nonce=nonce, claims={"scopes": [] if case == "claim" else ["knowledge:read"]})
    if case == "replay":
        assert (await client.post("/v1/knowledge/search", json=request, headers=auth)).status_code == 200
    response = await client.post("/v1/knowledge/search", json=request, headers=auth)
    assert response.status_code == (409 if case == "replay" else 403)
