"""CDP only for a process launched by AVE with a disposable offline profile."""
import asyncio
from contextlib import suppress
import os
from pathlib import Path
import re
import secrets
import time

from .browser_mcp import Browser, fetch_document
from .tab_host import TabMailbox


class AttachedBrowser(Browser):
    def __init__(self, site, pages, views, controls, extension, extension_origin):
        super().__init__(site, pages, views, controls)
        self.extension = Path(extension).resolve(strict=True)
        if not re.fullmatch(r"chrome-extension://[a-p]{32}/", extension_origin):
            raise ValueError("A pinned extension origin is required")
        self.extension_origin = extension_origin
        self.process = self.connection = self.mailbox_server = None
        self.marker = self.inflight = None

    async def start(self, playwright, profile):
        self.profile = Path(profile)
        token = secrets.token_urlsafe(32)
        self.mailbox = TabMailbox(self.pages, token)
        self.mailbox_server = await asyncio.start_server(self.mailbox.handle, "127.0.0.1", 0, limit=4096)
        port = self.mailbox_server.sockets[0].getsockname()[1]
        channel = f"{port},{token},{self.extension_origin}"
        args = [playwright.chromium.executable_path, f"--user-data-dir={profile}", "--remote-debugging-address=127.0.0.1",
                "--remote-debugging-port=0", f"--disable-extensions-except={self.extension}",
                f"--load-extension={self.extension}", "--proxy-server=http://127.0.0.1:1",
                "--proxy-bypass-list=<-loopback>", "--disable-quic", "--disable-background-networking",
                "--force-webrtc-ip-handling-policy=disable_non_proxied_udp", "--no-first-run", "about:blank"]
        self.process = await asyncio.create_subprocess_exec(
            *args, env=os.environ | {"AVE_TAB_SESSION": channel},
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            async with asyncio.timeout(15):
                discovery = self.profile / "DevToolsActivePort"
                while not discovery.exists():
                    if self.process.returncode is not None:
                        raise ValueError("Managed Chromium did not start")
                    await asyncio.sleep(.1)
                port, socket = discovery.read_text(encoding="ascii").splitlines()[:2]
                if not re.fullmatch(r"/devtools/browser/[0-9a-f-]+", socket) or not 1 <= int(port) <= 65535:
                    raise ValueError("Invalid private CDP endpoint")
                self.connection = await playwright.chromium.connect_over_cdp(f"ws://127.0.0.1:{port}{socket}")
                self.context = self.connection.contexts[0]
                await self.context.set_offline(True)
                await self.context.route("**/*", self.route)
                await self.context.route_web_socket("**/*", lambda ws: ws.close())
                self.page = self.context.pages[0]
                cdp = await self.context.new_cdp_session(self.page)
                await cdp.send("Emulation.setScriptExecutionDisabled", {"value": True})
                await cdp.send("Network.enable")
                await cdp.send("Network.setBypassServiceWorker", {"bypass": True})
                self.context.on("page", lambda page: asyncio.create_task(page.close()) if page != self.page else None)
        except BaseException:
            await self.close()
            raise

    async def route(self, route):
        request = route.request
        if (self.inflight is not None and request.url == self.inflight[0] and request.method == "GET"
                and request.is_navigation_request() and request.frame == self.page.main_frame):
            await route.fulfill(status=200, content_type="text/html", body=self.inflight[1],
                                headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; frame-src 'none'"})
        else:
            await route.abort()

    async def close(self):
        if self.mailbox_server is not None:
            self.mailbox_server.close()
            if self.mailbox.writer is not None:
                self.mailbox.writer.close()
            await self.mailbox_server.wait_closed()
        if self.connection is not None:
            with suppress(Exception):
                await self.connection.close()
        if self.process is not None and self.process.returncode is None:
            self.process.terminate()
            await self.process.wait()

    def selected(self):
        tab = self.mailbox.current
        if tab is None:
            raise ValueError("Select the current AVE tab with its toolbar button")
        if (tab["marker"] != self.marker or tab["expires"] <= time.monotonic()
                or tab["page"] != self.current or f'{tab["url"]}#ave-{self.marker}' != self.page.url):
            raise ValueError("Tab selection changed")
        return tab

    async def apply(self, call, frozen_revision=None):
        if call.tool == "browser.navigate":
            import hashlib

            if call.args.site != self.site:
                raise ValueError("Catalog site mismatch")
            url = self.pages[call.args.page]
            document = await fetch_document(url)
            self.marker = secrets.token_hex(32)
            address = f"{url}#ave-{self.marker}"
            self.inflight = (url, document)
            self.mailbox.current = None
            try:
                await self.page.goto("about:blank", wait_until="domcontentloaded", timeout=2500)
                await self.page.goto(address, wait_until="domcontentloaded", timeout=5000)
                if self.page.url != address:
                    raise ValueError("Managed tab navigated outside its catalog")
                self.current, self.revision = call.args.page, hashlib.sha256(document.encode()).hexdigest()
            finally:
                self.inflight = None
            return {"tool": call.tool, "outcome": "applied"}
        self.selected()
        return await super().apply(call, frozen_revision)
