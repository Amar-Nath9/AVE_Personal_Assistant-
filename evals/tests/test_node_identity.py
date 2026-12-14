import asyncio
import sys
from datetime import datetime, timezone
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import httpx
import pytest

from ave_node.identity import Broker
from ave_shared.pairing import b64, proof_bytes, unb64

ORIGIN = "https://hub.example.ts.net"


async def test_expired_token_recovers_once_under_concurrent_requests():
    now = 1_800_000_000
    key = Ed25519PrivateKey.generate()
    device, key_id = uuid4(), uuid4()
    requests = []

    async def refresh(request):
        import json

        proof = json.loads(request.content)
        nonce = request.headers["X-Request-Nonce"]
        signature = unb64(proof.pop("signature"))
        key.public_key().verify(signature, proof_bytes(request.url.path, ORIGIN, now, nonce, proof))
        requests.append(nonce)
        return httpx.Response(200, json=dict(
            device_id=str(device), key_id=str(key_id), access_token=f"fixture-access-{len(requests)}",
            expires_at=datetime.fromtimestamp(now + 900, timezone.utc).isoformat()))

    broker = Broker({"origin": ORIGIN, "device_id": str(device), "seed": b64(key.private_bytes_raw())},
                    transport=httpx.MockTransport(refresh), clock=lambda: now)
    assert await broker.access_token() == "fixture-access-1"
    now += 901
    assert await asyncio.gather(*(broker.access_token() for _ in range(6))) == ["fixture-access-2"] * 6
    assert len(set(requests)) == 2


@pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI required")
def test_windows_identity_is_encrypted_at_rest(tmp_path):
    from ave_node.identity import read_identity, write_identity

    path = tmp_path / "identity.dpapi"
    identity = {"origin": ORIGIN, "device_id": str(uuid4()), "seed": b64(b"x" * 32)}
    write_identity(path, identity)
    assert identity["seed"].encode() not in path.read_bytes()
    assert read_identity(path) == identity
    with pytest.raises(FileExistsError):
        write_identity(path, identity)
