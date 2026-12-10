"""Durable approval previews and independent decision transactions."""
import json
from uuid import uuid4

import asyncpg

from ave_shared.client import ApprovalRequestCard, DecisionReceipt
from ave_shared.knowledge import digest
from .auth import Rejected

WRITE = {"approvals:write"}
PREVIEW = WRITE | {"approvals:preview"}
FIELDS = set(ApprovalRequestCard.model_fields)
BINDING = {"approval_id", "job_id", "target_device_id", "approver_device_id", "action_sha256"}


def card(row):
    return ApprovalRequestCard(**{key: row[key] for key in FIELDS})


async def audit(conn, row, device, event, nonce, decision_id=None):
    await conn.execute("""
        INSERT INTO audit_logs(audit_id,request_id,device_id,event,status,approval_id,action_sha256,decision_id)
        VALUES($1,$2,$3,$4,$5,$6,$7,$8)
        """, uuid4(), nonce, device["device_id"], event, device["status"],
        row["approval_id"], row["action_sha256"], decision_id)


async def target_active(conn, target, owner):
    return await conn.fetchval("SELECT true FROM devices WHERE device_id=$1 AND login=$2 AND NOT revoked",
                               target, owner)


async def preview(store, identity, target):
    async with store.authorized(identity, PREVIEW) as (conn, device):
        owner = device["login"]
        if not await target_active(conn, target, owner):
            raise Rejected(403, "forbidden")
        count = await conn.fetchval("""
            SELECT count(*) FROM client_approvals
            WHERE approver_device_id=$1 AND state='pending' AND expires_at>clock_timestamp()
            """, device["device_id"])
        if count >= 32:
            raise Rejected(429, "busy")
        job, approval = uuid4(), uuid4()
        action = {"action": "preview.script", "approver_device_id": str(device["device_id"]),
                  "args": {"simulate": True}, "job_id": str(job), "target_device_id": str(target)}
        sha = digest(json.dumps(action, sort_keys=True, separators=(",", ":")).encode())
        now = await conn.fetchval("SELECT clock_timestamp()")
        row = await conn.fetchrow("""
            INSERT INTO client_approvals(approval_id,job_id,owner_login,target_device_id,approver_device_id,
                action,action_summary,action_sha256,risk_tier,created_at,expires_at,state)
            VALUES($1,$2,$3,$4,$5,'preview.script','Simulate a script approval',$6,'high',
                   $7::timestamptz,$7::timestamptz+interval '60 seconds','pending') RETURNING *
            """, approval, job, owner, target, device["device_id"], sha, now)
        await audit(conn, row, device, "approval.preview", identity.nonce)
        return card(row)


async def expire(conn, row, device):
    await conn.execute("UPDATE client_approvals SET state='expired' WHERE approval_id=$1", row["approval_id"])
    await audit(conn, row, device, "approval.expire", uuid4())


async def decide(store, identity, approval_id, decision, *, operator=False):
    try:
        async with store.authorized(identity, WRITE) as (conn, device):
            from . import job_store

            initial = await conn.fetchrow("SELECT * FROM client_approvals WHERE approval_id=$1", approval_id)
            if not initial or initial["owner_login"] != device["login"]:
                raise Rejected(404, "not_found")
            real = initial["action"] != "preview.script"
            job = None
            entry = None
            if real:
                if not operator or initial["approver_device_id"] != device["device_id"]:
                    raise Rejected(403, "forbidden")
                job = await conn.fetchrow("SELECT * FROM agent_jobs WHERE job_id=$1 FOR UPDATE", initial["job_id"])
                await conn.fetchrow("SELECT * FROM job_steps WHERE job_id=$1 AND step_no=$2 FOR UPDATE",
                                    initial["job_id"], initial["step_no"])
                version = job.get("contract_version", 1)
                if version > operator:
                    raise Rejected(403, "forbidden")
                entry = json.loads(job["plan"])[initial["step_no"]]
            row = await conn.fetchrow("SELECT * FROM client_approvals WHERE approval_id=$1 FOR UPDATE", approval_id)
            from ave_shared.operator_v1 import RealDecisionReceipt

            def receipt(saved):
                if real:
                    result = {"decision_id": saved["decision_id"], "card": job_store.real_card(saved, entry, version),
                              "decided_at": saved["decided_at"]}
                    if version == 2:
                        return result
                    return RealDecisionReceipt(**result)
                return DecisionReceipt(decision_id=saved["decision_id"], card=card(saved), decided_at=saved["decided_at"])
            now = await conn.fetchval("SELECT clock_timestamp()")
            identity.check_token(int(store.clock()))
            if not row or row["owner_login"] != device["login"]:
                raise Rejected(404, "not_found")
            if row["approver_device_id"] != device["device_id"] or not await target_active(
                    conn, row["target_device_id"], device["login"]):
                raise Rejected(403, "forbidden")
            if any(getattr(decision, field) != row[field] for field in BINDING):
                raise Rejected(409, "decision_conflict")
            state = "approved" if decision.decision == "approve" else "denied"
            if row["decision_id"]:
                if (row["decision_id"], row["state"]) != (decision.decision_id, state):
                    raise Rejected(409, "decision_conflict")
                return receipt(row)
            if real and job["state"] == "cancelled":
                raise Rejected(409, "decision_conflict")
            if row["state"] == "pending" and now < row["expires_at"]:
                saved = await conn.fetchrow("""
                    UPDATE client_approvals SET state=$2,decision_id=$3,decided_at=$4
                    WHERE approval_id=$1 RETURNING *
                    """, approval_id, state, decision.decision_id, now)
                await audit(conn, saved, device, "approval." + decision.decision, identity.nonce,
                            decision.decision_id)
                return receipt(saved)
            if row["state"] == "pending":
                await expire(conn, row, device)
    except asyncpg.UniqueViolationError as error:
        if error.constraint_name != "client_approvals_decision_id_key":
            raise
        raise Rejected(409, "decision_conflict") from None
    raise Rejected(410, "expired")


async def sweep(pool):
    async with pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch("""
            SELECT a.*, d.device_id, d.status FROM client_approvals a JOIN devices d
                ON d.device_id=a.approver_device_id
            WHERE a.state='pending' AND a.expires_at<=clock_timestamp()
            ORDER BY a.expires_at LIMIT 64 FOR UPDATE OF a SKIP LOCKED
            """)
        for row in rows:
            await expire(conn, row, row)
