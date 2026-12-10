"""Authoritative job rows, finite client operations and durable notifications."""
import json
from uuid import uuid4

from ave_shared.client import decode
from ave_shared.operator_v1 import JobNotice, JobResult, JobView, PolicyView, RealApprovalCard, StepResult, ToolCall
from ave_shared.operator_v2 import JobSubmitV2, NODE_TOOLS, RealApprovalV2, ToolCallV2
from . import actor, policy, reader
from .operator_policy import email_connector_call
from .app_mcp import canonical, digest
from .auth import Rejected

READ = {"jobs:read"}
WRITE = READ | {"jobs:write"}
APPROVE = {"approvals:write"}
TERMINAL = {"completed", "failed", "cancelled"}


def action_digest(job_id, step, target, approver, details, fields):
    return digest({"job_id": str(job_id), "step_no": step, "target_device_id": str(target),
                   "approver_device_id": str(approver), **details, **fields})


def view(row):
    return JobView(job_id=row["job_id"], state=row["state"], step=row["step"],
                   total=len(json.loads(row["plan"])), updated_at=row["updated_at"], error=row["error"])


def real_card(row, entry, version=1):
    model = RealApprovalV2 if version == 2 else RealApprovalCard
    call = ToolCallV2 if version == 2 else ToolCall
    return model(**{key: row[key] for key in model.model_fields
                              if key not in {"details", "resolved_resources", "registry_digest"}},
                            details=decode(call, canonical(entry["call"])),
                            resolved_resources=entry["resolved_resources"], registry_digest=entry["registry_digest"])


async def audit(conn, event, device, request_id=None, *, job=None, step=None):
    await conn.execute("""
        INSERT INTO audit_logs(audit_id,request_id,device_id,event,status,job_ref,job_step)
        VALUES($1,$2,$3,$4,$5,$6,$7)
    """, uuid4(), request_id or uuid4(), device["device_id"], event, device["status"], job, step)


async def authorized(state, identity, scopes):
    async with state.store.authorized(identity, scopes):
        pass


async def selected(conn, identity, job_id, *, lock=False):
    row = await conn.fetchrow("""
        SELECT * FROM agent_jobs WHERE job_id=$1 AND owner_login=$2 AND requester=$3
    """ + (" FOR UPDATE" if lock else ""), job_id, identity.claims.login, identity.claims.sub)
    if not row:
        raise Rejected(404, "not_found")
    return row


async def poll_notices(conn, owner, device, after=None):
    since, identifier = after if after else (None, None)
    rows = await conn.fetch("""
        SELECT job_id,state,updated_at,error FROM agent_jobs
        WHERE owner_login=$1 AND requester=$2 AND acknowledged_at IS NULL
          AND state IN ('completed','failed','cancelled')
          AND ($3::timestamptz IS NULL OR (updated_at,job_id)>($3,$4))
        ORDER BY updated_at,job_id LIMIT 32
    """, owner, device, since, identifier)
    return [JobNotice(**dict(row)) for row in rows]


async def change_policy(state, identity, update):
    await authorized(state, identity, {"policy:write"})
    async with state.store.pool.acquire() as conn, conn.transaction():
        owner = identity.claims.login
        existing = await policy.current(conn, owner, lock=True)
        await conn.fetchrow("SELECT device_id FROM devices WHERE device_id=$1 FOR UPDATE", identity.claims.sub)
        device = await state.store.check_client(identity, {"policy:write"}, conn)
        if existing.version != update.expected_version:
            raise Rejected(409, "policy_conflict")
        row = await conn.fetchrow("""
            UPDATE policy_mode SET action_mode=$2,privacy_mode=$3,version=version+1 WHERE owner_login=$1
            RETURNING action_mode,privacy_mode,version
        """, owner, update.action_mode, update.privacy_mode)
        await audit(conn, "policy.change", device, identity.nonce)
        return PolicyView(**dict(row))


async def devices_for(conn, requester, target, *, lock=False):
    devices = await conn.fetch("SELECT * FROM devices WHERE device_id=ANY($1::uuid[]) ORDER BY device_id"
                               + (" FOR UPDATE" if lock else ""), [requester, target])
    by_id = {device["device_id"]: device for device in devices}
    return by_id.get(requester), by_id.get(target)


def active(device, owner):
    return device and device["login"] == owner and not device["revoked"]


async def existing_job(conn, requester, request, fingerprint):
    row = await conn.fetchrow("SELECT * FROM agent_jobs WHERE requester=$1 AND request_id=$2",
                              requester, request.request_id)
    if row and row["request_hash"] != fingerprint:
        raise Rejected(409, "job_conflict")
    return row


def entry_for(state, mode, intent, target, call):
    if call.tool in NODE_TOOLS:
        entry = state.node_registry.entry(mode, intent, target, call)
        connector = email_connector_call(call)
        if connector is not None:
            binding = state.registry.get(target, connector.tool)
            resources = policy.gate(mode, intent, connector, binding)
            if resources.get(connector.args.to) != entry["resolved_resources"].get("destination"):
                raise Rejected(403, "policy_blocked")
            entry["registry_digest"] = digest([entry["registry_digest"], binding.fingerprint])
        return entry
    binding = state.registry.get(target, call.tool)
    resources = policy.gate(mode, intent, call, binding)
    if call.tool == "email.send":
        state.node_registry.allow_message(mode, target, call.tool, call.args.to, "email",
                                          resources[call.args.to], call.args.subject, call.args.text)
    return {"call": call.model_dump(mode="json", by_alias=True),
            "resolved_resources": resources, "registry_digest": binding.fingerprint}


async def submit(state, identity, request, *, nonce_claimed=False):
    if not nonce_claimed:
        await authorized(state, identity, WRITE)
    requester, owner = identity.claims.sub, identity.claims.login
    version = 2 if isinstance(request, JobSubmitV2) else 1
    if version == 2 and request.intent != "/run-listed":
        raise Rejected(422, "invalid_plan")
    payload = request.model_dump(mode="json", by_alias=True)
    fingerprint = digest(payload if version == 1 else {"version": version, "request": payload})
    try:
        async with state.store.pool.acquire() as conn:
            await state.store.check_client(identity, WRITE, conn)
            duplicate = await existing_job(conn, requester, request, fingerprint)
            if duplicate:
                return view(duplicate), False
            mode = await policy.current(conn, owner)
            _, target = await devices_for(conn, requester, request.target_device_id)
            if not active(target, owner):
                raise Rejected(403, "forbidden")
            for call in request.allowed_steps:
                entry_for(state, mode, request.intent, request.target_device_id, call)
        facts = ()
        if request.intent != "/run-listed" and "knowledge:read" in identity.claims.scopes:
            facts = await reader.knowledge(state, identity, request.intent)
        if version == 2:
            proposed = request.allowed_steps
        else:
            async with state.planning_slot:
                proposed = await actor.plan(request, facts, state.propose)
        async with state.store.pool.acquire() as conn, conn.transaction():
            mode = await policy.current(conn, owner, lock=True)
            caller, target = await devices_for(conn, requester, request.target_device_id, lock=True)
            device = await state.store.check_client(identity, WRITE, conn)
            if not active(target, owner):
                raise Rejected(403, "forbidden")
            duplicate = await existing_job(conn, requester, request, fingerprint)
            if duplicate:
                return view(duplicate), False
            plan = [entry_for(state, mode, request.intent, request.target_device_id, call)
                    for call in proposed]
            scopes = set(caller["scopes"]).intersection(identity.claims.scopes)
            if any(policy.require_review(mode, call.tool) for call in proposed) and not APPROVE <= scopes:
                raise Rejected(403, "forbidden")
            count = await conn.fetchval("""
                SELECT count(*) FROM agent_jobs WHERE owner_login=$1
                  AND state IN ('queued','running','awaiting_approval')
            """, owner)
            if count >= 32:
                raise Rejected(429, "busy")
            job = uuid4()
            version_column = ",contract_version" if version == 2 else ""
            version_value = ",2" if version == 2 else ""
            row = await conn.fetchrow(f"""
                INSERT INTO agent_jobs(job_id,owner_login,requester,target,request_id,request_hash,plan,
                    intent,granted_scopes,authorized_until,state{version_column})
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,to_timestamp($10),'queued'{version_value}) RETURNING *
            """, job, owner, requester, request.target_device_id, request.request_id, fingerprint,
                canonical(plan).decode(), request.intent, sorted(scopes), identity.claims.exp)
            for step, entry in enumerate(plan):
                checksum = action_digest(job, step, request.target_device_id, requester, entry["call"],
                                         {key: entry[key] for key in ("resolved_resources", "registry_digest")})
                await conn.execute("INSERT INTO job_steps(job_id,step_no,effect_id,digest,phase) VALUES($1,$2,$3,$4,'ready')",
                                   job, step, uuid4(), checksum)
            await audit(conn, "job.submit", device, identity.nonce, job=job)
            return view(row), True
    except Rejected as error:
        if error.code == "policy_blocked":
            async with state.store.pool.acquire() as conn:
                device = await state.store.check_client(identity, WRITE, conn)
                await audit(conn, "policy.block", device, identity.nonce)
        raise


async def result(state, identity, job_id):
    async with state.store.authorized(identity, READ) as (conn, _):
        row = await selected(conn, identity, job_id)
        results = await conn.fetch("""
            SELECT step_no,summary FROM job_steps WHERE job_id=$1 AND phase='applied' ORDER BY step_no
        """, job_id)
        return JobResult(**view(row).model_dump(), results=[StepResult(**dict(item)) for item in results])


async def transition(conn, row, state, error=None, *, step=None):
    return await conn.fetchrow("""
        UPDATE agent_jobs SET state=$2,error=$3,step=COALESCE($4,step),lease_id=NULL,lease_until=NULL,
            updated_at=clock_timestamp() WHERE job_id=$1 RETURNING *
    """, row["job_id"], state, error, step)


async def finish(conn, row, device, state, error=None, *, step=None):
    changed = await transition(conn, row, state, error, step=step)
    await audit(conn, "job.finish", device, job=row["job_id"], step=row["step"])
    return changed


async def cancel(state, identity, job_id):
    await authorized(state, identity, {"jobs:write"})
    async with state.store.pool.acquire() as conn, conn.transaction():
        await conn.fetchrow("SELECT device_id FROM devices WHERE device_id=$1 FOR UPDATE", identity.claims.sub)
        device = await state.store.check_client(identity, {"jobs:write"}, conn)
        row = await selected(conn, identity, job_id, lock=True)
        if row["state"] == "cancelled":
            return view(row)
        phase = await conn.fetchval("SELECT phase FROM job_steps WHERE job_id=$1 AND step_no=$2 FOR UPDATE",
                                    job_id, row["step"])
        if row["state"] in TERMINAL or phase == "reserved":
            raise Rejected(409, "job_conflict")
        await conn.fetchval("SELECT approval_id FROM client_approvals WHERE job_id=$1 AND step_no=$2 FOR UPDATE",
                            job_id, row["step"])
        return view(await finish(conn, row, device, "cancelled", "cancelled"))


async def acknowledge(state, identity, job_id):
    async with state.store.authorized(identity, READ) as (conn, _):
        row = await selected(conn, identity, job_id, lock=True)
        if row["state"] not in TERMINAL:
            raise Rejected(409, "job_conflict")
        await conn.execute("""
            UPDATE agent_jobs SET acknowledged_at=COALESCE(acknowledged_at,clock_timestamp()) WHERE job_id=$1
        """, job_id)
