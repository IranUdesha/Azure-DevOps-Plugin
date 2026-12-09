"""MCP tool wrappers for the runs toolset: the four read tools (thin layer over ``service``).

These tools only read Azure DevOps (Build (Read) and Release (Read)); they start and change
nothing. Plan tools for runs are added to this module later.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from ...mcp_support import READ_ONLY, MCPServer, cap_lists, get_ado, get_settings, run_tool
from . import service


def register(mcp: MCPServer) -> None:
    """Register the run read tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def run_list(client: Optional[str] = None, definition: Optional[str] = None, kind: str = "ci",
                 top: int = 10, status: Optional[str] = None) -> Dict[str, Any]:
        """List recent runs in PRODUCTION Azure DevOps, newest first (read-only; changes nothing).

        Give exactly one of ``client`` (a code like RIL or a name like PHR-RIL: its CI definition
        for ``kind="ci"``, its release definition for ``kind="release"``) or ``definition`` (the exact
        name of a definition, e.g. Client-Initiate with ``kind="release"``). ``top`` is 1-100.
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
