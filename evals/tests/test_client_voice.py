import struct

import pytest

from ave_hub.auth import Rejected
from ave_hub.voice_service import validate_wav


def wave(size=32000, channels=1):
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", size+36, b"WAVE", b"fmt ",
                       16, 1, channels, 16000, channels*32000, channels*2, 16, b"data", size) + bytes(size)


@pytest.mark.parametrize("body,status", [(wave(), None), (wave(channels=2), 415),
                                        (wave(10), 422), (b"broken", 422)], ids=["valid","stereo","short","bad_header"])
def test_voice_input(body, status):
    if status is None:
        assert validate_wav(body) == body
    else:
        with pytest.raises(Rejected) as error:
            validate_wav(body)
        assert error.value.status == status


@pytest.mark.parametrize("outcome", ["text_only", "spoken", "tts_error", "empty", "overlong", "wrong_scope"])
async def test_mocked_pipeline(client_env, client, outcome):
    from dataclasses import replace
    from uuid import uuid4
    from conftest import headers

    app, _, _, _, _ = client_env
    app.state.settings = replace(app.state.settings, voice_enabled=True)
    audio = struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 38, b"WAVE", b"fmt ",
                        16, 1, 1, 24000, 48000, 2, 16, b"data", 2) + bytes(2)

    async def speech(_, operation, payload):
        if operation == "stt":
            assert payload == wave()
            return {"empty": b"", "overlong": b"x"*513}.get(outcome, b"search notes")
        if outcome == "tts_error":
            raise OSError
        assert payload == b"No indexed evidence found."
        return audio

    app.state.voice_worker = speech
    scopes = ["client:voice", "knowledge:read"] if outcome != "wrong_scope" else ["client:voice"]
    response = await client.post("/v1/client/voice", params={
        "spoken_reply": str(outcome in {"spoken", "tts_error"}).lower()},
        content=wave(), headers=headers(client_env, claims={"scopes": scopes}) | {
            "Content-Type": "audio/wav", "X-Request-ID": str(uuid4())})
    if outcome in {"empty", "overlong", "wrong_scope"}:
        assert response.status_code == (403 if outcome == "wrong_scope" else 422)
    else:
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["transcript"] == "search notes"
        assert payload["tts_status"] == {"text_only": "omitted", "spoken": "ready", "tts_error": "unavailable"}[outcome]
