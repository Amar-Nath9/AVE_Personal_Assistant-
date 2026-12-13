"""Resolve bounded spoken requests against the operator authority registry."""
import re
from dataclasses import dataclass
from time import monotonic

from ave_shared.operator_v2 import JobSubmitV2
from . import job_store, policy
from .auth import Rejected
from .voice_service import VOICE_SCOPES

MESSAGE = re.compile(r"draft (sms|whatsapp) to ([a-z0-9_-]+) on (.{1,64}?) saying (.{1,400})", re.I)
TAB = re.compile(r"read browser tab on (.{1,64})", re.I)


@dataclass(frozen=True, slots=True)
class JobDraft:
    payload: JobSubmitV2
    expires: float


async def make_draft(state, identity, request):
    message = MESSAGE.fullmatch(request.query)
    tab = TAB.fullmatch(request.query)
    if not message and not tab:
        return None
    device_name = (message[3].strip() if message else tab[1].strip().rstrip('.?!'))
    scopes = VOICE_SCOPES | job_store.WRITE
    if message:
        scopes |= job_store.APPROVE
    async with state.store.pool.acquire() as conn:
        await state.store.check_client(identity, scopes, conn)
        devices = await conn.fetch("""
            SELECT device_id FROM devices WHERE login=$1 AND NOT revoked
            AND lower(name)=lower($2) AND status='online' LIMIT 2
            """, identity.claims.login, device_name)
        if len(devices) != 1:
            raise Rejected(403, "forbidden")
        target = devices[0]["device_id"]
        mode = await policy.current(conn, identity.claims.login)
    call = {"tool": "browser.tab", "args": {}}
    if message:
        channel, alias, _, body = message.groups()
        binding = state.node_registry.bindings.get((target, "message.send", alias.lower()))
        if binding is None:
            raise Rejected(403, "policy_blocked")
        call = {"tool": "message.send", "args": {"channel": channel.lower(), "recipient": alias.lower(),
                "revision": binding.revision, "body": body, "subject": None}}
    payload = JobSubmitV2.model_validate({"request_id": request.request_id, "target_device_id": target,
                                         "intent": "/run-listed", "allowed_steps": [call]})
    job_store.entry_for(state, mode, request.query, target, payload.allowed_steps[0])
    return JobDraft(payload, monotonic() + 60)
