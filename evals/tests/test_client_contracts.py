import json
from pathlib import Path

import pytest

from ave_shared import client

ROOT = Path(__file__).resolve().parents[2] / "shared/contracts/client_v1"
EXAMPLES = json.loads((ROOT / "examples.json").read_text())


@pytest.mark.parametrize("case", EXAMPLES, ids=lambda row: row["model"])
def test_roundtrip(case):
    model = client.MODELS[case["model"]]
    if not case["valid"]:
        with pytest.raises(ValueError):
            client.decode(model, case["raw"])
        return
    value = client.decode(model, case["raw"])
    assert value.model_dump(mode="json") == json.loads(case["raw"])


def test_schema():
    assert client.schema() == json.loads((ROOT / "schema.json").read_text())
