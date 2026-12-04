"""MCP tool wrappers for the security toolset (thin layer over service functions)."""
from __future__ import annotations

from ...mcp_support import MCPServer


def register(mcp: MCPServer) -> None:
    """Register the security tools on ``mcp``. None yet."""
