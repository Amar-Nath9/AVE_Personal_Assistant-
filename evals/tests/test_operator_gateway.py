from datetime import timedelta
from uuid import uuid4

import httpx
import pytest

from ave_hub.job_worker import run_once
from ave_hub.operator_policy import Binding, NodeRegistry
from ave_shared.operator_v2 import MessageResult, Result
from conftest import DDL, headers


async def test_only_reviewed_message_is_dispatched_and_handoff_is_durable(operator_env):
    app, db, _, _, requester = operator_env
    await db.execute(DDL.with_name("005_device_operator.sql").read_text(encoding="utf-8"))
    target = uuid4()
    await db.execute("""
        INSERT INTO devices(device_id,login,name,os,scopes)
        SELECT $1,login,'Phone','android',ARRAY['node:connect','node:execute','node:heartbeat']
        FROM devices WHERE device_id=$2
    """, target, requester)
    app.state.node_registry = NodeRegistry([Binding(
        target=target, tool="message.send", key="sam", revision="a"*64,
        resources={"channel": "sms", "destination": "+12025550123"}, trusted_messages=[],
    )])
    calls = []

    async def exchange(state, device, frame, tool, timeout):
        assert device == target and tool == "message.send"
        assert await db.fetchval("SELECT phase FROM job_steps WHERE effect_id=$1", frame.payload.effect_id) == "reserved"
        calls.append(frame.payload)
        return Result(effect_id=frame.payload.effect_id, digest=frame.payload.digest, status="ok",
                      data=MessageResult(tool=tool, outcome="handed_off"))

    app.state.executor_gateway.exchange = exchange
    scopes = ["jobs:read", "jobs:write", "approvals:write"]

    def auth(version=2):
        return headers(operator_env, claims={"scopes": scopes}) | {"X-AVE-Contract": f"operator_v{version}"}

    body = {"request_id": str(uuid4()), "target_device_id": str(target), "intent": "/run-listed",
            "allowed_steps": [{"tool": "message.send", "args": {
                "channel": "sms", "recipient": "sam", "revision": "a"*64, "body": "Meeting finished", "subject": None,
            }}]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/jobs", json=body, headers=auth())
        assert response.status_code == 202, response.text
        assert await run_once(app.state)
        assert not calls
        card = await db.fetchrow("SELECT * FROM client_approvals WHERE action='message.send'")
        assert card["expires_at"] - card["created_at"] == timedelta(seconds=60)
        decision = {key: str(card[key]) for key in ("approval_id", "job_id", "target_device_id",
                                                   "approver_device_id", "action_sha256")}
        decision.update(decision_id=str(uuid4()), decision="approve")
        path = f"/v1/approvals/{card['approval_id']}/decide"
        assert (await client.post(path, json=decision, headers=auth(1))).status_code == 403
        approved = await client.post(path, json=decision, headers=auth())
        assert approved.status_code == 200, approved.text
        assert approved.json()["card"]["resolved_resources"]["destination"] == "+12025550123"
        assert await run_once(app.state)
        assert len(calls) == 1
        job = await client.get(f"/v1/jobs/{card['job_id']}", headers=auth())
        assert job.json()["state"] == "completed"
        assert job.json()["results"] == [{"step_no": 0, "summary": "handed_off"}]
        assert await db.fetchval("SELECT count(*) FROM audit_logs WHERE event='approval.approve'") == 1
