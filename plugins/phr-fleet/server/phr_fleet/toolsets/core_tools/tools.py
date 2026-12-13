"""MCP tool wrappers for the core toolset (thin layer over service functions).

``apply`` is the only MCP tool that changes PRODUCTION Azure DevOps. It runs a saved
plan made by a ``*_plan_*`` tool, or a saved batch (``toolsets.batch.apply``), and only
after the user approved that plan or batch id.
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

from ...core import approvals
from ...core.guard import CONFIRM_MESSAGE, check_confirm, guard_plan
from ...core.plans import PlanStore, affected_clients, mask_secret_keys
from ...core.redact import scrub
from ...core.settings import ConfigError
from ...mcp_support import (PAT_MISSING_MESSAGE, READ_ONLY, WRITE, MCPServer, ToolError, cap_lists, get_ado,
                            get_settings, run_tool)
from ..batch.apply import BatchLocked, apply_batch
from ..runs.plans import runs_dir
from ..runs.records import RunRecords
from ..batch.batches import BATCH_ID_RE, BatchStore
from .. import registry as combined
from . import service

__all__ = ["CONFIRM_MESSAGE", "register"]

# Step params some kinds keep to explain the step; plan_show lifts them next to the summary.
SHOWN_PARAMS = ("changes", "pending", "planned_action")
# Client and batch plans (``core.plans.compose``) save their warnings and plan-time step states;
# plans made by the per-area plan tools save neither.
WARNINGS_SAVED_NOTE = ("warnings and states are the ones saved when this plan was made (plan-time; "
                       "apply re-checks every step against live Azure DevOps).")
WARNINGS_NOTE = ("Warnings and step states are not saved in the plan file of a per-area plan (release, "
                 "repo, CI, groups, permissions, policies, access, members): make the plan again to see them. "
                 "Client and batch plans save theirs.")
# The server folder (its pyproject.toml) of this install, where the CLI runs with ``uv run``.
SERVER_DIR = Path(__file__).resolve().parents[3]
# Apply result fields worth showing, whatever the step kind (ids, names, flags; never bodies).
RESULT_FIELDS = ("id", "revision", "backup", "name", "path", "created", "action", "group",
                 "definition_id", "authorized", "entries_set", "commitId", "branch",
                 "tree_matches_template", "warning", "run_id", "web_url", "detail")


def _show_plan(settings, plan_id: str) -> Dict[str, Any]:
    """The saved plan without input values (``params.inputs`` may hold variable values).
    Works for every step kind: ``changes``, ``pending`` and ``planned_action`` params are
    shown next to the summary; long lists are cut (``truncated``)."""
    plan = PlanStore(settings.plans_dir).load(plan_id)
    steps: List[Dict[str, Any]] = []
    for st in plan.steps:
        params = {k: v for k, v in st.params.items() if k != "inputs"}
        entry: Dict[str, Any] = {"id": st.id, "kind": st.kind, "target": st.target,
                                 "summary": scrub(st.summary), "permission": st.permission}
        if st.id in plan.states:
            entry["state"] = scrub(str(plan.states[st.id]))
        for k in SHOWN_PARAMS:
            if params.get(k):
                entry[k] = mask_secret_keys(params[k])
        entry["params"] = mask_secret_keys(params)
        steps.append(entry)
    out = {"plan_id": plan.id, "title": plan.title, "created": plan.created, "route": plan.route,
           "route_reason": plan.route_reason, "steps": steps, "text": scrub(plan.render_text(), cap=20000),
           "warnings": {c: [scrub(str(w)) for w in ws] for c, ws in plan.warnings.items()},
           "states": {k: scrub(str(v)) for k, v in plan.states.items()},
           "note": WARNINGS_SAVED_NOTE if plan.warnings or plan.states else WARNINGS_NOTE}
    return cap_lists(out)


WAITING_NEXT = ("A step is waiting for a run an earlier step started. Poll run_status every 30 to 60 seconds; "
                "once that run passed, call apply again with the same plan_id and no confirm (the user's "
                "approval of this plan still holds, ADR-0029). If it fails, call run_explain and stop.")


def _initiate_started(settings, plan) -> bool:
    """True when the plan's Onboarding release step has started its run (its run record says
    ``started``). Until then the plan's setup steps may still run, and those need the typed
    confirmation (ADR-0029)."""
    step = next((s for s in plan.steps if s.kind == "run_initiate"), None)
    if step is None:
        return False
    try:
        rec = RunRecords(runs_dir(settings)).load(plan.id, step.id)
    except ValueError:
        return False
    return rec is not None and rec.state == "started"


def _preflight(settings, plan_id: str, confirm: str):
    """Load the plan, refuse it whole when any step target is a template, and check that
    ``confirm`` is the plan id plus the number of clients it changes (ADR-0020).

    ADR-0029: an onboarding plan with a first CI step is approved once. Its accepted typed
    confirmation is recorded (``core.approvals``); a later apply of the same plan may leave
    ``confirm`` empty while that record is valid AND the plan's Onboarding release has started
    (so every setup step already ran under the typed confirmation). Any other plan needs
    ``confirm`` every time."""
    plan = PlanStore(settings.plans_dir).load(plan_id)
    guard_plan(plan, settings)
    if not confirm and approvals.is_approved(settings.home, plan) and _initiate_started(settings, plan):
        return plan
    check_confirm(plan_id, confirm, len(affected_clients(plan)))
    if approvals.continues(plan):
        approvals.record(settings.home, plan)
    return plan


def _apply_batch(settings, batch_id: str, confirm: str, continue_on_error: bool) -> Dict[str, Any]:
    """A batch over MCP: at most ``mcp_batch_max`` clients (else the CLI command to run), the
    PAT checked once up front, then ``apply_batch`` with one Azure DevOps client per client task."""
    if continue_on_error:
        raise ValueError("continue_on_error is not used for a batch: each client stops at its first "
                         "failed step and the other clients go on; nothing was applied")
    batch = BatchStore(settings.batches_dir).load(batch_id)
    if batch.count > settings.mcp_batch_max:
        # Never a runnable, pre-confirmed command (ADR-0020): no --confirm and no client count,
        # so only a person at a terminal, typing the confirmation at the prompt, can apply it.
        raise ToolError(f"Batch {batch_id} changes more clients than PHR_MCP_BATCH_MAX "
                        f"({settings.mcp_batch_max}) allows from Claude Code; nothing was applied. "
                        f"Ask the user to run this in their own terminal, in {SERVER_DIR}: "
                        f"uv run --frozen phr-fleet apply {batch_id} , with ADO_ORG, ADO_PROJECT, "
                        f"PHR_RELEASE_TEMPLATE, PHR_REPO_TEMPLATE, PHR_FLEET_HOME (if set) and ADO_PAT equal "
                        f'to the plugin options (README "Settings"), and to type "<batch id> <count>" at its '
                        f"prompt. Never run phr-fleet apply yourself.")
    try:
        settings.pat()
    except ConfigError:
        raise ToolError(PAT_MISSING_MESSAGE) from None
    try:
        out = apply_batch(settings, batch_id, confirm, ado_factory=lambda: get_ado(settings))
    except BatchLocked as e:
        raise ToolError(f"{e}; nothing was applied. Lock file {e.path}: the user may delete it only if no "
                        "apply is running (another Claude Code session or terminal).") from None
    out["audit_dir"] = str(settings.audit_dir)
    return cap_lists(out)


def _apply(settings, plan_id: str, confirm: str, continue_on_error: bool) -> Dict[str, Any]:
    if isinstance(plan_id, str) and BATCH_ID_RE.fullmatch(plan_id):
        return _apply_batch(settings, plan_id, confirm, continue_on_error)
    plan = _preflight(settings, plan_id, confirm)   # before any Azure DevOps client exists
    ado = get_ado(settings)
    by_id = {st.id: st for st in plan.steps}
    # The plan object that was loaded, guarded and confirmed is the one applied (no second read).
    results = combined.apply_plan(ado, settings, plan, continue_on_error=continue_on_error)
    steps: List[Dict[str, Any]] = []
    backups: List[str] = []
    for r in results:
        st = by_id.get(str(r.get("step_id")))
        res = mask_secret_keys(dict(r.get("result") or {}))
        entry = {"step_id": r.get("step_id"), "target": st.target if st else None,
                 "kind": st.kind if st else None, "status": r.get("status"),
                 "detail": scrub(str(r.get("detail") or ""))}
        if res.get("backup"):
            backups.append(str(res["backup"]))
        shown = {k: (scrub(v) if isinstance(v, str) else v) for k, v in res.items()
                 if k in RESULT_FIELDS and (v is None or isinstance(v, (str, int, float, bool)))}
        note = shown.pop("detail", None)       # the result's note (e.g. a build tag not added)
        entry.update(shown)
        if note:
            entry["detail"] = f"{entry['detail']}; {note}" if entry["detail"] else str(note)
        steps.append(entry)
    counts = dict(Counter(e["status"] for e in steps))
    out = {"plan_id": plan_id, "title": plan.title, "counts": counts, "steps": steps,
           "backups": backups, "audit_dir": str(settings.audit_dir),
           "ok": not any(e["status"] in ("failed", "skipped") for e in steps)}
    if any(e["status"] == "waiting" for e in steps):
        out["next"] = WAITING_NEXT
    return out


def _with_notices(out: Dict[str, Any], settings) -> Dict[str, Any]:
    """``out`` plus ``notices`` (e.g. that PHR_WRITE_TARGETS is no longer used) when there are any."""
    notices = list(getattr(settings, "notices", None) or ())
    return {**out, "notices": notices} if notices else out


def register(mcp: MCPServer) -> None:
    """Register the core tools on ``mcp``."""

    @mcp.tool(annotations=READ_ONLY)
    def whoami() -> Dict[str, Any]:
        """Show who the Azure DevOps PAT belongs to and which scopes it has (read-only).

        Returns the org, project, release template and repo template names, the authenticated user, and one
        result per scope probe (code, build, release, graph, identity, project,
        deployment_groups, variable_groups, permission_evaluation): ok, missing (401/203/403), error or
        skipped. permission_evaluation also reports create_repository (true/false),
        i.e. whether the caller may create repositories in the project. ``notices`` (when
        present) says a setting is no longer used, e.g. PHR_WRITE_TARGETS. Changes nothing.
        """
        s = get_settings()
        return _with_notices(run_tool(service.whoami, get_ado(s), s), s)

    @mcp.tool(annotations=READ_ONLY)
    def check_connection() -> Dict[str, Any]:
        """Check the plugin's Azure DevOps connection and PAT (read-only; changes nothing).

        Use it for setup, PAT rotation and any 401/403 or connection problem. Returns
        status OK or FAILED, the org, project and user display name, one result per
        probe (code, build, release, graph, identity, project, deployment_groups,
        variable_groups) and,
        for each probe that is not ok, the PAT scope it needs (as named on the Azure
        DevOps token page) and a one-line fix. ``problems`` lists what to fix. A missing
        setting or PAT is reported as FAILED rather than as an error. ``notices`` (when
        present) says a setting is no longer used, e.g. PHR_WRITE_TARGETS. Never shows the PAT.
        """
        s = None
        try:
            s = get_settings()
            ado = get_ado(s)
        except ToolError as e:
            return _with_notices({"status": "FAILED", "org": s.org if s else None,
                                  "project": s.project if s else None, "user": None,
                                  "probes": {}, "problems": [scrub(str(e))], "create_repository": None}, s)
        return _with_notices(run_tool(service.check_connection, ado, s), s)

    @mcp.tool(annotations=READ_ONLY)
    def plan_show(plan_id: str) -> Dict[str, Any]:
        """Show a saved plan (local file only). This tool changes nothing.

        Works for every plan kind (release, repo, groups, permissions, CI, policies, client).
        Returns the title, the steps (target, summary, required permission, params and,
        when a step has them, its changes, pending dependency, planned action and plan-time
        state) and the plan as text. Client and batch plans save their warnings and step
        states (``warnings``, ``states``; e.g. "blocked: ..."); plans from the per-area plan
        tools do not: make such a plan again to see its warnings (``note`` says which).
        Input values are left out and secrets are never shown: secrets are
        never accepted as values in a plan.
        """
        s = get_settings()
        return run_tool(_show_plan, s, plan_id)

    @mcp.tool(annotations=WRITE)
    def apply(plan_id: str, confirm: str = "", continue_on_error: bool = False) -> Dict[str, Any]:
        """APPLY a saved plan or batch: this CHANGES PRODUCTION Azure DevOps.

        Only call it after the user explicitly approved this exact plan id in the
        conversation; never on your own initiative and never for a plan the user has
        not seen. ``confirm`` must be the plan id and the number of clients the plan
        changes, in the form "<plan id> <n>" (for example "20261207-093000-a1b2c3 2"),
        exactly as the user typed it: ask the user to type it and never fill it in
        yourself. A wrong count applies nothing. It applies any saved plan: release,
        repo, groups, permissions, CI or policies. No target may be a template
        (PHR_RELEASE_TEMPLATE, PHR_REPO_TEMPLATE), or nothing is applied. Each step is re-checked against live Azure DevOps and aborted (never
        forced) when anything changed since the plan was made ("create a new plan"); a
        release definition is backed up before every overwrite (other kinds have no
        backup). A step whose dependency an earlier step or plan creates (e.g. the repo)
        fails if that is still missing. Stops at the first failed step unless
        ``continue_on_error``; even with it, a group-member step is never run after an
        earlier step of the plan failed or was skipped (it comes back ``skipped``): members
        are added only once every earlier step succeeded. Returns each step's status (changed, unchanged, failed,
        skipped) and detail, and the backup paths. Secrets are never accepted as values
        or shown.

        An onboarding plan that ends with the Onboarding release and the first CI build is approved
        ONCE (ADR-0029): the first apply needs the typed confirm; it creates everything, starts the
        Onboarding release and returns the first CI step as ``waiting``. Poll ``run_status`` until
        that release passed, then call ``apply`` again with the same ``plan_id`` and NO ``confirm``:
        the server accepts it only for that plan, within 24 hours of the typed confirmation and
        once the plan's Onboarding release has started, and starts the build only if that
        release passed. If the first apply stopped before the Onboarding release started, the
        user types the confirmation again. Never re-send the user's typed text yourself.

        ``plan_id`` may also be a batch id (``B...``): ``confirm`` is then "<batch id> <count>",
        the batch id and the number of clients it changes, typed by the user. Clients run in
        parallel, each stopping at its first failed step; the others go on. Returns each
        client's status (done, unchanged, failed, not_run), totals and a result file. Applying
        the same batch again resumes it. A batch of more than PHR_MCP_BATCH_MAX clients is
        refused here: relay the returned ``phr-fleet apply`` command for the user to run in
        their own terminal, where they type the confirmation at the prompt. Never run
        ``phr-fleet apply`` yourself.
        """
        s = get_settings()
        return run_tool(lambda: _apply(s, plan_id, confirm, continue_on_error))
