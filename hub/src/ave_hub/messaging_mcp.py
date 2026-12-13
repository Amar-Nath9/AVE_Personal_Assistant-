"""Authenticated MCP access to the existing job reservation and effect worker."""
from contextvars import ContextVar
import os
import re
from typing import Annotated

from fastapi import APIRouter, Request
from mcp.server import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import CallToolResult, Tool
from pydantic import Field
from starlette.responses import Response

from ave_shared.client import Hash, UID, decode
from ave_shared.models import Contract
from ave_shared.operator_v2 import ContactArgs, MessageArgs
from . import job_store as jobs, job_worker
from .auth import Rejected
from .client_routes import bounded_body
from .routes import identity_for

router = APIRouter()
invocation = ContextVar("operator_mcp_invocation")


class StepClaim(Contract):
    job_id: UID
    effect_id: UID
    lease_id: UID
    step_no: Annotated[int, Field(ge=0, le=7)]
    digest: Hash


class JobMCP:
    def __init__(self, kind, tool, arguments):
        self.kind, self.tool, self.arguments = kind, tool, arguments
        self.path = "/v1/mcp/" + kind
        self.scopes = jobs.WRITE | (jobs.APPROVE if tool == "message.send" else set())
        server = MCPServer("AVE " + kind)
        server.list_tools = self.list_tools
        server.call_tool = self.call_tool
        private_host = os.getenv("AVE_MCP_HOST", "")
        if private_host and not re.fullmatch(r"[a-z0-9-]+\.[a-z0-9-]+\.ts\.net", private_host):
            raise ValueError("AVE_MCP_HOST must be an exact tailnet HTTPS hostname")
        hosts = ["localhost", "localhost:*", "127.0.0.1", "127.0.0.1:*"]
        origins = ["http://localhost:*", "http://127.0.0.1:*"]
        if private_host:
            hosts.extend([private_host, private_host + ":443"])
            origins.append("https://" + private_host)
        self.app = server.streamable_http_app(
            streamable_http_path=self.path, json_response=True, stateless_http=True, max_request_body_size=16384,
            transport_security=TransportSecuritySettings(allowed_hosts=hosts, allowed_origins=origins),
        )

    async def list_tools(self):
        return [Tool(name=self.tool, input_schema=self.arguments.model_json_schema())]

    async def call_tool(self, name, arguments, context):
        state, identity, metadata = invocation.get()
        try:
            if name != self.tool or metadata is None:
                raise Rejected(403, "forbidden")
            claim = decode(StepClaim, metadata)
            args = self.arguments.model_validate(arguments)
            async with state.store.pool.acquire() as conn:
                await state.store.check_client(identity, self.scopes, conn)
                row = await conn.fetchrow("""
                    SELECT j.* FROM agent_jobs j JOIN job_steps s ON s.job_id=j.job_id AND s.step_no=j.step
                    WHERE j.job_id=$1 AND j.requester=$2 AND j.owner_login=$3 AND j.lease_id=$4
                    AND s.step_no=$5 AND s.effect_id=$6 AND s.digest=$7 AND s.phase='reserved'
                """, claim.job_id, identity.claims.sub, identity.claims.login, claim.lease_id,
                    claim.step_no, claim.effect_id, claim.digest)
            if not row:
                raise Rejected(403, "forbidden")
            _, call = job_worker.plan_entry(row)
            if call.tool != name or call.args != args or not await job_worker.prepare(state, row, grant=True):
                raise Rejected(403, "forbidden")
            if not await job_worker.execute_once(state, row):
                return CallToolResult(content=[], structured_content={"state": "running"})
            async with state.store.pool.acquire() as conn:
                await state.store.check_client(identity, self.scopes, conn)
                saved = await conn.fetchrow("SELECT phase,summary FROM job_steps WHERE effect_id=$1", claim.effect_id)
            if not saved or saved["phase"] != "applied":
                return CallToolResult(content=[], structured_content={"state": "pending"})
            output = state.operator_outputs.get((claim.job_id, claim.step_no))
            return CallToolResult(content=[], structured_content={"state": "applied", "outcome": saved["summary"],
                **({"data": output[1].model_dump(mode="json")} if output and name == "contacts.lookup" else {})})
        except (Rejected, ValueError, TypeError, RecursionError):
            return CallToolResult(content=[], is_error=True)

    async def handle(self, request):
        import json

        state = request.app.state
        identity = identity_for(request)
        await jobs.authorized(state, identity, self.scopes)
        body = await bounded_body(request, 16384)
        metadata = None
        if body:
            try:
                raw = decode(dict[str, object], body)
                if raw.get("method") == "tools/call":
                    metadata = json.dumps(raw["params"]["_meta"])
            except (ValueError, KeyError, AttributeError, TypeError, RecursionError):
                raise Rejected(422, "invalid_body") from None
        return MCPResponse(self.app, request, body, (state, identity, metadata))


class MCPResponse(Response):
    def __init__(self, app, request, body, binding):
        super().__init__()
        self.app, self.request, self.payload, self.binding = app, request, body, binding

    async def __call__(self, scope, receive, send):
        first = True

        async def replay():
            nonlocal first
            if first:
                first = False
                return {"type": "http.request", "body": self.payload, "more_body": False}
            return await receive()

        token = invocation.set(self.binding)
        try:
            await self.app(scope, replay, send)
        finally:
            invocation.reset(token)


@router.api_route("/v1/mcp/contacts", methods=["GET", "POST", "DELETE"])
async def contacts(request: Request):
    return await request.app.state.operator_mcps[0].handle(request)


@router.api_route("/v1/mcp/messaging", methods=["GET", "POST", "DELETE"])
async def messaging(request: Request):
    return await request.app.state.operator_mcps[1].handle(request)


def endpoints():
    return JobMCP("contacts", "contacts.lookup", ContactArgs), JobMCP("messaging", "message.send", MessageArgs)
