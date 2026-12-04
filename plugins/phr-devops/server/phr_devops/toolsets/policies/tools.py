"""MCP tool wrappers for the policies toolset (thin layer over service functions)."""
from __future__ import annotations

from ...mcp_support import READ_ONLY, MCPServer, get_ado, get_settings, run_tool
from . import service


def register(mcp: MCPServer) -> None:
    """Register the policies tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def policy_show(client: str, branch: str = "main") -> dict:
        """Show the branch policies on a client repo (read-only).

        ``client`` is a code like RIL or a name like PHR-RIL; ``branch`` defaults to main.
        Returns each policy's id, type, enabled/blocking flags and key settings.
        """
        s = get_settings()
        return run_tool(service.show_policies, get_ado(s), client, branch)
