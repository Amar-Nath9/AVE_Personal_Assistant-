"""Opt-in desktop executor using authenticated Hub grants and a private profile."""
import asyncio
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import random
import sys
import tempfile
from uuid import uuid4

import httpx
from pydantic import Field
from websockets.asyncio.client import connect
from websockets.exceptions import WebSocketException

from ave_shared.client import Hash, decode
from ave_shared.models import Contract
from ave_shared.operator_v1 import Alias
from ave_shared.operator_v2 import DispatchFrame, Hello, HelloFrame, LookupFrame, Receipt, ReceiptFrame, Result, ResultFrame
from .browser_mcp import Browser
from .attached_browser import AttachedBrowser
from .browser_protocol import BrowserMCP
from .operator_ledger import Ledger
from . import cloud_vision, desktop_ui, screen_inspect

BROWSER_TOOLS = ("browser.navigate", "browser.tab", "browser.extract", "browser.click", "browser.fill")
DESKTOP_TOOLS = ("desktop.click", "desktop.type")


class BrowserConfig(Contract):
    site: Alias
    revision: Hash
    pages: dict[Alias, str] = Field(min_length=1, max_length=32)
    views: dict[Alias, dict[Alias, Alias]]
    controls: dict[Alias, dict[Alias, Alias]] = Field(default_factory=dict)
    bindings: dict[str, Hash]
    desktop: dict[Alias, desktop_ui.Surface] = Field(default_factory=dict)
    inspect_surface: Alias | None = None
    extension_path: str | None = None
    extension_origin: str | None = None
    cloud_nlp_dir: str | None = None
    cloud_provider_id: Hash | None = None
    cloud_fields: list[Alias] = Field(default_factory=list, max_length=8)


def checksum(dispatch):
    call = dispatch.call.model_dump(mode="json")
    data = {"job_id": str(dispatch.job_id), "step_no": dispatch.step_no,
            "target_device_id": str(dispatch.binding.target_device_id),
            "approver_device_id": str(dispatch.binding.approver_device_id),
            "resolved_resources": dispatch.binding.resources, "registry_digest": dispatch.binding.registry_digest,
            **call}
    return hashlib.sha256(json.dumps(data, separators=(",", ":"), sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def apply(node, http, instance, dispatch, cfg, browser, ledger, tools, capture, release):
    call = dispatch.call
    fields = {"effect_id": dispatch.effect_id, "digest": dispatch.digest}
    if (dispatch.binding.target_device_id != node.heartbeat.device_id or call.tool not in tools
            or checksum(dispatch) != dispatch.digest
            or cfg.bindings.get(call.tool) != dispatch.binding.registry_digest):
        return Result(**fields, status="blocked", data=None)
    if dispatch.expires_at <= datetime.now(timezone.utc):
        return Result(**fields, status="unavailable", data=None)
    write = call.tool in {"browser.navigate", "browser.click", "browser.fill"} or call.tool in DESKTOP_TOOLS
    receipt, _ = ledger.receipt(dispatch.effect_id, dispatch.digest)
    if write and receipt != "absent":
        data = {"tool": call.tool, "outcome": "applied"} if receipt == "applied" else None
        return Result.model_validate_json(json.dumps({"effect_id": str(dispatch.effect_id), "digest": dispatch.digest,
            "status": "ok" if data else "unknown", "data": data}))
    headers = (await node.headers()) | {"X-AVE-Instance": str(instance)}
    url = f"{node.http_url}/v1/jobs/{dispatch.job_id}/effects/{dispatch.effect_id}/authorize"
    reply = await http.post(url, headers=headers, json={"lease_id": str(dispatch.lease_id), "digest": dispatch.digest})
    if reply.status_code != 204 or dispatch.expires_at <= datetime.now(timezone.utc):
        return Result(**fields, status="blocked", data=None)
    if write and not ledger.start(dispatch.effect_id, dispatch.digest):
        return Result(**fields, status="unknown", data=None)
    try:
        async with asyncio.timeout(min(16 if call.tool == "screen.inspect" else 5, max(0, (dispatch.expires_at - datetime.now(timezone.utc)).total_seconds()))):
            if call.tool == "screen.inspect":
                if call.args.provider == "cloud":
                    if release is None or call.args.surface != cfg.inspect_surface:
                        raise ValueError("No source-side release")
                    from ave_shared.vision_release import CloudImage
                    lines = release.consume(call.args.turn, dispatch.binding.target_device_id,
                                            dispatch.binding.resources.get("provider_id"), call.args.release,
                                            datetime.now(timezone.utc))
                    raw = CloudImage(released_at=release.timestamp, lines=lines).model_dump_json().encode()
                    media_type = "application/json"
                else:
                    raw = capture.take(call)
                    media_type = "image/png"
                headers = (await node.headers()) | {
                    "X-AVE-Instance": str(instance), "X-AVE-Lease": str(dispatch.lease_id),
                    "X-AVE-Digest": dispatch.digest, "Content-Type": media_type,
                }
                response = await http.post(f"{node.http_url}/v1/operator/vision/{dispatch.effect_id}/image",
                                           headers=headers, content=raw, timeout=15)
                response.raise_for_status()
                data = response.json()
            elif call.tool in DESKTOP_TOOLS:
                surface = cfg.desktop[call.args.surface]
                frozen = dispatch.binding.resources["control_fingerprint"]
                data = await asyncio.to_thread(desktop_ui.apply, surface, call, frozen, dispatch.expires_at)
            else:
                data = await browser.apply(call, dispatch.binding.resources.get("page_revision"))
        wire = Result.model_validate_json(json.dumps({"effect_id": str(dispatch.effect_id), "digest": dispatch.digest,
                                                      "status": "ok", "data": data}))
        if write:
            ledger.finish(dispatch.effect_id, dispatch.digest, "applied")
        return wire
    except Exception:
        # Browser/provider errors can contain document text. Send only the bounded status.
        return Result(**fields, status="unknown" if write else "unavailable", data=None)


async def run(node, path):
    from playwright.async_api import async_playwright

    path = Path(path).resolve(strict=True)
    config = decode(BrowserConfig, path.read_bytes())
    if config.extension_path is not None:
        if not sys.stdin.isatty() or input("Open a dedicated AVE Chromium window? Type attach: ") != "attach":
            raise ValueError("Local browser attachment consent required")
        browser = AttachedBrowser(config.site, config.pages, config.views, config.controls,
                                  config.extension_path, config.extension_origin or "")
    else:
        browser = Browser(config.site, config.pages, config.views, config.controls)
    tools = BROWSER_TOOLS + (DESKTOP_TOOLS if config.desktop and sys.platform == "win32" else ())
    capture = screen_inspect.LocalCapture()
    release = None
    if config.inspect_surface is not None:
        surface = config.desktop[config.inspect_surface]
        if config.cloud_provider_id is not None:
            if config.cloud_nlp_dir is None:
                raise ValueError("Cloud release requires a local Presidio model")
            release = await cloud_vision.consent(surface, config.cloud_fields, config.cloud_nlp_dir,
                                                 config.cloud_provider_id, node.heartbeat.device_id)
        else:
            await capture.consent(surface)
        if capture.preview is not None or release is not None:
            tools += ("screen.inspect",)
    device = node.heartbeat.device_id
    ledger_path = path.with_name(f"operator-{device}.sqlite3")
    with Ledger(ledger_path) as ledger, tempfile.TemporaryDirectory(prefix="ave-chromium-") as profile:
        async with (async_playwright() as playwright, httpx.AsyncClient(trust_env=False, timeout=5) as http,
                    BrowserMCP(browser) as browser_mcp):
            await browser.start(playwright, profile)
            retry = 1
            try:
                while True:
                    try:
                        instance = uuid4()
                        endpoint = node.http_url.replace("https:", "wss:", 1) + "/v1/operator/node"
                        handshake = await node.headers()
                        async with connect(endpoint, additional_headers=handshake, subprotocols=["ave.executor.v1"],
                                           proxy=None, max_size=65536, ping_interval=20, ping_timeout=10) as ws:
                            if ws.subprotocol != "ave.executor.v1":
                                raise ValueError("Executor protocol unavailable")
                            await ws.send(HelloFrame(v=1, type="hello",
                                payload=Hello(device_id=device, instance=instance, tools=[tool for tool in tools if tool in config.bindings])).model_dump_json())
                            retry = 1
                            while True:
                                try:
                                    message = await asyncio.wait_for(ws.recv(), 15)
                                except TimeoutError:
                                    if node.broker and (await node.headers())["Authorization"] != handshake["Authorization"]:
                                        break
                                    continue
                                if not isinstance(message, str):
                                    raise ValueError("Expected text frame")
                                frame = decode(DispatchFrame | LookupFrame, message)
                                if isinstance(frame, LookupFrame):
                                    key = frame.payload
                                    state, outcome = ledger.receipt(key.effect_id, key.digest)
                                    result = ReceiptFrame(v=1, type="receipt", payload=Receipt(
                                        effect_id=key.effect_id, digest=key.digest, state=state, outcome=outcome))
                                else:
                                    result = ResultFrame(v=1, type="result", payload=await apply(
                                        node, http, instance, frame.payload, config, browser_mcp, ledger, tools, capture, release))
                                await ws.send(result.model_dump_json())
                    except (OSError, ValueError, TimeoutError, httpx.HTTPError, WebSocketException):
                        await asyncio.sleep(random.uniform(1, retry))
                        retry = min(30, retry * 2)
            finally:
                if isinstance(browser, AttachedBrowser):
                    await browser.close()
                else:
                    await browser.context.close()
