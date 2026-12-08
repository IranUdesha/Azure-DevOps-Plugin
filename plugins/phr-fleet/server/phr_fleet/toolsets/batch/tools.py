"""MCP tool wrappers for batches (thin layer over ``batches`` and ``sheet``).

Every tool here only reads Azure DevOps and saves plans and batch records under
``~/.phr-fleet`` (``batch_sheet_template`` writes one new local .xlsx); none changes Azure
DevOps. Only the core ``apply`` tool writes, after the user types ``"<batch id> <count>"``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Dict

from ...core.redact import scrub
from ...mcp_support import (READ_ONLY, MCPServer, ToolError, cap_lists, get_ado, get_settings, run_tool,
                            with_batch_next)
from . import batches
from .sheet import write_template

SYNC_ALL_NEXT = ("Each batch is reviewed and approved on its own, the first (smallest) one first: show the "
                 "user batch_show(batch_id) of one batch, ask them to type \"<batch id> <count>\" for it, apply "
                 "it, check the result, and only then move to the next batch. Never fill in confirm yourself. "
                 "Clients under refused are in no saved batch: fix them (or plan them again with "
                 "allow_sync_loss / allow_stage_removal if the user accepts the losses) and plan them with "
                 "release_plan_sync.")


MAX_ERROR_CHARS = 4000   # a batch refusal lists every client (and sheet row): not cut at run_tool's 500
MAX_REFUSED = 50   # refused clients shown by batch_plan_sync_all; ``refused_more`` counts the rest


def whole_refusal(fn: Callable[[], Any]) -> Callable[[], Any]:
    """``fn`` with a ValueError (a batch refusal: every client or sheet row that cannot be planned)
    raised as a ToolError of up to MAX_ERROR_CHARS, so run_tool does not cut it to 500."""
    def call() -> Any:
        try:
            return fn()
        except ValueError as e:
            raise ToolError(scrub(str(e), cap=MAX_ERROR_CHARS)) from None
    return call


def _full_path(path: str) -> Path:
    p = Path(str(path)).expanduser()
    if not p.is_absolute():
        raise ValueError("give a full path (the MCP server's folder is not the user's)")
    return p.resolve()


def register(mcp: MCPServer) -> None:
    """Register the batch tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def batch_sheet_template(path: str) -> Dict[str, Any]:
        """Write a blank batch sheet (.xlsx) at ``path`` on this computer. This tool changes nothing in Azure DevOps.

        It only writes one new local file: a full path ending in .xlsx, never over an existing
        file. The sheet has the Clients, Variables, Approvals and VariableGroups tabs and an
        Instructions tab. Secret values never go in the sheet: secret NAMES only.
        """
        def write() -> Dict[str, Any]:
            try:
                out = write_template(_full_path(path))
            except OSError as e:   # e.g. FileExistsError: never written over an existing file
                raise ValueError(str(e)) from None
            return {"path": str(out), "next": "The user fills in the sheet, then run batch_plan_from_sheet(path)."}
        return run_tool(write)

    @mcp.tool(annotations=READ_ONLY)
    def batch_plan_from_sheet(path: str) -> Dict[str, Any]:
        """Plan a batch from a filled-in sheet (.xlsx or .csv, a full path; PRODUCTION). This tool changes nothing.

        Checks the sheet, plans one client per row (onboard, change or members) and saves the plans and
        a batch record; any error in any row saves nothing and lists the rows. Returns the batch
        review. Show it to the user and ask them to type "<batch id> <count>"; never fill that
        in yourself. Only apply writes.
        """
        s = get_settings()

        def plan() -> Dict[str, Any]:
            p = _full_path(path)
            if not p.is_file():
                raise ValueError(f"sheet {p.name} not found")
            return batches.plan_batch_from_sheet(get_ado(s), s, p)[1]
        return with_batch_next(cap_lists(run_tool(whole_refusal(plan))))

    @mcp.tool(annotations=READ_ONLY)
    def batch_show(batch_id: str) -> Dict[str, Any]:
        """Show a saved batch for review (no Azure DevOps call). This tool changes nothing.

        Returns counts, grouped changes, one line per client (its plan id, the allow_stage_removal
        / allow_sync_loss flags set, and any plan-time "blocked: ..." or "pending: ..." step),
        warnings and notes; the whole review is in review_file. Clients with a blocked step are
        counted (``blocked``) and listed first, marked BLOCKED: tell the user. Use
        plan_show(plan_id) of one client's plan for its detail.
        Show it to the user and ask them to type "<batch id> <count>"; never fill that in yourself.
        """
        s = get_settings()
        return with_batch_next(cap_lists(run_tool(batches.batch_show, s, batch_id)))

    @mcp.tool(annotations=READ_ONLY)
    def batch_plan_replace(batch_id: str, client: str) -> Dict[str, Any]:
        """Re-plan one client of a batch into a NEW batch that supersedes it (PRODUCTION). This tool changes nothing.

        The client is planned again from the inputs the batch keeps; every other client's plan
        is copied unchanged and the old batch is not touched. Approve the NEW batch: show it to
        the user and ask them to type "<batch id> <count>"; never fill that in yourself.
        """
        s = get_settings()
        return with_batch_next(cap_lists(run_tool(
            lambda: batches.plan_batch_replace(get_ado(s), s, batch_id, client)[1])))

    @mcp.tool(annotations=READ_ONLY)
    def batch_plan_sync_all(first_batch_size: int = 0, allow_stage_removal: bool = False,
                            allow_sync_loss: bool = False) -> Dict[str, Any]:
        """Plan syncing the release template onto EVERY client, as batches (PRODUCTION). This tool changes nothing.

        Every PHR-* release definition except the templates, in name order, split into batches
        of at most PHR_BATCH_MAX; ``first_batch_size`` (e.g. 2) makes a small first batch to
        look at first. A batch holding a refused client (e.g. a sync loss not allowed) is not
        saved; its clients are listed under ``refused`` (the first 50; ``refused_more`` counts
        the rest; the CLI sync-all lists them all). Returns every saved batch id with its
        count. Each batch is approved on its own: show it with batch_show and ask the user to
        type "<batch id> <count>"; never fill that in yourself.
        """
        s = get_settings()
        out = run_tool(lambda: batches.plan_batch_sync_all(
            get_ado(s), s, first_batch_size=first_batch_size, allow_stage_removal=allow_stage_removal,
            allow_sync_loss=allow_sync_loss))
        refused = list((out.get("refused") or {}).items())
        out["refused"] = dict(refused[:MAX_REFUSED])
        if len(refused) > MAX_REFUSED:
            out["refused_more"] = len(refused) - MAX_REFUSED
        return {**cap_lists(out), "next": SYNC_ALL_NEXT}

    @mcp.tool(annotations=READ_ONLY)
    def batch_plan_rollback(batch_id: str) -> Dict[str, Any]:
        """Plan a batch restoring the release definitions a batch changed (PRODUCTION). This tool changes nothing.

        Per client it uses the oldest backup that batch's applies (and those of batches it
        superseded) wrote: the definition before the batch. Release definitions only: repos,
        groups, CI and policies created by onboarding are not deleted (listed in the notes).
        Secret values are not restored. Show the batch to the user and ask them to type
        "<batch id> <count>"; never fill that in yourself.
        """
        s = get_settings()
        return with_batch_next(cap_lists(run_tool(whole_refusal(
            lambda: batches.plan_batch_rollback(get_ado(s), s, batch_id)[1]))))
