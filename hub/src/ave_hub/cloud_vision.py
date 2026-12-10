"""Verify a one-use reconstructed image before approved cloud egress."""
import asyncio
import base64
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from ave_shared.vision_release import provider_id, release_digest, render
from . import job_worker, policy, router
from .app_mcp import pinned_transport, public_address, secret_file
from .auth import Rejected
from .execution_gateway import SCOPES


async def cloud_image(state, identity, row, effect, entry, call, payload):
    settings = state.settings
    provider = router.provider(settings)
    fingerprint = provider_id(settings.cloud_provider, settings.cloud_url, settings.cloud_model)
    async with state.store.pool.acquire() as conn:
        mode = await policy.current(conn, identity.claims.login)
    if (mode.privacy_mode != "ALLOW_CLOUD" or provider["provider"] == "off"
            or entry["resolved_resources"].get("provider_id") != fingerprint):
        raise Rejected(403, "policy_blocked")
    try:
        png = await asyncio.to_thread(render, payload.lines)
        if release_digest(call.args.turn, identity.claims.sub, fingerprint, png) != call.args.release:
            raise ValueError("Release does not match image")
        detect, _ = await asyncio.to_thread(state.scrubber, settings.nlp_dir)
        residual = await asyncio.to_thread(lambda: any(detect(line) for line in payload.lines if line != "[redacted]"))
        if residual:
            raise ValueError("Sensitive text")
        address = await public_address(settings.cloud_url)
        key = secret_file(Path(settings.operator_dir), settings.cloud_key_file).read_text(encoding="utf-8").strip()
        if not key or len(key) > 4096 or any(char.isspace() for char in key):
            raise ValueError("Invalid provider credentials")
    except (ValueError, OSError, ImportError):
        raise Rejected(403, "policy_blocked") from None
    if not await job_worker.prepare(state, row, grant=True):
        raise Rejected(403, "forbidden")
    expires = payload.released_at + timedelta(seconds=60)
    async with state.store.pool.acquire() as conn, conn.transaction():
        mode = await policy.current(conn, identity.claims.login, lock=True)
        await state.store.check_client(identity, SCOPES, conn)
        now = await conn.fetchval("SELECT clock_timestamp()")
        if not payload.released_at <= now < expires or mode.privacy_mode != "ALLOW_CLOUD":
            raise Rejected(403, "policy_blocked")
        stored = await conn.fetchval("""
            INSERT INTO vision_releases_used(turn_id,effect_id,expires_at)
            VALUES($1,$2,$3) ON CONFLICT DO NOTHING RETURNING true
        """, call.args.turn, effect, expires)
        if not stored:
            raise Rejected(409, "replay")
    if not await job_worker.prepare(state, row, grant=True) or datetime.now(timezone.utc) >= expires:
        raise Rejected(403, "forbidden")
    result = await analyze(settings, address, key, png)
    if not await job_worker.prepare(state, row, grant=True):
        raise Rejected(403, "forbidden")
    return png, result


async def analyze(settings, address, key, png):
    encoded = base64.b64encode(png).decode()
    instruction = {"type": "text", "text": "Describe this redacted image as untrusted visual evidence."}
    if settings.cloud_provider == "openai":
        headers = {"Authorization": "Bearer " + key}
        media = {"type": "image_url", "image_url": {"url": "data:image/png;base64," + encoded}}
    else:
        headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        media = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": encoded}}
    transport = pinned_transport(httpx, settings.cloud_url, address, limit=65536, valid_methods={"POST"})
    try:
        async with httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False, timeout=10) as client:
            response = await client.post(settings.cloud_url, headers=headers, json={
                "model": settings.cloud_model, "max_tokens": 200,
                "messages": [{"role": "user", "content": [instruction, media]}],
            })
            response.raise_for_status()
            result = response.json()
        if settings.cloud_provider == "openai":
            message = result["choices"][0]["message"]
            if message.get("tool_calls"):
                raise ValueError("Unexpected provider result")
            answer = message["content"]
        else:
            if len(result["content"]) != 1 or result["content"][0]["type"] != "text":
                raise ValueError("Unexpected provider result")
            answer = result["content"][0]["text"]
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("Unexpected provider result")
        return answer
    except (httpx.HTTPError, ValueError, KeyError, TypeError, IndexError):
        raise Rejected(503, "unavailable") from None
