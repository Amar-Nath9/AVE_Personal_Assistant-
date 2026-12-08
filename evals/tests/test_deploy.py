import asyncio
import json
import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4

import httpx
import pytest
from websockets.asyncio.client import connect

pytestmark = pytest.mark.deployment
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def deployed():
    names = ("AVE_DEPLOY_URL","AVE_DEPLOY_NODE_TOKEN_FILE","AVE_DEPLOY_OWNER_TOKEN_FILE","AVE_DEPLOY_DEVICE_ID","AVE_DEPLOY_OS")
    values = [os.getenv(name) for name in names]
    if not all(values):
        pytest.skip("Live deployment requires " + ", ".join(names))
    return values


def compose(*args):
    return subprocess.check_output(["docker","compose",*args],cwd=ROOT,text=True)


def test_private_ports():
    config = json.loads(compose("config","--format","json"))
    assert set(config["services"]) == {"postgres","qdrant","ollama","hub-api"}
    networks = config["networks"]
    assert set(networks) == {"hub-net", "edge-net"}
    assert networks["hub-net"]["internal"] is True
    assert not networks["edge-net"].get("internal", False)
    assert all(network["driver"] == "bridge" for network in networks.values())
    for service in ("qdrant", "ollama"):
        assert "@sha256:" in config["services"][service]["image"]
    for name, service in config["services"].items():
        expected = {"hub-net", "edge-net"} if name == "hub-api" else {"hub-net"}
        assert set(service["networks"]) == expected
        assert len(service.get("ports",[])) == (name=="hub-api")
    port = config["services"]["hub-api"]["ports"][0]
    assert (port["host_ip"],str(port["published"]),port["target"]) == ("127.0.0.1","8000",8000)


def auth(path):
    return {"Authorization":"Bearer "+Path(path).read_text().strip(),"X-Request-Nonce":str(uuid4()),
            "X-Request-Timestamp":str(int(time.time()))}


async def test_real_node_round_trip(deployed):
    url,node,owner,device,special_os = deployed
    async with connect("wss://"+url.removeprefix("https://").rstrip("/")+"/v1/nodes/ws",
                       additional_headers=auth(node)) as ws:
        assert json.loads(await asyncio.wait_for(ws.recv(),5))["type"] == "ready"
        await ws.send(json.dumps(dict(nonce=str(uuid4()),timestamp=int(time.time()),
            heartbeat=dict(device_id=device,os=special_os,status="online",
                           capabilities=dict(cpu_cores=1,memory_bytes=1024,tools=[])))))
        assert json.loads(await asyncio.wait_for(ws.recv(),5))["type"] == "ack"
        async with httpx.AsyncClient() as client:
            listing = await client.get(url.rstrip("/")+"/v1/devices",headers=auth(owner))
        assert any(d["device_id"]==device and d["status"]=="online" for d in listing.json()["devices"])


async def test_hub_restart_recovery(deployed):
    url,node,owner,device,_ = deployed
    async with connect("wss://"+url.removeprefix("https://").rstrip("/")+"/v1/nodes/ws",
                       additional_headers=auth(node)) as ws:
        await asyncio.wait_for(ws.recv(),5)
        await asyncio.to_thread(compose,"kill","-s","SIGKILL","hub-api")
        await asyncio.to_thread(compose,"up","-d","hub-api")
        async with asyncio.timeout(65), httpx.AsyncClient() as client:
            while True:
                try:
                    response = await client.get(url.rstrip("/")+"/v1/devices",headers=auth(owner))
                    if response.status_code == 200 and any(d["device_id"]==device and d["status"]=="offline"
                                                          for d in response.json()["devices"]):
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(1)
