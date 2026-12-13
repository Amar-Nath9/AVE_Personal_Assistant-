"""Reuse a bounded local speech model in a killable subprocess."""

import asyncio
from struct import pack, unpack

from .voice_service import speech_limits, start_speech_process, stop_speech_process


class WarmSpeech:
    def __init__(self, root, operation):
        self.root = root
        self.operation = operation
        self.max_input, self.max_output, self.seconds = speech_limits(operation)
        self.process = None
        self.lock = asyncio.Lock()

    async def __aenter__(self):
        await self.prepare()
        return self

    async def __aexit__(self, *exc):
        await self.close()

    async def prepare(self):
        if self.process is not None and self.process.returncode is None:
            return
        self.process = await start_speech_process(self.root, self.operation, warm=True)
        try:
            async with asyncio.timeout(60):
                if await self.process.stdout.readexactly(4) != b"AVE1":
                    raise OSError("Speech warm-up failed")
        except BaseException:
            await self.close()
            raise

    async def close(self):
        process, self.process = self.process, None
        await stop_speech_process(process)

    async def infer(self, payload):
        if not 0 < len(payload) <= self.max_input:
            raise ValueError("Speech input exceeds bounds")
        async with self.lock:
            try:
                await self.prepare()
                async with asyncio.timeout(self.seconds):
                    self.process.stdin.write(pack(">I", len(payload)) + payload)
                    await self.process.stdin.drain()
                    size, = unpack(">I", await self.process.stdout.readexactly(4))
                    if size > self.max_output:
                        raise OSError("Speech output exceeds bounds")
                    return await self.process.stdout.readexactly(size)
            except asyncio.IncompleteReadError:
                await self.close()
                raise OSError("Speech child closed its stream") from None
            except BaseException:
                await self.close()
                raise
