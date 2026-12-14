"""Private pairing API. Only the isolated issuer can sign JWTs."""

import asyncio
import json
import re

from fastapi import APIRouter, Request
from starlette.responses import JSONResponse

from ave_shared.client import decode
from ave_shared.pairing import Grant, PairProof, RefreshProof
from .auth import Rejected, owner_login
from .device_issuer import PAIR, REFRESH
from .routes import error_response

router = APIRouter()


@router.post(PAIR, status_code=201)
@router.post(REFRESH)
async def issue(request: Request):
    settings = request.app.state.settings
    path = request.url.path
    try:
        login = owner_login(request.headers, settings)
        nonces = request.headers.getlist("X-Request-Nonce")
        timestamps = request.headers.getlist("X-Request-Timestamp")
        if (len(nonces) != 1 or len(nonces[0]) != 36 or len(timestamps) != 1
                or not re.fullmatch(r"[0-9]{1,12}", timestamps[0])):
            raise Rejected(401, "unauthenticated")
        body = bytearray()
        async for part in request.stream():
            body.extend(part)
            if len(body) > 8192:
                raise Rejected(422, "invalid_request")
        proof = decode(PairProof if path == PAIR else RefreshProof, bytes(body))
        if not settings.issuer_socket or settings.online_key is None:
            raise Rejected(503, "unavailable")
        envelope = dict(path=path, login=login, nonce=nonces[0], timestamp=int(timestamps[0]),
                        body=proof.model_dump(mode="json"))
        async with asyncio.timeout(8):
            reader, writer = await asyncio.open_unix_connection(settings.issuer_socket, limit=8192)
            try:
                writer.write(json.dumps(envelope, separators=(",", ":")).encode() + b"\n")
                await writer.drain()
                response = json.loads(await reader.readline())
            finally:
                writer.close()
                await writer.wait_closed()
        if "grant" not in response:
            raise Rejected(response["status"], response["error"])
        grant = Grant.model_validate_json(json.dumps(response["grant"]))
        return JSONResponse(grant.model_dump(mode="json"), status_code=201 if path == PAIR else 200,
                            headers={"Cache-Control": "no-store"})
    except Rejected as error:
        response = error_response(error)
        response.headers["Cache-Control"] = "no-store"
        if error.status == 429:
            response.headers["Retry-After"] = "60"
        return response
    except (ValueError, UnicodeError):
        return error_response(Rejected(422, "invalid_request"))
    except (OSError, TimeoutError):
        return error_response(Rejected(503, "unavailable"))
