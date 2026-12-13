from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
from conftest import DDL, headers

import pytest

from ave_hub.contacts_mcp import merge_contacts
from ave_hub.messaging_mcp import StepClaim
from ave_shared.vision_release import Release, release_digest, render, scrub_lines
from ave_node.tab_host import selected_context


@pytest.mark.parametrize("path", ["/checkout", "/bank", "/payments", "/credential-manager"])
def test_active_tab_rejects_protected_exact_catalog_match(path):
    url = "https://fixture.example" + path
    with pytest.raises(ValueError):
        selected_context(url, "Fixture", "", {"home": url})


def test_active_tab_uses_exact_catalog_and_bounds_selection():
    url = "https://fixture.example/page"
    assert selected_context(url, "Fixture", "Hello", {"home": url})["page"] == "home"
    with pytest.raises(ValueError):
        selected_context(url + "?next=/checkout", "Fixture", "", {"home": url})


def test_contact_federation_preserves_ambiguous_sources():
    laptop, handset = uuid4(), uuid4()
    fixture = {"ref": "sam", "label": "Sam", "revision": "a" * 64, "masked": "Ending 0123"}
    entries = merge_contacts([(laptop, [fixture, fixture]), (handset, [fixture])])
    assert len(entries) == 2
    assert {entry["source_device_id"] for entry in entries} == {laptop, handset}


def test_mcp_metadata_is_closed():
    row = {"job_id": uuid4(), "effect_id": uuid4(), "lease_id": uuid4(), "step_no": 0, "digest": "a"*64}
    assert StepClaim(**row).step_no == 0
    with pytest.raises(ValueError):
        StepClaim(**(row | {"approved": True}))


def test_vision_release_binds_provider_pixels_and_one_use():
    turn, device = uuid4(), uuid4()
    lines = ["Workshop schedule", "Morning session"]
    png = render(lines)
    now = datetime.now(timezone.utc)
    release = Release(turn, device, "fixture", lines, now)
    checksum = release_digest(turn, device, "fixture", png)
    assert checksum != release_digest(turn, device, "other", png)
    assert checksum != release_digest(turn, device, "fixture", render(["Different"]))
    assert release.consume(turn, device, "fixture", checksum, now) == lines
    with pytest.raises(ValueError):
        release.consume(turn, device, "fixture", checksum, now)
    with pytest.raises(ValueError):
        Release(turn, device, "fixture", lines, now).consume(turn, device, "fixture", checksum, now+timedelta(seconds=60))


def test_cloud_reconstruction_drops_pii_and_known_secrets():
    lines = scrub_lines(["Workshop schedule", "Jane Example", "password example"],
                        lambda line: line == "Jane Example")
    assert lines == ["Workshop schedule", "[redacted]", "[redacted]"]
    with pytest.raises(ValueError):
        render(["Contact alice@example.test"])


async def test_mcp_catalog_and_unbound_send_are_gated(operator_env):
    app, db, _, _, _ = operator_env
    await db.execute(DDL.with_name("005_device_operator.sql").read_text(encoding="utf-8"))
    await db.execute(DDL.with_name("006_vision_release.sql").read_text(encoding="utf-8"))
    scopes = ["jobs:read", "jobs:write", "approvals:write"]

    def request_headers():
        return headers(operator_env, claims={"scopes": scopes}) | {
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": "2025-03-26",
        }

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8000") as client:
            path = "/v1/mcp/messaging"
            message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
            denied = await client.post(path, headers=headers(operator_env), json=message)
            assert denied.status_code == 403
            result = await client.post(path, headers=request_headers(), json=message)
            assert result.status_code == 200, result.text
            assert [tool["name"] for tool in result.json()["result"]["tools"]] == ["message.send"]
            call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "message.send", "arguments": {"channel": "sms", "recipient": "sam",
                    "body": "Meeting finished", "revision": "a"*64, "subject": None},
                "_meta": {"job_id": str(uuid4()), "effect_id": str(uuid4()), "lease_id": str(uuid4()),
                          "step_no": 0, "digest": "a"*64}}}
            result = await client.post(path, headers=request_headers(), json=call)
            assert result.status_code == 200, result.text
            assert result.json()["result"]["isError"] is True
            assert await db.fetchval("SELECT count(*) FROM client_approvals") == 0


async def test_contact_federation_fans_out_and_replays_same_jobs(operator_env):
    from types import SimpleNamespace

    from ave_hub.job_worker import run_once
    from ave_hub.operator_policy import Binding, NodeRegistry
    from ave_shared.operator_v2 import Contact, ContactResult, Result

    app, db, _, _, requester = operator_env
    await db.execute(DDL.with_name("005_device_operator.sql").read_text(encoding="utf-8"))
    sources = [uuid4(), uuid4(), uuid4()]
    for i, source in enumerate(sources):
        await db.execute("""
            INSERT INTO devices(device_id,login,name,os,status,scopes)
            SELECT $1,login,$4,'android',$2,ARRAY['node:heartbeat','node:connect','node:execute']
            FROM devices WHERE device_id=$3
        """, source, "online" if i < 2 else "offline", requester, f"Contact source {i}")
    app.state.node_registry = NodeRegistry([
        Binding(target=source, tool="contacts.lookup", key="sms", resources={}, revision="a"*64, trusted_messages=[])
        for source in sources
    ])
    app.state.executor_gateway.sessions = {
        source: SimpleNamespace(tools={"contacts.lookup"}) for source in sources[:2]
    }

    async def exchange(state, target, frame, tool, timeout):
        assert target in sources[:2] and tool == "contacts.lookup"
        item = Contact(ref="sam", label="Sam", masked="Ending 0123", revision="a"*64)
        return Result(effect_id=frame.payload.effect_id, digest=frame.payload.digest, status="ok",
                      data=ContactResult(tool=tool, items=[item]))

    app.state.executor_gateway.exchange = exchange
    query = {"request_id": str(uuid4()), "query": "Sam", "channel": "sms"}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        async def search():
            return await client.post("/v1/operator/contacts/search", json=query,
                headers=headers(operator_env, claims={"scopes": ["jobs:read", "jobs:write"]}))
        first = await search()
        assert first.status_code == 200, first.text
        assert len(first.json()["pending"]) == 2
        assert first.json()["unavailable"] == [str(sources[2])]
        assert await run_once(app.state)
        assert await run_once(app.state)
        again = await search()
        assert again.status_code == 200, again.text
        assert not again.json()["pending"]
        assert {entry["source_device_id"] for entry in again.json()["contacts"]} == set(map(str, sources[:2]))
        assert await db.fetchval("SELECT count(*) FROM agent_jobs") == 2


async def test_real_attached_cdp_keeps_scripts_off(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    if os.getenv("AVE_TEST_ATTACHED_BROWSER") != "1":
        pytest.skip("Requires optional Chromium and a desktop session")
    from playwright.async_api import async_playwright
    from ave_node import attached_browser
    from ave_shared.operator_v2 import BrowserNavigate, NavigateArgs, BrowserExtract, ExtractArgs

    async def fixture(url):
        assert url == "https://fixture.example/page"
        return "<!doctype html><title>AVE fixture</title><script>document.title='unexpected'</script><p data-testid='field'>Fixture text</p>"

    monkeypatch.setattr(attached_browser, "fetch_document", fixture)
    extension = Path(__file__).resolve().parents[2] / "browser-extension"
    async with async_playwright() as playwright:
        browser = attached_browser.AttachedBrowser("fixture", {"home": "https://fixture.example/page"},
            {"home": {"label": "field"}}, {}, extension, "chrome-extension://"+"a"*32+"/")
        await browser.start(playwright, str(tmp_path))
        try:
            await browser.apply(BrowserNavigate(tool="browser.navigate", args=NavigateArgs(site="fixture", page="home")))
            assert await browser.page.title() == "AVE fixture"
            browser.mailbox.accept({"kind":"select","url":"https://fixture.example/page",
                                    "title":"AVE fixture","selection":"Fixture text","marker":browser.marker})
            reply = await browser.apply(BrowserExtract(tool="browser.extract",
                                                        args=ExtractArgs(site="fixture", view="label")))
            assert reply["text"] == "Fixture text"
        finally:
            await browser.close()
