"""Hardware-free stdio server used to verify real MCP task ownership."""
from mcp.server.fastmcp import FastMCP

server = FastMCP("session-lifetime-test")


@server.tool()
def ping() -> str:
    return "pong"


if __name__ == "__main__":
    server.run(transport="stdio")
