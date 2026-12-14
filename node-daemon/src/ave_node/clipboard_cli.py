"""Explicit one-phrase clipboard handoff for an interactive Windows node."""
import argparse
import asyncio
import base64
from datetime import datetime, timezone
from getpass import getpass
from pathlib import Path
import sys
from urllib.parse import urlsplit
from uuid import UUID

import httpx

from ave_shared.client import decode
from ave_shared.operator_v2 import ClipboardEnvelope
from .client import NodeClient
from .clipboard import ClipboardPair


async def transfer(config):
    if sys.platform != "win32" or not sys.stdin.isatty():
        raise ValueError("Interactive Windows session required")
    gateway = urlsplit(config.gateway)
    if not (gateway.hostname or "").endswith(".ts.net"):
        raise ValueError("Private tailnet gateway required")
    import win32clipboard
    import win32gui
    import win32con

    if not win32gui.GetForegroundWindow():
        raise ValueError("Interactive Windows session required")
    node = NodeClient(config.gateway, config.token_file, None)
    key = getpass("Directional key (URL-safe Base64): ")
    raw = base64.urlsafe_b64decode(key + "=" * (-len(key) % 4))
    pairing = ClipboardPair(config.ledger, config.key_id, raw, config.src, config.dst, {config.phrase})
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=5) as client:
            url = node.http_url + "/v1/operator/clipboard"
            if config.action == "share":
                if input(f"Share approved phrase {config.phrase!r}? Type share: ") != "share":
                    return
                parcel = pairing.seal(config.phrase, datetime.now(timezone.utc), confirmed=True)
                response = await client.post(url, headers=await node.headers(), json=parcel.model_dump(mode="json"))
                response.raise_for_status()
                return
            response = await client.get(url + "/next", headers=await node.headers())
            response.raise_for_status()
            if response.status_code == 204:
                print("No eligible phrase waiting.")
                return
            parcel = decode(ClipboardEnvelope, response.content)
            if input(f"Copy the approved phrase {config.phrase!r} if it matches? Type copy: ") != "copy":
                return
            phrase = pairing.open(parcel, datetime.now(timezone.utc), confirmed=True)
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(phrase, win32con.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
    finally:
        pairing.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["share", "receive"])
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--ledger", type=Path, required=True)
    parser.add_argument("--key-id", type=UUID, required=True)
    parser.add_argument("--src", type=UUID, required=True)
    parser.add_argument("--dst", type=UUID, required=True)
    parser.add_argument("--phrase", required=True)
    args = parser.parse_args()
    try:
        asyncio.run(transfer(args))
    except (ValueError, OSError, httpx.HTTPError):
        parser.exit(1, "Clipboard transfer unavailable.\n")


if __name__ == "__main__":
    main()
