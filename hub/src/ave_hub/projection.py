"""Materialize immutable Qdrant revisions before publishing their SQL pointer."""
import asyncio
import logging
from uuid import uuid5

import asyncpg
import httpx
from qdrant_client import models as q
from qdrant_client.http.exceptions import ApiException

from ave_shared.knowledge import SyncDeltaBatch
from .sync_store import eligible, publish

COLLECTION = "ave_knowledge_v1"
VECTOR_ERRORS = (ApiException, httpx.HTTPError, OSError, TimeoutError)
PROJECTION_ERRORS = VECTOR_ERRORS + (asyncpg.PostgresError,)
log = logging.getLogger(__name__)


def version_id(device, seq):
    return uuid5(device, str(seq))


def point_id(version, sha):
    return uuid5(version, sha)


def match(key, value):
    return q.FieldCondition(key=key, match=q.MatchValue(value=str(value)))


def path_parts(path):
    parts = path.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts) + 1)]


class Projection:
    def __init__(self, pool, client, owner, collection=COLLECTION):
        self.pool = pool
        self.client = client
        self.owner = owner
        self.collection = collection
        self.ready = False

    async def initialize(self):
        if not await self.client.collection_exists(self.collection):
            if await self.pool.fetchval("SELECT EXISTS(SELECT 1 FROM knowledge_files)"):
                raise OSError("Published manifest has no collection")
            await self.client.create_collection(
                self.collection, shard_number=1,
                vectors_config={"dense": q.VectorParams(size=384, distance=q.Distance.COSINE)},
                sparse_vectors_config={"bm25": q.SparseVectorParams(modifier=q.Modifier.IDF)})
        info = await self.client.get_collection(self.collection)
        params = info.config.params
        dense = params.vectors
        sparse = params.sparse_vectors or {}
        if (not isinstance(dense, dict) or set(dense) != {"dense"} or dense["dense"].size != 384
                or dense["dense"].distance != q.Distance.COSINE or set(sparse) != {"bm25"}
                or sparse["bm25"].modifier != q.Modifier.IDF or params.shard_number != 1):
            raise OSError("Incompatible knowledge collection")
        for key in ("device_id", "path", "path_parts", "version_id", "modified_at"):
            kind = q.PayloadSchemaType.DATETIME if key == "modified_at" else q.PayloadSchemaType.KEYWORD
            existing = info.payload_schema.get(key)
            if existing and existing.data_type != kind:
                raise OSError("Incompatible payload index")
            if not existing:
                await self.client.create_payload_index(self.collection, key, kind, wait=True)
        self.ready = True

    async def project(self, pending):
        delta = SyncDeltaBatch.model_validate_json(pending["body"])
        device = await self.pool.fetchrow("SELECT * FROM devices WHERE device_id=$1", delta.device_id)
        if not eligible(device, self.owner):
            return
        base = await self.pool.fetchrow("SELECT * FROM knowledge_files WHERE device_id=$1 AND path=$2",
                                        delta.device_id, delta.path)
        if self.client is not None and not await self.client.collection_exists(self.collection):
            self.ready = False
            raise OSError('Knowledge collection missing')
        revision = version_id(delta.device_id, delta.seq)
        chunks = {c.chunk_sha256: c for c in delta.chunks}
        ordinals = {}
        for index, sha in enumerate(delta.manifest):
            ordinals.setdefault(sha, index)
        digests = list(ordinals)
        for offset in range(0, len(digests), 32):
            group = digests[offset:offset + 32]
            missing = [sha for sha in group if sha not in chunks]
            old = {}
            if missing:
                if base is None:
                    raise OSError("Missing base revision")
                ids = {str(point_id(base["version_id"], sha)): sha for sha in missing}
                records = await self.client.retrieve(self.collection, list(ids), with_vectors=True)
                old = {ids[str(record.id)]: record for record in records}
                if set(old) != set(missing):
                    raise OSError("Missing base points")
            points = []
            for sha in group:
                if sha in chunks:
                    chunk = chunks[sha]
                    vector = {"dense": chunk.dense, "bm25": q.SparseVector(**chunk.bm25.model_dump())}
                    content = chunk.text
                else:
                    vector, content = old[sha].vector, old[sha].payload["text"]
                points.append(q.PointStruct(id=str(point_id(revision, sha)), vector=vector, payload={
                    "device_id": str(delta.device_id), "path": delta.path,
                    "path_parts": path_parts(delta.path), "version_id": str(revision),
                    "revision": delta.seq, "file_sha256": delta.file_sha256, "chunk_sha256": sha,
                    "chunk_index": ordinals[sha], "text": content,
                    "modified_at": delta.modified_at.isoformat(), "profile": delta.profile,
                }))
            result = await self.client.upsert(self.collection, points, wait=True)
            if result.status != q.UpdateStatus.COMPLETED:
                raise OSError("Vector write incomplete")
        await publish(self.pool, self.owner, delta, pending, revision, base)

    async def collect(self, row):
        selector = q.Filter(must=[match("device_id", row["device_id"]), match("version_id", row["version_id"])])
        result = await self.client.delete(self.collection, selector, wait=True)
        if result.status != q.UpdateStatus.COMPLETED:
            raise OSError("Vector delete incomplete")
        await self.pool.execute("DELETE FROM knowledge_gc WHERE version_id=$1", row["version_id"])

    async def run(self):
        failures = {}
        while True:
            try:
                if not self.ready:
                    await self.initialize()
                for table, key, action in (("sync_pending", "device_id", self.project),
                                           ("knowledge_gc", "version_id", self.collect)):
                    ids = await self.pool.fetch(f"SELECT {key} FROM {table} ORDER BY {key}")
                    for row in ids:
                        job = (table, row[key])
                        clock = asyncio.get_running_loop().time
                        delay, deadline = failures.get(job, (0.5, 0))
                        if clock() < deadline:
                            continue
                        try:
                            async with asyncio.timeout(25):
                                record = await self.pool.fetchrow(f"SELECT * FROM {table} WHERE {key}=$1", row[key])
                                if record:
                                    await action(record)
                            failures.pop(job, None)
                        except PROJECTION_ERRORS:
                            delay = min(delay * 2, 30)
                            failures[job] = (delay, clock() + delay)
                            log.warning("Knowledge projection or cleanup will retry")
            except PROJECTION_ERRORS:
                self.ready = False
                log.warning("Knowledge backend unavailable")
            await asyncio.sleep(0.5)
