"""MCP tool wrappers for the core toolset (thin layer over service functions)."""
from __future__ import annotations

from typing import Any, Dict

from ...mcp_support import READ_ONLY, MCPServer, get_ado, get_settings, run_tool
from . import service


def register(mcp: MCPServer) -> None:
    """Register the core tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def whoami() -> Dict[str, Any]:
        """Show who the Azure DevOps PAT belongs to and which scopes it has (read-only).

        Returns the org, project and template names, the authenticated user, and one
        result per scope probe (code, build, release, graph, identity, project,
        deployment_groups, permission_evaluation): ok, missing (401/203/403), error or
        skipped. permission_evaluation also reports create_repository (true/false),
        i.e. whether the caller may create repositories in the project. Changes nothing.
        """
        s = get_settings()
        return run_tool(service.whoami, get_ado(s), s)
