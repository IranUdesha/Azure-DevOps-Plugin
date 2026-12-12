"""The one write guard every apply uses (ADR-0015, ADR-0018, ADR-0020).

Every plan step, of every kind, names the client it writes in ``params["target"]``
(the canonical client name, e.g. ``PHR-ZZTEST``). The guard decides on that value
only, and fails closed:

* a missing, empty or non-string ``params["target"]`` is refused ("create a new
  plan": plans saved before ADR-0018 have no ``target`` param);
* ``params["target"]`` must equal ``step.target``, so a hand-edited plan cannot
  point the guard at one client while the step names another;
* the target must pass ``Settings.can_write``: any client except the release template
  (``PHR_RELEASE_TEMPLATE``) and the repo template (``PHR_REPO_TEMPLATE``). There is no
  allowlist (ADR-0020); instead every apply calls ``check_confirm``: the user types the
  plan (or batch) id and the number of clients it changes.

Run steps (kinds starting with ``run_``, spec 5.2) never write a definition and may
target a template: ``guard_step`` sends them to ``core.runguard.guard_run`` instead, and
an ``ensure_*`` step never reaches the run guard. ``guard_plan(..., allow_runs=False)``
refuses run steps outright (a batch never starts runs).

Refusals raise PermissionError. Callers: the MCP ``apply`` and the CLI ``apply``
check every step up front (``guard_plan``); the combined registry
(``toolsets.registry``) calls ``guard_step`` again right before each ``apply``;
plan builders call ``guard_target`` before saving a plan.
"""
from __future__ import annotations

from typing import Any

from .naming import client_name
from .plans import Plan, Step
from .runguard import guard_run, is_run_kind
from .settings import Settings, _canon

__all__ = ["TARGET_PARAM", "RUNS_NOT_ALLOWED", "CONFIRM_MESSAGE", "guard_target", "guard_step", "guard_plan",
           "guard_not_template", "expected_confirm", "check_confirm"]

TARGET_PARAM = "target"
RUNS_NOT_ALLOWED = "run steps are not allowed here"
CONFIRM_MESSAGE = ('confirm must be the plan (or batch) id and the number of clients it changes, '
                   'as the user typed them, e.g. "<id> <n>"')


def expected_confirm(item_id: str, n: int) -> str:
    """The text the user types to approve ``item_id`` (a plan or batch id) changing ``n`` clients."""
    return f"{item_id} {n}"


def check_confirm(item_id: str, confirm: str, n: int) -> None:
    """Raise PermissionError(CONFIRM_MESSAGE) unless ``confirm`` is exactly the id and ``n``."""
    if not isinstance(confirm, str) or confirm.split() != [item_id, str(n)]:
        raise PermissionError(CONFIRM_MESSAGE)


def guard_target(settings: Settings, name: Any) -> None:
    """Raise PermissionError unless apply may write client ``name``."""
    if not isinstance(name, str) or not name.strip():
        raise PermissionError(f"write guard: step target {name!r} is not a client name; "
                              "the plan file is invalid, create a new plan")
    try:
        canonical = client_name(name)
    except ValueError:
        canonical = None
    if canonical != name:
        raise PermissionError(f"write guard: step target {name!r} is not a canonical client name "
                              "(like PHR-ZZTEST); the plan file is invalid, create a new plan")
    if settings.can_write(name):
        return
    if _same(name, settings.release_template):
        why = "it is the release template (PHR_RELEASE_TEMPLATE), never a write target"
    else:
        why = "it is the repo template (PHR_REPO_TEMPLATE), never a write target"
    raise PermissionError(f"write guard: {name} may not be changed: {why}")


def guard_step(step: Step, settings: Settings) -> None:
    """Raise PermissionError unless ``step`` may be applied (see the module docstring):
    a run step by the run guard, every other step by the write guard."""
    if is_run_kind(step.kind):
        return guard_run(step, settings)
    params = step.params if isinstance(step.params, dict) else {}
    if TARGET_PARAM not in params:
        raise PermissionError(f"write guard: plan step {step.id} has no target param (a plan made "
                              "before this version); nothing in it is trusted, create a new plan")
    target = params[TARGET_PARAM]
    for value in (target, step.target):
        if not isinstance(value, str) or not value.strip():
            raise PermissionError(f"write guard: step target {value!r} is not a client name; "
                                  "the plan file is invalid, create a new plan")
    if step.target != target:
        raise PermissionError(f"write guard: plan step {step.id} names {step.target!r} but its target "
                              f"param is {target!r}; the plan file is invalid, create a new plan")
    guard_target(settings, target)


def guard_plan(plan: Plan, settings: Settings, *, allow_runs: bool = True) -> None:
    """``guard_step`` for every step; the first refusal is raised with "nothing was applied".
    With ``allow_runs=False`` any run step is refused too (batches never start runs)."""
    for step in plan.steps:
        try:
            if not allow_runs and is_run_kind(step.kind):
                raise PermissionError(f"plan step {step.id} is a {step.kind} step: {RUNS_NOT_ALLOWED}")
            guard_step(step, settings)
        except PermissionError as e:
            raise PermissionError(f"{e}; nothing was applied") from None


def _same(a: Any, b: Any) -> bool:
    """Case-insensitive canonical comparison of two client names or codes."""
    return _canon(a) is not None and _canon(a) == _canon(b)


def guard_not_template(settings: Settings, resource_name: Any) -> None:
    """Defence in depth for ensurers: raise PermissionError if a resource they are about
    to write (a repo, a CI definition, a release definition) IS the release or repo
    template, whatever the step's target says. Call it with the resolved resource name
    right before each write."""
    if settings.is_template(resource_name):
        raise PermissionError(f"write guard: refusing to write {resource_name!r}: it is a template "
                              "(PHR_RELEASE_TEMPLATE / PHR_REPO_TEMPLATE)")
