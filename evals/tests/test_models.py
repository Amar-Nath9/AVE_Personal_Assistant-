import json
from uuid import uuid4

import pytest
from pydantic import TypeAdapter, ValidationError

from ave_shared import models

ID = str(uuid4())
TIME = "2026-12-08T12:00:00Z"
CAPS = dict(cpu_cores=4, memory_bytes=1024, tools=["test"])
HB = dict(device_id=ID, os="linux", status="online", capabilities=CAPS)
EXAMPLES = {
    "DeviceOS": "linux", "DeviceStatus": "offline", "NodeCapabilities": CAPS,
    "NodeHeartbeat": HB,
    "DeviceClaims": dict(iss="ave-hub", aud="ave-api", sub=ID, login="owner@example.test",
                         scopes=["node:connect"], iat=1, nbf=1, exp=2, jti=ID),
    "UnifiedMessage": dict(message_id=ID, session_id=ID, source_device_id=ID, sent_at=TIME, text="Hello"),
    "ApprovalCallback": dict(approval_id=ID, job_id=ID, target_device_id=ID, approver_device_id=ID,
                             decision="approve", action_sha256="a"*64, decided_at=TIME),
    "AuditRecord": dict(audit_id=ID, recorded_at=TIME, request_id=ID, device_id=ID,
                        event="ws.open", status="online"),
    "DeviceView": HB | dict(name="Laptop", last_seen_at=TIME),
}


@pytest.mark.parametrize("name", EXAMPLES)
def test_valid_json(name):
    adapter = TypeAdapter(getattr(models, name))
    value = adapter.validate_json(json.dumps(EXAMPLES[name]), strict=True)
    assert json.loads(adapter.dump_json(value)) == EXAMPLES[name]


@pytest.mark.parametrize(("name", "changes"), [
    ("NodeHeartbeat", {"extra": 1}), ("NodeCapabilities", {"cpu_cores": "4"}),
    ("UnifiedMessage", {"sent_at": "2026-12-08T12:00:00"}),
    ("ApprovalCallback", {"action_sha256": "bad"}), ("NodeHeartbeat", {"status": "offline"}),
    ("NodeCapabilities", {"tools": ["same", "same"]}),
], ids=["unknown_field","coerced_int","naive_time","bad_digest","offline_heartbeat","duplicate_tool"])
def test_strict_boundary(name, changes):
    with pytest.raises(ValidationError):
        TypeAdapter(getattr(models, name)).validate_json(json.dumps(EXAMPLES[name] | changes), strict=True)
