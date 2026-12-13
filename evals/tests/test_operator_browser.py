import pytest

from ave_node.browser_mcp import eligible_url
from ave_node.browser_protocol import BrowserMCP
from ave_shared.operator_v2 import BrowserTab
from ave_shared.models import Contract


async def test_node_scoped_stateless_mcp_roundtrip():
    class Browser:
        async def apply(self, call, revision):
            assert call.tool == "browser.tab"
            assert revision == "a"*64
            return {"tool": call.tool, "site": "site", "page": "home", "revision": revision}

    protocol = BrowserMCP(Browser())
    async with protocol:
        for _ in range(2):
            result = await protocol.apply(BrowserTab(tool="browser.tab", args=Contract()), "a"*64)
            assert result["page"] == "home"


@pytest.mark.parametrize("url", [
    "https://bank.example.test/info", "https://example.test/checkout",
    "https://example.test/payment", "https://credential-manager.example.test/",
    "https://example.test/%63heckout", "https://example.test/p/../checkout",
    "https://example.test/page?next=checkout", "https://user@example.test/",
])
def test_ineligible_destination_is_rejected_before_browser_access(url):
    with pytest.raises(ValueError):
        eligible_url(url)
