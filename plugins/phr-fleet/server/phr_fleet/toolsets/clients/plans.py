"""Client plans: one plan for a whole client (Phase 6).

``plan_client_onboard`` composes the repo, CI, release, group, permission, policy and access
steps of a new client (and, when e-mails are given, its group members) into ONE plan, in the onboarding order.
With ``runs`` (ADR-0029) the same plan ends with the two runs that prove the client works: the
Onboarding release (``run_initiate``) and, once that release passed, the client's first CI build
on ``main`` (``run_first_ci``); the user approves the whole plan once. Batches never add runs.
``plan_client_change`` plans a
release change (sync or update) for an existing client. Both only read Azure DevOps and save
a plan; only ``apply`` writes, after the user types ``"<plan id> <n>"``. The parts come from
each toolset's ``collect_*`` builder; everything already right is left out and reported in
``unchanged``, so a half-onboarded client plans only what is missing.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional, Tuple

from ...core.guard import guard_target
from ...core.naming import client_name
from ...core.plans import Plan, PlanStore, Step, StepSet, affected_clients, compose
from ...core.runguard import RUN_INITIATE, is_run_kind
from ...core.redact import scrub
from ...core.settings import Settings
from ..pipelines.plans import collect_ci_create
from ..policies.plans import collect_policy_apply
from ..release.plans import collect_release_change, collect_release_create
from ..release.transform import EMPTY_SECRET
from ..repos.plans import collect_repo_create
from ..security.access import collect_access_apply
from ..security.members import collect_members_add, normalise_emails
from ..runs.first_ci import PERMISSION as FIRST_CI_PERMISSION
from ..runs.first_ci import RUN_FIRST_CI
from ..runs.initiate import build_initiate_step
from ..security.plans import collect_group_create, collect_permissions_apply

__all__ = ["needs_secret_values", "RUN_INPUTS", "RUN_VARIABLES", "FIRST_CI_NOTE", "collect_onboard_runs", "ONBOARD_ORDER", "STOPPED_ONBOARDING", "CONFIRM_FORMAT", "collect_client_onboard", "collect_client_change",
           "build_client_plan",
           "plan_client_onboard", "plan_client_change"]

ONBOARD_ORDER = ("repo", "ci", "release", "groups", "permissions", "policies", "access", "members")
# The release is created before the groups (ADR-0022), so an onboarding that stopped at
# groups, permissions, policies, access or members leaves a client with a release: say how to finish it.
STOPPED_ONBOARDING = ("If its onboarding stopped after the release step, apply the same onboarding plan id "
                      "again (finished steps come back unchanged), or, if that plan is out of date, plan "
                      "the rest with group_plan_create, permissions_plan_apply, policy_plan_apply and "
                      "access_plan_apply, then group_plan_add_members if it had members, in that order")
CONFIRM_FORMAT = "<plan id> 1"   # a format hint, never filled in: the user types the real text
ROUTE = "local"
ROUTE_REASON = "pipeline route arrives in Phase 7"


def _guard(settings: Settings, name: str) -> None:
    try:
        guard_target(settings, name)
    except PermissionError as e:
        raise ValueError(str(e)) from None


def _name(inputs: Mapping[str, Any]) -> str:
    client = inputs.get("client") if isinstance(inputs, Mapping) else None
    if not isinstance(client, str) or not client.strip():
        raise ValueError("inputs need a client (a code like RIL or a name like PHR-RIL)")
    return client_name(client)


def collect_client_onboard(ado: Any, settings: Settings, inputs: Mapping[str, Any]) -> List[StepSet]:
    """The parts of an onboarding plan, in ``ONBOARD_ORDER``. The ``members`` part is there
    only when ``inputs["members"]`` is a non-empty list of e-mails (users already in the
    organization; the group is created empty otherwise). ValueError when the client already
    has a release definition, is a template, or any part refuses. Reads only."""
    name = _name(inputs)
    _guard(settings, name)
    # Bad e-mails are refused before any read of Azure DevOps.
    given = inputs.get("members")
    emails = None if given is None or given == [] else normalise_emails(given)
    if ado.find_release_definition(name):
        raise ValueError(f"{name} already has a release definition: use client_plan_change. {STOPPED_ONBOARDING}")
    # The release inputs are validated first, so a bad value is refused before any other read.
    release = collect_release_create(ado, settings, inputs)
    collectors = {"repo": collect_repo_create, "groups": collect_group_create,
                  "permissions": collect_permissions_apply, "ci": collect_ci_create,
                  "policies": collect_policy_apply, "access": collect_access_apply}
    parts: List[StepSet] = []
    for area in ONBOARD_ORDER:
        if area == "members":
            if emails:
                parts.append(collect_members_add(ado, settings, name, emails))
        else:
            parts.append(release if area == "release" else collectors[area](ado, settings, name))
    return parts


# What the two run steps of an onboarding plan take besides the client's variables (ADR-0029).
RUN_INPUTS = ("email", "default_schema")
# The Onboarding release's values that come from the client's own release variables, so the
# user gives each value once and the Onboarding release can only match the new release.
RUN_VARIABLES = ("db_server_name", "db_name", "site_name", "db_server_ip", "dab_server_name",
                 "web_server_name", "job_server_name", "port")
FIRST_CI_NOTE = ("the first CI build runs on main once the Onboarding release passed; it is tagged dab and "
                 "customizations, so its automatic release deploys the sample customizations and the DAB "
                 "container to the client's servers (PRODUCTION)")


def _run_value(variables: Mapping[str, Any], name: str) -> Any:
    value = variables.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        raise ValueError(f"the Onboarding release needs the client's {name}: give it in variables")
    return value


def collect_onboard_runs(ado: Any, settings: Settings, inputs: Mapping[str, Any],
                         runs: Mapping[str, Any]) -> Tuple[StepSet, List[str]]:
    """The two run steps that end an onboarding plan, and the Onboarding release's queue-time
    value lines. ``runs`` holds ``email`` and ``default_schema``; every other value comes from
    ``inputs["variables"]`` (``RUN_VARIABLES``). The client's release definition is created by an
    earlier step of the same plan, so it is not read here. ``plan_id`` and step 10's
    ``after_step`` are set when the plan is composed. Reads only."""
    name = _name(inputs)
    if not isinstance(runs, Mapping):
        raise ValueError("runs must hold email and default_schema")
    missing = [k for k in RUN_INPUTS if not isinstance(runs.get(k), str) or not runs.get(k).strip()]
    if missing:
        raise ValueError(f"the Onboarding release needs {' and '.join(missing)}")
    variables = inputs.get("variables") or {}
    if not isinstance(variables, Mapping):
        raise ValueError("variables must map names to values")
    v = {k: _run_value(variables, k) for k in RUN_VARIABLES}
    initiate, warnings, lines = build_initiate_step(
        ado, settings, name, v["db_server_name"], v["db_name"], v["site_name"], runs["email"],
        default_schema=runs["default_schema"], db_server_ip=v["db_server_ip"],
        dab_server_name=v["dab_server_name"], web_server_name=v["web_server_name"],
        job_server_name=v["job_server_name"], port=v["port"], client_exists=False)
    first_ci = Step("2", RUN_FIRST_CI, name,
                    scrub(f"Queue the first CI build {name} on main once the Onboarding release passed"),
                    FIRST_CI_PERMISSION,
                    {"target": name, "org": settings.org, "project": settings.project, "definition_name": name,
                     "branch": "main", "after_step": "1"})
    states = {"1": "would_change", "2": "pending: needs the Onboarding release of the step before it to pass"}
    return StepSet([initiate, first_ci], warnings + [FIRST_CI_NOTE], states), lines


def _link_run_steps(plan: Plan) -> None:
    """After ``compose`` renumbered the steps: every run step gets the plan id (its run record
    and marker), and ``run_first_ci`` the id of the plan's ``run_initiate`` step."""
    initiate = next((s.id for s in plan.steps if s.kind == RUN_INITIATE), None)
    for step in plan.steps:
        if is_run_kind(step.kind):
            step.params["plan_id"] = plan.id
        if step.kind == RUN_FIRST_CI:
            if initiate is None:
                raise ValueError("a first CI step needs an Onboarding release step in the same plan")
            step.params["after_step"] = initiate


def collect_client_change(ado: Any, settings: Settings, inputs: Mapping[str, Any], *, sync: bool = True,
                          allow_stage_removal: bool = False, allow_sync_loss: bool = False) -> List[StepSet]:
    """The parts of a change plan: the release step only. ValueError when the client has no
    release definition (onboard it first). Reads only."""
    name = _name(inputs)
    _guard(settings, name)
    if not ado.find_release_definition(name):
        raise ValueError(f"{name} has no release definition: use client_plan_onboard")
    return [collect_release_change(ado, settings, inputs, sync=sync, allow_stage_removal=allow_stage_removal,
                                   allow_sync_loss=allow_sync_loss)]


SECRETS_NOTE = "Secret variables are created EMPTY: set their values in Azure DevOps."
EMPTY_GROUP_NOTE = ("The client group is created empty (no members were given): add people later with "
                    "group_plan_add_members. ")


def needs_secret_values(plan: Plan) -> bool:
    """True when the plan creates a secret variable that someone must set in Azure DevOps: its
    warnings name one as "created EMPTY". Secrets the release reads from App Configuration at
    run time (``db_user_pw``) are created empty without that warning (ADR-0029)."""
    return any(EMPTY_SECRET in str(w) for ws in plan.warnings.values() for w in ws)


def _notes(plan: Plan) -> List[str]:
    kinds = {s.kind for s in plan.steps}
    secrets = SECRETS_NOTE if needs_secret_values(plan) else ""
    if "ensure_group" in kinds and "ensure_group_member" not in kinds:
        return [(EMPTY_GROUP_NOTE + secrets).strip()]
    return [secrets] if secrets else []


def build_client_plan(title: str, name: str, parts: List[StepSet]) -> Tuple[Plan, Dict[str, Any]]:
    """Compose the plan and its result mapping WITHOUT saving (a batch saves nothing until
    every client has planned)."""
    plan = compose(title, name, parts, route=ROUTE, route_reason=ROUTE_REASON)
    _link_run_steps(plan)
    unchanged = [scrub(u) for part in parts for u in part.unchanged]
    if not plan.steps:
        unchanged = [name]
    else:
        unchanged = [u if u == name else f"{name}: {u}" for u in unchanged]
    result = {
        "plan_id": plan.id,
        "title": plan.title,
        "clients": affected_clients(plan),
        "confirm_format": CONFIRM_FORMAT,
        "steps": [{"id": s.id, "kind": s.kind, "target": s.target, "summary": s.summary,
                   "state": plan.states.get(s.id, "")} for s in plan.steps],
        "warnings": {c: [scrub(w) for w in ws] for c, ws in plan.warnings.items()},
        "unchanged": unchanged,
        "notes": _notes(plan) if plan.steps else [],
        "route": ROUTE,
    }
    return plan, result


def _finish(settings: Settings, title: str, name: str, parts: List[StepSet]) -> Tuple[Plan, Dict[str, Any]]:
    plan, result = build_client_plan(title, name, parts)
    PlanStore(settings.plans_dir).save(plan)
    return plan, result


def plan_client_onboard(ado: Any, settings: Settings, inputs: Mapping[str, Any],
                        runs: Optional[Mapping[str, Any]] = None) -> Tuple[Plan, Dict[str, Any]]:
    """Plan onboarding a client in one plan. Saves it; changes nothing in Azure DevOps.

    With ``runs`` (``email``, ``default_schema``) the plan ends with the Onboarding release and
    the first CI build (ADR-0029); the run inputs are checked before anything is saved."""
    parts = collect_client_onboard(ado, settings, inputs)
    name = _name(inputs)
    lines: List[str] = []
    if runs is not None:
        run_part, lines = collect_onboard_runs(ado, settings, inputs, runs)
        parts = [*parts, run_part]
    plan, result = _finish(settings, f"Onboard client: {name}", name, parts)
    if lines:
        result["onboarding_release_values"] = [scrub(x[2:] if x.startswith("- ") else x) for x in lines[1:]]
    return plan, result


def plan_client_change(ado: Any, settings: Settings, inputs: Mapping[str, Any], *, sync: bool = True,
                       allow_stage_removal: bool = False,
                       allow_sync_loss: bool = False) -> Tuple[Plan, Dict[str, Any]]:
    """Plan a release change for an existing client. Saves it; changes nothing in Azure DevOps."""
    parts = collect_client_change(ado, settings, inputs, sync=sync, allow_stage_removal=allow_stage_removal,
                                  allow_sync_loss=allow_sync_loss)
    name = _name(inputs)
    return _finish(settings, f"Change client: {name}", name, parts)
