"""Offline enrollment and Ed25519 token issuance for an operator."""

import argparse
import asyncio
import os
from pathlib import Path
import time
from uuid import UUID, uuid4

import asyncpg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PrivateFormat, PublicFormat, NoEncryption, load_pem_private_key
import jwt

from ave_shared.models import DeviceOS


def create_file(path: Path, content: bytes):
    # Exclusive creation avoids overwriting existing credentials or following links.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(content)


async def enrollment(args):
    dsn = args.dsn_file.read_text(encoding="utf-8").strip()
    conn = await asyncpg.connect(dsn)
    try:
        if args.command == "register":
            if not args.login.isascii() or any(c.isspace() for c in args.login):
                raise ValueError("Use the exact ASCII Tailscale login")
            device_id = uuid4()
            await conn.execute("INSERT INTO devices(device_id,login,name,os,scopes) VALUES($1,$2,$3,$4,$5)",
                               device_id,args.login,args.name,args.os,list(dict.fromkeys(args.scope)))
            print(device_id)
        elif args.command == "pair-invite":
            from .device_issuer import create_invite
            import json

            invite = await create_invite(conn, args.device_id, args.role, args.origin)
            create_file(args.output, json.dumps(invite).encode("utf-8"))
        elif args.command == "revoke":
            if await conn.execute("UPDATE devices SET revoked=true WHERE device_id=$1",args.device_id) == "UPDATE 0":
                raise ValueError("Device is not enrolled")
        else:
            device = await conn.fetchrow("SELECT login,scopes FROM devices WHERE device_id=$1 AND NOT revoked",
                                        args.device_id)
            if device is None:
                raise ValueError("Device is not actively enrolled")
            key = load_pem_private_key(args.private_key.read_bytes(), password=None)
            if not isinstance(key, Ed25519PrivateKey):
                raise ValueError("An Ed25519 private key is required")
            now = int(time.time())
            claims = dict(iss="ave-hub",aud="ave-api",sub=str(args.device_id),login=device["login"],
                          scopes=device["scopes"],iat=now,nbf=now,exp=now+900,jti=str(uuid4()))
            create_file(args.output, jwt.encode(claims,key,algorithm="EdDSA").encode("ascii"))
    finally:
        await conn.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    keys = sub.add_parser("keys")
    keys.add_argument("--private-key", type=Path, required=True)
    keys.add_argument("--public-key", type=Path, required=True)
    for command in ("register","revoke","issue","pair-invite"):
        action = sub.add_parser(command)
        action.add_argument("--dsn-file", type=Path, required=True)
        if command == "register":
            action.add_argument("--login", required=True)
            action.add_argument("--name", required=True)
            action.add_argument("--os", choices=list(DeviceOS), required=True)
            action.add_argument("--scope", action="append", required=True,
                                choices=["node:execute","clipboard:read","clipboard:write","jobs:read","jobs:write","policy:read","policy:write","node:heartbeat","node:connect","devices:read","sync:write","knowledge:read","client:chat","client:voice","approvals:write","approvals:preview"])
        else:
            action.add_argument("--device-id",type=UUID,required=True)
        if command == "pair-invite":
            action.add_argument("--role", choices=["client", "node"], required=True)
            action.add_argument("--origin", required=True)
            action.add_argument("--output", type=Path, required=True)
        if command == "issue":
            action.add_argument("--private-key",type=Path,required=True)
            action.add_argument("--output",type=Path,required=True)
    args = parser.parse_args()
    if args.command == "keys":
        key = Ed25519PrivateKey.generate()
        create_file(args.private_key,key.private_bytes(Encoding.PEM,PrivateFormat.PKCS8,NoEncryption()))
        create_file(args.public_key,key.public_key().public_bytes(Encoding.PEM,PublicFormat.SubjectPublicKeyInfo))
    else:
        asyncio.run(enrollment(args))


if __name__ == "__main__":
    main()
