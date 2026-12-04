"""The three MCP servers (prices, news, macro). Each reads one frozen snapshot
directory given by $AIPM_SNAPSHOT and runs over stdio:

    AIPM_SNAPSHOT=snapshots/2026-11-20 uv run python -m aipm.mcp_servers.prices

`SERVERS` maps each server name to its module path, for the controller.
"""

SERVERS = {
    "prices": "aipm.mcp_servers.prices",
    "news": "aipm.mcp_servers.news",
    "macro": "aipm.mcp_servers.macro",
}
