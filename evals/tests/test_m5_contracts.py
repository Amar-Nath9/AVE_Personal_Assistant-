import json
from pathlib import Path

import pytest

from ave_shared.duplex import MODELS, parse_wire, schema

FIXTURES = Path(__file__).resolve().parents[2] / "shared/contracts/duplex_v1"


def test_duplex_fixtures_round_trip():
    examples = json.loads((FIXTURES / "examples.json").read_text())
    assert set(examples["valid"]) == set(MODELS)
    for name, frames in examples["valid"].items():
        for frame in frames:
            validated = parse_wire(MODELS[name], json.dumps(frame).encode())
            assert validated.model_dump(mode="json", exclude_unset=True) == frame
    for case in examples["invalid"]:
        with pytest.raises(ValueError):
            parse_wire(MODELS[case["model"]], case["json"].encode())
    assert schema() == json.loads((FIXTURES / "schema.json").read_text())


@pytest.mark.parametrize("body", [b"\xff", b"{}" + b" " * 8192, b'{"v":1,"v":1}'])
def test_duplex_rejects_invalid_json(body):
    with pytest.raises(ValueError):
        parse_wire(MODELS["VoiceOpen"], body)
