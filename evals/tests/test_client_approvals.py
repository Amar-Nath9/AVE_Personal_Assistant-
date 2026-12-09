import asyncio

import pytest

from ave_hub import approval_store
from ave_shared.client import ApprovalDecision
from ave_hub.auth import authenticate
from conftest import DDL, headers
from uuid import uuid4


@pytest.mark.parametrize("choice", ["approve", "deny"])
async def test_single_terminal_audit(knowledge_env, choice):
    app, db, _, _, device = knowledge_env
    await db.execute(DDL.with_name("003_client_approvals.sql").read_text())
    scopes = ["approvals:write", "approvals:preview"]
    await db.execute("UPDATE devices SET scopes=$2 WHERE device_id=$1", device, scopes)
    from starlette.datastructures import Headers

    def identity():
        return authenticate(Headers(headers(knowledge_env, claims={"scopes": scopes})), app.state.settings,
                            int(app.state.clock()))

    store = app.state.store
    card = await approval_store.preview(store, identity(), device)
    decision = ApprovalDecision(**card.model_dump(include={"approval_id", "job_id", "target_device_id",
                                                          "approver_device_id", "action_sha256"}),
                                decision_id=uuid4(), decision=choice)
    first, retry = await asyncio.gather(*(approval_store.decide(store, identity(), card.approval_id, decision)
                                          for _ in range(2)))
    assert first == retry
    assert first.card.state == choice + "d" if choice == "approve" else first.card.state == "denied"
    assert await db.fetchval("SELECT count(*) FROM audit_logs WHERE approval_id=$1 AND decision_id IS NOT NULL",
                             card.approval_id) == 1


async def test_expired_decision_commits_audit_once(client_env):
    from ave_hub.auth import Rejected
    from starlette.datastructures import Headers

    app, db, _, _, device = client_env
    store = app.state.store

    def identity():
        claims = {"scopes": ["approvals:preview", "approvals:write"]}
        return authenticate(Headers(headers(client_env, claims=claims)), app.state.settings, int(app.state.clock()))

    card = await approval_store.preview(store, identity(), device)
    await db.execute("""
        UPDATE client_approvals SET created_at=expires_at-interval '120 seconds',
            expires_at=expires_at-interval '60 seconds' WHERE approval_id=$1
        """, card.approval_id)
    decision = ApprovalDecision(**card.model_dump(include=approval_store.BINDING),
                                decision_id=uuid4(), decision="approve")
    with pytest.raises(Rejected) as rejected:
        await approval_store.decide(store, identity(), card.approval_id, decision)
    assert rejected.value.status == 410
    await approval_store.sweep(store.pool)
    assert await db.fetchval("SELECT state FROM client_approvals WHERE approval_id=$1", card.approval_id) == "expired"
    assert await db.fetchval("SELECT count(*) FROM audit_logs WHERE approval_id=$1 AND event='approval.expire'",
                            card.approval_id) == 1
