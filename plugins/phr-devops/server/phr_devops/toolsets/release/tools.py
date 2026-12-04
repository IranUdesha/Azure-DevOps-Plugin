"""MCP tool wrappers for the release toolset (thin layer over service functions)."""
from __future__ import annotations

from typing import Optional

from ...core.naming import client_name
from ...mcp_support import READ_ONLY, MCPServer, get_ado, get_settings, run_tool
from . import read


def register(mcp: MCPServer) -> None:
    """Register the read-only release tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def release_list(search: Optional[str] = None) -> dict:
        """List classic release pipelines in the PRODUCTION Azure DevOps project (read-only).

        Optional ``search`` filters by name. Returns id, name and path of each (up to
        500; ``count`` is the total and ``truncated`` says when more exist).
        """
        s = get_settings()
        return run_tool(read.list_definitions, get_ado(s), search)

    @mcp.tool(annotations=READ_ONLY)
    def release_show(client: str, full: bool = False) -> dict:
        """Show a client's release pipeline (read-only, PRODUCTION, secrets masked).

        ``client`` is a code (RIL), a name (PHR-RIL) or the template name (the PHR_TEMPLATE setting, e.g. PHR-ABC).
        Returns a compact summary: artifact, triggers, stages, approvals, variables.
        Secret variables, variables whose name looks secret (password, secret, token, PAT, api key, connection string ...), and values that look like credentials show as masked.
        ``full=True`` also returns the whole definition JSON (large); secret variables and
        task inputs that look like passwords, tokens or keys are masked.
        """
        s = get_settings()

        def show() -> dict:
            name = client_name(client)
            if name.lower() == s.template.lower():
                name = s.template  # the template itself: show it as named in settings
            return read.show_definition(get_ado(s), name, full)
        return run_tool(show)

    @mcp.tool(annotations=READ_ONLY)
    def release_diff(client: str) -> dict:
        """Compare a client's release pipeline with the template (read-only, PRODUCTION).

        Structure only: stages, phases, tasks, input keys and variable names.
        Up to 200 differences are listed (``truncated`` says when there are more).
        Client-specific values are ignored and secrets are never shown.
        ``client`` is a code (RIL) or name (PHR-RIL).
        """
        s = get_settings()
        return run_tool(lambda: read.diff_definition(get_ado(s), client_name(client), s.template))
