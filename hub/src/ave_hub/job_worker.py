"""Leased background execution with a durable reservation before effects."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from uuid import uuid4

import asyncpg

from ave_shared.client import decode
from ave_shared.operator_v1 import ToolCall
from ave_shared.operator_v2 import Dispatch, DispatchFrame, Lookup, LookupFrame, MUTATING, NODE_TOOLS, Resolved, ToolCallV2
from . import approval_store, job_store as jobs, policy
from .app_mcp import Applied, canonical
from .auth import Rejected
from .telemetry import traced
from .privacy import PrivacyBlocked, Vault
from .operator_policy import email_connector_call

logger = logging.getLogger(__name__)


async def claim(pool):
    async with pool.acquire() as conn, conn.transaction():
        return await conn.fetchrow("""
            WITH next AS (
                SELECT j.job_id FROM agent_jobs j
                WHERE (j.state='queued' AND j.updated_at<=clock_timestamp())
                   OR (j.state='running' AND j.lease_until<=clock_timestamp())
                   OR (j.state='awaiting_approval' AND
                       (j.authorized_until<=clock_timestamp() OR EXISTS (
                        SELECT 1 FROM client_approvals a
                        WHERE a.job_id=j.job_id AND a.step_no=j.step
                          AND (a.state<>'pending' OR a.expires_at<=clock_timestamp()))))
                ORDER BY j.updated_at,j.job_id LIMIT 1 FOR UPDATE OF j SKIP LOCKED
            )
            UPDATE agent_jobs j SET state='running',lease_id=$1,lease_until=clock_timestamp()+interval '30 seconds'
            FROM next WHERE j.job_id=next.job_id RETURNING j.*
        """, uuid4())


async def locked(conn, claimed):
    return await conn.fetchrow("""
        SELECT * FROM agent_jobs WHERE job_id=$1 AND step=$2 AND state='running'
          AND lease_id=$3 AND lease_until>clock_timestamp() FOR UPDATE
    """, claimed["job_id"], claimed["step"], claimed["lease_id"])


def plan_entry(row):
    entry = json.loads(row["plan"])[row["step"]]
    return entry, decode(ToolCallV2 if row.get("contract_version", 1) == 2 else ToolCall, canonical(entry["call"]))


async def step_for(conn, row):
    return await conn.fetchrow("SELECT * FROM job_steps WHERE job_id=$1 AND step_no=$2 FOR UPDATE",
                               row["job_id"], row["step"])


async def approval_for(conn, row):
    return await conn.fetchrow("SELECT * FROM client_approvals WHERE job_id=$1 AND step_no=$2 FOR UPDATE",
                               row["job_id"], row["step"])


def permissions(mode, row, requester, target, call, now):
    owner = row["owner_login"]
    if not jobs.active(requester, owner) or not jobs.active(target, owner):
        raise Rejected(403, "forbidden")
    if now >= row["authorized_until"]:
        raise Rejected(410, "expired")
    if (call.tool in NODE_TOOLS and email_connector_call(call) is None
            and not {"node:connect", "node:execute"} <= set(target["scopes"])):
        raise Rejected(403, "forbidden")
    scopes = jobs.WRITE
    if policy.require_review(mode, call.tool):
        scopes = scopes | jobs.APPROVE
    if not scopes.issubset(set(row["granted_scopes"]).intersection(requester["scopes"])):
        raise Rejected(403, "forbidden")


async def make_approval(conn, row, step, requester, call, now):
    count = await conn.fetchval("""
        SELECT count(*) FROM client_approvals WHERE approver_device_id=$1 AND state='pending'
          AND expires_at>$2
    """, row["requester"], now)
    if count >= 32:
        await jobs.transition(conn, row, "queued")
        await conn.execute("UPDATE agent_jobs SET updated_at=$2+interval '1 second' WHERE job_id=$1",
                           row["job_id"], now)
        return
    card = await conn.fetchrow("""
        INSERT INTO client_approvals(approval_id,job_id,owner_login,target_device_id,approver_device_id,
            action,action_summary,action_sha256,risk_tier,created_at,expires_at,state,step_no)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8,'high',$9::timestamptz,$9+interval '60 seconds','pending',$10)
        RETURNING *
    """, uuid4(), row["job_id"], row["owner_login"], row["target"], row["requester"],
        call.tool, "Review " + call.tool, step["digest"], now, row["step"])
    await approval_store.audit(conn, card, requester, "approval.request", uuid4())
    await jobs.transition(conn, row, "awaiting_approval")


async def prepare(state, claimed, *, retry=False, grant=False):
    async with state.store.pool.acquire() as conn, conn.transaction():
        mode = await policy.current(conn, claimed["owner_login"], lock=True)
        requester, target = await jobs.devices_for(conn, claimed["requester"], claimed["target"], lock=True)
        row = await locked(conn, claimed)
        if row is None:
            return None
        step = await step_for(conn, row)
        approval = await approval_for(conn, row)
        now = await conn.fetchval("SELECT clock_timestamp()")
        entry, call = plan_entry(row)
        connector = email_connector_call(call)
        binding = state.registry.get(row["target"], connector.tool if connector else call.tool)
        # A reserved write is reconciled before checking permission to retry it.
        if step["phase"] == "reserved" and call.tool in (policy.WRITES | MUTATING) and not (retry or grant):
            # Receipt lookup is also an egress operation. Revocation or a policy change can block it.
            try:
                if jobs.entry_for(state, mode, row["intent"], row["target"], call) != entry:
                    raise Rejected(403, "policy_blocked")
                if not jobs.active(requester, row["owner_login"]) or not jobs.active(target, row["owner_login"]):
                    raise Rejected(403, "forbidden")
            except Rejected:
                await jobs.finish(conn, row, requester, "failed", "effect_unknown")
                return None
            return row, step, call, binding, entry, True
        try:
            permissions(mode, row, requester, target, call, now)
            if jobs.entry_for(state, mode, row["intent"], row["target"], call) != entry:
                raise Rejected(403, "policy_blocked")
            expected = jobs.action_digest(row["job_id"], row["step"], row["target"], row["requester"],
                                          entry["call"], {key: entry[key] for key in (
                                              "resolved_resources", "registry_digest")})
            if expected != step["digest"] or (approval and approval["action_sha256"] != expected):
                raise Rejected(403, "policy_blocked")
            if grant and step["phase"] != "reserved":
                raise Rejected(403, "forbidden")
            if approval and approval["state"] == "denied":
                if grant:
                    raise Rejected(403, "forbidden")
                await jobs.finish(conn, row, requester, "cancelled", "denied")
                return None
            if approval and (approval["state"] == "expired" or now >= approval["expires_at"]):
                if grant:
                    raise Rejected(403, "expired")
                if approval["state"] == "pending":
                    await approval_store.expire(conn, approval, requester)
                raise Rejected(410, "expired")
            if policy.require_review(mode, call.tool) or approval:
                if not approval:
                    if grant or retry:
                        raise Rejected(403, "forbidden")
                    if row["authorized_until"] < now + timedelta(seconds=60):
                        raise Rejected(410, "expired")
                    await make_approval(conn, row, step, requester, call, now)
                    return None
                if approval["state"] == "pending":
                    if grant:
                        raise Rejected(403, "forbidden")
                    await jobs.transition(conn, row, "awaiting_approval")
                    return None
            if not grant and call.tool in (policy.WRITES | NODE_TOOLS) and step["phase"] == "ready":
                await conn.execute("UPDATE job_steps SET phase='reserved' WHERE job_id=$1 AND step_no=$2",
                                   row["job_id"], row["step"])
                await jobs.audit(conn, "job.reserve", requester, job=row["job_id"], step=row["step"])
            return row, step, call, binding, entry, False
        except Rejected as error:
            if grant:
                raise
            await jobs.finish(conn, row, requester, "failed", error.code)
            return None


async def complete(state, claimed, step, *, receipt=None, summary=None, error=None):
    async with state.store.pool.acquire() as conn, conn.transaction():
        requester = await conn.fetchrow("SELECT * FROM devices WHERE device_id=$1 FOR UPDATE", claimed["requester"])
        row = await locked(conn, claimed)
        if row is None:
            return
        current = await step_for(conn, row)
        if current["effect_id"] != step["effect_id"]:
            return
        if error:
            await jobs.finish(conn, row, requester, "failed", error)
            return
        await conn.execute("""
            UPDATE job_steps SET phase='applied',receipt_id=$3,summary=$4 WHERE job_id=$1 AND step_no=$2
        """, row["job_id"], row["step"], receipt, summary)
        next_step = row["step"] + 1
        if next_step == len(json.loads(row["plan"])):
            await jobs.finish(conn, row, requester, "completed", step=next_step)
        else:
            await jobs.transition(conn, row, "queued", step=next_step)


async def receipt(state, binding, step, expected):
    if binding is None or binding.fingerprint != expected:
        return None
    try:
        result = await state.registry.lookup(binding, step["effect_id"])
        if isinstance(result, Applied) and result.effect_id != step["effect_id"]:
            return None
        return result
    except Exception:
        # Provider responses and exceptions can carry private data.
        return None


async def renew(pool, row):
    while True:
        await asyncio.sleep(10)
        async with pool.acquire() as conn:
            renewed = await conn.fetchval("""
                UPDATE agent_jobs SET lease_until=clock_timestamp()+interval '30 seconds'
                WHERE job_id=$1 AND step=$2 AND lease_id=$3
                  AND state='running' AND lease_until>clock_timestamp() RETURNING true
            """, row["job_id"], row["step"], row["lease_id"])
        if not renewed:
            return


async def execute_once(state, row):
    key = row["job_id"], row["lease_id"]
    if key in state.operator_executing:
        return False
    state.operator_executing.add(key)
    try:
        return await execute(state, row)
    finally:
        state.operator_executing.remove(key)


async def run_once(state):
    row = await claim(state.store.pool)
    if row is None:
        return False
    keeper = asyncio.create_task(renew(state.store.pool, row))
    try:
        return await execute_once(state, row)
    finally:
        keeper.cancel()
        await asyncio.gather(keeper, return_exceptions=True)


async def execute_node(state, row, step, call, entry, recovering):
    target = row["target"]
    key = {"effect_id": step["effect_id"], "digest": step["digest"]}
    mutating = call.tool in MUTATING
    try:
        if recovering:
            frame = LookupFrame(v=1, type="lookup", payload=Lookup(**key))
            receipt = await state.executor_gateway.exchange(state, target, frame, call.tool)
            if receipt.state == "applied":
                await complete(state, row, step, receipt=str(step["effect_id"]), summary=receipt.outcome)
                return
            if receipt.state != "absent":
                await complete(state, row, step, error="effect_unknown")
                return
        if not await prepare(state, row, retry=True, grant=True):
            return
        async with state.store.pool.acquire() as conn:
            expires = await conn.fetchval("""
                SELECT LEAST(j.authorized_until,j.lease_until,a.expires_at)
                FROM agent_jobs j LEFT JOIN client_approvals a ON a.job_id=j.job_id AND a.step_no=j.step
                WHERE j.job_id=$1 AND j.lease_id=$2
            """, row["job_id"], row["lease_id"])
        if expires is None:
            return
        payload = Dispatch(**key, job_id=row["job_id"], step_no=row["step"], lease_id=row["lease_id"],
                           expires_at=expires, call=call,
                           binding=Resolved(target_device_id=target, approver_device_id=row["requester"],
                                            resources=entry["resolved_resources"], registry_digest=entry["registry_digest"]))
        frame = DispatchFrame(v=1, type="dispatch", payload=payload)
        timeout = max(0, (expires - datetime.now(timezone.utc)).total_seconds())
        result = await state.executor_gateway.exchange(state, target, frame, call.tool, timeout=min(timeout, 30))
        if result.status != "ok":
            await complete(state, row, step, error={"blocked": "policy_blocked", "unknown": "effect_unknown",
                                                     "unavailable": "unavailable"}[result.status])
            return
        if result.data.tool != call.tool:
            raise ValueError("Wrong result tool")
        if not mutating:
            outputs = state.operator_outputs
            if len(outputs) >= 128:
                outputs.pop(next(iter(outputs)))
            outputs[row["job_id"], row["step"]] = (step["effect_id"], result.data,
                                                   datetime.now(timezone.utc) + timedelta(seconds=60))
        await complete(state, row, step, receipt=str(step["effect_id"]), summary=getattr(result.data, "outcome", "Read"))
    except Rejected as error:
        await complete(state, row, step, error=("effect_unknown" if recovering or mutating else
                                                error.code if error.code in {"policy_blocked", "expired", "forbidden"}
                                                else "unavailable"))
    except (TimeoutError, OSError, RuntimeError, ValueError):
        # A first lost mutation reply leaves the reservation for receipt reconciliation.
        if recovering or not mutating:
            await complete(state, row, step, error="effect_unknown" if recovering else "unavailable")


@traced("tool.execute")
async def execute(state, row):
    work = await prepare(state, row)
    if work is None:
        return True
    row, step, call, binding, entry, recovering = work
    connector = email_connector_call(call)
    if call.tool in NODE_TOOLS and connector is None:
        await execute_node(state, row, step, call, entry, recovering)
        return True
    if connector:
        call = connector
    write = call.tool in policy.WRITES
    if recovering:
        found = await receipt(state, binding, step, binding.fingerprint if connector and binding else entry["registry_digest"])
        if isinstance(found, Applied):
            await complete(state, row, step, receipt=found.receipt_id, summary="accepted" if connector else "Applied")
            return True
        if not found or found.state != "definitively_absent":
            await complete(state, row, step, error="effect_unknown")
            return True
        if not await prepare(state, row, retry=True):
            return True
    elif write:
        try:
            if not await prepare(state, row, grant=True):
                return True
        except Rejected as error:
            await complete(state, row, step, error=error.code)
            return True
    try:
        if call.tool == "web.search" and binding.visibility == "external":
            detect, replace = await asyncio.to_thread(state.scrubber, state.settings.nlp_dir)
            with Vault(detect, replace) as vault:
                masked = vault.mask((call.args.query,))
                if vault.local_only:
                    raise PrivacyBlocked()
                call = call.model_copy(update={"args": call.args.model_copy(update={"query": masked[0]})})
        metadata = {"job_id": str(row["job_id"]), "step_no": step["step_no"],
                    "target_device_id": str(row["target"]), "lease_id": str(row["lease_id"]),
                    "digest": step["digest"], "effect_id": str(step["effect_id"]),
                    "expires_at": min(row["authorized_until"], row["lease_until"]).isoformat()}
        if not write and not await prepare(state, row, retry=True):
            return True
        resolved = {connector.args.to: entry["resolved_resources"]["destination"]} if connector else entry["resolved_resources"]
        applied, summary = await state.registry.apply(binding, call, resolved, metadata if write else None)
        if connector:
            summary = "accepted"
        if write and (not isinstance(applied, Applied) or applied.effect_id != step["effect_id"]):
            raise ValueError("Mismatched receipt")
        await complete(state, row, step, receipt=applied.receipt_id if applied else str(step["effect_id"]),
                       summary=summary)
    except (PrivacyBlocked, ImportError):
        await complete(state, row, step, error="policy_blocked")
    except Exception:
        # Leave uncertain writes leased and reserved. The next worker starts with receipt lookup.
        if not write:
            await complete(state, row, step, error="unavailable")
    return True


async def work_forever(state):
    while True:
        try:
            async with state.store.pool.acquire() as conn:
                installed = await conn.fetchval("SELECT to_regclass('agent_jobs') IS NOT NULL")
            if installed and await run_once(state):
                continue
        except (OSError, TimeoutError, asyncpg.PostgresError):
            logger.warning("Job worker storage unavailable")
        await asyncio.sleep(1)
