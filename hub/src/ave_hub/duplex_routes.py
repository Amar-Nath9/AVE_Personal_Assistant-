"""Scoped finite HTTP endpoints for private voice sessions."""
from time import monotonic

from fastapi import APIRouter, Request, Response
from ave_shared.operator_v2 import JobSubmitV2
from .job_store import WRITE

from ave_shared.client import uuid4_value
from ave_shared.duplex import VoiceGrant, VoiceOpen, VoiceRelease, parse_wire
from .auth import Rejected
from .client_routes import bounded_body
from .routes import identity_for
from .voice_service import VOICE_SCOPES

router = APIRouter(prefix="/v1/client/duplex/sessions")


def sessions_for(request):
    sessions = request.app.state.duplex_sessions
    if sessions is None:
        raise Rejected(503, "unavailable")
    return sessions


@router.post("", response_model=VoiceGrant, status_code=201)
async def open_session(request: Request, response: Response):
    state = request.app.state
    identity = identity_for(request)
    body = await bounded_body(request, 8192)
    try:
        payload = parse_wire(VoiceOpen, body)
    except (ValueError, RecursionError):
        raise Rejected(422, "invalid_body") from None
    async with state.store.authorized(identity, VOICE_SCOPES):
        pass
    response.headers["Cache-Control"] = "no-store"
    return await sessions_for(request).open(identity, payload.request_id)


@router.delete("/{session_id}", status_code=204)
async def close_session(session_id: str, request: Request):
    state = request.app.state
    identity = identity_for(request)
    try:
        sid = uuid4_value(session_id)
    except ValueError:
        raise Rejected(404, "not_found") from None
    async with state.store.authorized(identity, VOICE_SCOPES):
        pass
    await sessions_for(request).close(identity, sid)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})


@router.get("/{session_id}/turns/{turn_id}/draft", response_model=JobSubmitV2)
async def get_draft(session_id: str, turn_id: str, request: Request, response: Response):
    state = request.app.state
    identity = identity_for(request)
    try:
        sid, turn = uuid4_value(session_id), uuid4_value(turn_id)
    except ValueError:
        raise Rejected(404, "not_found") from None
    async with state.store.authorized(identity, VOICE_SCOPES | WRITE):
        pass
    sessions = sessions_for(request)
    current = sessions.active
    if current is None or current.grant.session_id != sid or not current.owned_by(identity):
        raise Rejected(404, "not_found")
    draft = sessions.media.drafts.get(sid)
    if draft is None or draft.payload.request_id != turn:
        raise Rejected(409, "draft_unavailable")
    if draft.expires <= monotonic():
        raise Rejected(410, "expired")
    response.headers["Cache-Control"] = "no-store"
    return draft.payload


@router.post("/{session_id}/release", status_code=204)
async def release_passages(session_id: str, request: Request):
    state = request.app.state
    identity = identity_for(request)
    try:
        sid = uuid4_value(session_id)
        release = parse_wire(VoiceRelease, await bounded_body(request, 8192))
    except (ValueError, RecursionError):
        raise Rejected(422, "invalid_body") from None
    async with state.store.authorized(identity, VOICE_SCOPES):
        pass
    sessions = sessions_for(request)
    current = sessions.active
    if current is None or current.grant.session_id != sid or not current.owned_by(identity):
        raise Rejected(404, "not_found")
    await sessions.media.release(sid, identity, release)
    return Response(status_code=204, headers={"Cache-Control": "no-store"})
