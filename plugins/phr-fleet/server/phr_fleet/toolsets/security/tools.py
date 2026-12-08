"""MCP tool wrappers for the security toolset (thin layer over service functions)."""
from __future__ import annotations

from typing import Any, Dict, List

from ...mcp_support import READ_ONLY, MCPServer, cap_lists, get_ado, get_settings, run_tool, with_next
from . import access, members, plans, service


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

        Onboarding step 4 of 8 (order: repo -> CI -> release -> groups -> permissions -> policies -> access -> members).
        ``client`` is a code (RIL) or name (PHR-RIL); it is
        never the repo template. Copied from the repo template (the PHR_REPO_TEMPLATE
        setting, e.g. PHR-ABC): each project group whose name carries the template code
        (e.g. "PHR-ABC Developers" becomes "PHR-RIL Developers"), with its description.
        Never copied: members (groups are created EMPTY; members are added only from e-mails the
        user gives (group_plan_add_members, onboarding step 8); never copied),
        shared groups, and secret values. Groups that already exist are left as they are.
        Saves a plan and returns its id, one step per group with its state, warnings,
        notes and the next step. Only ``apply(plan_id, confirm)`` writes, after the user
        types the plan id and the number of clients.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: plans.plan_group_create(get_ado(s), s, client)[1])))

    @mcp.tool(annotations=READ_ONLY)
    def permissions_plan_apply(client: str) -> Dict[str, Any]:
        """Plan the client repo's permissions, copied from the repo template's (PRODUCTION). This tool changes nothing.

        Onboarding step 5 of 8 (order: repo -> CI -> release -> groups -> permissions -> policies -> access -> members).
        ``client`` is a code (RIL) or name (PHR-RIL); it is
        never the repo template. Copied from the repo template (the PHR_REPO_TEMPLATE
        setting, e.g. PHR-ABC): the explicit allow/deny entries on its Git repository,
        with the template's own groups remapped to the client's groups; shared groups and
        users keep their entries as-is. Never copied: group members, inherited entries,
        and secret values; other entries on the client repo are never changed or removed,
        and inheritance is only reported. Each entry shows its before and after. The
        step is ``pending`` until the repo and group plans are applied. Saves a plan and
        returns its id, the step, warnings, notes and the next step. Only
        ``apply(plan_id, confirm)`` writes, after the user types the plan id and the number of clients.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: plans.plan_permissions_apply(get_ado(s), s, client)[1])))

    @mcp.tool(annotations=READ_ONLY)
    def access_plan_apply(client: str) -> Dict[str, Any]:
        """Plan read access for the client's groups on the project, its CI pipeline and its release pipeline (PRODUCTION). This tool changes nothing.

        Onboarding step 7 of 8 (order: repo -> CI -> release -> groups -> permissions -> policies -> access -> members).
        ``client`` is a code (RIL) or name (PHR-RIL); it is
        never a template. A fixed read-only standard (ADR-0019), not copied: every client
        group (each group made from a repo template group, the PHR_REPO_TEMPLATE setting,
        e.g. "PHR-ABC" becomes "PHR-RIL") gets Allow for "View project-level information"
        on the project, "View builds" and "View build pipeline" on the client CI pipeline,
        and "View release pipeline" and "View releases" on the client release pipeline.
        Only Allow bits are added: other permissions and every Deny are kept, and a required
        permission that is explicitly denied is reported, never overridden. Never copied:
        members (groups stay EMPTY; members are added only from e-mails the user gives
        (group_plan_add_members, onboarding step 8); never copied) and secret values. Steps are ``pending`` until the
        groups, CI and release plans are applied. Saves a plan and returns its id, one step
        per area with its state, warnings, notes and the next step. Only
        ``apply(plan_id, confirm)`` writes, after the user types the plan id and the number of clients.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: access.plan_access_apply(get_ado(s), s, client)[1])))

    @mcp.tool(annotations=READ_ONLY)
    def group_plan_add_members(client: str, emails: List[str]) -> Dict[str, Any]:
        """Plan adding users (by e-mail) to the client's security group (PRODUCTION). This tool changes nothing.

        Onboarding step 8 of 8 (order: repo -> CI -> release -> groups -> permissions -> policies -> access -> members).
        ``client`` is a code (RIL) or name (PHR-RIL); it is never a template.
        ``emails`` is a list of e-mail addresses (at most 100; a longer list is refused,
        not truncated). Users only. This tool never adds anyone to the Azure DevOps
        organization: a user who is not in the organization is never added, the plan is
        refused and names them; they must be invited first with the right access level,
        then plan again. The client repo's ``main`` must already have an enabled, blocking
        branch policy (members get repo rights): otherwise the plan is refused with "apply
        policy_plan_apply first". Already a member: unchanged. It never removes anyone. Saves a
        plan and returns its id, one step per user with its state, warnings, notes and
        the next step. Only ``apply(plan_id, confirm)`` writes, after the user types
        ``"<plan id> <n>"`` (the plan id and the number of clients); never fill confirm in yourself.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: members.plan_group_add_members(get_ado(s), s, client, emails)[1])))

    @mcp.tool(annotations=READ_ONLY)
    def group_plan_remove_members(client: str, emails: List[str]) -> Dict[str, Any]:
        """Plan REMOVING users from the client's security group (PRODUCTION). This tool changes nothing.

        Call this ONLY after the user has explicitly approved, in their own words in this
        conversation, removing exactly these people from this client's group; never on your
        own initiative, and never as part of onboarding, a sheet or a sync. ``client`` is a
        code (RIL) or name (PHR-RIL); it is never a template. ``emails`` is a list of
        e-mail addresses (at most 100; a longer list is refused, not truncated). The plan
        holds only removals, never mixed with other changes. A user who is not a member:
        unchanged. Saves a plan and returns its id, one step per user with its state,
        warnings, notes and the next step. Only ``apply(plan_id, confirm)`` writes, after
        the user types ``"<plan id> <n>"`` (the plan id and the number of clients); never
        fill confirm in yourself.
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: members.plan_group_remove_members(get_ado(s), s, client, emails)[1])))
