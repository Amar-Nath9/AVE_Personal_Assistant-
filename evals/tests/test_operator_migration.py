from uuid import uuid4

import asyncpg
import pytest

from conftest import DDL


async def test_migration_preserves_preview_and_extends_scopes(operator_env):
    app, db, _, _, device = operator_env
    approval, job = uuid4(), uuid4()
    await db.execute("""
        INSERT INTO client_approvals(approval_id,job_id,owner_login,target_device_id,approver_device_id,
            action,action_summary,action_sha256,risk_tier,created_at,expires_at,state)
        SELECT $1,$2,login,device_id,device_id,'preview.script','Preview',repeat('a',64),'high',
               now(),now()+interval '60 seconds','pending'
        FROM devices WHERE device_id=$3
    """, approval, job, device)
    await db.execute(DDL.with_name("005_device_operator.sql").read_text(encoding="utf-8"))
    assert await db.fetchval("SELECT action FROM client_approvals WHERE approval_id=$1", approval) == "preview.script"
    await db.execute("UPDATE devices SET scopes=scopes || ARRAY['node:execute','clipboard:read','clipboard:write'] WHERE device_id=$1", device)
    async with app.state.store.pool.acquire() as conn:
        assert await conn.fetchval("SELECT has_table_privilege(current_user,'audit_logs','INSERT')")
        assert not await conn.fetchval("SELECT has_table_privilege(current_user,'audit_logs','UPDATE')")
    with pytest.raises(asyncpg.CheckViolationError):
        await db.execute("UPDATE client_approvals SET action='message.send' WHERE approval_id=$1", approval)
