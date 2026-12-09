"""PostgreSQL receipt and publication transactions."""
from ave_shared.knowledge import SyncDeltaAck, SyncDeltaProbe, digest
from .auth import Rejected


async def receive(store, identity, delta, body):
    device_id = identity.claims.sub
    if (delta.device_id != device_id or
            any(chunk.device_id != device_id for chunk in getattr(delta, "chunks", ())) or
            (getattr(delta, "tombstone", None) and delta.tombstone.device_id != device_id)):
        raise Rejected(403, "forbidden")
    probe = isinstance(delta, SyncDeltaProbe)
    sha = delta.body_sha256 if probe else digest(body)

    def ack(state, synced_at=None):
        return SyncDeltaAck(device_id=device_id, seq=delta.seq, body_sha256=sha,
                            state=state, synced_at=synced_at)

    conflict = Rejected(409, "sequence_conflict")
    async with store.authorized(identity, {"sync:write"}) as (conn, device):
        cursor = await conn.fetchrow("SELECT * FROM sync_cursor WHERE device_id=$1", device_id)
        pending = await conn.fetchrow("SELECT seq,body_sha FROM sync_pending WHERE device_id=$1", device_id)
        if cursor and cursor["seq"] == delta.seq:
            if cursor["body_sha"].hex() != sha:
                raise conflict
            return ack("applied", cursor["synced_at"])
        if pending and pending["seq"] == delta.seq:
            if pending["body_sha"].hex() != sha:
                raise conflict
            return ack("queued")
        if pending or delta.seq != (cursor["seq"] if cursor else 0) + 1:
            raise conflict
        if probe:
            return ack("missing")
        base = await conn.fetchrow("SELECT * FROM knowledge_files WHERE device_id=$1 AND path=$2",
                                   device_id, delta.path)
        if delta.base_seq != (base["seq"] if base else 0):
            raise conflict
        if delta.tombstone:
            if (not base or not base["live"] or delta.manifest or delta.chunks
                    or delta.path != delta.tombstone.path
                    or delta.file_sha256 != delta.tombstone.file_sha256
                    or delta.file_sha256 != base["file_sha"] or delta.modified_at != base["modified_at"]):
                raise Rejected(422, "invalid_body")
        else:
            previous = set(base["manifest"]) if base and base["live"] else set()
            if set(delta.manifest) - previous != {chunk.chunk_sha256 for chunk in delta.chunks}:
                raise Rejected(422, "invalid_body")
        await conn.execute("INSERT INTO sync_pending VALUES ($1,$2,$3,$4)",
                           device_id, delta.seq, bytes.fromhex(sha), bytes(body))
        await store.audit(conn, device_id, "sync.accept", device["status"], identity.nonce)
        return ack("queued")


def eligible(device, owner):
    return device and device["login"] == owner and not device["revoked"] and "sync:write" in device["scopes"]


async def publish(pool, owner, delta, pending, revision, base):
    async with pool.acquire() as conn, conn.transaction():
        device = await conn.fetchrow("SELECT * FROM devices WHERE device_id=$1 FOR UPDATE", delta.device_id)
        if not eligible(device, owner):
            return
        current = await conn.fetchrow("SELECT seq,body_sha FROM sync_pending WHERE device_id=$1", delta.device_id)
        if not current or current["seq"] != delta.seq or current["body_sha"] != pending["body_sha"]:
            return
        prior = await conn.fetchval("SELECT seq FROM knowledge_files WHERE device_id=$1 AND path=$2",
                                    delta.device_id, delta.path)
        if (prior or 0) != delta.base_seq:
            return
        now = await conn.fetchval("SELECT clock_timestamp()")
        await conn.execute("""
            INSERT INTO knowledge_files VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
            ON CONFLICT(device_id,path) DO UPDATE SET seq=excluded.seq, version_id=excluded.version_id,
            live=excluded.live, file_sha=excluded.file_sha, modified_at=excluded.modified_at,
            synced_at=excluded.synced_at, manifest=excluded.manifest
            """, delta.device_id, delta.path, delta.seq, revision, delta.tombstone is None,
            delta.file_sha256, delta.modified_at, now, delta.manifest)
        await conn.execute("""
            INSERT INTO sync_cursor VALUES ($1,$2,$3,$4) ON CONFLICT(device_id)
            DO UPDATE SET seq=excluded.seq, body_sha=excluded.body_sha, synced_at=excluded.synced_at
            """, delta.device_id, delta.seq, pending["body_sha"], now)
        if base and base["live"]:
            await conn.execute("INSERT INTO knowledge_gc VALUES ($1,$2)", base["version_id"], delta.device_id)
        await conn.execute("DELETE FROM sync_pending WHERE device_id=$1", delta.device_id)
