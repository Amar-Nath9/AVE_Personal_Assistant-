from uuid import uuid4
from datetime import datetime, timezone
from types import SimpleNamespace

import httpx
import pytest

from ave_node.outbox import Outbox
from ave_node.sync import deliver
from ave_shared.knowledge import SyncDeltaProbe, digest


def test_offline_queue(tmp_path):
    device = uuid4()
    with Outbox(tmp_path, device) as queue:
        assert queue.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        queue.record("docs/a.txt", "a" * 64, datetime.now(timezone.utc), [], None)
        queue.record("docs/a.txt", None, None, None, None)
        before = queue.head()
    with Outbox(tmp_path, device) as queue:
        assert queue.head() == before
        queue.acknowledge(*before[:2])
        assert queue.head()[0] == 2
    with pytest.raises(ValueError):
        with Outbox(tmp_path, uuid4()):
            pass


@pytest.mark.parametrize("state", ["queued", "applied", "missing"])
async def test_sender(state):
    device = uuid4()
    body = b'{"kind":"delta"}'
    sha = digest(body)
    requests = []

    def answer(request):
        requests.append(request)
        if len(requests) == 1:
            probe = SyncDeltaProbe.model_validate_json(request.content)
            assert (probe.device_id, probe.seq, probe.body_sha256) == (device, 1, sha)
        else:
            assert request.content == body
        receipt = state if len(requests) == 1 else "queued"
        return httpx.Response(200, json=dict(
            device_id=str(device), seq=1, body_sha256=sha, state=receipt,
            synced_at="2026-01-01T00:00:00Z" if receipt == "applied" else None,
        ))

    async def request_headers():
        return {"X-Request-Nonce": str(uuid4())}

    node = SimpleNamespace(http_url="https://hub.example", headers=request_headers, broker=None)
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        actual = await deliver(client, node, device, (1, sha, body))
    assert actual == ("queued" if state == "missing" else state)
    assert len(requests) == (2 if state == "missing" else 1)
    assert len({request.headers["X-Request-Nonce"] for request in requests}) == len(requests)
