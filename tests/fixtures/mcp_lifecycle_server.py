"""Hardware-free stdio server used to verify real MCP task ownership."""
try:
    from mcp.server.fastmcp import FastMCP
except ModuleNotFoundError:  # MCP SDK 2.x renamed FastMCP.
    from mcp.server.mcpserver import MCPServer as FastMCP

server = FastMCP("session-lifetime-test")


@server.tool()
def ping() -> str:
    return "pong"


if __name__ == "__main__":
    server.run(transport="stdio")
