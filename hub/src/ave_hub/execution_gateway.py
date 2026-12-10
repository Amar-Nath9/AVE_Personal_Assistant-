"""Bound, instance-fenced execution sockets initiated by enrolled nodes."""
import asyncio
from contextlib import suppress
from dataclasses import dataclass, field

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from ave_shared.client import decode
from ave_shared.operator_v2 import HelloFrame, ReceiptFrame, ResultFrame
from .auth import Rejected
from .routes import STORAGE_ERRORS, error_response, identity_for

SCOPES = {"node:connect", "node:execute"}
PROTOCOL = "ave.executor.v1"
router = APIRouter()


@dataclass
class Executor:
    socket: WebSocket
    identity: object
    tools: frozenset[str]
    instance: object
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending: asyncio.Future | None = None
    queued: int = 0


class Gateway:
    def __init__(self):
        self.sessions = {}

    async def exchange(self, state, device, frame, tool, timeout=10):
        current = self.sessions.get(device)
        if current is None or tool not in current.tools or current.queued >= 9:
            raise Rejected(503, "unavailable")
        current.queued += 1
        try:
            async with asyncio.timeout(timeout), current.lock:
                if self.sessions.get(device) is not current:
                    raise Rejected(503, "unavailable")
                async with state.store.pool.acquire() as conn:
                    await state.store.check_client(current.identity, SCOPES, conn)
                current.pending = asyncio.get_running_loop().create_future()
                await current.socket.send_text(frame.model_dump_json())
                response = await current.pending
                expected = ReceiptFrame if frame.type == "lookup" else ResultFrame
                if (self.sessions.get(device) is not current or not isinstance(response, expected)
                        or response.payload.effect_id != frame.payload.effect_id
                        or response.payload.digest != frame.payload.digest):
                    raise Rejected(503, "unavailable")
                return response.payload
        finally:
            current.queued -= 1
            if not current.lock.locked():
                current.pending = None


async def read(socket):
    body = await socket.receive_text()
    if len(body.encode("utf-8")) > 65536:
        raise Rejected(413, "too_large")
    return body


@router.websocket("/v1/operator/node")
async def executor_socket(socket: WebSocket):
    state = socket.app.state
    try:
        identity = identity_for(socket)
        if PROTOCOL not in socket.scope.get("subprotocols", ()):
            raise Rejected(403, "forbidden")
        async with state.store.authorized(identity, SCOPES):
            pass
    except Rejected as error:
        await socket.send_denial_response(error_response(error))
        return
    except STORAGE_ERRORS:
        await socket.send_denial_response(error_response(Rejected(503, "unavailable")))
        return
    await socket.accept(subprotocol=PROTOCOL)
    device = identity.claims.sub
    gateway = state.executor_gateway
    current = None
    try:
        async with asyncio.timeout(5):
            hello = decode(HelloFrame, await read(socket)).payload
        if hello.device_id != device:
            raise Rejected(403, "forbidden")
        tools = frozenset(hello.tools) & state.node_registry.tools(device)
        current = Executor(socket, identity, tools, hello.instance)
        previous = gateway.sessions.get(device)
        gateway.sessions[device] = current
        if previous:
            with suppress(WebSocketDisconnect, OSError, RuntimeError):
                await previous.socket.close(1008)
        while gateway.sessions.get(device) is current:
            async with state.store.pool.acquire() as conn:
                await state.store.check_client(identity, SCOPES, conn)
            remaining = identity.claims.exp - state.clock()
            try:
                async with asyncio.timeout(min(5, max(0, remaining))):
                    body = await read(socket)
            except TimeoutError:
                if remaining <= 0:
                    raise
                continue
            reply = decode(ResultFrame | ReceiptFrame, body)
            async with state.store.pool.acquire() as conn:
                await state.store.check_client(identity, SCOPES, conn)
            if current.pending is not None and not current.pending.done():
                current.pending.set_result(reply)
    except (Rejected, ValueError, KeyError, TimeoutError, RecursionError):
        with suppress(WebSocketDisconnect, OSError, RuntimeError):
            await socket.close(1008)
    except (WebSocketDisconnect, OSError, RuntimeError):
        pass
    finally:
        if current is not None and current.pending is not None and not current.pending.done():
            current.pending.set_exception(Rejected(503, "unavailable"))
        if gateway.sessions.get(device) is current:
            gateway.sessions.pop(device, None)
