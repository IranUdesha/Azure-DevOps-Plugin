"""MCP tool wrappers for the security toolset (thin layer over service functions)."""
from __future__ import annotations

from ...mcp_support import READ_ONLY, MCPServer, get_ado, get_settings, run_tool
from . import service


def register(mcp: MCPServer) -> None:
    """Register the security tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def group_show(client: str) -> dict:
        """Show the project security groups for a client and their members (read-only).

        ``client`` is a code like RIL or a name like PHR-RIL. Lists up to 50 members per group.
        """
        s = get_settings()
        return run_tool(service.show_groups, get_ado(s), client)
