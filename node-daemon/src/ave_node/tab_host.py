"""Native messages from an explicitly selected tab in the private AVE profile."""
import asyncio
import hmac
import json
import os
import re
import socket
import struct
import sys
import time

from ave_shared.client import decode
from .browser_mcp import DENY, eligible_url


def selected_context(url, title, selection, pages):
    eligible_url(url)
    page = next((alias for alias, value in pages.items() if value == url), None)
    if page is None or not all(isinstance(value, str) for value in (title, selection)):
        raise ValueError("Tab is outside the catalog")
    if len(title) > 160 or len(selection) > 512 or DENY.search(title + " " + selection):
        raise ValueError("Sensitive tab context")
    if any(ord(char) < 32 and char not in "\n\t" for char in title + selection):
        raise ValueError("Invalid tab context")
    return {"page": page, "url": url, "title": title, "selection": selection}


def receive(stream):
    header = stream.read(4)
    if not header:
        return None
    if len(header) != 4:
        raise ValueError("Truncated native frame")
    size, = struct.unpack("<I", header)
    if size not in range(1, 4097):
        raise ValueError("Oversized native frame")
    raw = stream.read(size)
    if len(raw) != size:
        raise ValueError("Truncated native frame")
    return decode(dict[str, object], raw)


class TabMailbox:
    def __init__(self, pages, token):
        self.pages, self.token = pages, token
        self.current = None
        self.writer = None

    def accept(self, frame):
        if frame == {"kind": "clear"}:
            self.current = None
            return
        if set(frame) != {"kind", "url", "title", "selection", "marker"} or frame["kind"] != "select":
            raise ValueError("Invalid selection")
        if not isinstance(frame["marker"], str) or not re.fullmatch("[0-9a-f]{64}", frame["marker"]):
            raise ValueError("Missing page challenge")
        data = selected_context(frame["url"], frame["title"], frame["selection"], self.pages)
        data.update(marker=frame["marker"], expires=time.monotonic() + 60)
        self.current = data

    async def handle(self, reader, writer):
        try:
            async with asyncio.timeout(2):
                key = (await reader.readline()).rstrip(b"\n")
            if not hmac.compare_digest(key, self.token.encode()) or self.writer is not None:
                return
            self.writer = writer
            while True:
                try:
                    async with asyncio.timeout(60):
                        raw = await reader.readline()
                except TimeoutError:
                    break
                if not raw or len(raw) > 4096:
                    break
                try:
                    self.accept(decode(dict[str, object], raw))
                    result = b'{"ok":true}\n'
                except (ValueError, TypeError):
                    self.current = None
                    result = b'{"ok":false}\n'
                writer.write(result)
                await writer.drain()
        except (ValueError, OSError, TimeoutError):
            pass
        finally:
            if self.writer is writer:
                self.writer = self.current = None
            writer.close()
            await writer.wait_closed()



def main():
    port, token, origin = os.environ["AVE_TAB_SESSION"].split(",", 2)
    if len(sys.argv) < 2 or sys.argv[1] != origin:
        return
    with socket.create_connection(("127.0.0.1", int(port)), timeout=3) as channel, channel.makefile("rb") as replies:
        channel.sendall(token.encode() + b"\n")
        while (frame := receive(sys.stdin.buffer)) is not None:
            channel.sendall(json.dumps(frame, separators=(",", ":")).encode() + b"\n")
            reply = replies.readline(256).rstrip(b"\n")
            if not reply:
                return
            sys.stdout.buffer.write(struct.pack("<I", len(reply)) + reply)
            sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
