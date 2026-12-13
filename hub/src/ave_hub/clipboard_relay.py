"""Short-lived scoped ciphertext relay with no persistence."""
from collections import deque
from datetime import datetime, timezone

from fastapi import APIRouter, Request, Response

from ave_shared.operator_v2 import ClipboardEnvelope
from .auth import Rejected
from .operator_routes import parse
from .routes import identity_for

router = APIRouter()
CAPACITY = 256


class Relay:
    def __init__(self):
        self.queue = deque()

    def prune(self, now):
        self.queue = deque(item for item in self.queue if item.expires_at > now)

    def push(self, item, now):
        self.prune(now)
        if not item.issued_at <= now < item.expires_at:
            raise Rejected(410, "expired")
        if any(entry.id == item.id for entry in self.queue):
            return
        pair = [e for e in self.queue if (e.src, e.dst) == (item.src, item.dst)]
        if len(pair) >= 8:
            self.queue.remove(pair[0])
        if len(self.queue) >= CAPACITY:
            self.queue.popleft()
        self.queue.append(item)


async def check_peer(conn, identity, peer, scope):
    allowed = await conn.fetchval(
        "SELECT EXISTS(SELECT 1 FROM devices WHERE device_id=$1 AND login=$2 AND NOT revoked AND $3=ANY(scopes))",
        peer, identity.claims.login, scope,
    )
    if not allowed:
        raise Rejected(403, "forbidden")


@router.post("/v1/operator/clipboard", status_code=202)
async def push(request: Request):
    state = request.app.state
    identity = identity_for(request)
    parcel = await parse(request, ClipboardEnvelope, 2048)
    if parcel.src != identity.claims.sub:
        raise Rejected(403, "forbidden")
    async with state.store.authorized(identity, {"clipboard:read"}) as (conn, _):
        await check_peer(conn, identity, parcel.dst, "clipboard:write")
    state.clipboard_relay.push(parcel, datetime.fromtimestamp(state.clock(), timezone.utc))
    return Response(status_code=202)


@router.get("/v1/operator/clipboard/next")
async def pull(request: Request):
    state = request.app.state
    identity = identity_for(request)
    relay = state.clipboard_relay
    async with state.store.authorized(identity, {"clipboard:write"}) as (conn, _):
        relay.prune(datetime.fromtimestamp(state.clock(), timezone.utc))
        for item in tuple(relay.queue):
            if item.dst != identity.claims.sub:
                continue
            permitted = await conn.fetchval(
                "SELECT EXISTS(SELECT 1 FROM devices WHERE device_id=$1 AND login=$2 AND NOT revoked AND 'clipboard:read'=ANY(scopes))",
                item.src, identity.claims.login,
            )
            if item not in relay.queue:
                continue
            relay.queue.remove(item)
            if permitted and item.expires_at.timestamp() > state.clock():
                return item
    return Response(status_code=204)
