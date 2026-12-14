"""Protected desktop enrollment and single-flight bearer renewal."""

import argparse
import asyncio
import ctypes
from ctypes import wintypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import httpx

from ave_shared.client import decode
from ave_shared.pairing import Grant, Invitation, b64, private_origin, proof_bytes, unb64


class DataBlob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]


def dpapi(data, *, encrypt):
    source = ctypes.create_string_buffer(data)
    incoming = DataBlob(len(data), source)
    outgoing = DataBlob()
    crypt = ctypes.windll.crypt32
    function = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    if not function(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        ctypes.windll.kernel32.LocalFree(outgoing.data)


def protect(data, *, encrypt):
    if sys.platform == "win32":
        return dpapi(data, encrypt=encrypt)
    if sys.platform == "linux":
        if encrypt:
            command = ["systemd-creds", "encrypt", "--name=ave-node-identity", "-", "-"]
        else:
            command = ["systemd-creds", "decrypt", "--name=ave-node-identity", "-", "-"]
        return subprocess.run(command, input=data, stdout=subprocess.PIPE, check=True, timeout=15).stdout
    raise ValueError("Protected identity requires Windows DPAPI or Linux systemd-creds")


def read_identity(path):
    # systemd delivers a decrypted credential through its protected runtime mount.
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if sys.platform == "linux" and directory and path == Path(directory) / "ave-node-identity":
        return json.loads(path.read_bytes())
    return json.loads(protect(path.read_bytes(), encrypt=False))


def write_identity(path, data):
    sealed = protect(json.dumps(data).encode(), encrypt=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as output:
        output.write(sealed)
        output.flush()
        os.fsync(output.fileno())


class Broker:
    def __init__(self, identity, *, clock=time.time, transport=None):
        self.origin = private_origin(identity["origin"])
        self.device = UUID(identity["device_id"])
        self.key = Ed25519PrivateKey.from_private_bytes(unb64(identity["seed"]))
        self.clock = clock
        self.transport = transport
        self.lock = asyncio.Lock()
        self.grant = None
        self.refresh_at = 0.0

    async def signed_request(self, path, extras=None):
        nonce, timestamp = uuid4(), int(self.clock())
        body = {"device_id": str(self.device), "role": "node"} | (extras or {})
        body["signature"] = b64(self.key.sign(proof_bytes(path, self.origin, timestamp, nonce, body)))
        async with httpx.AsyncClient(timeout=10, trust_env=False, follow_redirects=False,
                                     transport=self.transport) as client:
            result = await client.post(
                self.origin + path, json=body,
                headers={"X-Request-Nonce": str(nonce), "X-Request-Timestamp": str(timestamp)})
            result.raise_for_status()
        grant = decode(Grant, result.content)
        if grant.device_id != self.device or grant.expires_at.timestamp() <= self.clock():
            raise ValueError("Issuer returned another identity or expired grant")
        return grant

    async def access_token(self, *, rejected=None):
        async with self.lock:
            if (self.grant and self.clock() < self.refresh_at
                    and self.grant.access_token != rejected):
                return self.grant.access_token
            try:
                grant = await self.signed_request("/v1/auth/refresh")
            except (httpx.RequestError, httpx.HTTPStatusError) as error:
                transient = isinstance(error, httpx.RequestError) or error.response.status_code >= 500
                if (transient and self.grant and rejected != self.grant.access_token
                        and self.grant.expires_at.timestamp() > self.clock()):
                    return self.grant.access_token
                if not transient:
                    self.grant = None
                raise
            self.grant = grant
            self.refresh_at = grant.expires_at.timestamp() - 120 - random.uniform(0, 30)
            return grant.access_token


async def pair(invite_file, identity_file):
    invite = decode(Invitation, invite_file.read_bytes())
    if invite.role != "node" or invite.expires_at <= datetime.now(timezone.utc):
        raise ValueError("Expected a current node invitation")
    origin = private_origin(invite.origin)
    if identity_file.exists():
        saved = read_identity(identity_file)
        if saved["origin"] != origin or saved["device_id"] != str(invite.device_id):
            raise ValueError("The existing identity belongs to another enrollment")
    else:
        seed = Ed25519PrivateKey.generate().private_bytes_raw()
        saved = {"origin": origin, "device_id": str(invite.device_id), "seed": b64(seed)}
        write_identity(identity_file, saved)
    broker = Broker(saved)
    try:
        await broker.signed_request("/v1/auth/pair", {
            "invite_id": str(invite.invite_id), "secret": invite.secret,
            "public_key": b64(broker.key.public_key().public_bytes_raw()),
        })
    except httpx.HTTPStatusError as error:
        if error.response.status_code != 409:
            raise
        await broker.access_token()
    print("Node pairing verified.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--invite-file", required=True, type=Path)
    parser.add_argument("--identity-file", required=True, type=Path)
    args = parser.parse_args()
    asyncio.run(pair(args.invite_file, args.identity_file))


if __name__ == "__main__":
    main()
