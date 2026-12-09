import os
from pathlib import Path
import socket

import pytest

from ave_shared.embedding import Encoder


def test_private_topology():
    compose = (Path(__file__).resolve().parents[2] / "compose.yaml").read_text()
    qdrant = compose.split("  qdrant:\n", 1)[1].split("  ollama:", 1)[0]
    assert "networks: [hub-net]" in qdrant
    assert "ports:" not in qdrant
    assert "AVE_QDRANT_URL: http://qdrant:6333" in compose


@pytest.mark.deployment
def test_model_cache_offline(monkeypatch):
    directory = os.getenv("AVE_TEST_MODEL_DIR")
    if not directory:
        pytest.skip("Set AVE_TEST_MODEL_DIR to the pinned model files")

    def denied(*args, **kwargs):
        raise AssertionError("Offline model tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", denied)
    encoder = Encoder(directory)
    for method in (encoder.query, encoder.encode):
        dense, lexical = method("Deploy the watchdog observer")
        assert len(dense) == 384 and any(dense)
        assert lexical.indices
