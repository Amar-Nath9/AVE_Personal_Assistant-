"""Foreground WebSocket session with independent input, polling and writer tasks."""
import asyncio
import json
from contextlib import aclosing, suppress
from dataclasses import replace
from datetime import datetime, timezone
from uuid import uuid4

from fastapi import WebSocketDisconnect

from ave_shared.client import (ApprovalRequestCard, ChatFrame, ClientError, ClientWsFrame, DevicePresenceSnapshot,
                               DeviceSummary, Ready, decode)
from ave_shared.models import DeviceOS, DeviceStatus
from ave_shared.operator_v1 import JobNotice, OperatorChatFrame, RealApprovalCard
from . import job_store
from .approval_store import card, WRITE
from .auth import Rejected
from .chat_service import check_evidence, stream
from .routes import STORAGE_ERRORS, error_response, identity_for

CHAT_SCOPES = {"client:chat", "devices:read", "knowledge:read"}


class CloseSession(Exception):
    def __init__(self, code):
        self.code = code


class Session:
    def __init__(self, socket, identity, operator=False):
        self.socket = socket
        self.state = socket.app.state
        self.store = self.state.store
        self.identity = identity
        self.operator = operator
        self.notice_cursor = None
        self.notice_ids = set()
        self.queue = asyncio.Queue(maxsize=64)
        self.abort = asyncio.Event()
        self.chat = None
        self.active_request = None
        self.used = set()
        self.interrupted = set()

    def enqueue(self, tag, payload, evidence=None):
        try:
            self.queue.put_nowait((tag, payload, evidence))
        except asyncio.QueueFull:
            self.abort.set()
            raise CloseSession(1013) from None

    async def send(self, tag, payload):
        body = json.dumps({"v": 1, "type": tag, "payload": payload.model_dump(mode="json")},
                          ensure_ascii=False, separators=(",", ":"))
        if len(body.encode("utf-8")) > 512 * 1024:
            raise CloseSession(1009)
        try:
            async with asyncio.timeout(5):
                await self.socket.send_text(body)
        except TimeoutError:
            raise CloseSession(1013) from None

    async def writer(self):
        while True:
            tag, payload, evidence = await self.queue.get()
            if tag in {"chat.chunk", "error"} and payload.request_id in self.interrupted:
                continue
            if tag == "chat.chunk":
                try:
                    await check_evidence(self.store, self.identity, CHAT_SCOPES, evidence)
                except Rejected:
                    self.interrupted.add(payload.request_id)
                    if self.active_request == payload.request_id:
                        self.active_request = None
                        if self.chat and not self.chat.done():
                            self.chat.cancel()
                    await self.send("error", ClientError(request_id=payload.request_id, code="interrupted"))
                    try:
                        async with self.store.pool.acquire() as conn:
                            await self.store.check_client(self.identity, CHAT_SCOPES, conn)
                    except Rejected:
                        raise CloseSession(1008) from None
                    continue
            else:
                try:
                    async with self.store.pool.acquire() as conn:
                        scopes = CHAT_SCOPES
                        if isinstance(payload, (ApprovalRequestCard, RealApprovalCard)):
                            scopes = scopes | WRITE
                        if isinstance(payload, JobNotice):
                            scopes = scopes | job_store.READ
                        await self.store.check_client(self.identity, scopes, conn)
                except Rejected:
                    if tag == "error" and payload.code == "interrupted":
                        await self.send(tag, payload)
                    raise CloseSession(1008) from None
            await self.send(tag, payload)
            if (tag == "chat.chunk" and payload.kind == "done" or
                    tag == "error" and payload.code != "busy") and payload.request_id == self.active_request:
                self.active_request = None
            if tag == "error" and payload.code == "interrupted":
                self.interrupted.add(payload.request_id)

    async def poll(self):
        try:
            await self.poll_snapshots()
        except Rejected:
            await self.expire_session()

    async def expire_session(self):
        if self.active_request is None:
            raise CloseSession(1008)
        if self.chat and not self.chat.done():
            self.chat.cancel()
        self.enqueue("error", ClientError(request_id=self.active_request, code="interrupted"))
        await asyncio.Future()

    async def poll_snapshots(self):
        previous_devices = previous_cards = None
        allowed_approvals = None
        while True:
            async with self.store.pool.acquire() as conn:
                caller = await self.store.check_client(self.identity, CHAT_SCOPES, conn)
                owner = caller["login"]
                devices = await conn.fetch("""
                    SELECT device_id,name,os,status,last_seen_at FROM devices
                    WHERE login=$1 AND NOT revoked ORDER BY name COLLATE "C",device_id LIMIT 1025
                    """, owner)
                allowed = WRITE.issubset(caller["scopes"]) and WRITE.issubset(self.identity.claims.scopes)
                if allowed_approvals and not allowed:
                    raise CloseSession(1008)
                allowed_approvals = allowed
                installed = bool(self.operator) and await conn.fetchval("SELECT to_regclass('agent_jobs') IS NOT NULL")
                cards = await conn.fetch("""
                    SELECT a.* FROM client_approvals a JOIN devices d ON d.device_id=a.target_device_id
                    WHERE a.approver_device_id=$1 AND a.owner_login=$2 AND NOT d.revoked AND d.login=$2
                    AND (a.state='pending' OR a.expires_at>clock_timestamp()-interval '60 seconds')
                    AND (a.action='preview.script' OR $3)
                    ORDER BY a.created_at DESC LIMIT 64
                    """, caller["device_id"], owner, installed) if allowed else []
                real_cards = {}
                if installed:
                    for row in cards:
                        if row["action"] != "preview.script":
                            job = await conn.fetchrow("SELECT * FROM agent_jobs WHERE job_id=$1", row["job_id"])
                            if job.get("contract_version", 1) <= self.operator and (job["state"] != "cancelled" or row["state"] != "pending"):
                                real_cards[row["approval_id"]] = job_store.real_card(
                                    row, json.loads(job["plan"])[row["step_no"]], job.get("contract_version", 1))
                    cards = [row for row in cards if row["action"] == "preview.script" or row["approval_id"] in real_cards]
                if installed and job_store.READ.issubset(set(caller["scopes"]).intersection(self.identity.claims.scopes)):
                    await self.poll_job_notices(conn, owner, caller["device_id"])
                now = await conn.fetchval("SELECT clock_timestamp()")
            if len(devices) > 1024:
                self.enqueue("error", ClientError(request_id=None, code="limit_exceeded"))
            elif devices != previous_devices:
                self.enqueue("devices.snapshot", DevicePresenceSnapshot(
                    observed_at=now, devices=[DeviceSummary(**(dict(row) | {
                        "os": DeviceOS(row["os"]), "status": DeviceStatus(row["status"])})) for row in devices]))
            known = {row["approval_id"]: row["state"] for row in cards}
            for row in cards:
                old = (previous_cards or {}).get(row["approval_id"])
                if old != row["state"]:
                    self.enqueue("approval.card", real_cards.get(row["approval_id"]) or card(row))
            if not installed and previous_cards and any(state == "pending" and key not in known for key, state in previous_cards.items()):
                raise CloseSession(1013)
            previous_devices, previous_cards = devices, known
            await asyncio.sleep(1)

    async def poll_job_notices(self, conn, owner, device):
        notices = await job_store.poll_notices(conn, owner, device, self.notice_cursor)
        for notice in notices:
            if notice.job_id not in self.notice_ids:
                if len(self.notice_ids) >= 2048:
                    raise CloseSession(1013)
                self.enqueue("job.terminal", notice)
                self.notice_ids.add(notice.job_id)
        tail = notices[-1] if len(notices) == 32 else None
        self.notice_cursor = (tail.updated_at, tail.job_id) if tail else None

    async def generate(self, request, consent=None):
        try:
            async with aclosing(stream(self.state, self.identity, CHAT_SCOPES, request, consent)) as chunks:
                async for chunk, evidence in chunks:
                    self.enqueue("chat.chunk", chunk, evidence)
        except Rejected as error:
            code = error.code if error.code in {"interrupted", "filter_required"} else "unavailable"
            self.enqueue("error", ClientError(request_id=request.request_id, code=code))
        except STORAGE_ERRORS:
            self.enqueue("error", ClientError(request_id=request.request_id, code="unavailable"))
        except CloseSession:
            # Wake the session supervisor if a producer outruns the socket.
            self.abort.set()

    async def receive(self):
        while True:
            packet = await self.socket.receive()
            if packet["type"] == "websocket.disconnect":
                return
            if packet.get("bytes") is not None:
                raise CloseSession(1003)
            body = packet["text"]
            if len(body.encode("utf-8")) > 8192:
                raise CloseSession(1009)
            try:
                frame = decode(OperatorChatFrame if self.operator else ClientWsFrame, body)
                if not isinstance(frame, (ChatFrame, OperatorChatFrame)):
                    raise ValueError("Wrong direction")
            except (ValueError, RecursionError):
                raise CloseSession(1007) from None
            admission = frame.payload
            request = admission.request
            try:
                async with self.store.authorized(replace(self.identity, nonce=admission.nonce,
                                                         timestamp=admission.timestamp), CHAT_SCOPES):
                    pass
                if self.active_request is not None:
                    raise Rejected(429, "busy")
                if request.request_id in self.used:
                    raise Rejected(422, "invalid_body")
                if len(self.used) == 256:
                    raise CloseSession(1013)
                self.used.add(request.request_id)
                self.active_request = request.request_id
                self.chat = asyncio.create_task(self.generate(request, getattr(admission, "cloud_release", None)))
            except Rejected as error:
                self.enqueue("error", ClientError(request_id=request.request_id, code=error.code))

    async def expiry(self):
        await asyncio.sleep(max(0, self.identity.claims.exp - self.state.clock()))
        await self.expire_session()

    async def overflow(self):
        await self.abort.wait()
        raise CloseSession(1013)

    async def run(self):
        tasks = [asyncio.create_task(task()) for task in
                 (self.writer, self.poll, self.receive, self.expiry, self.overflow)]
        try:
            complete, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in complete:
                task.result()
        finally:
            if self.chat:
                tasks.append(self.chat)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def client_socket(socket):
    try:
        identity = identity_for(socket)
        async with socket.app.state.store.authorized(identity, CHAT_SCOPES):
            pass
    except Rejected as error:
        await socket.send_denial_response(error_response(error))
        return
    except STORAGE_ERRORS:
        await socket.send_denial_response(error_response(Rejected(503, "unavailable")))
        return
    protocols = socket.scope.get("subprotocols", ())
    operator = next((v for v in (2, 1) if f"ave.operator.v{v}" in protocols), 0)
    await socket.accept(subprotocol=f"ave.operator.v{operator}" if operator else None)
    session = Session(socket, identity, operator)
    session.enqueue("ready", Ready(connection_id=uuid4(), server_time=datetime.now(timezone.utc)))
    try:
        await session.run()
    except CloseSession as error:
        with suppress(WebSocketDisconnect, OSError, RuntimeError):
            await socket.close(error.code)
    except STORAGE_ERRORS:
        with suppress(WebSocketDisconnect, RuntimeError):
            await socket.close(1011)
    except WebSocketDisconnect:
        pass
