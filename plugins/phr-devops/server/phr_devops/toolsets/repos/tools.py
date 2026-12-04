"""MCP tool wrappers for the repos toolset (thin layer over service functions)."""
from __future__ import annotations

from typing import Any, Dict

from ...mcp_support import READ_ONLY, MCPServer, get_ado, get_settings, run_tool
from . import service


def register(mcp: MCPServer) -> None:
    """Register the repos tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def repo_show(client: str, full: bool = False) -> Dict[str, Any]:
        """Show a client Git repository (PHR-<CODE>): id, default branch, size, disabled flag, web URL, branches and whether `main` exists (has_main is null when the repo is disabled). Up to 200 branches are listed. Read-only. Set full=true to include the raw (secret values masked) repository JSON."""
        s = get_settings()
        return run_tool(service.show_repo, get_ado(s), client, full)
