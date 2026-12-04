"""MCP tool wrappers for the policies toolset (thin layer over service functions)."""
from __future__ import annotations

from ...mcp_support import MCPServer


def register(mcp: MCPServer) -> None:
    """Register the policies tools on ``mcp``. None yet."""
