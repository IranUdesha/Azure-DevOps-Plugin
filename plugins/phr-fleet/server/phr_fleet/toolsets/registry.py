"""The combined ensurer registry used by every apply (ADR-0018).

``build_registry(settings)`` merges the ``registry(settings)`` of every toolset in
``TOOLSET_PLANS`` into one ``{step kind: ensurer}`` mapping for
``core.plans.execute``. ``apply_plan_id`` loads a saved plan and applies it with
that mapping, whatever toolsets its steps come from.

How a toolset registers its step kinds (wave tasks edit only their own module):

1. In ``toolsets/<area>/plans.py`` define ``KINDS`` (a tuple of kind names, e.g.
   ``("ensure_repo", "ensure_repo_seed")``) and ``registry(settings)`` returning
   ``{kind: ensurer}`` for exactly those kinds. The module is already listed in
   ``TOOLSET_PLANS`` below.
2. An ensurer implements ``core.plans.Ensurer`` (``check`` reads only; ``apply``
   writes idempotently). Every step it handles carries ``params["target"]``, the
   canonical client name, equal to ``Step.target``.

Step param conventions (every kind):

* ``target``: the client name (``PHR-RIL``); the only value the write guard reads.
* ``org``, ``project`` and the template the step copies (``release_template`` or
  ``repo_template``): checked against the current settings at apply (fail closed).
* A resource that an earlier step creates (repo, CI definition, group) is named,
  never identified: store ``<thing>_name`` (``repo_name``, ``ci_definition_name``,
  ``group_names``) and look the id or descriptor up by name when the step runs.
  Ids are stored only for resources that existed at plan time and are part of a
  stale check (e.g. the template's revision).
* Never bodies or secrets (``core.plans.validate_params`` rejects secret-looking keys).

Every kind starts with ``ensure_`` (a write, checked by the write guard) or ``run_``
(starts a pipeline run, checked by the run guard; ``core.runguard``); any other kind
raises ValueError when the registry is built, so no kind can sit outside both guards.

Fail closed: a kind registered twice, or a registry that returns kinds other than
its ``KINDS``, raises ValueError when the registry is built; a step whose kind no
toolset registered fails (``core.plans.execute`` reports ``Unknown step kind``).
Every ensurer is wrapped so that ``core.guard.guard_step`` runs right before its
``apply`` (the write guard, or the run guard for ``run_`` kinds): a new kind cannot
skip its guard.
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping

from ..core.guard import guard_step
from ..core.plans import Plan, PlanStore, Step, execute
from ..core.runguard import RUN_KIND_PREFIX
from ..core.settings import Settings
from .pipelines import plans as pipelines_plans
from .policies import plans as policies_plans
from .release import plans as release_plans
from .repos import plans as repos_plans
from .runs import plans as runs_plans
from .security import access as security_access
from .security import members as security_members
from .security import plans as security_plans

KIND_PREFIXES = ("ensure_", RUN_KIND_PREFIX)

__all__ = ["TOOLSET_PLANS", "KIND_PREFIXES", "GuardedEnsurer", "build_registry", "apply_plan", "apply_plan_id"]

# Apply order is the plan's step order; this tuple only lists who owns which kinds.
TOOLSET_PLANS = (release_plans, repos_plans, security_plans, pipelines_plans, policies_plans,
                 security_access, security_members, runs_plans)


class GuardedEnsurer:
    """Wraps an ensurer: ``check`` unchanged, ``apply`` only after ``guard_step``;
    ``requires_prior_success`` is passed through."""

    def __init__(self, inner: Any, settings: Settings):
        self.inner = inner
        self.settings = settings

    @property
    def requires_prior_success(self) -> bool:
        return bool(getattr(self.inner, "requires_prior_success", False))

    def check(self, step: Step, ado: Any) -> Any:
        return self.inner.check(step, ado)

    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        guard_step(step, self.settings)
        return self.inner.apply(step, ado)


def build_registry(settings: Settings, modules: Any = None) -> Dict[str, GuardedEnsurer]:
    """``{kind: ensurer}`` for every toolset in ``modules`` (default ``TOOLSET_PLANS``)."""
    merged: Dict[str, GuardedEnsurer] = {}
    owner: Dict[str, str] = {}
    for mod in TOOLSET_PLANS if modules is None else modules:
        name = getattr(mod, "__name__", repr(mod))
        reg: Mapping[str, Any] = mod.registry(settings)
        kinds = set(getattr(mod, "KINDS", ()))
        if set(reg) != kinds:
            raise ValueError(f"{name}: registry kinds {sorted(reg)} differ from KINDS {sorted(kinds)}")
        for kind, ensurer in reg.items():
            if not isinstance(kind, str) or not kind.startswith(KIND_PREFIXES):
                raise ValueError(f"{name}: step kind {kind!r} must start with 'ensure_' or 'run_'")
            if kind in merged:
                raise ValueError(f"step kind {kind!r} is registered by both {owner[kind]} and {name}")
            merged[kind] = GuardedEnsurer(ensurer, settings)
            owner[kind] = name
    return merged


def apply_plan(ado: Any, settings: Settings, plan: Plan, *,
               continue_on_error: bool = False) -> List[Dict[str, Any]]:
    """APPLY an already loaded plan to PRODUCTION Azure DevOps (audited), with a registry
    of its own (a batch applies clients in parallel). Returns ``StepResult.to_dict()`` per step."""
    results = execute(plan, build_registry(settings), ado, apply=True,
                      continue_on_error=continue_on_error, audit_dir=settings.audit_dir)
    return [r.to_dict() for r in results]


def apply_plan_id(ado: Any, settings: Settings, plan_id: str, *,
                  continue_on_error: bool = False) -> List[Dict[str, Any]]:
    """Load a saved plan and APPLY it to PRODUCTION Azure DevOps (audited).
    Returns ``StepResult.to_dict()`` per step."""
    plan = PlanStore(settings.plans_dir).load(plan_id)
    return apply_plan(ado, settings, plan, continue_on_error=continue_on_error)
