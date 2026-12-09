import pytest

from ave_hub.auth import Rejected
from ave_hub.policy import check_text


@pytest.mark.parametrize("text", [
    "Make a bank transfer", "pay by UPI", "upi://pay",
    "Transfer money", "brokerage trade", "Export credentials",
    "api_key=fixture-secret", "https://sub.bank.test",
])
def test_deny_has_no_mode_override(text):
    with pytest.raises(Rejected) as error:
        check_text(text)
    assert (error.value.status, error.value.code) == (403, "policy_blocked")


@pytest.mark.parametrize("mode", ["STRICT", "TRUSTED_AUTO"])
async def test_financial_intent_blocked_over_http_in_both_modes(operator_env, mode):
    from uuid import uuid4

    import httpx
    from conftest import headers
    from test_job_gateway import FakeRegistry, OPERATOR

    app, db, _, _, device = operator_env
    app.state.registry = FakeRegistry(device)

    def auth():
        return headers(operator_env, claims={"scopes": sorted(OPERATOR)})

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        admitted = {"action_mode": mode, "privacy_mode": "ALLOW_CLOUD", "expected_version": 0}
        changed = await client.put("/v1/policy", headers=auth(), json=admitted)
        assert changed.json()["version"] == 1
        stale = await client.put("/v1/policy", headers=auth(), json=admitted)
        assert stale.status_code == 409
        result = await client.post("/v1/jobs", headers=auth(), json={
            "request_id": str(uuid4()), "target_device_id": str(device), "intent": "Make a UPI payment",
            "allowed_steps": [{"tool": "email.send", "args": {"to": "friend", "subject": "Hello", "text": "Hi"}}],
        })
    assert result.status_code == 403 and result.json() == {"error": "policy_blocked"}
    assert await db.fetchval("SELECT count(*) FROM agent_jobs") == 0
    assert await db.fetchval("SELECT count(*) FROM client_approvals") == 0
    assert await db.fetchval("SELECT count(*) FROM audit_logs WHERE event='policy.block'") == 1
