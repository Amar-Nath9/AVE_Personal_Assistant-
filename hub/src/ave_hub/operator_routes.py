"""Private HTTP entry points for policy, jobs and executor authorization."""
from fastapi import APIRouter, Request, Response

from ave_shared.client import canonical_uuid, decode
from ave_shared.operator_v1 import EffectCheck, JobAck, JobSubmit, PolicyUpdate
from . import job_store as jobs, job_worker, policy, router as routing
from .auth import Rejected
from .client_routes import bounded_body
from .routes import identity_for

router = APIRouter()


def identifier(text):
    try:
        return canonical_uuid(text)
    except ValueError:
        raise Rejected(404, "not_found") from None


async def parse(request, model, size=4096):
    try:
        return decode(model, await bounded_body(request, size))
    except (ValueError, RecursionError):
        raise Rejected(422, "invalid_body") from None


@router.get("/v1/router/provider")
async def provider(request: Request):
    state = request.app.state
    await jobs.authorized(state, identity_for(request), {"client:chat"})
    return routing.provider(state.settings)


@router.get("/v1/policy")
async def get_policy(request: Request):
    state = request.app.state
    identity = identity_for(request)
    async with state.store.authorized(identity, {"policy:read"}) as (conn, _):
        return await policy.current(conn, identity.claims.login)


@router.put("/v1/policy")
async def set_policy(request: Request):
    identity = identity_for(request)
    return await jobs.change_policy(request.app.state, identity, await parse(request, PolicyUpdate))


@router.post("/v1/jobs")
async def submit(request: Request, response: Response):
    identity = identity_for(request)
    payload = await parse(request, JobSubmit, 32768)
    result, created = await jobs.submit(request.app.state, identity, payload)
    response.status_code = 202 if created else 200
    return result


@router.get("/v1/jobs/{job_id}")
async def get_job(job_id: str, request: Request):
    return await jobs.result(request.app.state, identity_for(request), identifier(job_id))


@router.post("/v1/jobs/{job_id}/cancel")
async def cancel(job_id: str, request: Request):
    identity = identity_for(request)
    if await bounded_body(request, 4096):
        raise Rejected(422, "invalid_body")
    return await jobs.cancel(request.app.state, identity, identifier(job_id))


@router.post("/v1/jobs/{job_id}/ack", status_code=204)
async def acknowledge(job_id: str, request: Request):
    identity = identity_for(request)
    job = identifier(job_id)
    body = await parse(request, JobAck)
    if body.job_id != job:
        raise Rejected(422, "invalid_body")
    await jobs.acknowledge(request.app.state, identity, job)
    return Response(status_code=204)


@router.post("/v1/jobs/{job_id}/effects/{effect_id}/authorize", status_code=204)
async def effect(job_id: str, effect_id: str, request: Request):
    identity = identity_for(request)
    state = request.app.state
    body = await parse(request, EffectCheck)
    async with state.store.authorized(identity, {"node:connect"}) as (conn, device):
        row = await conn.fetchrow("""
            SELECT j.* FROM agent_jobs j JOIN job_steps s ON j.job_id=s.job_id AND s.step_no=j.step
            WHERE j.job_id=$1 AND s.effect_id=$2 AND s.digest=$3 AND s.phase='reserved'
              AND j.target=$4 AND j.owner_login=$5 AND j.lease_id=$6
        """, identifier(job_id), identifier(effect_id), body.digest, device["device_id"],
            device["login"], body.lease_id)
    try:
        authorized = row is not None and await job_worker.prepare(state, row, grant=True)
    except Rejected as error:
        raise Rejected(403, "policy_blocked" if error.code == "policy_blocked" else "forbidden") from None
    if not authorized:
        raise Rejected(403, "forbidden")
    return Response(status_code=204)
