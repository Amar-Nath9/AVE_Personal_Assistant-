from uuid import uuid4

import pytest

from conftest import headers, heartbeat, LOGIN, SCOPES


@pytest.mark.parametrize("ready",[True,False],ids=["ready","db_down"])
async def test_health(client, env, ready, monkeypatch):
    if not ready:
        async def unavailable():
            raise TimeoutError
        monkeypatch.setattr(env[0].state.store, "ping", unavailable)
    response = await client.get("/health")
    assert (response.status_code,response.json()) == ((200,{"status":"ok"}) if ready else (503,{"status":"unavailable"}))


@pytest.mark.parametrize("case", ["online","sleeping","oversize","bad_json","active_socket"])
async def test_heartbeat(case, client, env):
    h = headers(env)
    if case == "active_socket":
        await env[1].execute("UPDATE devices SET connection_id=$1",uuid4())
    if case in {"oversize","bad_json"}:
        response = await client.post("/v1/nodes/heartbeat",headers=h,content=b" "*16385 if case=="oversize" else b"{")
    else:
        response = await client.post("/v1/nodes/heartbeat",headers=h,
                                     json=heartbeat(env,status="sleeping" if case=="sleeping" else "online"))
    assert response.status_code == {"oversize":413,"bad_json":422,"active_socket":409}.get(case,200)
    if response.status_code == 200:
        assert response.json()["status"] == case
        assert response.json()["last_seen_at"]
        assert await env[1].fetchval("SELECT count(*) FROM audit_logs") == 1


async def test_list_devices(env, client):
    for name, login, revoked in [("Alpha",LOGIN,False),("Foreign","other@example.test",False),("Revoked",LOGIN,True)]:
        await env[1].execute("INSERT INTO devices(device_id,login,name,os,scopes,revoked) VALUES($1,$2,$3,'linux',$4,$5)",
                             uuid4(),login,name,SCOPES,revoked)
    result = await client.get("/v1/devices",headers=headers(env))
    assert [(x["name"],x["status"]) for x in result.json()["devices"]] == [("Alpha","offline"),("Laptop","offline")]
