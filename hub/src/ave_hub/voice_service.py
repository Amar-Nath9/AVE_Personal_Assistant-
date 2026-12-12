"""Bounded recorded voice notes and isolated CPU inference."""
import asyncio
import base64
from contextlib import aclosing
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import sys
import wave

from ave_shared.client import ChatRequest, VoiceNoteResponse, pcm_wave_rate
from .auth import Rejected
from .chat_service import check_evidence, stream

VOICE_SCOPES = {"client:voice", "knowledge:read"}
MAX_WAV = 960044


def validate_wav(body):
    if len(body) > MAX_WAV:
        raise Rejected(413, "too_large")
    try:
        if pcm_wave_rate(body) != 16000:
            raise TypeError("Invalid input rate")
    except TypeError:
        raise Rejected(415, "unsupported_media") from None
    except ValueError:
        raise Rejected(422, "invalid_body") from None
    if len(body) < 32044:
        raise Rejected(422, "invalid_body")
    return body


async def worker(settings, operation, payload):
    # The child receives only the audio or text, never authorization material.
    keep = {"PATH", "SYSTEMROOT", "WINDIR", "LD_LIBRARY_PATH", "TEMP", "TMP"}
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-m", __name__, operation, str(settings.speech_dir),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={key: value for key, value in os.environ.items() if key.upper() in keep},
    )
    try:
        async with asyncio.timeout(45 if operation == "stt" else 20):
            output, _ = await process.communicate(payload)
            if process.returncode or len(output) > (2048 if operation == "stt" else 1440044):
                raise OSError("Speech worker failed")
            return output
    finally:
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
            await process.wait()


async def answer(state, identity, request_id, body, spoken):
    if state.voice_slot.locked():
        raise Rejected(429, "busy")
    async with state.voice_slot:
        try:
            async with asyncio.timeout(120):
                transcript = (await state.voice_worker(state.settings, "stt", validate_wav(body))).decode().strip()
                if not transcript:
                    raise Rejected(422, "empty_transcript")
                if len(transcript) > 512:
                    raise Rejected(422, "limit_exceeded")
                await check_evidence(state.store, identity, VOICE_SCOPES, [])
                text, citations = [], []
                request = ChatRequest(request_id=request_id, query=transcript)
                async with aclosing(stream(state, identity, VOICE_SCOPES, request)) as chunks:
                    async for chunk, citations in chunks:
                        text.append(chunk.text)
                result = "".join(text)
                audio, tts = None, "omitted"
                if spoken:
                    tts = "unavailable"
                    try:
                        wav = await state.voice_worker(state.settings, "tts", result.encode())
                        if len(wav) <= 1440044 and pcm_wave_rate(wav) == 24000:
                            audio, tts = base64.b64encode(wav).decode(), "ready"
                    except (OSError, TimeoutError, TypeError, ValueError):
                        pass
                await check_evidence(state.store, identity, VOICE_SCOPES, citations)
                return VoiceNoteResponse(request_id=request_id, transcript=transcript, answer=result,
                                         citations=citations, audio_wav_b64=audio, tts_status=tts)
        except (OSError, TimeoutError, ValueError):
            raise Rejected(503, "unavailable") from None


def verify_assets(root, operation):
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    group = "whisper" if operation == "stt" else "kokoro"
    spec = manifest[group]
    if not spec["revision"]:
        raise ValueError("Missing pinned model revision")
    directory = root / group
    names = {path.relative_to(directory).as_posix() for path in directory.rglob("*") if path.is_file()}
    required = {"config.json", "model.bin", "tokenizer.json"} if operation == "stt" else {
        "kokoro-v1.0.onnx", "voices-v1.0.bin"}
    if not required.issubset(names) or names != set(spec["files"]):
        raise ValueError("Incomplete model manifest")
    for name in names:
        path = directory / name
        if not path.resolve().is_relative_to(directory.resolve()):
            raise ValueError("Model asset escapes its directory")
        with path.open("rb") as file:
            if hashlib.file_digest(file, "sha256").hexdigest() != spec["files"][name]:
                raise ValueError("Model checksum mismatch")
    return directory


def run_inference(operation, root, payload):
    import onnxruntime

    onnxruntime.disable_telemetry_events()
    directory = verify_assets(root, operation)
    if operation == "stt":
        import numpy as np
        from faster_whisper import WhisperModel

        if len(payload) > MAX_WAV or pcm_wave_rate(payload) != 16000:
            raise ValueError("Expected bounded 16 kHz PCM audio")
        samples = np.frombuffer(payload, dtype="<i2", offset=44).astype(np.float32)
        samples /= 32768.0

        threads = min(4, os.cpu_count() or 1)
        model = WhisperModel(str(directory), device="cpu", compute_type="int8",
                             local_files_only=True, cpu_threads=threads)
        segments, _ = model.transcribe(
            samples, language="en", beam_size=2, temperature=0.0, without_timestamps=True,
            condition_on_previous_text=False, max_new_tokens=128, vad_filter=True,
            vad_parameters={"threshold": 0.55, "min_speech_duration_ms": 160,
                            "min_silence_duration_ms": 400, "speech_pad_ms": 180},
        )
        text = ""
        for segment in segments:
            text = (text + " " + segment.text.strip()).strip()
            if len(text) > 512:
                return text[:513].encode()
        return text.encode()
    from kokoro_onnx import Kokoro

    model = Kokoro(str(directory / "kokoro-v1.0.onnx"), str(directory / "voices-v1.0.bin"))
    samples, rate = model.create(payload.decode(), voice="af_heart", speed=1.0, lang="en-us")
    if rate != 24000 or len(samples) > rate * 30:
        raise ValueError("Speech output exceeds WAV limits")
    file = BytesIO()
    with wave.open(file, "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        wav.writeframes((samples.clip(-1, 1) * 32767).astype("<i2").tobytes())
    return file.getvalue()


if __name__ == "__main__":
    operation, directory = sys.argv[1:]
    if operation not in {"stt", "tts"}:
        raise SystemExit(2)
    sys.stdout.buffer.write(run_inference(operation, Path(directory), sys.stdin.buffer.read(MAX_WAV)))
