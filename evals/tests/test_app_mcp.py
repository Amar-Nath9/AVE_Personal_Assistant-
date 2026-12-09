import pytest

from ave_hub.app_mcp import origin


@pytest.mark.parametrize("url", [
    "http://public.test/mcp", "https://user@public.test/mcp",
    "https://public.test/mcp?next=elsewhere", "https://public.test/mcp#x",
])
def test_connector_destination_is_closed(url):
    with pytest.raises(ValueError):
        origin(url)


async def test_stateless_mcp_structured_search(tmp_path, monkeypatch):
    from uuid import uuid4

    import httpx2
    from mcp.server import MCPServer
    from mcp.types import CallToolResult, Tool

    from ave_hub.app_mcp import Binding, ReadResult, Registry
    from ave_shared.operator_v1 import SearchArgs, SearchCall

    server = MCPServer("AVE fixture")

    async def listing():
        return [Tool(name="web.search", input_schema=SearchArgs.model_json_schema(),
                     output_schema=ReadResult.model_json_schema())]

    async def run(name, arguments, context):
        assert name == "web.search" and arguments == {"query": "nature"}
        return CallToolResult(content=[], structured_content={
            "items": [{"id": "one", "revision": "r1", "text": "A locally rendered result."}]
        })

    monkeypatch.setattr(server, "list_tools", listing)
    monkeypatch.setattr(server, "call_tool", run)
    asgi = server.streamable_http_app(stateless_http=True, json_response=True, host="apps.test")
    (tmp_path / "key").write_text("fixture-only")
    target = uuid4()
    binding = Binding(tool="web.search", target_device_id=target, origin="https://apps.test",
                      mcp_path="/mcp", address="10.0.0.5", account_id="test", credential_file="key",
                      visibility="private", allowed_aliases={}, script_sha256=None)
    registry = Registry([binding], root=tmp_path,
                        transport_factory=lambda *_, **__: httpx2.ASGITransport(app=asgi))
    async with asgi.router.lifespan_context(asgi):
        outcome, summary = await registry.apply(
            binding, SearchCall(tool="web.search", args=SearchArgs(query="nature")), {}, None)
    assert outcome is None
    assert summary == "A locally rendered result."
