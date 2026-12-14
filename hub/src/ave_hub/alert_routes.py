"""Send expiry-bounded approval references to paired mobile clients."""

import asyncio
from contextlib import suppress

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ave_shared.alerts import ApprovalSnapshot, PendingAlert
from .approval_store import WRITE
from .auth import Rejected
from .routes import STORAGE_ERRORS, error_response, identity_for

router = APIRouter()
PROTOCOL = "ave.alerts.v1"


async def pending(conn, caller):
    return await conn.fetch("""
        SELECT a.approval_id,a.expires_at FROM client_approvals a
        JOIN devices d ON d.device_id=a.target_device_id
        LEFT JOIN agent_jobs j ON j.job_id=a.job_id
        WHERE a.approver_device_id=$1 AND a.owner_login=$2 AND d.login=$2 AND NOT d.revoked
          AND a.state='pending' AND a.expires_at>clock_timestamp()
          AND (a.action='preview.script' OR
               (j.owner_login=$2 AND j.requester=$1 AND j.state='awaiting_approval'
                AND j.contract_version<=2 AND j.authorized_until>clock_timestamp()))
        ORDER BY a.expires_at,a.approval_id LIMIT 64
    """, caller["device_id"], caller["login"])


@router.websocket("/v1/approvals/ws")
async def approvals(socket: WebSocket):
    state = socket.app.state
    try:
        identity = identity_for(socket)
        if PROTOCOL not in socket.scope.get("subprotocols", ()):
            raise Rejected(422, "invalid_request")
        if not state.settings.issuer_socket:
            raise Rejected(503, "unavailable")
        async with state.store.authorized(identity, WRITE) as (conn, caller):
            if caller["os"] != "android" or not await conn.fetchval(
                "SELECT 1 FROM device_keys WHERE device_id=$1", identity.claims.sub
            ):
                raise Rejected(403, "forbidden")
    except Rejected as error:
        await socket.send_denial_response(error_response(error))
        return
    except STORAGE_ERRORS:
        await socket.send_denial_response(error_response(Rejected(503, "unavailable")))
        return
    await socket.accept(subprotocol=PROTOCOL)
    receive = asyncio.create_task(socket.receive())
    sequence, previous, ticks = 0, None, 0
    try:
        while True:
            async with state.store.pool.acquire() as conn:
                caller = await state.store.check_client(identity, WRITE, conn)
                now = await conn.fetchval("SELECT clock_timestamp()")
                rows = await pending(conn, caller)
            if rows != previous or ticks >= 15:
                sequence += 1
                snapshot = ApprovalSnapshot(seq=sequence, server_time=now,
                                            pending=[PendingAlert(**dict(row)) for row in rows])
                async with asyncio.timeout(2):
                    await socket.send_text(snapshot.model_dump_json())
                previous, ticks = rows, 0
            finished, _ = await asyncio.wait({receive}, timeout=1)
            if finished:
                if receive.result()["type"] != "websocket.disconnect":
                    await socket.close(1008)
                return
            ticks += 1
    except Rejected:
        with suppress(RuntimeError, OSError):
            await socket.close(1008)
    except (WebSocketDisconnect, *STORAGE_ERRORS):
        with suppress(RuntimeError, OSError):
            await socket.close(1013)
    finally:
        receive.cancel()
        await asyncio.gather(receive, return_exceptions=True)
