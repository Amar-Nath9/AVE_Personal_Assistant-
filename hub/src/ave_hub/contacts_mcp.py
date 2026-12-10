"""Bounded contact fan-out without sharing raw phone-book data."""
import asyncio
from datetime import datetime, timezone
import hashlib
from uuid import UUID

from fastapi import APIRouter, Request

from ave_shared.client import UID4
from ave_shared.operator_v2 import ContactArgs, ContactLookup, JobSubmitV2
from . import job_store as jobs
from .auth import Rejected
from .operator_routes import parse
from .routes import identity_for

router = APIRouter()


class FederateRequest(ContactArgs):
    request_id: UID4


def merge_contacts(results):
    by_source = {}
    for device, entries in results:
        for entry in entries:
            key = device, entry["ref"], entry["revision"]
            by_source[key] = {"source_device_id": device, **entry}
    return sorted(by_source.values(), key=lambda row: (row["label"].casefold(), str(row["source_device_id"]), row["ref"]))


@router.post("/v1/operator/contacts/search")
async def federate(request: Request):
    state = request.app.state
    identity = identity_for(request)
    payload = await parse(request, FederateRequest)
    call = ContactLookup(tool="contacts.lookup", args=ContactArgs(query=payload.query, channel=payload.channel))
    async with state.store.authorized(identity, jobs.WRITE) as (conn, _):
        rows = await conn.fetch("""
            SELECT device_id,status FROM devices WHERE login=$1 AND NOT revoked
            AND scopes @> ARRAY['node:connect','node:execute']::text[] ORDER BY device_id LIMIT 128
        """, identity.claims.login)

    async def enqueue(device):
        original = hashlib.sha256(payload.request_id.bytes + device.bytes).digest()
        query = JobSubmitV2(request_id=UUID(bytes=original[:16], version=4), target_device_id=device,
                            intent="/run-listed", allowed_steps=[call])
        try:
            job, _ = await jobs.submit(state, identity, query, nonce_claimed=True)
            return device, job.job_id
        except Rejected as error:
            if error.code == "job_conflict":
                raise
            return device, None

    online, unavailable = [], []
    for row in rows:
        device = row["device_id"]
        registered = state.node_registry.bindings.get((device, call.tool, payload.channel))
        if registered is None:
            continue
        socket = state.executor_gateway.sessions.get(device)
        if row["status"] == "online" and socket and call.tool in socket.tools and len(online) < 4:
            online.append(device)
        else:
            unavailable.append(device)
    jobs_by_device = await asyncio.gather(*(enqueue(device) for device in online), return_exceptions=True)
    if any(isinstance(item, Rejected) and item.code == "job_conflict" for item in jobs_by_device):
        raise Rejected(409, "job_conflict")
    pending, results = [], []
    now = datetime.now(timezone.utc)
    for device, item in zip(online, jobs_by_device, strict=True):
        if isinstance(item, BaseException) or item[1] is None:
            unavailable.append(device)
            continue
        job = item[1]
        ready = state.operator_outputs.get((job, 0))
        if ready and ready[2] > now:
            results.append((device, [record.model_dump(mode="json") for record in ready[1].items]))
        else:
            pending.append({"source_device_id": device, "job_id": job})
    return {"contacts": merge_contacts(results), "pending": pending, "unavailable": unavailable}
