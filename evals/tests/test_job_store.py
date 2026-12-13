from uuid import uuid4

from conftest import DDL, LOGIN


async def test_migration_preserves_inert_preview(client_env):
    _, db, _, _, device = client_env
    approval_id = uuid4()
    await db.execute("""
        INSERT INTO client_approvals VALUES(
            $1,$2,$3,$4,$4,'preview.script','Preview',repeat('a',64),'high',
            now(),now()+interval '60 seconds','pending',NULL,NULL)
        """, approval_id, uuid4(), LOGIN, device)
    await db.execute(DDL.with_name("004_router_jobs.sql").read_text(encoding="utf-8"))
    assert await db.fetchval("SELECT state FROM client_approvals WHERE approval_id=$1", approval_id) == "pending"
    assert await db.fetchval("SELECT to_regclass('job_steps') IS NOT NULL")


def test_migration_has_job_schema():
    ddl = DDL.with_name("004_router_jobs.sql")
    assert ddl.is_file()
    assert "CREATE TABLE agent_jobs" in ddl.read_text()


def test_operator_examples_round_trip():
    import json

    from pydantic import TypeAdapter
    from ave_shared.operator_v1 import MODELS

    directory = DDL.parents[2] / "shared/contracts/operator_v1"
    examples = json.loads((directory / "examples.json").read_text(encoding="utf-8"))
    for name, value in examples.items():
        model = TypeAdapter(MODELS[name])
        assert model.dump_python(model.validate_json(json.dumps(value)), mode="json", by_alias=True) == value
