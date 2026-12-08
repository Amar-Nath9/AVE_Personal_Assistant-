"""Exercise the desktop tool over its real stdio transport."""

import asyncio
from pathlib import Path
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def check() -> None:
    entry = Path(__file__).with_name("ave_mcp.py")
    params = StdioServerParameters(command=sys.executable, args=[str(entry)])
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        names = {tool.name for tool in (await session.list_tools()).tools}
        assert names == {"desktop_disk_space"}, names
        result = await session.call_tool("desktop_disk_space", {})
        assert not result.isError, result.content
        report = result.structuredContent
        assert report and report["volume"] and report["total_bytes"] > 0, report
        assert 0 <= report["free_bytes"] <= report["total_bytes"], report
        print(f"Verified desktop_disk_space on {report['volume']}")


if __name__ == "__main__":
    asyncio.run(check())
