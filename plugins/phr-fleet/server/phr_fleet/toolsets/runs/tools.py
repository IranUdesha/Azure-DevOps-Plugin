"""MCP tool wrappers for the runs toolset (thin layer over ``service``, ``plans`` and ``initiate``).

The four read tools only read Azure DevOps (Build (Read) and Release (Read)); they start and
change nothing. The four plan tools (``run_plan_*``) read and save a plan; only
``apply(plan_id, confirm)`` starts a run.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from ...mcp_support import READ_ONLY, MCPServer, cap_lists, get_ado, get_settings, run_tool, with_next
from . import initiate, plans, service


def register(mcp: MCPServer) -> None:
    """Register the run read and plan tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def run_list(client: Optional[str] = None, definition: Optional[str] = None, kind: str = "ci",
                 top: int = 10, status: Optional[str] = None) -> Dict[str, Any]:
        """List recent runs in PRODUCTION Azure DevOps, newest first (read-only; changes nothing).

        Give exactly one of ``client`` (a code like RIL or a name like PHR-RIL: its CI definition
        for ``kind="ci"``, its release definition for ``kind="release"``) or ``definition`` (the exact
        name of a definition, e.g. ``Onboarding`` with ``kind="release"``). ``top`` is 1-100.
        ``status`` keeps only builds or releases with that status or result (e.g. failed, inProgress,
        active). Returns for a build: id, name, status, result, branch, commit, tags, created,
        requested_by; for a release: id, name, status, description, created, created_by.
        """
        s = get_settings()
        return cap_lists(run_tool(lambda: service.run_list(get_ado(s), s, client=client, definition=definition,
                                                          kind=kind, top=top, status=status)))

    @mcp.tool(annotations=READ_ONLY)
    def run_show(build_id: Optional[int] = None, release_id: Optional[int] = None) -> Dict[str, Any]:
        """Show one run in full (read-only; changes nothing). Give exactly one of ``build_id`` or ``release_id``.

        A build: status, result, tags, branch, commit, a timeline summary and the releases created
        from it. A release: every stage with status, attempt, pending approvals, whether the build
        tags make it expected, the CI build it came from and its tags, and the verdict (passed,
        failed, running, waiting_for_approval, no_stages_selected or unknown) over the expected
        stages. Release variables are never returned.
        """
        s = get_settings()
        return cap_lists(run_tool(lambda: service.run_show(get_ado(s), s, build_id=build_id,
                                                          release_id=release_id)))

    @mcp.tool(annotations=READ_ONLY)
    def run_status(build_id: Optional[int] = None, release_id: Optional[int] = None) -> Dict[str, Any]:
        """Short state of one run, for polling (read-only; changes nothing). Give exactly one of ``build_id`` or ``release_id``.

        Returns ``state``, ``detail`` and, when known, ``verdict`` and ``release_id``. A build is
        queued, running, failed, canceled or partially_succeeded; after it succeeds it is
        waiting_for_release until the release it triggers exists; no release 10 minutes after the build
        finished is failed. When ``release_id`` is set (the state is then succeeded or
        partially_succeeded) the build is done but polling continues: call run_status(release_id=...)
        on that release until it is final. A release
        gives the verdict: running, waiting_for_approval, passed, failed, no_stages_selected,
        unknown or canceled (abandoned). Call again every 30-60 seconds until the state is final
        (not queued, running, waiting_for_release or waiting_for_approval, and no release_id left to poll).
        """
        s = get_settings()
        return run_tool(lambda: service.run_status(get_ado(s), s, build_id=build_id, release_id=release_id))

    @mcp.tool(annotations=READ_ONLY)
    def run_explain(build_id: Optional[int] = None, release_id: Optional[int] = None,
                    stage: Optional[str] = None, log_tail: bool = False) -> Dict[str, Any]:
        """Explain why a build or release failed (read-only; changes nothing). Give exactly one of ``build_id`` or ``release_id``.

        For every failed stage, job and task: its name, the error and warning issues Azure DevOps
        recorded, and ``first_failure``, the step that failed first. ``stage`` (a release only)
        keeps one stage. ``log_tail=True`` adds the last 50 lines of each failed task's log,
        masked on a best-effort basis; release logs are known to print credentials, so tell the
        user this before using it and never repeat those lines elsewhere.
        """
        s = get_settings()
        return cap_lists(run_tool(lambda: service.run_explain(get_ado(s), s, build_id=build_id,
                                                             release_id=release_id, stage=stage,
                                                             log_tail=log_tail)))

    # ------------------------------------------------------------ plan builders
    # Read Azure DevOps and save a plan; never start anything, so they keep READ_ONLY.

    @mcp.tool(annotations=READ_ONLY)
    def run_plan_ci(client: str, branch: str = "main") -> Dict[str, Any]:
        """Plan a CI build of one client's pipeline PHR-<CODE> on ``branch`` (PRODUCTION). This tool changes nothing.

        On ``main`` the build creates a release and deploys to the client's servers (PRODUCTION).
        Any client may be planned (ADR-0028); a name that is not a client is refused.
        Refused when the client has no succeeded ``main`` build and no passed Onboarding
        release (run run_plan_initiate first). Saves a one-step plan and returns its id, the step,
        warnings and the plan text. Only ``apply(plan_id, confirm)`` starts the run, after the
        user types the plan id and 1 (one client).
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: plans.plan_run_ci(get_ado(s), s, client, branch)[1])))

    @mcp.tool(annotations=READ_ONLY)
    def run_plan_release(client: str, build_id: Optional[int] = None) -> Dict[str, Any]:
        """Plan a release of one client's release pipeline PHR-<CODE> (PRODUCTION). This tool changes nothing.

        Creates the release from ``build_id`` (a succeeded build of the client's CI pipeline);
        by default the newest succeeded ``main`` build. For when the automatic release did not
        happen. The release deploys to the client's servers (PRODUCTION). Saves a one-step plan
        and returns its id, the step, warnings and the plan text. Only ``apply(plan_id, confirm)``
        creates the release, after the user types the plan id and 1 (one client).
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: plans.plan_run_release(get_ado(s), s, client, build_id)[1])))

    @mcp.tool(annotations=READ_ONLY)
    def run_plan_redeploy(client: str, release_id: int, stage: str) -> Dict[str, Any]:
        """Plan the redeploy of one stage of an existing release of a client (PRODUCTION). This tool changes nothing.

        ``stage`` is the stage name (e.g. Customizations, DAB); it must be succeeded,
        partiallySucceeded, rejected or canceled, not running. A redeploy reuses the variables
        copied when the release was created, and deploys to the client's servers (PRODUCTION).
        Saves a one-step plan and returns its id, the step, warnings and the plan text. Only
        ``apply(plan_id, confirm)`` starts the redeploy, after the user types the plan id and 1
        (one client).
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: plans.plan_run_redeploy(get_ado(s), s, client,
                                                                           release_id, stage)[1])))

    @mcp.tool(annotations=READ_ONLY)
    def run_plan_initiate(client: str, db_server_name: str, db_name: str, site_name: str,
                          email: str, default_schema: str, db_server_ip: str, dab_server_name: str,
                          web_server_name: str, job_server_name: str, port: str) -> Dict[str, Any]:
        """Plan an Onboarding release for one client (PRODUCTION). This tool changes nothing.

        The Onboarding release creates the client's database user and runs the DAB stage, on the
        database server ``db_server_name`` for database ``db_name`` (PRODUCTION). The values
        are validated like the Onboarding release's own first job (lowercase, allowed characters).
        The release never rotates a password and never updates a location. Also required, as the
        Onboarding release's first job refuses them empty: ``default_schema`` (the client database
        user's default schema, sent as typed), ``db_server_ip``, ``dab_server_name``,
        ``web_server_name``, ``job_server_name`` and ``port``; the plan refuses when the Onboarding
        definition cannot take one of them at release time. ``db_server_name``
        and ``db_name`` must equal the client's own release definition variables of the same
        name where it has them (ADR-0028); a variable it lacks is not checked and the plan warns.
        Whether DAB runs follows its history (a re-run after a success skips it). Saves a
        one-step plan and returns its id, the step, warnings and the plan text. Only
        ``apply(plan_id, confirm)`` creates the release, after the user types the plan id and 1
        (one client).
        """
        s = get_settings()
        return with_next(cap_lists(run_tool(lambda: initiate.plan_run_initiate(
            get_ado(s), s, client, db_server_name, db_name, site_name, email,
            default_schema=default_schema, db_server_ip=db_server_ip, dab_server_name=dab_server_name,
            web_server_name=web_server_name, job_server_name=job_server_name, port=port)[1])))
