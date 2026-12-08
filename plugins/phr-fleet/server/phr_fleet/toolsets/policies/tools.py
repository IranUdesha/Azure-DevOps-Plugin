"""MCP tool wrappers for the policies toolset (thin layer over service functions)."""
from __future__ import annotations

from typing import Any, Dict

from ...mcp_support import READ_ONLY, MCPServer, cap_lists, get_ado, get_settings, run_tool, with_next
from . import plans, service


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

    # ------------------------------------------------------------ plan builder
    # Reads Azure DevOps and saves a plan; never writes, so it keeps READ_ONLY.

    @mcp.tool(annotations=READ_ONLY)
    def policy_plan_apply(client: str) -> Dict[str, Any]:
        """Plan the client repo's main-branch policies, copied from the repo template's (PRODUCTION). This tool changes nothing.

        Onboarding step 6 of 8 (order: repo -> CI -> release -> groups -> permissions -> policies -> access -> members).
        ``client`` is a code (RIL) or name (PHR-RIL); it is
        never the repo template. Copied from the repo template (the PHR_REPO_TEMPLATE
        setting, e.g. PHR-ABC): every branch policy on its main branch (reviewers, build
        validation, comment and work-item rules ...), remapped to the client repo, the
        client CI pipeline and the client's own groups; shared groups and users are kept
        as-is. Never copied: inherited or cross-repo policies (listed in ``skipped``),
        group members and secret values. A client policy that differs is updated (each
        step's ``changes`` lists what); client policies the template lacks are reported,
        never removed. Steps that need the client repo, CI pipeline or groups are
        ``pending`` until those plans are applied. Saves a plan and returns its id, the
        steps, warnings and the next step. Only ``apply(plan_id, confirm)`` writes, after
        the user types the plan id and the number of clients.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: plans.plan_policy_apply(get_ado(s), s, client)[1])))
