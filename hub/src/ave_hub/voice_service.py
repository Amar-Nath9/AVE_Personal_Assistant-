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
from struct import pack, unpack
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


def speech_limits(operation):
    if operation == "stt":
        return MAX_WAV, 2048, 45
    if operation == "tts":
        return 16384, 1440044, 20
    raise ValueError("Unknown speech operation")


async def start_speech_process(root, operation, *, warm=False):
    # Only bounded content is sent over the child process's standard streams.
    keep = {"PATH", "SYSTEMROOT", "WINDIR", "LD_LIBRARY_PATH", "TEMP", "TMP"}
    return await asyncio.create_subprocess_exec(
        sys.executable, "-I", "-m", __name__, operation, str(root), *(("warm",) if warm else ()),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        env={key: value for key, value in os.environ.items() if key.upper() in keep},
    )


async def stop_speech_process(process):
    if process is not None and process.returncode is None:
        try:
            process.kill()
        except ProcessLookupError:
            pass
        await process.wait()


async def worker(settings, operation, payload):
    max_input, max_output, seconds = speech_limits(operation)
    if not 0 < len(payload) <= max_input:
        raise ValueError("Speech input exceeds bounds")
    process = await start_speech_process(settings.speech_dir, operation)
    try:
        async with asyncio.timeout(seconds):
            output, _ = await process.communicate(payload)
            if process.returncode or len(output) > max_output:
                raise OSError("Speech worker failed")
            return output
    finally:
        await stop_speech_process(process)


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


def load_inference(operation, root):
    import onnxruntime

    onnxruntime.disable_telemetry_events()
    directory = verify_assets(root, operation)
    if operation == "stt":
        import numpy as np
        from faster_whisper import WhisperModel

        threads = min(4, os.cpu_count() or 1)
        model = WhisperModel(str(directory), device="cpu", compute_type="int8",
                             local_files_only=True, cpu_threads=threads)
        def transcribe(payload):
            if len(payload) > MAX_WAV or pcm_wave_rate(payload) != 16000:
                raise ValueError("Expected bounded 16 kHz PCM audio")
            samples = np.frombuffer(payload, dtype="<i2", offset=44).astype(np.float32)
            samples /= 32768.0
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
        return transcribe

    from kokoro_onnx import Kokoro

    model = Kokoro(str(directory / "kokoro-v1.0.onnx"), str(directory / "voices-v1.0.bin"))
    def synthesize(payload):
        samples, rate = model.create(payload.decode(), voice="af_heart", speed=1.0, lang="en-us")
        if rate != 24000 or len(samples) > rate * 30:
            raise ValueError("Speech output exceeds WAV limits")
        file = BytesIO()
        with wave.open(file, "wb") as wav:
            wav.setparams((1, 2, rate, 0, "NONE", "not compressed"))
            wav.writeframes((samples.clip(-1, 1) * 32767).astype("<i2").tobytes())
        return file.getvalue()
    return synthesize


def run_inference(operation, root, payload):
    return load_inference(operation, root)(payload)


def serve_speech(operation, root):
    max_input, max_output, _ = speech_limits(operation)
    infer = load_inference(operation, root)
    source, sink = sys.stdin.buffer, sys.stdout.buffer
    sink.write(b"AVE1")
    sink.flush()
    while header := source.read(4):
        if len(header) != 4:
            break
        size, = unpack(">I", header)
        if not 0 < size <= max_input:
            raise ValueError("Speech input exceeds bounds")
        payload = source.read(size)
        if len(payload) != size:
            break
        result = infer(payload)
        if len(result) > max_output:
            raise ValueError("Speech output exceeds bounds")
        sink.write(pack(">I", len(result)) + result)
        sink.flush()


if __name__ == "__main__":
    operation, directory, *mode = sys.argv[1:]
    max_input, _, _ = speech_limits(operation)
    if mode == ["warm"]:
        serve_speech(operation, Path(directory))
    elif not mode:
        payload = sys.stdin.buffer.read(max_input + 1)
        if not 0 < len(payload) <= max_input:
            raise ValueError("Speech input exceeds bounds")
        sys.stdout.buffer.write(run_inference(operation, Path(directory), payload))
    else:
        raise SystemExit(2)
