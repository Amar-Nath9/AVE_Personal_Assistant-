"""Static, operator-pinned MCP connectors. Models cannot choose a destination."""
import asyncio
import hashlib
import ipaddress
import json
from pathlib import Path
import re
import socket
from typing import Annotated, Literal, get_args
from urllib.parse import urlsplit

import httpx
import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult
from pydantic import Field, TypeAdapter

from ave_shared.client import Hash, UID, decode
from ave_shared.models import Contract
from ave_shared.operator_v1 import Alias, Body, Short, ToolCall
from .auth import Rejected
from .policy import WRITES
from . import reader

TAILNET = ipaddress.ip_network("100.64.0.0/10")
TOOLS = {get_args(model.model_fields["tool"].annotation)[0]: model.model_fields["args"].annotation
         for model in get_args(get_args(ToolCall)[0])}
ALIASES = {
    "calendar.list": ("calendar",), "calendar.update": ("calendar", "event"),
    "email.list": ("folder",), "email.send": ("to",),
    "tasks.list": ("list",), "tasks.complete": ("list", "task"),
    "node.run_script": ("script",),
}


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def origin(url):
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname
            or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", parts.hostname)
            or ".." in parts.hostname or parts.netloc not in {parts.hostname, f"{parts.hostname}:443"}
            or not re.fullmatch(r"/[A-Za-z0-9/_-]*", parts.path)
            or parts.query or parts.fragment or "?" in url or "#" in url
            or url != parts.geturl()):
        raise ValueError("Invalid connector destination")
    return parts


def pinned_transport(library, url, address, *, limit, valid_methods):
    parts = origin(url)

    class BoundedStream(library.AsyncByteStream):
        def __init__(self, upstream):
            self.upstream = upstream

        async def __aiter__(self):
            size = 0
            async for chunk in self.upstream:
                size += len(chunk)
                if size > limit:
                    raise ValueError("Oversized upstream response")
                yield chunk

        async def aclose(self):
            await self.upstream.aclose()

    class Pinned(library.AsyncHTTPTransport):
        async def handle_async_request(self, request):
            if str(request.url) != url or request.method not in valid_methods:
                raise ValueError("Unexpected upstream destination")
            request.url = request.url.copy_with(host=address)
            request.headers["host"] = parts.netloc
            request.headers["accept-encoding"] = "identity"
            request.extensions["sni_hostname"] = parts.hostname
            response = await super().handle_async_request(request)
            if response.headers.get("content-encoding", "identity").lower() != "identity":
                await response.aclose()
                raise ValueError("Unexpected upstream encoding")
            response.stream = BoundedStream(response.stream)
            return response

    return Pinned(trust_env=False)


async def public_address(url):
    host = origin(url).hostname
    records = await asyncio.get_running_loop().getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = sorted({item[4][0] for item in records})
    if not addresses or any(not ipaddress.ip_address(address).is_global for address in addresses):
        raise ValueError("Nonpublic cloud destination")
    return addresses[0]


def secret_file(root, name):
    path = Path(name)
    candidate = path.resolve() if path.is_absolute() else (root / path).resolve()
    if not candidate.is_relative_to(root.resolve()) or not candidate.is_file():
        raise ValueError("Invalid operator file")
    return candidate


class Binding(Contract):
    tool: str
    target_device_id: UID
    origin: str
    mcp_path: str
    address: str
    account_id: Alias
    credential_file: str
    visibility: Literal["private", "external"]
    allowed_aliases: dict[Alias, Short]
    script_sha256: Hash | None

    @property
    def url(self):
        return self.origin + self.mcp_path

    @property
    def fingerprint(self):
        return digest(self.model_dump(mode="json", exclude={"credential_file"}))

    def resolve(self, call):
        args = call.args.model_dump()
        try:
            resources = {args[field]: self.allowed_aliases[args[field]]
                         for field in ALIASES.get(call.tool, ())}
            if call.tool == "node.run_script" and (args["sha256"] != self.script_sha256
                                                  or resources[args["script"]] != "disk-space-report"):
                raise KeyError
            return resources
        except KeyError:
            raise Rejected(403, "policy_blocked") from None


class Item(Contract):
    id: Short
    revision: Short
    text: Body


class ReadResult(Contract):
    items: Annotated[list[Item], Field(max_length=10)]


class Applied(Contract):
    effect_id: UID
    receipt_id: Short
    state: Literal["applied"]


class Absent(Contract):
    state: Literal["definitively_absent", "unknown"]


class ReceiptArgs(Contract):
    effect_id: UID


def schemas_match(actual, expected):
    def normalize(value):
        if isinstance(value, dict):
            return {key: normalize(item) for key, item in value.items() if key not in {"title", "$schema"}}
        if isinstance(value, list):
            return [normalize(item) for item in value]
        return value

    return normalize(actual) == normalize(expected)


class Registry:
    def __init__(self, bindings=(), root=Path("/run/ave-operator"), transport_factory=None):
        self.root = root
        self.bindings = {}
        self.transport_factory = transport_factory or pinned_transport
        self.slots = asyncio.Semaphore(2)
        for binding in bindings:
            key = (binding.target_device_id, binding.tool)
            scheme = origin(binding.url)
            address = ipaddress.ip_address(binding.address)
            if (key in self.bindings or binding.tool not in TOOLS or binding.origin != f"https://{scheme.netloc}"
                    or not binding.mcp_path.startswith("/") or not (address.is_private or address in TAILNET)
                    or address.is_unspecified or address.is_link_local or address.is_multicast):
                raise ValueError("Invalid MCP binding")
            self.bindings[key] = binding

    @classmethod
    def load(cls, settings):
        if not settings.app_registry_file:
            return cls()
        root = Path(settings.operator_dir)
        path = secret_file(root, settings.app_registry_file)
        if path.stat().st_size > 128 * 1024:
            raise ValueError("Oversized operator registry")
        return cls(decode(list[Binding], path.read_bytes()), root)

    def get(self, target, tool):
        return self.bindings.get((target, tool))

    async def _call(self, binding, name, args, result_type, metadata=None):
        key = secret_file(self.root, binding.credential_file).read_text(encoding="utf-8").strip()
        if not key or len(key) > 4096 or any(c.isspace() for c in key):
            raise ValueError("Invalid connector credential")
        transport = self.transport_factory(httpx2, binding.url, binding.address, limit=32768,
                                           valid_methods={"GET", "POST", "DELETE"})
        async with asyncio.timeout(10), self.slots, httpx2.AsyncClient(
            transport=transport, follow_redirects=False, trust_env=False,
            headers={"Authorization": f"Bearer {key}"},
        ) as http:
            connection = streamable_http_client(binding.url, http_client=http, max_sse_event_size=32768)
            async with Client(connection, mode="legacy") as client:
                catalog = await client.list_tools()
                listing = {tool.name: tool for tool in catalog.tools}
                if catalog.next_cursor or len(listing) != len(catalog.tools):
                    raise ValueError("Unexpected connector pagination")
                expected = {binding.tool}
                if binding.tool in WRITES:
                    expected.add("effect.receipt")
                if set(listing) != expected:
                    raise ValueError("Unexpected connector tool list")
                for tool, schema in listing.items():
                    input_model = ReceiptArgs if tool == "effect.receipt" else TOOLS[tool]
                    output_model = Applied | Absent if tool == "effect.receipt" else (
                        Applied if tool in WRITES else ReadResult)
                    if (schema.meta or not schemas_match(schema.input_schema, input_model.model_json_schema())
                            or not schemas_match(schema.output_schema, TypeAdapter(output_model).json_schema())):
                        raise ValueError("Connector schema mismatch")
                result = await client.session.call_tool(name, args, meta=metadata)
                if not isinstance(result, CallToolResult) or result.is_error or result.structured_content is None:
                    raise ValueError("Connector call failed")
                return decode(result_type, canonical(result.structured_content))

    async def lookup(self, binding, effect_id):
        return await self._call(binding, "effect.receipt", {"effect_id": str(effect_id)}, Applied | Absent)

    async def apply(self, binding, call, resources, metadata):
        args = call.args.model_dump(mode="json", by_alias=True)
        outcome = await self._call(binding, call.tool, args,
                                   Applied if call.tool in WRITES else ReadResult, metadata)
        if isinstance(outcome, Applied):
            return outcome, "Applied"
        if call.tool == "web.search" and len(outcome.items) > 5:
            raise ValueError("Oversized search result")
        return None, reader.summarize(call.tool.split(".")[0], outcome.items)
