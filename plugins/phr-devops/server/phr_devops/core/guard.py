"""The one write guard every apply uses (ADR-0015, ADR-0018).

Every plan step, of every kind, names the client it writes in ``params["target"]``
(the canonical client name, e.g. ``PHR-ZZTEST``). The guard decides on that value
only, and fails closed:

* a missing, empty or non-string ``params["target"]`` is refused ("create a new
  plan": plans saved before ADR-0018 have no ``target`` param);
* ``params["target"]`` must equal ``step.target``, so a hand-edited plan cannot
  point the guard at one client while the step names another;
* the target must pass ``Settings.can_write``: listed in ``PHR_WRITE_TARGETS`` and
  neither the release template (``PHR_RELEASE_TEMPLATE``) nor the repo template
  (``PHR_REPO_TEMPLATE``).

Refusals raise PermissionError. Callers: the MCP ``apply`` and the CLI ``apply``
check every step up front (``guard_plan``); the combined registry
(``toolsets.registry``) calls ``guard_step`` again right before each ``apply``;
plan builders call ``guard_target`` before saving a plan.
"""
from __future__ import annotations

from typing import Any

from .plans import Plan, Step
from .settings import WRITE_TARGETS_ENV, Settings

__all__ = ["TARGET_PARAM", "guard_target", "guard_step", "guard_plan"]

TARGET_PARAM = "target"


def guard_target(settings: Settings, name: Any) -> None:
    """Raise PermissionError unless apply may write client ``name``."""
    if not isinstance(name, str) or not name.strip():
        raise PermissionError(f"write guard: step target {name!r} is not a client name; "
                              "the plan file is invalid, create a new plan")
    if settings.can_write(name):
        return
    upper = name.strip().upper()
    if upper == (settings.release_template or "").strip().upper():
        why = ("it is the release template (PHR_RELEASE_TEMPLATE), never a write target "
               f"(even if listed in {WRITE_TARGETS_ENV})")
    elif upper == (settings.repo_template or "").strip().upper():
        why = ("it is the repo template (PHR_REPO_TEMPLATE), never a write target "
               f"(even if listed in {WRITE_TARGETS_ENV})")
    else:
        why = f"it is not in {WRITE_TARGETS_ENV} ({', '.join(settings.write_targets)})"
    raise PermissionError(f"write guard: {name} may not be changed: {why}")


def guard_step(step: Step, settings: Settings) -> None:
    """Raise PermissionError unless ``step`` may be applied (see the module docstring)."""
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


def guard_plan(plan: Plan, settings: Settings) -> None:
    """``guard_step`` for every step; the first refusal is raised with "nothing was applied"."""
    for step in plan.steps:
        try:
            guard_step(step, settings)
        except PermissionError as e:
            raise PermissionError(f"{e}; nothing was applied") from None
