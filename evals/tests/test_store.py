import asyncpg
import pytest

from conftest import headers, heartbeat


@pytest.mark.parametrize("verb", ["update","delete","truncate"])
async def test_audit_append_only(env, client, verb):
    assert (await client.post("/v1/nodes/heartbeat",headers=headers(env),json=heartbeat(env))).status_code == 200
    async with env[0].state.store.pool.acquire() as conn:
        with pytest.raises(asyncpg.InsufficientPrivilegeError):
            await conn.execute({"update":"UPDATE audit_logs SET status='offline'",
                                "delete":"DELETE FROM audit_logs","truncate":"TRUNCATE audit_logs"}[verb])
    assert await env[1].fetchval("SELECT count(*) FROM audit_logs") == 1


async def test_rollback_on_audit_failure(env, client):
    h = headers(env)
    await env[1].execute("ALTER TABLE audit_logs ADD CHECK(event <> 'heartbeat')")
    response = await client.post("/v1/nodes/heartbeat",headers=h,json=heartbeat(env))
    assert response.status_code == 503
    assert await env[1].fetchval("SELECT status FROM devices") == "offline"
    assert await env[1].fetchval("SELECT count(*) FROM request_nonces") == 0


async def test_nonce_cleanup(env, client):
    assert (await client.get("/v1/devices",headers=headers(env))).status_code == 200
    await env[1].execute("INSERT INTO request_nonces VALUES($1,gen_random_uuid(),now()-interval '1 second')",env[4])
    await env[0].state.store.sweep()
    assert await env[1].fetchval("SELECT count(*) FROM request_nonces") == 1
