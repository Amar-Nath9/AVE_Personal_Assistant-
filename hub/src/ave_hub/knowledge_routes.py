"""Bounded authenticated knowledge endpoints."""
from fastapi import APIRouter, Request, Response
from pydantic import ValidationError

from ave_shared.knowledge import (DELTA_LIMIT, KnowledgeSearchRequest, KnowledgeSearchResponse,
                                  SyncDeltaAck, SyncDeltaBatch, SyncDeltaProbe, load_object)
from .auth import Rejected
from .routes import identity_for
from .search import find
from .sync_store import receive

router = APIRouter()


async def read_body(request, limit):
    if any(value.lower() != "identity" for value in request.headers.getlist("Content-Encoding")):
        raise Rejected(415, "unsupported_encoding")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > limit:
            raise Rejected(413, "too_large")
        body.extend(chunk)
    return bytes(body)


@router.post("/v1/sync/deltas", response_model=SyncDeltaAck)
async def deltas(request: Request, response: Response):
    identity = identity_for(request)
    body = await read_body(request, DELTA_LIMIT)
    try:
        kind = load_object(body).get("kind")
        if kind == "probe" and len(body) > 8192:
            raise Rejected(413, "too_large")
        model = SyncDeltaProbe if kind == "probe" else SyncDeltaBatch
        delta = model.model_validate_json(body)
    except (ValueError, RecursionError, ValidationError):
        raise Rejected(422, "invalid_body") from None
    ack = await receive(request.app.state.store, identity, delta, body)
    response.status_code = 202 if ack.state == "queued" else 200
    return ack


@router.post("/v1/knowledge/search", response_model=KnowledgeSearchResponse)
async def search(request: Request):
    identity = identity_for(request)
    body = await read_body(request, 8192)
    try:
        load_object(body)
        query = KnowledgeSearchRequest.model_validate_json(body)
    except (ValueError, RecursionError, ValidationError):
        raise Rejected(422, "invalid_body") from None
    state = request.app.state
    return await find(state.store, state.projection, state.encode_query, identity, query)
