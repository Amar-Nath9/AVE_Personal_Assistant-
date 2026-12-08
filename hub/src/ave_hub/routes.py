"""HTTP and WebSocket transport for authenticated device presence."""

import asyncio
from contextlib import suppress
from dataclasses import replace
from uuid import uuid4

import asyncpg
from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from pydantic import ValidationError
from starlette.responses import JSONResponse

from ave_shared.models import HeartbeatFrame, NodeHeartbeat
from .auth import Rejected, authenticate

router = APIRouter()
MAX_BODY = 16 * 1024
STORAGE_ERRORS = (asyncpg.PostgresError, OSError, TimeoutError)


def identity_for(request):
    state = request.app.state
    return authenticate(request.headers, state.settings, int(state.clock()))


def error_response(error):
    return JSONResponse({"error": error.code}, status_code=error.status)


@router.get("/health")
async def health(request: Request):
    try:
        async with asyncio.timeout(1):
            await request.app.state.store.ping()
    except STORAGE_ERRORS:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ok"}


@router.post("/v1/nodes/heartbeat")
async def heartbeat(request: Request):
    identity = identity_for(request)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY:
            raise Rejected(413, "too_large")
        body.extend(chunk)
    try:
        message = NodeHeartbeat.model_validate_json(body)
    except ValidationError:
        raise Rejected(422, "invalid_body") from None
    return await request.app.state.store.heartbeat(identity, message)


@router.get("/v1/devices")
async def devices(request: Request):
    return {"devices": await request.app.state.store.list_devices(identity_for(request))}


async def read_frame(socket, signal, seconds):
    receive = asyncio.create_task(socket.receive())
    stop = asyncio.create_task(signal.wait())
    try:
        done, _ = await asyncio.wait({receive, stop}, timeout=max(0, seconds),
                                     return_when=asyncio.FIRST_COMPLETED)
        return receive.result() if receive in done and stop not in done else None
    finally:
        for task in (receive, stop):
            if not task.done():
                task.cancel()
        await asyncio.gather(receive, stop, return_exceptions=True)


@router.websocket("/v1/nodes/ws")
async def nodes(socket: WebSocket):
    state = socket.app.state
    connection = uuid4()
    signal = asyncio.Event()
    state.sweeper.sockets[connection] = signal
    try:
        try:
            identity = identity_for(socket)
            previous = await state.store.open_socket(identity, connection)
        except Rejected as error:
            await socket.send_denial_response(error_response(error))
            return
        except STORAGE_ERRORS:
            await socket.send_denial_response(error_response(Rejected(503, "unavailable")))
            return
        state.sweeper.supersede(previous)

        try:
            await socket.accept()
            await socket.send_json({"type": "ready", "connection_id": str(connection)})
            while True:
                packet = await read_frame(socket, signal, identity.claims.exp - state.clock())
                if packet is None:
                    await socket.close(1008)
                    break
                if packet["type"] == "websocket.disconnect":
                    break
                if packet.get("bytes") is not None:
                    await socket.close(1003)
                    break
                payload = packet["text"]
                if len(payload.encode("utf-8")) > MAX_BODY:
                    await socket.close(1009)
                    break
                try:
                    frame = HeartbeatFrame.model_validate_json(payload)
                    frame_identity = replace(identity, nonce=frame.nonce, timestamp=frame.timestamp)
                    result = await state.store.heartbeat(frame_identity, frame.heartbeat, connection)
                except ValidationError:
                    await socket.close(1007)
                    break
                except Rejected:
                    await socket.close(1008)
                    break
                except STORAGE_ERRORS:
                    await socket.close(1011)
                    break
                await socket.send_json({"type": "ack", "status": result.status})
        except (WebSocketDisconnect, OSError):
            pass
        finally:
            with suppress(*STORAGE_ERRORS):
                await state.store.close_socket(identity.claims.sub, connection)
    finally:
        state.sweeper.sockets.pop(connection, None)
