"""MCP tool wrappers for the security toolset (thin layer over service functions)."""
from __future__ import annotations

from typing import Any, Dict

from ...mcp_support import READ_ONLY, MCPServer, cap_lists, get_ado, get_settings, run_tool, with_next
from . import access, plans, service


def register(mcp: MCPServer) -> None:
    """Register the security tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def group_show(client: str) -> dict:
        """Show the project security groups for a client and their members (read-only).

        ``client`` is a code like RIL or a name like PHR-RIL. Lists up to 50 members per group.
        """
        s = get_settings()
        return run_tool(service.show_groups, get_ado(s), client)

    # ----------------------------------------------------------- plan builders
    # Each reads Azure DevOps and saves a plan; neither writes, so both keep READ_ONLY.

    @mcp.tool(annotations=READ_ONLY)
    def group_plan_create(client: str) -> Dict[str, Any]:
        """Plan the client's security groups, copied EMPTY from the repo template's groups (PRODUCTION). This tool changes nothing.

        Onboarding step 2 of 7 (order: repo -> groups -> permissions -> CI -> policies -> release -> access).
        ``client`` is a code (RIL) or name (PHR-RIL); it must be in PHR_WRITE_TARGETS and
        is never the repo template. Copied from the repo template (the PHR_REPO_TEMPLATE
        setting, e.g. PHR-ABC): each project group whose name carries the template code
        (e.g. "PHR-ABC Developers" becomes "PHR-RIL Developers"), with its description.
        Never copied: members (groups are created EMPTY; add members in Azure DevOps),
        shared groups, and secret values. Groups that already exist are left as they are.
        Saves a plan and returns its id, one step per group with its state, warnings,
        notes and the next step. Only ``apply(plan_id, confirm)`` writes, after the user
        types the plan id.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: plans.plan_group_create(get_ado(s), s, client)[1])))

    @mcp.tool(annotations=READ_ONLY)
    def permissions_plan_apply(client: str) -> Dict[str, Any]:
        """Plan the client repo's permissions, copied from the repo template's (PRODUCTION). This tool changes nothing.

        Onboarding step 3 of 7 (order: repo -> groups -> permissions -> CI -> policies -> release -> access).
        ``client`` is a code (RIL) or name (PHR-RIL); it must be in PHR_WRITE_TARGETS and
        is never the repo template. Copied from the repo template (the PHR_REPO_TEMPLATE
        setting, e.g. PHR-ABC): the explicit allow/deny entries on its Git repository,
        with the template's own groups remapped to the client's groups; shared groups and
        users keep their entries as-is. Never copied: group members, inherited entries,
        and secret values; other entries on the client repo are never changed or removed,
        and inheritance is only reported. Each entry shows its before and after. The
        step is ``pending`` until the repo and group plans are applied. Saves a plan and
        returns its id, the step, warnings, notes and the next step. Only
        ``apply(plan_id, confirm)`` writes, after the user types the plan id.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: plans.plan_permissions_apply(get_ado(s), s, client)[1])))

    @mcp.tool(annotations=READ_ONLY)
    def access_plan_apply(client: str) -> Dict[str, Any]:
        """Plan read access for the client's groups on the project, its CI pipeline and its release pipeline (PRODUCTION). This tool changes nothing.

        Onboarding step 7 of 7 (order: repo -> groups -> permissions -> CI -> policies -> release -> access).
        ``client`` is a code (RIL) or name (PHR-RIL); it must be in PHR_WRITE_TARGETS and
        is never a template. A fixed read-only standard (ADR-0019), not copied: every client
        group (each group made from a repo template group, the PHR_REPO_TEMPLATE setting,
        e.g. "PHR-ABC" becomes "PHR-RIL") gets Allow for "View project-level information"
        on the project, "View builds" and "View build pipeline" on the client CI pipeline,
        and "View release pipeline" and "View releases" on the client release pipeline.
        Only Allow bits are added: other permissions and every Deny are kept, and a required
        permission that is explicitly denied is reported, never overridden. Never copied:
        members (groups stay EMPTY) and secret values. Steps are ``pending`` until the
        groups, CI and release plans are applied. Saves a plan and returns its id, one step
        per area with its state, warnings, notes and the next step. Only
        ``apply(plan_id, confirm)`` writes, after the user types the plan id.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: access.plan_access_apply(get_ado(s), s, client)[1])))
