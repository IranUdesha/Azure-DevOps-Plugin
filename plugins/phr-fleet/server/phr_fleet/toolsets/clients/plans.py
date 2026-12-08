"""Client plans: one plan for a whole client (Phase 6).

``plan_client_onboard`` composes the repo, CI, release, group, permission, policy and access
steps of a new client (and, when e-mails are given, its group members) into ONE plan, in the onboarding order; ``plan_client_change`` plans a
release change (sync or update) for an existing client. Both only read Azure DevOps and save
a plan; only ``apply`` writes, after the user types ``"<plan id> <n>"``. The parts come from
each toolset's ``collect_*`` builder; everything already right is left out and reported in
``unchanged``, so a half-onboarded client plans only what is missing.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Tuple

from ...core.guard import guard_target
from ...core.naming import client_name
from ...core.plans import Plan, PlanStore, StepSet, affected_clients, compose
from ...core.redact import scrub
from ...core.settings import Settings
from ..pipelines.plans import collect_ci_create
from ..policies.plans import collect_policy_apply
from ..release.plans import collect_release_change, collect_release_create
from ..repos.plans import collect_repo_create
from ..security.access import collect_access_apply
from ..security.members import collect_members_add, normalise_emails
from ..security.plans import collect_group_create, collect_permissions_apply

__all__ = ["ONBOARD_ORDER", "STOPPED_ONBOARDING", "CONFIRM_FORMAT", "collect_client_onboard", "collect_client_change",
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


def _notes(plan: Plan) -> List[str]:
    kinds = {s.kind for s in plan.steps}
    if kinds <= {"ensure_group_member"}:   # a members-only plan creates no secret variable
        return []
    if "ensure_group" in kinds and "ensure_group_member" not in kinds:
        return [EMPTY_GROUP_NOTE + SECRETS_NOTE]
    return [SECRETS_NOTE]


def build_client_plan(title: str, name: str, parts: List[StepSet]) -> Tuple[Plan, Dict[str, Any]]:
    """Compose the plan and its result mapping WITHOUT saving (a batch saves nothing until
    every client has planned)."""
    plan = compose(title, name, parts, route=ROUTE, route_reason=ROUTE_REASON)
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


def plan_client_onboard(ado: Any, settings: Settings, inputs: Mapping[str, Any]) -> Tuple[Plan, Dict[str, Any]]:
    """Plan onboarding a client in one plan. Saves it; changes nothing in Azure DevOps."""
    parts = collect_client_onboard(ado, settings, inputs)
    name = _name(inputs)
    return _finish(settings, f"Onboard client: {name}", name, parts)


def plan_client_change(ado: Any, settings: Settings, inputs: Mapping[str, Any], *, sync: bool = True,
                       allow_stage_removal: bool = False,
                       allow_sync_loss: bool = False) -> Tuple[Plan, Dict[str, Any]]:
    """Plan a release change for an existing client. Saves it; changes nothing in Azure DevOps."""
    parts = collect_client_change(ado, settings, inputs, sync=sync, allow_stage_removal=allow_stage_removal,
                                  allow_sync_loss=allow_sync_loss)
    name = _name(inputs)
    return _finish(settings, f"Change client: {name}", name, parts)
