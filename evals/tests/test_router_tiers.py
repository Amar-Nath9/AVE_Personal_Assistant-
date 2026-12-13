import pytest

from ave_hub.router import classify


@pytest.mark.parametrize("question,tier", [
    (" /DEVICES ", 0), ("pending approvals", 0), ("/invalid", 0),
    ("Summarize my files", 1), ("/cloud compare A || B", 2),
    ("/cloud synthesize A || B || C", 0),
])
def test_tier_classification(question, tier):
    assert classify(question)[0] == tier


@pytest.mark.parametrize("mode,consent,expected", [
    ("STRICT", True, False), ("ALLOW_CLOUD", False, False), ("ALLOW_CLOUD", True, True),
])
async def test_cloud_requires_release_and_policy(monkeypatch, mode, consent, expected):
    from types import SimpleNamespace

    from ave_hub import router
    from ave_hub.privacy import Span
    from ave_shared.operator_v1 import CloudRelease, PolicyView

    calls = []

    async def checked(*_):
        return PolicyView(action_mode="STRICT", privacy_mode=mode, version=2)

    async def cloud(settings, action, passages, recheck):
        await recheck()
        calls.append(passages)
        return "[PERSON_1] compared the notes."

    async def local(*_):
        return "Local answer"

    monkeypatch.setattr(router, "checked_policy", checked)
    monkeypatch.setattr(router, "local_json", local)
    state = SimpleNamespace(settings=SimpleNamespace(
        cloud_provider="openai", cloud_url="https://models.example.test/v1/chat/completions",
        cloud_model="test", cloud_key_file="fake", nlp_dir="fake",
    ), cloud_call=cloud, scrubber=lambda _: (lambda v: [Span(0, 5, "PERSON")] if v.startswith("Alice") else [], None))
    release = CloudRelease(provider="openai", origin="https://models.example.test") if consent else None
    reply = await router.synthesis(state, None, set(), "compare", ("Alice wrote notes", "Other notes"), release)
    assert bool(calls) is expected
    if expected:
        assert calls == [("[PERSON_1] wrote notes", "Other notes")]
        assert reply == "[Cloud] Alice compared the notes."
    else:
        assert reply == "[Local] Local answer"


@pytest.mark.parametrize("provider,path", [("openai", "/v1/chat/completions"), ("anthropic", "/v1/messages")])
async def test_cloud_serialization_contains_only_masked_fields(monkeypatch, tmp_path, provider, path):
    import json
    from types import SimpleNamespace

    import httpx
    from ave_hub import router

    (tmp_path / "key").write_text("fixture-key")
    requests = []

    def transport(request):
        requests.append(request)
        result = {"choices": [{"message": {"content": "[PERSON_1]"}}]} if provider == "openai" else {
            "content": [{"type": "text", "text": "[PERSON_1]"}]}
        return httpx.Response(200, json=result)

    async def address(_):
        return "8.8.8.8"

    async def check():
        pass

    monkeypatch.setattr(router, "public_address", address)
    monkeypatch.setattr(router, "pinned_transport", lambda *a, **kw: httpx.MockTransport(transport))
    settings = SimpleNamespace(cloud_provider=provider, cloud_url="https://models.example.test" + path,
                               cloud_model="test", operator_dir=str(tmp_path), cloud_key_file="key")
    assert await router.cloud_http(settings, "compare", ("[PERSON_1]", "Notes"), check) == "[PERSON_1]"
    assert len(requests) == 1
    assert b"[PERSON_1]" in requests[0].content and b"fixture-key" not in requests[0].content
    assert set(json.loads(requests[0].content)) <= {"model", "system", "messages", "stream", "max_tokens"}



async def test_device_status_places_online_devices_first(env):
    from time import time
    from uuid import uuid4

    from starlette.datastructures import Headers

    from ave_hub.auth import authenticate
    from ave_hub.router import tier_zero
    from conftest import LOGIN, headers

    app, db, *_ = env
    await db.execute("INSERT INTO devices(device_id,login,name,os,scopes,status) VALUES($1,$2,'Zulu','windows',ARRAY['node:heartbeat'],'online')",
                     uuid4(), LOGIN)
    identity = authenticate(Headers(headers(env)), app.state.settings, int(time()))
    reply = await tier_zero(app.state, identity, {"devices:read"}, "devices")
    assert reply.splitlines() == ["Zulu: ONLINE", "Laptop: OFFLINE"]
