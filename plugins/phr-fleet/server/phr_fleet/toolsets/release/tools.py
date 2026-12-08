"""MCP tool wrappers for the release toolset (thin layer over service functions).

The ``release_plan_*`` tools only read Azure DevOps and save a plan under
``~/.phr-fleet/plans``; they change nothing. Only the core ``apply`` tool writes.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Union

from ...core import backup as backups
from ...core.naming import client_name
from ...mcp_support import (NEXT_STEP, NO_STEPS, READ_ONLY, MCPServer, cap_lists, get_ado, get_settings,  # noqa: F401
                             run_tool, with_batch_next, with_next)
from ..batch.tools import whole_refusal
from . import plans, read

# The approval reminder is shared with the provisioning plan tools (mcp_support.with_next).
_with_next = with_next


def register(mcp: MCPServer) -> None:
    """Register the release tools on ``mcp``: read-only views and plan builders."""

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

        ``client`` is a code (RIL), a name (PHR-RIL) or the release template name (the PHR_RELEASE_TEMPLATE setting, e.g. PHR-ABC).
        Returns a compact summary: artifact, triggers, stages, approvals, variables.
        Secret variables, variables whose name looks secret (password, secret, token, PAT, api key, connection string ...), and values that look like credentials show as masked.
        ``full=True`` also returns the whole definition JSON (large); secret variables and
        task inputs that look like passwords, tokens or keys are masked.
        """
        s = get_settings()

        def show() -> dict:
            name = client_name(client)
            if name.lower() == s.release_template.lower():
                name = s.release_template  # the release template itself: show it as named in settings
            return read.show_definition(get_ado(s), name, full)
        return run_tool(show)

    @mcp.tool(annotations=READ_ONLY)
    def release_diff(client: str) -> dict:
        """Compare a client's release pipeline with the release template (read-only, PRODUCTION).

        Structure only: stages, phases, tasks, input keys and variable names.
        Up to 200 differences are listed (``truncated`` says when there are more).
        Client-specific values are ignored and secrets are never shown.
        ``client`` is a code (RIL) or name (PHR-RIL).
        """
        s = get_settings()
        return run_tool(lambda: read.diff_definition(get_ado(s), client_name(client), s.release_template))

    # ------------------------------------------------------------ plan builders
    # Each one reads Azure DevOps, saves a plan and returns it. None of them writes
    # to Azure DevOps, so they keep the READ_ONLY annotations.

    @mcp.tool(annotations=READ_ONLY)
    def release_plan_create(client: str, ci_definition: Optional[str] = None, path: Optional[str] = None,
                            deployment_group: Optional[Union[int, str]] = None,
                            trigger_branch: Optional[str] = None,
                            variables: Optional[Dict[str, Any]] = None,
                            secrets: Optional[List[str]] = None,
                            approvals: Optional[Dict[str, Any]] = None,
                            variable_groups: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Plan a new client release pipeline from the release template (PRODUCTION). This tool changes nothing.

        Onboarding step 3 of 8 (order: repo -> CI -> release -> groups -> permissions -> policies -> access -> members).
        It reads Azure DevOps, renders the new definition and saves a plan; nothing
        is created until the user approves the plan id and ``apply`` runs it.
        ``client`` is a code (RIL) or name (PHR-RIL). ``deployment_group`` (a name
        or id) is REQUIRED: without it the plan is refused, because the new pipeline
        would otherwise deploy to the release template's deployment group and servers. Pass
        the client's server-name variables too (e.g. db_server_name); a warning names
        any machine-tag variable that keeps the release template's value. ``approvals`` maps a
        stage to {pre, post, mode}: mode all (every approver, any order; default),
        any (any one approver) or sequence (every approver, in the listed order).
        ``variables`` maps name to a
        non-secret value. ``secrets`` is a list of variable NAMES only: secrets are
        never accepted as values; they are created EMPTY and set in Azure DevOps.
        A value that looks like a credential is refused. Returns the plan id, one
        summary per step, warnings and the next step. The client must not be a
        template, or no plan is saved.
        """
        s = get_settings()
        inputs = {"client": client, "ci_definition": ci_definition, "path": path,
                  "deployment_group": deployment_group, "trigger_branch": trigger_branch,
                  "variables": variables, "secrets": secrets, "approvals": approvals,
                  "variable_groups": variable_groups}
        return _with_next(run_tool(lambda: plans.plan_create(get_ado(s), s, inputs)[1]))

    @mcp.tool(annotations=READ_ONLY)
    def release_plan_sync(clients: List[str], allow_stage_removal: bool = False,
                          allow_sync_loss: bool = False) -> Dict[str, Any]:
        """Plan to push the release template onto the listed client release pipelines (PRODUCTION). This tool changes nothing.

        Makes a BATCH: one saved change plan per client (sync only), at most PHR_BATCH_MAX
        clients. For every client use batch_plan_sync_all. Each client keeps its own CI
        artifact, trigger branch, values and secrets; stages the release template no longer
        has are only removed with ``allow_stage_removal=True``. A client whose sync would drop
        a stage secret variable (its value cannot be restored) or a release variable group is
        refused unless ``allow_sync_loss=True``; other losses are warnings. Any refused client
        (a template, missing, errors, a refused loss) refuses the whole batch, naming each
        client, and nothing is saved. Sync REPLACES each client's stage variables, release
        variable groups and other stage settings with the release template's. Secrets are
        never accepted as values and never shown. Returns the batch review (batch_id, count,
        grouped changes, client lines, warnings). Show it to the user and ask them to type
        "<batch id> <count>"; never fill that in yourself. Only apply writes.
        """
        s = get_settings()
        return with_batch_next(cap_lists(run_tool(whole_refusal(
            lambda: plans.plan_sync(get_ado(s), s, clients, allow_stage_removal=allow_stage_removal,
                                    allow_sync_loss=allow_sync_loss)[1]))))

    @mcp.tool(annotations=READ_ONLY)
    def release_plan_update(client: str, deployment_group: Optional[Union[int, str]] = None,
                            trigger_branch: Optional[str] = None,
                            variables: Optional[Dict[str, Any]] = None,
                            secrets: Optional[List[str]] = None,
                            approvals: Optional[Dict[str, Any]] = None,
                            variable_groups: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Plan to change one client's values on its live release pipeline (PRODUCTION). This tool changes nothing.

        Changes the deployment group, trigger branch, variables, approvals or
        variable groups. ``secrets`` is a list of variable NAMES only: secrets are
        never accepted as values; new ones are created EMPTY and set in Azure
        DevOps. A value that looks like a credential is refused. ``approvals`` maps a
        stage to {pre, post, mode}: mode all (every approver, any order; default), any
        (any one approver) or sequence (in the listed order). Returns the plan id (no
        steps when nothing would change), each step's summary and its full list of
        changes (names only), and the next step.
        """
        s = get_settings()
        inputs = {"client": client, "deployment_group": deployment_group,
                  "trigger_branch": trigger_branch, "variables": variables, "secrets": secrets,
                  "approvals": approvals, "variable_groups": variable_groups}
        return _with_next(run_tool(lambda: plans.plan_update(get_ado(s), s, inputs)[1]))

    @mcp.tool(annotations=READ_ONLY)
    def release_plan_rollback(client: str, backup: Optional[str] = None) -> Dict[str, Any]:
        """Plan to restore a client release pipeline from a backup (PRODUCTION). This tool changes nothing.

        ``backup`` is a file name from ``available_backups`` (the newest when
        omitted). Backups are saved before every overwrite apply makes (sync, update,
        rollback; a create has nothing to back up), under
        ~/.phr-fleet/backups/<PHR-CODE>/. Returns the available backups, the plan
        id, the step summary and the next step. Secrets are never accepted as values
        and never shown.
        """
        s = get_settings()

        def build() -> Dict[str, Any]:
            name = client_name(client)
            files = [f.name for f in backups.list_backups(s.backup_dir, name)]
            if not files:
                raise ValueError(f"no backups for {name}; apply saves one before every change")
            result = plans.plan_rollback(get_ado(s), s, name, backup)[1]
            return {**result, "available_backups": files}
        return _with_next(run_tool(build))
