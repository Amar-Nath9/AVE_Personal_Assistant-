"""AVE desktop tools for a gateway running on this machine."""

from mcp.server.fastmcp import FastMCP

from actions.disk_space import disk_space

server = FastMCP("AVE desktop")


@server.tool()
def desktop_disk_space() -> dict[str, str | int]:
    """Read system-volume capacity, used bytes and free bytes on the gateway PC."""
    return disk_space()


if __name__ == "__main__":
    server.run(transport="stdio")
