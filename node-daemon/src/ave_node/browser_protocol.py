"""Stateless MCP transport for the node-local Playwright tool registry."""
from contextvars import ContextVar
import hmac
import secrets
from typing import get_args

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.server import MCPServer
from mcp.types import CallToolResult, Tool
from starlette.responses import Response

from ave_shared.operator_v2 import NodeCall

CATALOG = {get_args(model.model_fields["tool"].annotation)[0]: model.model_fields["args"].annotation
           for model in get_args(get_args(NodeCall)[0])
           if get_args(model.model_fields["tool"].annotation)[0].startswith("browser.")}


class BrowserMCP:
    def __init__(self, browser):
        self.browser = browser
        self.token = secrets.token_urlsafe(32)
        self.dispatch = ContextVar("browser_dispatch")
        server = MCPServer("AVE scoped browser")
        server.list_tools = self.list_tools
        server.call_tool = self.call_tool
        self.app = server.streamable_http_app(stateless_http=True, json_response=True, host="ave-browser.test")

    async def __aenter__(self):
        self.lifespan = self.app.router.lifespan_context(self.app)
        await self.lifespan.__aenter__()
        return self

    async def __aexit__(self, *args):
        await self.lifespan.__aexit__(*args)

    async def list_tools(self):
        return [Tool(name=name, input_schema=args.model_json_schema()) for name, args in CATALOG.items()]

    async def call_tool(self, name, arguments, context):
        call, revision = self.dispatch.get()
        if name != call.tool or arguments != call.args.model_dump(mode="json"):
            return CallToolResult(content=[], is_error=True)
        result = await self.browser.apply(call, revision)
        return CallToolResult(content=[], structured_content=result)

    async def verified_app(self, scope, receive, send):
        headers = [(k, v) for k, v in scope["headers"] if k == b"authorization"]
        if (len(headers) != 1 or not hmac.compare_digest(headers[0][1], ("Bearer " + self.token).encode())):
            await Response(status_code=403)(scope, receive, send)
            return
        await self.app(scope, receive, send)

    async def apply(self, call, revision):
        token = self.dispatch.set((call, revision))
        try:
            # In-process HTTP transport exposes no OS listener. Only this adapter has a token and live grant context.
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=self.verified_app), headers={"Authorization": "Bearer " + self.token},
            ) as http:
                transport = streamable_http_client("http://ave-browser.test/mcp", http_client=http)
                async with Client(transport, mode="legacy") as session:
                    result = await session.call_tool(call.tool, call.args.model_dump(mode="json"))
                    if result.is_error or result.structured_content is None:
                        raise ValueError("Browser MCP operation unavailable")
                    return result.structured_content
        finally:
            self.dispatch.reset(token)
