"""Client transport adapters for streaming and finite HTTPS requests."""
import asyncio

from fastapi import APIRouter, Request, WebSocket
from starlette.requests import ClientDisconnect

from ave_shared.client import ApprovalDecision, ApprovalRequestCard, PreviewRequest, VoiceNoteResponse
from ave_shared.client import decode, uuid4_value
from . import approval_store, voice_service
from .auth import Rejected
from .client_gateway import client_socket
from .routes import identity_for

router = APIRouter()


async def bounded_body(request, limit):
    if any(value.lower() != "identity" for value in request.headers.getlist("content-encoding")):
        raise Rejected(415, "unsupported_media")
    length = request.headers.get("content-length")
    if length is not None and not length.isdecimal():
        raise Rejected(422, "invalid_body")
    if length is not None and int(length) > limit:
        raise Rejected(413, "too_large")
    body = bytearray()
    async for block in request.stream():
        if len(body) + len(block) > limit:
            raise Rejected(413, "too_large")
        body.extend(block)
    if length is not None and int(length) != len(body):
        raise Rejected(422, "invalid_body")
    return bytes(body)


async def parse(request, model):
    body = await bounded_body(request, 4096)
    try:
        return decode(model, body)
    except (ValueError, RecursionError):
        raise Rejected(422, "invalid_body") from None


@router.websocket("/v1/client/ws")
async def socket(websocket: WebSocket):
    await client_socket(websocket)


@router.post("/v1/client/voice", response_model=VoiceNoteResponse)
async def voice(request: Request):
    state = request.app.state
    identity = identity_for(request)
    spoken = request.query_params.getlist("spoken_reply")
    ids = request.headers.getlist("x-request-id")
    try:
        if spoken not in ([], ["true"], ["false"]) or len(ids) != 1:
            raise ValueError
        request_id = uuid4_value(ids[0])
    except ValueError:
        raise Rejected(422, "invalid_body") from None
    async with state.store.authorized(identity, voice_service.VOICE_SCOPES):
        pass
    if not state.settings.voice_enabled:
        raise Rejected(503, "unavailable")
    if request.headers.getlist("content-type") != ["audio/wav"]:
        raise Rejected(415, "unsupported_media")
    body = await bounded_body(request, voice_service.MAX_WAV)

    async def disconnected():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    jobs = (asyncio.create_task(voice_service.answer(state, identity, request_id, body, spoken == ["true"])),
            asyncio.create_task(disconnected()))
    try:
        complete, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
        if jobs[0] in complete:
            return jobs[0].result()
        raise ClientDisconnect()
    finally:
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)


@router.post("/v1/dev/approvals/preview", response_model=ApprovalRequestCard, status_code=201)
async def preview(request: Request):
    state = request.app.state
    if not state.settings.preview_enabled:
        raise Rejected(404, "not_found")
    identity = identity_for(request)
    payload = await parse(request, PreviewRequest)
    return await approval_store.preview(state.store, identity, payload.target_device_id)


@router.post("/v1/approvals/{approval_id}/decide")
async def decide(approval_id: str, request: Request):
    from ave_shared.client import canonical_uuid

    identity = identity_for(request)
    try:
        identifier = canonical_uuid(approval_id)
    except ValueError:
        raise Rejected(404, "not_found") from None
    return await approval_store.decide(request.app.state.store, identity, identifier,
                                       await parse(request, ApprovalDecision),
                                       operator={("operator_v1",): 1, ("operator_v2",): 2}.get(tuple(request.headers.getlist("X-AVE-Contract")), 0))
