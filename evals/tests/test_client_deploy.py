"""Opt-in private tailnet smoke coverage against an enrolled test client."""
import os
import time
from uuid import uuid4

import pytest
from websockets.asyncio.client import connect

from test_client_ws import receive


@pytest.mark.deployment
async def test_private_roundtrip():
    origin = os.getenv("AVE_TEST_CLIENT_ORIGIN")
    token = os.getenv("AVE_TEST_CLIENT_TOKEN")
    if not origin or not token:
        pytest.skip("Requires AVE_TEST_CLIENT_ORIGIN and an enrolled AVE_TEST_CLIENT_TOKEN")
    headers = {"Authorization": "Bearer " + token, "X-Request-Nonce": str(uuid4()),
               "X-Request-Timestamp": str(int(time.time()))}
    async with connect(origin.rstrip("/").replace("https://", "wss://", 1) + "/v1/client/ws",
                       additional_headers=headers) as ws:
        assert (await receive(ws))["type"] == "ready"
        assert (await receive(ws))["type"] == "devices.snapshot"


@pytest.mark.deployment
async def test_offline_voice_smoke():
    from importlib.util import find_spec
    from pathlib import Path

    from ave_hub.voice_service import worker
    from ave_shared.client import pcm_wave_rate
    from test_client_voice import wave

    assets = os.getenv("AVE_TEST_SPEECH_DIR")
    if not assets or any(find_spec(module) is None for module in ("faster_whisper", "kokoro_onnx")):
        pytest.skip("Requires the optional voice extra and provisioned AVE_TEST_SPEECH_DIR")
    # A separately scoped settings stub carries only the model path to the worker.
    from types import SimpleNamespace

    settings = SimpleNamespace(speech_dir=Path(assets))
    transcript = await worker(settings, "stt", wave())
    assert isinstance(transcript.decode("utf-8"), str)
    audio = await worker(settings, "tts", b"AVE voice smoke test.")
    assert len(audio) <= 1440044 and pcm_wave_rate(audio) == 24000
