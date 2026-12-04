"""MCP tool wrappers for the pipelines toolset (thin layer over service functions)."""
from __future__ import annotations

from typing import Any, Dict

from ...mcp_support import READ_ONLY, MCPServer, get_ado, get_settings, run_tool
from . import service


def register(mcp: MCPServer) -> None:
    """Register the pipelines tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def ci_show(client: str, full: bool = False) -> Dict[str, Any]:
        """Show a client's CI build pipeline (named PHR-<CODE>): folder, repository, YAML file, agent queue, triggers, variable names (no values) and whether it is authorized to use the PHR-Pipelines repo. Read-only. Set full=true to include the raw (secret values masked) definition JSON."""
        s = get_settings()
        return run_tool(service.show_ci, get_ado(s), client, full)
