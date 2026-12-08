"""MCP tool wrappers for the repos toolset (thin layer over service functions)."""
from __future__ import annotations

from typing import Any, Dict

from ...mcp_support import READ_ONLY, MCPServer, cap_lists, get_ado, get_settings, run_tool, with_next
from . import plans, service


def register(mcp: MCPServer) -> None:
    """Register the repos tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def repo_show(client: str, full: bool = False) -> Dict[str, Any]:
        """Show a client Git repository (PHR-<CODE>): id, default branch, size, disabled flag, web URL, branches and whether `main` exists (has_main is null when the repo is disabled). Up to 200 branches are listed. Read-only. Set full=true to include the raw (secret values masked) repository JSON."""
        s = get_settings()
        return run_tool(service.show_repo, get_ado(s), client, full)

    # ------------------------------------------------------------ plan builder
    # Reads Azure DevOps and saves a plan; never writes, so it keeps READ_ONLY.

    @mcp.tool(annotations=READ_ONLY)
    def repo_plan_create(client: str) -> Dict[str, Any]:
        """Plan the client Git repository PHR-<CODE>, copied from the repo template (PRODUCTION). This tool changes nothing.

        Onboarding step 1 of 8 (order: repo -> CI -> release -> groups -> permissions -> policies -> access -> members).
        ``client`` is a code (RIL) or name (PHR-RIL); it is
        never the repo template. Copied from the repo template (the PHR_REPO_TEMPLATE
        setting, e.g. PHR-ABC): its default branch, as-is, in ONE fresh initial commit
        (no history). Nothing is rewritten: ``files_mentioning_template`` lists the files
        whose path or text mentions the template code, for the user to review. Files are
        copied as-is (nothing is masked or rewritten, so anything committed to the
        template is copied); the plan and the output hold no file contents and no secret
        values. Never copied: history, other branches, permissions and group members. Steps:
        create the repo if missing, then seed it only if it has no refs; a repo that
        already has commits is left alone (``unchanged``). Saves a plan and returns its
        id, one summary and state per step, warnings and the next step. Only
        ``apply(plan_id, confirm)`` writes, after the user types the plan id and the number of clients.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: plans.plan_repo_create(get_ado(s), s, client)[1])))
