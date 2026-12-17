"""MCP tool wrappers for the client plans (thin layer over ``plans``)."""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from ...mcp_support import READ_ONLY, MCPServer, cap_lists, get_ado, get_settings, run_tool, with_next
from . import plans


def _given(**kw: Any) -> Dict[str, Any]:
    return {k: v for k, v in kw.items() if v is not None}


def register(mcp: MCPServer) -> None:
    """Register the client plan tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def client_plan_onboard(client: str, deployment_group: Union[int, str],
                            trigger_branch: Optional[str] = None,
                            variables: Optional[Dict[str, Any]] = None,
                            secrets: Optional[List[str]] = None,
                            approvals: Optional[Dict[str, Any]] = None,
                            variable_groups: Optional[Dict[str, Any]] = None,
                            path: Optional[str] = None,
                            members: Optional[List[str]] = None,
                            email: Optional[str] = None,
                            default_schema: Optional[str] = None,
                            skip_runs: bool = False) -> Dict[str, Any]:
        """Plan onboarding one new client in ONE plan (PRODUCTION). This tool changes nothing.

        The preferred way to onboard a single client. Order: repo -> CI -> release -> groups -> permissions -> policies -> access -> members.
        Members are added last, only from the e-mails in ``members`` (a list; users who are already in the
        Azure DevOps organization); none given, the client group stays empty.
        Everything is copied from the repo template and the release template; what the client
        already has is left out and listed in ``unchanged``, so a client whose onboarding
        stopped before the release plans only what is missing. Refused when the client already
        has a release definition (use client_plan_change; if its onboarding stopped after the
        release step, apply the same plan id again or plan the rest with the per-area tools). ``client`` is a code (RIL) or name (PHR-RIL), never a template.
        ``deployment_group`` (name or id) is REQUIRED. ``variables`` maps name to a non-secret
        value; ``secrets`` is a list of variable NAMES only (never values; created EMPTY and set
        in Azure DevOps); ``approvals`` maps a stage to {pre, post, mode}. Steps that need an
        earlier step of the plan are ``pending`` in the result. Saves a plan and returns its id,
        the steps with their state, warnings and the next step. Only ``apply(plan_id, confirm)``
        writes, after the user types "<plan id> <n>"; never fill confirm in yourself.

        The plan ends with the two runs that prove the client works (ADR-0029), unless
        ``skip_runs``: the Onboarding release (database users and DAB setup) and, once it passed,
        the client's first CI build on ``main`` (which deploys to the client's servers). They need
        ``email`` and ``default_schema`` (the client database user's default schema, as typed);
        every other Onboarding value is taken from ``variables``, which must give the client's own
        db_server_name, db_name, site_name, db_server_ip, dab_server_name, web_server_name,
        job_server_name and port (a new client never inherits the template's). The user approves
        the whole plan once with "<plan id> 1"; see ``apply`` for the second call that starts the
        build.
        """
        s = get_settings()
        inputs = _given(client=client, deployment_group=deployment_group, trigger_branch=trigger_branch,
                        variables=variables, secrets=secrets, approvals=approvals,
                        variable_groups=variable_groups, path=path, members=members)

        def plan() -> Dict[str, Any]:
            if skip_runs:
                return plans.plan_client_onboard(get_ado(s), s, inputs)[1]
            if not email or not default_schema:
                raise ValueError("the Onboarding release and first CI build need email and default_schema "
                                 "(or skip_runs=True to onboard without them); nothing was planned")
            return plans.plan_client_onboard(get_ado(s), s, inputs,
                                             runs={"email": email, "default_schema": default_schema})[1]
        return with_next(cap_lists(run_tool(plan)))

    @mcp.tool(annotations=READ_ONLY)
    def client_plan_change(client: str, sync: bool = True,
                           variables: Optional[Dict[str, Any]] = None,
                           secrets: Optional[List[str]] = None,
                           approvals: Optional[Dict[str, Any]] = None,
                           deployment_group: Optional[Union[int, str]] = None,
                           trigger_branch: Optional[str] = None,
                           variable_groups: Optional[Dict[str, Any]] = None,
                           allow_stage_removal: bool = False,
                           allow_sync_loss: bool = False) -> Dict[str, Any]:
        """Plan a release change for one existing client (PRODUCTION). This tool changes nothing.

        The preferred way to change a single client's release pipeline (onboarding order, for
        new clients: repo -> CI -> release -> groups -> permissions -> policies -> access -> members; use
        client_plan_onboard for those). ``sync=True`` (default) syncs the client with the release
        template, keeping its CI, trigger branch and secrets, then sets the given values;
        ``sync=False`` only sets the given values. A sync that would drop stage secret variables
        or release variable groups is refused unless ``allow_sync_loss``; stages the release
        template no longer has are removed only with ``allow_stage_removal``. Refused when the
        client has no release definition (use client_plan_onboard). ``secrets`` are NAMES only.
        Saves a plan and returns its id, the step, warnings and the next step. Only
        ``apply(plan_id, confirm)`` writes, after the user types "<plan id> <n>"; never fill
        confirm in yourself.
        """
        s = get_settings()
        inputs = _given(client=client, variables=variables, secrets=secrets, approvals=approvals,
                        deployment_group=deployment_group, trigger_branch=trigger_branch,
                        variable_groups=variable_groups)
        return with_next(cap_lists(run_tool(lambda: plans.plan_client_change(
            get_ado(s), s, inputs, sync=sync, allow_stage_removal=allow_stage_removal,
            allow_sync_loss=allow_sync_loss)[1])))
