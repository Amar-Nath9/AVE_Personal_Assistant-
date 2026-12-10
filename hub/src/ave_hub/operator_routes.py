"""Private HTTP entry points for policy, jobs and executor authorization."""
from datetime import datetime, timezone

from fastapi import APIRouter, Request, Response

from ave_shared.client import canonical_uuid, decode
from ave_shared.operator_v1 import EffectCheck, JobAck, JobSubmit, PolicyUpdate
from . import job_store as jobs, job_worker, policy, router as routing
from ave_shared.operator_v2 import JobSubmitV2, NODE_TOOLS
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
    contract = request.headers.getlist("X-AVE-Contract")
    if contract not in ([], ["operator_v1"], ["operator_v2"]):
        raise Rejected(422, "invalid_body")
    payload = await parse(request, JobSubmitV2 if contract == ["operator_v2"] else JobSubmit, 32768)
    result, created = await jobs.submit(request.app.state, identity, payload)
    response.status_code = 202 if created else 200
    return result


@router.get("/v1/jobs/{job_id}")
async def get_job(job_id: str, request: Request):
    return await jobs.result(request.app.state, identity_for(request), identifier(job_id))


@router.get("/v1/jobs/{job_id}/steps/{step_no}/output")
async def get_output(job_id: str, step_no: int, request: Request):
    state = request.app.state
    identity = identity_for(request)
    job_id = identifier(job_id)
    async with state.store.authorized(identity, jobs.READ) as (conn, _):
        row = await jobs.selected(conn, identity, job_id)
        step = await conn.fetchrow("SELECT phase FROM job_steps WHERE job_id=$1 AND step_no=$2", job_id, step_no)
    if not step:
        raise Rejected(404, "not_found")
    if step["phase"] != "applied":
        raise Rejected(409, "job_conflict")
    item = state.operator_outputs.get((job_id, step_no))
    if item is None or item[2] <= datetime.now(timezone.utc):
        state.operator_outputs.pop((job_id, step_no), None)
        raise Rejected(410, "expired")
    return {"effect_id": item[0], "data": item[1], "expires_at": item[2]}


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
        if row and row.get("contract_version", 1) == 2:
            _, call = job_worker.plan_entry(row)
            if call.tool in NODE_TOOLS:
                await state.store.check_client(identity, {"node:connect", "node:execute"}, conn)
                executor = state.executor_gateway.sessions.get(device["device_id"])
                if (executor is None or executor.identity.claims.jti != identity.claims.jti
                        or request.headers.getlist("X-AVE-Instance") != [str(executor.instance)]
                        or call.tool not in executor.tools):
                    raise Rejected(403, "forbidden")
    try:
        authorized = row is not None and await job_worker.prepare(state, row, grant=True)
    except Rejected as error:
        raise Rejected(403, "policy_blocked" if error.code == "policy_blocked" else "forbidden") from None
    if not authorized:
        raise Rejected(403, "forbidden")
    return Response(status_code=204)
