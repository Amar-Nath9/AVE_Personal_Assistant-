from uuid import uuid4

from ave_hub.alert_routes import pending

from conftest import DDL, SCOPES


async def test_pending_alerts_exclude_expired_foreign_and_revoked_targets(operator_env):
    _, db, _, _, approver = operator_env
    for ddl in sorted(DDL.parent.glob("00[5-7]*.sql")):
        await db.execute(ddl.read_text(encoding="utf-8"))
    caller = await db.fetchrow("SELECT * FROM devices WHERE device_id=$1", approver)
    target = uuid4()
    await db.execute("INSERT INTO devices(device_id,login,name,os,scopes) VALUES($1,$2,'Target','windows',$3)",
                     target, caller["login"], SCOPES)
    ids = [uuid4(), uuid4(), uuid4()]
    for index, approval in enumerate(ids):
        await db.execute("""
            INSERT INTO client_approvals(approval_id,job_id,owner_login,target_device_id,
                                        approver_device_id,action,action_summary,action_sha256,risk_tier,
                                        created_at,expires_at,state)
            SELECT $1,$2,$3,$4,$5,'preview.script','Preview',repeat('a',64),'high',
                   start,start+interval '60 seconds','pending'
              FROM (SELECT date_trunc('second', clock_timestamp()) - $6::int*interval '1 second' AS start) t
        """, approval, uuid4(), caller["login"], target, target if index == 2 else approver,
            65 if index == 1 else 0)
    assert [row["approval_id"] for row in await pending(db, caller)] == [ids[0]]
    await db.execute("UPDATE devices SET revoked_at=clock_timestamp() WHERE device_id=$1", target)
    assert await db.fetchval("SELECT revoked FROM devices WHERE device_id=$1", target)
    assert await pending(db, caller) == []
