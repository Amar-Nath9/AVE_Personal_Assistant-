from types import SimpleNamespace
from uuid import uuid4
from ave_hub import job_store

import pytest

from ave_hub.app_mcp import digest
from ave_hub.auth import Rejected
from ave_hub.operator_policy import Binding, NodeRegistry
from ave_hub.policy import require_review
from ave_shared.operator_v1 import PolicyView
from ave_shared.operator_v2 import MessageArgs, MessageSend


@pytest.mark.parametrize("mode", ["STRICT", "TRUSTED_AUTO"])
def test_exact_message_requires_review_in_both_modes(mode):
    target = uuid4()
    call = MessageSend(tool="message.send", args=MessageArgs(
        channel="sms", recipient="teja", revision="a"*64, body="Meeting finished", subject=None))
    exact = digest({"target": str(target), "channel": "sms", "recipient": "+12025550123",
                    "subject": None, "body": "Meeting finished"})
    binding = Binding(target=target, tool=call.tool, key="teja", resources={
        "channel": "sms", "destination": "+12025550123"}, revision="a"*64, trusted_messages=[exact])
    registry = NodeRegistry([binding])
    policy = PolicyView(action_mode=mode, privacy_mode="STRICT", version=1)
    assert require_review(policy, call.tool)
    assert registry.entry(policy, "/run-listed", target, call)["resolved_resources"]["destination"] == "+12025550123"
    with pytest.raises(Rejected):
        registry.entry(policy, "/run-listed", uuid4(), call)
    if mode == "TRUSTED_AUTO":
        changed = call.model_copy(update={"args": call.args.model_copy(update={"body": "Meeting moved"})})
        with pytest.raises(Rejected):
            registry.entry(policy, "/run-listed", target, changed)


def test_email_binding_must_match_connector_destination():
    target = uuid4()
    call = MessageSend(tool="message.send", args=MessageArgs(channel="email", recipient="sam",
        revision="a"*64, body="Meeting finished", subject="Schedule"))
    entry = Binding(target=target, tool=call.tool, key="sam",
                    resources={"channel": "email", "destination": "sam@example.test"},
                    revision="a"*64, trusted_messages=[])
    mode = PolicyView(action_mode="STRICT", privacy_mode="STRICT", version=1)
    connector = SimpleNamespace(origin="https://apps.test", visibility="private", fingerprint="b"*64,
                                resolve=lambda _: {"sam": "sam@example.test"})
    state = SimpleNamespace(node_registry=NodeRegistry([entry]), registry=SimpleNamespace(get=lambda *_: connector))
    result = job_store.entry_for(state, mode, "/run-listed", target, call)
    assert result["resolved_resources"]["destination"] == "sam@example.test"
    connector.resolve = lambda _: {"sam": "other@example.test"}
    with pytest.raises(Rejected):
        job_store.entry_for(state, mode, "/run-listed", target, call)
