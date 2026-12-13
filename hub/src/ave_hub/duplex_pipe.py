"""A length-delimited private channel shared by the Hub and speech worker."""
import asyncio
import json
import re

from opentelemetry import propagate
from pathlib import Path
from struct import pack, unpack

from ave_shared.client import decode

SOCKET = Path("/run/ave-duplex/worker.sock")
LIMIT = 16384


class Pipe:
    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer
        self.send_lock = asyncio.Lock()
        self.received = self.sent = 0
        self.parent = None

    async def send(self, frame_type, /, **payload):
        async with self.send_lock:
            seq = self.sent + 1
            frame = {"v": 1, "seq": seq, "type": frame_type, "payload": payload}
            carrier = {}
            propagate.inject(carrier)
            if "traceparent" in carrier:
                frame["traceparent"] = carrier["traceparent"]
            data = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode()
            if len(data) > LIMIT:
                raise ValueError("Worker frame exceeds bounds")
            self.writer.write(pack(">I", len(data)) + data)
            async with asyncio.timeout(2):
                await self.writer.drain()
            self.sent = seq

    async def read(self):
        header = await self.reader.readexactly(4)
        size, = unpack(">I", header)
        if not 1 <= size <= LIMIT:
            raise ValueError("Invalid worker frame length")
        value = decode(dict[str, object], (await self.reader.readexactly(size)).decode())
        traceparent = value.pop("traceparent", None)
        if traceparent is not None and (not isinstance(traceparent, str) or
                not re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-[0-9a-f]{2}", traceparent)):
            raise ValueError("Invalid trace context")
        self.parent = propagate.extract({"traceparent": traceparent}) if traceparent else None
        if (set(value) != {"v", "seq", "type", "payload"} or type(value["v"]) is not int
                or value["v"] != 1 or type(value["seq"]) is not int or value["seq"] != self.received + 1
                or not isinstance(value["type"], str) or not isinstance(value["payload"], dict)):
            raise ValueError("Invalid worker frame")
        self.received += 1
        return value["type"], value["payload"]

    async def close(self):
        self.writer.close()
        try:
            async with asyncio.timeout(2):
                await self.writer.wait_closed()
        except (OSError, TimeoutError):
            pass
