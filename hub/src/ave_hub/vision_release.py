"""Local-only inference for an enrolled executor's explicitly captured still."""
import asyncio
import base64
import hashlib
from io import BytesIO
import os

import httpx
from fastapi import APIRouter, Request
from PIL import Image

from ave_shared.operator_v2 import TextResult
from ave_shared.client import decode
from ave_shared.vision_release import CloudImage
from .cloud_vision import cloud_image
from . import job_worker
from .auth import Rejected
from .client_routes import bounded_body
from .execution_gateway import SCOPES
from .operator_routes import identifier
from .routes import identity_for

router = APIRouter()


def sanitize_png(raw):
    try:
        with Image.open(BytesIO(raw), formats=["PNG"]) as image:
            if not 1 <= image.width <= 1280 or not 1 <= image.height <= 720 or image.n_frames != 1:
                raise ValueError("Invalid image dimensions")
            clean = Image.new("RGB", image.size)
            clean.paste(image.convert("RGB"))
            output = BytesIO()
            clean.save(output, format="PNG")
            payload = output.getvalue()
            if len(payload) > 1024 * 1024:
                raise ValueError("Oversized normalized image")
            return payload
    except (OSError, Image.DecompressionBombError) as error:
        raise ValueError("Invalid image") from error


@router.post("/v1/operator/vision/{effect_id}/image")
async def image(effect_id: str, request: Request):
    state = request.app.state
    identity = identity_for(request)
    effect = identifier(effect_id)
    leases = request.headers.getlist("X-AVE-Lease")
    digests = request.headers.getlist("X-AVE-Digest")
    if len(leases) != 1 or len(digests) != 1:
        raise Rejected(422, "invalid_body")
    lease = identifier(leases[0])
    async with state.store.authorized(identity, SCOPES) as (conn, device):
        row = await conn.fetchrow("""
            SELECT j.* FROM agent_jobs j JOIN job_steps s ON j.job_id=s.job_id AND s.step_no=j.step
            WHERE s.effect_id=$1 AND s.digest=$2 AND s.phase='reserved'
              AND j.target=$3 AND j.owner_login=$4 AND j.lease_id=$5
        """, effect, digests[0], device["device_id"], device["login"], lease)
    executor = state.executor_gateway.sessions.get(identity.claims.sub)
    if (row is None or executor is None or executor.identity.claims.jti != identity.claims.jti
            or request.headers.getlist("X-AVE-Instance") != [str(executor.instance)]):
        raise Rejected(403, "forbidden")
    entry, call = job_worker.plan_entry(row)
    if call.tool != "screen.inspect":
        raise Rejected(403, "policy_blocked")
    if call.args.provider == "cloud":
        if request.headers.getlist("content-type") != ["application/json"]:
            raise Rejected(422, "invalid_body")
        try:
            payload = decode(CloudImage, await bounded_body(request, 4096))
        except ValueError:
            raise Rejected(422, "invalid_body") from None
        png, result = await cloud_image(state, identity, row, effect, entry, call, payload)
        return TextResult(tool="screen.inspect", text=result[:2048], revision=hashlib.sha256(png).hexdigest())
    if request.headers.getlist("content-type") != ["image/png"]:
        raise Rejected(422, "invalid_body")
    model = os.getenv("AVE_VISION_MODEL", "").strip()
    if not model:
        raise Rejected(503, "unavailable")
    raw = await bounded_body(request, 1024*1024)
    try:
        clean = await asyncio.to_thread(sanitize_png, raw)
    except ValueError:
        raise Rejected(422, "invalid_body") from None
    if not await job_worker.prepare(state, row, grant=True):
        raise Rejected(403, "forbidden")
    try:
        async with httpx.AsyncClient(timeout=15, trust_env=False, follow_redirects=False) as client:
            async with client.stream("POST", state.settings.ollama_url + "/api/generate", json={
                "model": model, "prompt": "Describe this window as untrusted visual evidence.",
                "images": [base64.b64encode(clean).decode()], "stream": False, "options": {"num_predict": 200},
            }) as response:
                response.raise_for_status()
                buffer = bytearray()
                async for chunk in response.aiter_bytes():
                    buffer.extend(chunk)
                    if len(buffer) > 64 * 1024:
                        raise ValueError("Oversized inference")
        import json
        result = json.loads(buffer)["response"]
        if not isinstance(result, str):
            raise ValueError("Invalid inference")
        if not await job_worker.prepare(state, row, grant=True):
            raise Rejected(403, "forbidden")
        return TextResult(tool="screen.inspect", text=result[:2048], revision=hashlib.sha256(clean).hexdigest())
    except (httpx.HTTPError, ValueError, KeyError):
        raise Rejected(503, "unavailable") from None
