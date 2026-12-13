import os
from pathlib import Path
import time
from uuid import uuid4

import asyncpg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import httpx
import jwt
import pytest

from ave_hub.app import create_app
from ave_hub.settings import Settings
from evals.benchmarks.report import manifest, write_report

def pytest_addoption(parser):
    parser.addoption("--m5-report", metavar="PATH", help="Write the deterministic Milestone 5 results")


@pytest.fixture(scope="session")
def m5_report(request):
    manifest()
    request.config.m5_results = {}
    return request.config.m5_results


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    path = session.config.getoption("--m5-report", default=None)
    if path and not write_report(path, getattr(session.config, "m5_results", {}), exitstatus):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


DDL = Path(__file__).resolve().parents[2] / "hub/sql/001_init.sql"
LOGIN = "owner@example.test"
SCOPES = ["node:heartbeat", "node:connect", "devices:read"]


@pytest.fixture
async def env():
    dsn = os.getenv("AVE_TEST_ADMIN_DSN")
    if not dsn:
        pytest.skip("Set AVE_TEST_ADMIN_DSN to a disposable PostgreSQL 16 administrator")
    admin = await asyncpg.connect(dsn)
    schema = "test_" + uuid4().hex
    # A separate database gives the migration its actual public schema.
    await admin.execute(f'CREATE DATABASE "{schema}"')
    db_dsn = dsn.rsplit("/", 1)[0] + "/" + schema
    db = await asyncpg.connect(db_dsn)
    pool = None
    try:
        if not await db.fetchval("SELECT EXISTS(SELECT FROM pg_roles WHERE rolname='ave_runtime')"):
            await db.execute("CREATE ROLE ave_runtime")
        await db.execute(DDL.read_text())
        device = uuid4()
        await db.execute("INSERT INTO devices(device_id,login,name,os,scopes) VALUES($1,$2,'Laptop','windows',$3)",
                         device, LOGIN, SCOPES)
        pool = await asyncpg.create_pool(db_dsn, min_size=0, max_size=4,
                                         server_settings={"role": "ave_runtime"})
        key = Ed25519PrivateKey.generate()
        settings = Settings(db_dsn, LOGIN, key.public_key())
        app = create_app(settings, pool=pool)
        yield app, db, db_dsn, key, device
    finally:
        if pool:
            await pool.close()
        await db.close()
        await admin.execute(f'DROP DATABASE "{schema}" WITH (FORCE)')
        await admin.close()


def headers(env, *, nonce=None, offset=0, login=LOGIN, claims=None, signer=None, algorithm="EdDSA"):
    now = int(time.time())
    payload = dict(iss="ave-hub", aud="ave-api", sub=str(env[4]), login=LOGIN,
                   scopes=SCOPES, iat=now, nbf=now, exp=now+120, jti=str(uuid4()))
    payload.update(claims or {})
    token = jwt.encode(payload, signer or env[3], algorithm=algorithm)
    return {"Tailscale-User-Login": login, "Authorization": "Bearer "+token,
            "X-Request-Nonce": str(nonce or uuid4()), "X-Request-Timestamp": str(now+offset)}


def heartbeat(env, **changes):
    payload = {"device_id": str(env[4]), "os": "windows", "status": "online",
               "capabilities": {"cpu_cores": 4, "memory_bytes": 1024, "tools": []}}
    return payload | changes


@pytest.fixture
async def client(env):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=env[0]), base_url="http://test") as client:
        yield client

@pytest.fixture
async def knowledge_env(env):
    _, db, _, _, device = env
    await db.execute(DDL.with_name("002_knowledge.sql").read_text(encoding="utf-8"))
    await db.execute(
        "UPDATE devices SET scopes=scopes || ARRAY['sync:write','knowledge:read']::text[] WHERE device_id=$1",
        device,
    )
    return env


@pytest.fixture
async def client_env(knowledge_env):
    _, db, _, _, device = knowledge_env
    await db.execute(DDL.with_name("003_client_approvals.sql").read_text())
    await db.execute("""
        UPDATE devices SET scopes=scopes || ARRAY['client:chat','client:voice','approvals:write','approvals:preview']
        WHERE device_id=$1
        """, device)
    return knowledge_env


@pytest.fixture
async def operator_env(client_env):
    _, db, _, _, device = client_env
    await db.execute(DDL.with_name("004_router_jobs.sql").read_text(encoding="utf-8"))
    await db.execute("""
        UPDATE devices SET scopes=scopes || ARRAY['jobs:read','jobs:write','policy:read','policy:write']
        WHERE device_id=$1
    """, device)
    return client_env
