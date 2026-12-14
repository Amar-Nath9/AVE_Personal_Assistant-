"""Receipt-first HTTP delivery of the SQLite head revision."""
import asyncio
import logging
import random
import sqlite3

import httpx

from ave_shared.knowledge import SyncDeltaAck, SyncDeltaProbe
from .outbox import Outbox

log = logging.getLogger(__name__)


async def deliver(client, node, device, entry):
    seq, sha, body = entry
    probe = SyncDeltaProbe(kind="probe", device_id=device, seq=seq, body_sha256=sha)

    async def post(payload):
        headers = {**await node.headers(), "Content-Type": "application/json"}
        response = await client.post(node.http_url + "/v1/sync/deltas", headers=headers, content=payload)
        if response.status_code == 401 and node.broker:
            rejected = headers["Authorization"].removeprefix("Bearer ")
            headers.update(await node.headers(rejected=rejected))
            response = await client.post(node.http_url + "/v1/sync/deltas", headers=headers, content=payload)
        response.raise_for_status()
        ack = SyncDeltaAck.model_validate_json(response.content)
        if (ack.device_id, ack.seq, ack.body_sha256) != (device, seq, sha):
            raise ValueError("Receipt identity mismatch")
        return ack.state

    state = await post(probe.model_dump_json().encode())
    if state == "missing":
        state = await post(body)
    return state


async def send(node, indexer):
    def access(ack=None):
        with Outbox(indexer.state_dir, indexer.device) as queue:
            if ack:
                return queue.acknowledge(*ack)
            return queue.head()

    delay = 1
    async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False) as client:
        while True:
            try:
                item = await asyncio.to_thread(access)
                if item is None:
                    await asyncio.sleep(1)
                    continue
                if await deliver(client, node, indexer.device, item) == "applied":
                    await asyncio.to_thread(access, item[:2])
                    delay = 1
                    continue
            except httpx.HTTPStatusError as error:
                status = error.response.status_code
                if status == 403 or (status == 409 and error.response.content != b'{"error":"replay"}'):
                    log.error("Sync sender suspended after authorization or sequence conflict")
                    return
            except (httpx.RequestError, sqlite3.OperationalError, OSError, ValueError):
                log.warning("Sync sender will retry")
            await asyncio.sleep(delay + random.random())
            delay = min(delay * 2, 30)
