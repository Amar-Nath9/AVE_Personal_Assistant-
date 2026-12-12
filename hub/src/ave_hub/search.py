"""Hybrid retrieval over owner-visible published revisions."""
import asyncio
from contextlib import asynccontextmanager
from uuid import UUID

import asyncpg
from qdrant_client import models as q

from ave_shared.knowledge import KnowledgeHit, KnowledgeSearchResponse
from ave_shared.models import DeviceStatus
from .auth import Rejected
from .telemetry import traced
from .projection import VECTOR_ERRORS, match, path_parts as path_parts


SEARCH_ERRORS = VECTOR_ERRORS + (ValueError,)


class ManifestChanged(Exception):
    pass


async def visible(conn, owner, request, lock=False):
    if request.device_id and not await conn.fetchval(
        "SELECT true FROM devices WHERE device_id=$1 AND login=$2 AND NOT revoked",
        request.device_id, owner,
    ):
        raise Rejected(403, "forbidden")
    sql = """
        SELECT k.*,d.status FROM knowledge_files k JOIN devices d USING(device_id)
        WHERE d.login=$1 AND NOT d.revoked AND k.live
        AND ($2::uuid IS NULL OR k.device_id=$2)
        AND ($3::text IS NULL OR k.path=$3 OR starts_with(k.path,$3 || '/'))
        AND ($4::timestamptz IS NULL OR k.modified_at >= $4)
        AND ($5::timestamptz IS NULL OR k.modified_at < $5)
        ORDER BY k.device_id,k.path LIMIT 4097
        """
    if lock:
        sql += " FOR SHARE OF d,k"
    rows = await conn.fetch(sql, owner, request.device_id, request.path_prefix,
                            request.modified_from, request.modified_before)
    if len(rows) > 4096:
        raise Rejected(422, "filter_required")
    return {row["version_id"]: row for row in rows}


@asynccontextmanager
async def finalize(store, identity, admitted):
    if admitted:
        async with store.pool.acquire() as conn, conn.transaction():
            yield conn, await store.check_client(identity, {"knowledge:read"}, conn)
    else:
        async with store.authorized(identity, {"knowledge:read"}) as admission:
            yield admission


async def ranked_points(client, collection, dense, sparse, selector, limit, *, arm="rrf"):
    options = {"query_filter": selector, "limit": limit, "with_payload": True, "with_vectors": False}
    lexical = q.SparseVector(**sparse.model_dump()) if sparse.indices else None
    if arm == "dense":
        options.update(query=dense, using="dense")
    elif arm == "bm25":
        if lexical is None:
            return []
        options.update(query=lexical, using="bm25")
    elif arm == "rrf":
        legs = [q.Prefetch(query=dense, using="dense", filter=selector, limit=limit * 4)]
        if lexical is not None:
            legs.append(q.Prefetch(query=lexical, using="bm25", filter=selector, limit=limit * 4))
        options.update(prefetch=legs, query=q.FusionQuery(fusion=q.Fusion.RRF))
    else:
        raise ValueError("Unknown ranking arm")
    return (await client.query_points(collection, **options)).points


@traced("knowledge.retrieve")
async def find(store, projection, encode, identity, request, *, admitted=False):
    claims = identity.claims
    scope = "knowledge:read"
    for _ in range(2):
        async with store.pool.acquire() as conn:
            if admitted:
                identity.check_token(int(store.clock()))
            else:
                identity.check_freshness(int(store.clock()))
            allowed = await conn.fetchval("""
                SELECT true FROM devices WHERE device_id=$1 AND login=$2
                AND NOT revoked AND $3=ANY(scopes)
                """, claims.sub, claims.login, scope)
            if not allowed or scope not in claims.scopes:
                raise Rejected(403, "forbidden")
            if not admitted and await conn.fetchval("SELECT true FROM request_nonces WHERE device_id=$1 AND nonce=$2",
                                   claims.sub, identity.nonce):
                raise Rejected(409, "replay")
            original = await visible(conn, claims.login, request)
        results = []
        if original:
            if not projection or not projection.ready:
                raise Rejected(503, "unavailable")
            try:
                dense, sparse = await asyncio.to_thread(encode, request.query)
                conditions = [
                    q.FieldCondition(key="version_id", match=q.MatchAny(any=[str(v) for v in original])),
                    q.FieldCondition(key="device_id", match=q.MatchAny(
                        any=sorted({str(row["device_id"]) for row in original.values()}))),
                ]
                if request.path_prefix:
                    conditions.append(match("path_parts", request.path_prefix))
                if request.modified_from or request.modified_before:
                    conditions.append(q.FieldCondition(key="modified_at", range=q.DatetimeRange(
                        gte=request.modified_from, lt=request.modified_before)))
                selector = q.Filter(must=conditions)
                results = await ranked_points(projection.client, projection.collection, dense, sparse,
                                              selector, request.limit)
            except SEARCH_ERRORS:
                raise Rejected(503, "unavailable") from None
        try:
            async with finalize(store, identity, admitted) as (conn, caller):
                current = await visible(conn, claims.login, request, lock=True)
                if current.keys() != original.keys():
                    raise ManifestChanged
                hits = []
                for point in results:
                    payload = point.payload
                    row = current.get(UUID(payload["version_id"]))
                    if row is None or str(row["device_id"]) != payload["device_id"] or payload["path"] != row["path"]:
                        raise ManifestChanged
                    hits.append(KnowledgeHit(
                        point_id=UUID(str(point.id)), device_id=row["device_id"], path=row["path"],
                        revision=row["seq"], file_sha256=row["file_sha"], chunk_sha256=payload["chunk_sha256"],
                        chunk_index=payload["chunk_index"], text=payload["text"], modified_at=row["modified_at"],
                        synced_at=row["synced_at"], source_status=DeviceStatus(row["status"]), profile=payload["profile"],
                        score=point.score,
                    ))
                await store.audit(conn, claims.sub, "knowledge.search", caller["status"], identity.nonce)
                return KnowledgeSearchResponse(hits=hits)
        except (ManifestChanged, asyncpg.DeadlockDetectedError, asyncpg.SerializationError):
            continue
    raise Rejected(503, "unavailable")
