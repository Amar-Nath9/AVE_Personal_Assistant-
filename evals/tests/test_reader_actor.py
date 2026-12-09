from pydantic import ValidationError
import pytest
from uuid import uuid4

from ave_hub.actor import restrict
from ave_hub.auth import Rejected
from ave_shared.client import decode
from ave_shared.operator_v1 import JobSubmit


def job(steps):
    import json

    return decode(JobSubmit, json.dumps({
        "request_id": str(uuid4()), "target_device_id": str(uuid4()),
        "intent": "/run-listed", "allowed_steps": steps,
    }))


def test_actor_cannot_change_recipient_or_repeat_action():
    approved = job([{"tool": "email.send", "args": {"to": "alex", "subject": "Hi", "text": "Hello"}}])
    other = job([{"tool": "email.send", "args": {"to": "mallory", "subject": "Hi", "text": "Hello"}}])
    with pytest.raises(Rejected):
        restrict(approved, other.allowed_steps)
    with pytest.raises(Rejected):
        restrict(approved, approved.allowed_steps * 2)


def test_schema_rejects_dispatch_extensions():
    with pytest.raises(ValidationError):
        job([{"tool": "web.search", "args": {"query": "cats", "url": "https://public.test"}}])
