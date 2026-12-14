"""Send outbound heartbeat frames over a private HTTPS gateway."""

import asyncio
import base64
import json
import logging
from pathlib import Path
import random
import time
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from ave_shared.models import HeartbeatFrame, NodeHeartbeat


class NodeClient:
    def __init__(self, gateway: str, token_file: Path | None, heartbeat: NodeHeartbeat, *, broker=None):
        url = urlsplit(gateway)
        if (url.scheme != "https" or not url.hostname or url.username or url.password
                or url.path not in {"","/"} or url.query or url.fragment):
            raise ValueError("Gateway must be a private HTTPS origin")
        self.http_url = gateway.rstrip("/")
        self.ws_url = f"wss://{url.netloc}/v1/nodes/ws"
        self.token_file = token_file
        self.heartbeat = heartbeat
        self.broker = broker

    async def headers(self, *, rejected=None):
        if self.broker:
            token = await self.broker.access_token(rejected=rejected)
        else:
            token = self.token_file.read_text(encoding="utf-8").strip()
        # Read exp only to avoid reconnecting with expired credentials. Hub verifies signatures.
        try:
            raw = token.split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)))
            if type(claims["exp"]) is not int or claims["exp"] <= time.time():
                raise ValueError
        except (IndexError, KeyError, TypeError, ValueError):
            raise ValueError("Awaiting valid token file") from None
        return {"Authorization": "Bearer " + token, "X-Request-Nonce": str(uuid4()),
                "X-Request-Timestamp": str(int(time.time()))}

    async def post_heartbeat(self):
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            response = await client.post(self.http_url + "/v1/nodes/heartbeat",
                                         headers=await self.headers(), json=self.heartbeat.model_dump(mode="json"))
            response.raise_for_status()
            return response.json()

    async def run(self):
        delay = 1
        logger = logging.getLogger(__name__)
        while True:
            try:
                headers = await self.headers()
                async with connect(self.ws_url, additional_headers=headers,
                                   proxy=None, max_size=16384) as socket:
                    if json.loads(await asyncio.wait_for(socket.recv(), 10))["type"] != "ready":
                        raise ValueError("Expected ready response")
                    while True:
                        frame = HeartbeatFrame(nonce=uuid4(), timestamp=int(time.time()), heartbeat=self.heartbeat)
                        await socket.send(frame.model_dump_json())
                        if json.loads(await asyncio.wait_for(socket.recv(), 10))["type"] != "ack":
                            raise ValueError("Expected heartbeat acknowledgement")
                        delay = 1
                        await asyncio.sleep(15)
                        if self.broker and (await self.headers())["Authorization"] != headers["Authorization"]:
                            break
            except httpx.HTTPStatusError as error:
                if error.response.status_code == 403:
                    logger.error("Node enrollment forbidden. Review device status before restarting.")
                    return
                await asyncio.sleep(random.uniform(0, delay))
                delay = min(delay * 2, 30)
            except (OSError, ValueError, KeyError, TimeoutError, WebSocketException, httpx.RequestError):
                logger.warning("Node disconnected or token unavailable. Retrying.")
                await asyncio.sleep(delay + random.random())
                delay = min(delay * 2, 30)
