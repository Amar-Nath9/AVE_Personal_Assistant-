"""Inspect and interact with an explicitly cataloged, isolated document."""
import asyncio
import hashlib
import ipaddress
import re
import socket
from urllib.parse import urlsplit

import httpx

DENY = re.compile(
    r"bank|checkout|payment|credential|password|brokerage|trading|finance|login|oauth|upi",
    re.IGNORECASE,
)
MAX_DOCUMENT = 512 * 1024


def eligible_url(url):
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or not parsed.hostname.isascii()
            or parsed.netloc != parsed.hostname or parsed.query or parsed.fragment or "%" in url
            or DENY.search(url) or not re.fullmatch(r"/[a-zA-Z0-9_./-]*", parsed.path)
            or any(part in {".", ".."} for part in parsed.path.split("/"))):
        raise ValueError("Protected or unrecognized destination")
    return parsed


async def fetch_document(url):
    parsed = eligible_url(url)
    addresses = await asyncio.get_running_loop().getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
    ips = sorted({record[4][0] for record in addresses})
    if not ips or not all(ipaddress.ip_address(ip).is_global for ip in ips):
        raise ValueError("Nonpublic browser destination")
    pinned = httpx.URL(url).copy_with(host=ips[0])
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=5) as client:
        async with client.stream("GET", pinned, headers={"Host": parsed.hostname, "Accept-Encoding": "identity"},
                                 extensions={"sni_hostname": parsed.hostname}) as response:
            if (response.status_code != 200 or response.headers.get("content-encoding", "identity") != "identity"
                    or response.headers.get("content-type", "").split(";", 1)[0] != "text/html"):
                raise ValueError("Unrecognized browser document")
            document = bytearray()
            async for chunk in response.aiter_raw():
                document.extend(chunk)
                if len(document) > MAX_DOCUMENT:
                    raise ValueError("Oversized browser document")
            return document.decode("utf-8", errors="strict")


class Browser:
    """Chromium renders catalog pages with no browser-side network or scripts."""

    def __init__(self, site, pages, views, controls=None):
        self.site, self.pages, self.views = site, pages, views
        self.controls = controls or {}
        for url in pages.values():
            eligible_url(url)
        self.context = self.page = self.current = self.revision = None

    async def start(self, playwright, profile):
        self.context = await playwright.chromium.launch_persistent_context(
            profile, headless=True, java_script_enabled=False, offline=True, service_workers="block",
            accept_downloads=False, proxy={"server": "http://127.0.0.1:1"},
            args=["--disable-quic", "--disable-background-networking"],
        )
        await self.context.route("**/*", lambda route: route.abort())
        await self.context.route_web_socket("**/*", lambda ws: ws.close())
        self.page = self.context.pages[0]

    async def apply(self, call, frozen_revision=None):
        args, tool = call.args, call.tool
        if getattr(args, "site", self.site) != self.site:
            raise ValueError("Catalog site mismatch")
        if tool == "browser.navigate":
            document = await fetch_document(self.pages[args.page])
            await self.page.set_content(document, wait_until="domcontentloaded", timeout=5000)
            self.current, self.revision = args.page, hashlib.sha256(document.encode()).hexdigest()
            return {"tool": tool, "outcome": "applied"}
        if self.current is None:
            raise ValueError("No admitted document")
        if tool == "browser.tab":
            return {"tool": tool, "site": self.site, "page": self.current, "revision": self.revision}
        if tool == "browser.extract":
            control = self.page.get_by_test_id(self.views[self.current][args.view])
            if await control.count() != 1 or not await control.is_visible():
                raise ValueError("Control is ambiguous or sensitive")
            forbidden = await control.evaluate("""element => {
                const fields = 'input,textarea,select,[contenteditable],[role="textbox"],[aria-hidden="true"]';
                return element.isContentEditable || Boolean(element.closest(fields) || element.querySelector(fields));
            }""")
            if forbidden:
                raise ValueError("Control is ambiguous or sensitive")
            text = (await control.inner_text(timeout=2500)).strip()[:2048]
            if not text or DENY.search(text):
                raise ValueError("No eligible evidence")
            return {"tool": tool, "text": text, "revision": self.revision}
        if tool in {"browser.click", "browser.fill"}:
            if self.revision != frozen_revision:
                raise ValueError("Document changed after approval")
            control = self.page.get_by_test_id(self.controls[self.current][args.control])
            if await control.count() != 1 or not await control.is_visible() or not await control.is_enabled():
                raise ValueError("Control is ambiguous or unavailable")
            attributes = await control.evaluate("""el => ({
                name: el.tagName, type: el.getAttribute('type'), label: el.getAttribute('aria-label') || '',
                form: !!el.closest('form'), editable: el.isContentEditable, placeholder: el.getAttribute('placeholder') || '',
            })""")
            if (attributes["form"] or attributes["editable"] or DENY.search(
                    attributes["label"] + " " + attributes["placeholder"])):
                raise ValueError("Protected or unrecognized control")
            if tool == "browser.fill" and attributes["name"] == "INPUT" and attributes["type"] == "text":
                if DENY.search(args.value):
                    raise ValueError("Protected value")
                await control.fill(args.value, timeout=1500)
            elif tool == "browser.click" and attributes["name"] == "BUTTON" and attributes["type"] == "button":
                label = await control.inner_text(timeout=1500)
                if DENY.search(label) or re.search(r"send|submit|buy|purchase", label, re.I):
                    raise ValueError("Protected button")
                await control.click(timeout=1500)
            else:
                raise ValueError("Control type is outside the catalog")
            return {"tool": tool, "outcome": "applied"}
        raise ValueError("Unsupported browser operation")
