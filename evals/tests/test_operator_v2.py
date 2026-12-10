from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from uuid import uuid4

import pytest

from ave_shared.client import decode
from ave_shared.operator_v2 import ClipboardEnvelope, JobSubmitV2
from ave_hub.operator_policy import check_surface
from ave_hub.auth import Rejected


def test_shared_examples_match_python():
    root = Path(__file__).resolve().parents[2] / "shared/contracts/operator_v2"
    for entry in json.loads((root / "examples.json").read_bytes()):
        raw = json.dumps(entry["value"])
        if entry["valid"]:
            model = decode(JobSubmitV2, raw)
            assert model.model_dump(mode="json") == entry["value"]
        else:
            with pytest.raises(ValueError):
                decode(JobSubmitV2, raw)


def job(step):
    return {"request_id": str(uuid4()), "target_device_id": str(uuid4()),
            "intent": "/run-listed", "allowed_steps": [step]}


@pytest.mark.parametrize("channel,subject", [("sms", None), ("whatsapp", None), ("email", "Meeting")])
def test_one_recipient_message(channel, subject):
    body = job({"tool": "message.send", "args": {"channel": channel, "recipient": "sam",
                "revision": "a" * 64, "body": "Meeting finished", "subject": subject}})
    assert JobSubmitV2.model_validate_json(json.dumps(body)).allowed_steps[0].args.recipient == "sam"
    body["allowed_steps"][0]["args"]["recipient"] = ["sam", "jo"]
    with pytest.raises(ValueError):
        JobSubmitV2.model_validate_json(json.dumps(body))


@pytest.mark.parametrize("surface", ["https://pay.example", "https://shop.example/checkout",
                                     "credential-manager", "ba%6eking.example", "UPI"])
def test_protected_surfaces(surface):
    with pytest.raises(Rejected, match="policy_blocked"):
        check_surface(surface)


def test_clipboard_expiry_and_duplicate_fields():
    now = datetime.now(timezone.utc)
    base = dict(v=1, id=uuid4(), key_id=uuid4(), src=uuid4(), dst=uuid4(), seq=1,
                issued_at=now, expires_at=now+timedelta(seconds=30), ciphertext="A"*22)
    valid = ClipboardEnvelope(**base)
    assert decode(ClipboardEnvelope, valid.model_dump_json()) == valid
    with pytest.raises(ValueError):
        decode(ClipboardEnvelope, valid.model_dump_json().replace('{"v":1', '{"v":1,"v":1'))
    with pytest.raises(ValueError):
        ClipboardEnvelope(**(base | {"expires_at": now+timedelta(seconds=31)}))
