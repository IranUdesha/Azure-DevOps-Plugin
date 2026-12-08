"""MCP tool wrappers for the pipelines toolset (thin layer over service functions)."""
from __future__ import annotations

from typing import Any, Dict

from ...mcp_support import READ_ONLY, MCPServer, cap_lists, get_ado, get_settings, run_tool, with_next
from . import plans, service


def register(mcp: MCPServer) -> None:
    """Register the pipelines tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def ci_show(client: str, full: bool = False) -> Dict[str, Any]:
        """Show a client's CI build pipeline (named PHR-<CODE>): folder, repository, YAML file, agent queue, triggers, variable names (no values) and whether it is authorized to use the PHR-Pipelines repo. Read-only. Set full=true to include the raw (secret values masked) definition JSON."""
        s = get_settings()
        return run_tool(service.show_ci, get_ado(s), client, full)

    # ------------------------------------------------------------ plan builder
    # Reads Azure DevOps and saves a plan; never writes, so it keeps READ_ONLY.

    @mcp.tool(annotations=READ_ONLY)
    def ci_plan_create(client: str) -> Dict[str, Any]:
        """Plan the client CI build pipeline PHR-<CODE>, cloned from the repo template's CI pipeline (PRODUCTION). This tool changes nothing.

        Onboarding step 2 of 8 (order: repo -> CI -> release -> groups -> permissions -> policies -> access -> members).
        ``client`` is a code (RIL) or name (PHR-RIL); it is
        never the repo template. Copied from the CI pipeline of the repo template (the
        PHR_REPO_TEMPLATE setting, e.g. PHR-ABC): YAML path, agent pool, triggers, tags and
        variables, renamed to the client, in the client's own build folder (named after the client), building the client repo.
        Never copied: ids, the template's repo, members and secret values (secret variables
        are created EMPTY; set them in Azure DevOps). Steps: the folder, the definition (an
        existing one is never overwritten; drift is only reported) and its permission to
        check out PHR-Pipelines. Steps that need the client repo or definition are
        ``pending`` until the repo plan is applied. Saves a plan and returns its id, the
        steps, the steps already done (``unchanged_steps``), warnings and the next step.
        Only ``apply(plan_id, confirm)`` writes, after the user types the plan id and the number of clients.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: plans.plan_ci_create(get_ado(s), s, client)[1])))
