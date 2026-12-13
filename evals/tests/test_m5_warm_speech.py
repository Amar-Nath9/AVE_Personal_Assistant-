import asyncio
from pathlib import Path
import sys

import pytest


async def test_speech_child_is_reused_and_replaced_after_cancellation(monkeypatch):
    from ave_hub import warm_speech

    script = """
import struct, sys, time
input_stream, output = sys.stdin.buffer, sys.stdout.buffer
output.write(b"AVE1")
output.flush()
while header := input_stream.read(4):
    size, = struct.unpack(">I", header)
    payload = input_stream.read(size)
    if payload == b"block":
        time.sleep(30)
    output.write(struct.pack(">I", len(payload)) + payload)
    output.flush()
"""
    children = []

    async def start(*args, **kwargs):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-c", script, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
        )
        children.append(process)
        return process

    monkeypatch.setattr(warm_speech, "start_speech_process", start)
    async with warm_speech.WarmSpeech(Path("unused"), "stt") as model:
        assert await model.infer(b"first") == b"first"
        assert await model.infer(b"second") == b"second"
        assert len(children) == 1
        task = asyncio.create_task(model.infer(b"block"))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert children[0].returncode is not None
        assert await model.infer(b"next") == b"next"
        assert len(children) == 2
    assert all(process.returncode is not None for process in children)
