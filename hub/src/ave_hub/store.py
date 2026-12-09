"""Transactional device presence, audit records and nonce claims."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import json
import time
from uuid import uuid4

from ave_shared.models import DeviceView
from .auth import Rejected


class Store:
    def __init__(self, pool, clock=time.time):
        self.pool = pool
        self.clock = clock

    async def ping(self):
        async with self.pool.acquire() as conn:
            await conn.fetchval("SELECT 1")

    @asynccontextmanager
    async def authorized(self, identity, scopes):
        claims = identity.claims
        async with self.pool.acquire() as conn, conn.transaction():
            device = await conn.fetchrow("SELECT * FROM devices WHERE device_id=$1 FOR UPDATE", claims.sub)
            identity.check_freshness(int(self.clock()))
            if (device is None or device["revoked"] or device["login"] != claims.login
                    or not scopes.issubset(claims.scopes) or not scopes.issubset(device["scopes"])):
                raise Rejected(403, "forbidden")
            expires = datetime.fromtimestamp(identity.timestamp + 31, timezone.utc)
            inserted = await conn.fetchval(
                "INSERT INTO request_nonces VALUES($1,$2,$3) ON CONFLICT DO NOTHING RETURNING true",
                claims.sub, identity.nonce, expires)
            if not inserted:
                raise Rejected(409, "replay")
            yield conn, device

    async def check_client(self, identity, scopes, conn):
        identity.check_token(int(self.clock()))
        claims = identity.claims
        row = await conn.fetchrow("SELECT * FROM devices WHERE device_id=$1", claims.sub)
        if (not row or row["revoked"] or row["login"] != claims.login
                or not scopes.issubset(claims.scopes) or not scopes.issubset(row["scopes"])):
            raise Rejected(403, "forbidden")
        return row

    @staticmethod
    async def audit(conn, device_id, event, status, request_id=None):
        await conn.execute(
            "INSERT INTO audit_logs(audit_id,request_id,device_id,event,status) VALUES($1,$2,$3,$4,$5)",
            uuid4(), request_id or uuid4(), device_id, event, status)

    @staticmethod
    def view(row):
        return DeviceView.model_validate(dict(
            device_id=row["device_id"], name=row["name"], os=row["os"], status=row["status"],
            last_seen_at=row["last_seen_at"],
            capabilities=json.loads(row["capabilities"]) if row["capabilities"] else None), strict=False)

    async def list_devices(self, identity):
        async with self.authorized(identity, {"devices:read"}) as (conn, _):
            rows = await conn.fetch(
                "SELECT * FROM devices WHERE login=$1 AND NOT revoked ORDER BY name,device_id",
                identity.claims.login)
            return [self.view(row) for row in rows]

    async def heartbeat(self, identity, heartbeat, connection=None):
        scopes = {"node:heartbeat"} if connection is None else {"node:heartbeat", "node:connect"}
        async with self.authorized(identity, scopes) as (conn, device):
            if heartbeat.device_id != device["device_id"] or heartbeat.os != device["os"]:
                raise Rejected(403, "forbidden")
            if device["connection_id"] != connection:
                raise Rejected(409, "active_socket")
            row = await conn.fetchrow(
                """UPDATE devices SET status=$2, capabilities=$3::jsonb, last_seen_at=clock_timestamp()
                   WHERE device_id=$1 RETURNING *""",
                heartbeat.device_id, heartbeat.status, heartbeat.capabilities.model_dump_json())
            await self.audit(conn, heartbeat.device_id, "heartbeat", heartbeat.status, identity.nonce)
            return self.view(row)

    async def open_socket(self, identity, connection):
        async with self.authorized(identity, {"node:heartbeat", "node:connect"}) as (conn, device):
            await conn.execute(
                "UPDATE devices SET status='online',last_seen_at=clock_timestamp(),connection_id=$2 WHERE device_id=$1",
                device["device_id"], connection)
            await self.audit(conn, device["device_id"], "ws.open", "online", identity.nonce)
            return device["connection_id"]

    async def close_socket(self, device_id, connection):
        async with self.pool.acquire() as conn, conn.transaction():
            row = await conn.fetchrow(
                """UPDATE devices SET status=CASE WHEN status='sleeping' THEN status ELSE 'offline' END,
                   connection_id=NULL WHERE device_id=$1 AND connection_id=$2 RETURNING status""",
                device_id, connection)
            if row:
                await self.audit(conn, device_id, "ws.close", row["status"])

    async def sweep(self):
        async with self.pool.acquire() as conn, conn.transaction():
            await conn.execute("DELETE FROM request_nonces WHERE expires_at <= clock_timestamp()")
            rows = await conn.fetch("""
                SELECT device_id, connection_id, revoked FROM devices
                WHERE (revoked AND (connection_id IS NOT NULL OR status <> 'offline'))
                   OR (status='online' AND last_seen_at <= clock_timestamp()-interval '45 seconds')
                   OR (status='sleeping' AND last_seen_at <= clock_timestamp()-interval '300 seconds')
                ORDER BY device_id FOR UPDATE
            """)
            for row in rows:
                await conn.execute("UPDATE devices SET status='offline',connection_id=NULL WHERE device_id=$1",
                                   row["device_id"])
                event = "ws.close" if row["revoked"] and row["connection_id"] else "presence.expire"
                await self.audit(conn, row["device_id"], event, "offline")
            return [row["connection_id"] for row in rows if row["connection_id"]]
