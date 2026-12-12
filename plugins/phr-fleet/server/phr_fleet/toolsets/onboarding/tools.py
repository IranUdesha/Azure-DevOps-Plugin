"""MCP tool wrappers for the onboarding toolset (thin layer over service functions)."""
from __future__ import annotations

from typing import Any, Dict

from ...mcp_support import READ_ONLY, MCPServer, get_ado, get_settings, run_tool
from . import service


def register(mcp: MCPServer) -> None:
    """Register the onboarding tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def client_inspect(client: str) -> Dict[str, Any]:
        """Inspect a whole client in one call (read-only, PRODUCTION): repo, CI pipeline, branch policies, security groups, release pipeline summary, its diff against the release template and `last_runs` (the latest CI build, the latest release and the client's Onboarding release state: ids and states only). Reports facts only, with no pass/fail; standards are not defined yet. Each section reports its own error, and `warnings` lists sections that failed with 401/403 (missing PAT scope?). `client` is a code (RIL) or name (PHR-RIL)."""
        s = get_settings()
        return run_tool(service.inspect_client, get_ado(s), s, client)
