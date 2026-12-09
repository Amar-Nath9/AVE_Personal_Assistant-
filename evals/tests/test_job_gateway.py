from uuid import uuid4

import httpx
import pytest
from websockets.asyncio.client import connect

from ave_hub.app_mcp import Applied, Binding, Registry
from ave_hub.client_gateway import CHAT_SCOPES
from ave_hub.job_worker import run_once
from conftest import headers
from test_client_ws import receive
from test_ws import gateway

OPERATOR = CHAT_SCOPES | {"jobs:read", "jobs:write", "policy:read", "policy:write", "approvals:write"}


class FakeRegistry(Registry):
    def __init__(self, device):
        aliases = {"friend": "friend@people.test", "work": "personal-calendar", "meet": "morning-event"}
        super().__init__([Binding(tool=tool, target_device_id=device, origin="https://apps.test",
                                  mcp_path="/mcp", address="10.0.0.5", account_id="owner",
                                  credential_file="fixture", visibility="private", allowed_aliases=aliases,
                                  script_sha256=None)
                          for tool in ("email.send", "calendar.update")])
        self.receipts = {}
        self.lost_response = True

    async def apply(self, binding, call, resources, metadata):
        assert metadata["effect_id"] not in self.receipts
        self.receipts[metadata["effect_id"]] = Applied.model_validate_json(
            '{"effect_id":"' + metadata["effect_id"] + '","receipt_id":"fixture","state":"applied"}')
        if self.lost_response:
            self.lost_response = False
            raise TimeoutError
        return self.receipts[metadata["effect_id"]], "Applied"

    async def lookup(self, binding, effect_id):
        return self.receipts[str(effect_id)]


async def test_operator_scope_is_required(operator_env):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=operator_env[0]), base_url="http://test") as client:
        response = await client.get("/v1/policy", headers=headers(operator_env))
    assert response.status_code == 403


async def test_detached_two_step_approval_receipts_and_notice(operator_env):
    app, db, _, _, device = operator_env
    registry = FakeRegistry(device)
    app.state.registry = registry

    def auth():
        return headers(operator_env, claims={"scopes": sorted(OPERATOR)})

    async def until(ws, action):
        for _ in range(6):
            frame = await receive(ws)
            if frame["type"] == action:
                return frame["payload"]
        pytest.fail("Expected WebSocket frame " + action)

    request = {"request_id": str(uuid4()), "target_device_id": str(device), "intent": "/run-listed",
               "allowed_steps": [
                   {"tool": "email.send", "args": {"to": "friend", "subject": "Hello", "text": "See you soon"}},
                   {"tool": "calendar.update", "args": {"calendar": "work", "event": "meet", "title": "Meet",
                                                        "start": "2026-12-10T09:00:00Z",
                                                        "end": "2026-12-10T10:00:00Z"}},
               ]}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post("/v1/jobs", headers=auth(), json=request)
        assert response.status_code == 202, response.text
        job = response.json()["job_id"]
        assert (await client.post("/v1/jobs", headers=auth(), json=request)).status_code == 200
        conflict = await client.post("/v1/jobs", headers=auth(), json=request | {"intent": "different"})
        assert conflict.status_code == 409
        await run_once(app.state)
        assert not registry.receipts
        async with gateway(app) as node:
            url = node.replace("/v1/nodes/ws", "/v1/client/ws")
            digests = []
            for step in range(2):
                async with connect(url, additional_headers=auth(), subprotocols=["ave.operator.v1"]) as ws:
                    assert ws.subprotocol == "ave.operator.v1"
                    card = await until(ws, "approval.card")
                    assert card["step_no"] == step
                    assert card["details"] == request["allowed_steps"][step]
                    digests.append(card["action_sha256"])
                decision = {key: card[key] for key in ("approval_id", "job_id", "target_device_id",
                                                      "approver_device_id", "action_sha256")}
                decision.update(decision_id=str(uuid4()), decision="approve")
                path = f"/v1/approvals/{card['approval_id']}/decide"
                legacy = await client.post(path, headers=auth(), json=decision)
                assert legacy.status_code == 403
                forged = await client.post(path, headers=auth() | {"X-AVE-Contract": "operator_v1"},
                                           json=decision | {"action_sha256": "0" * 64})
                assert forged.status_code == 409
                got = await client.post(path, headers=auth() | {"X-AVE-Contract": "operator_v1"}, json=decision)
                assert got.status_code == 200, got.text
                repeat = await client.post(path, headers=auth() | {"X-AVE-Contract": "operator_v1"}, json=decision)
                assert repeat.json() == got.json()
                assert await run_once(app.state)
                if step == 0:
                    await db.execute("UPDATE agent_jobs SET lease_until=clock_timestamp() WHERE lease_id IS NOT NULL")
                    assert await run_once(app.state)
                    assert await run_once(app.state)
            assert digests[0] != digests[1]
            assert len(registry.receipts) == 2
            async with connect(url, additional_headers=auth(), subprotocols=["ave.operator.v1"]) as ws:
                notice = await until(ws, "job.terminal")
                assert notice["job_id"] == job and notice["state"] == "completed"
                ack = await client.post(f"/v1/jobs/{job}/ack", headers=auth(), json={"job_id": job})
                assert ack.status_code == 204
            async with connect(url, additional_headers=auth(), subprotocols=["ave.operator.v1"]) as ws:
                for _ in range(2):
                    assert (await receive(ws))["type"] != "job.terminal"
                assert await db.fetchval("SELECT count(*) FROM audit_logs WHERE event='approval.approve'") == 2
