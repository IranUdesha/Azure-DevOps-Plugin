"""The run guard: what ``apply`` checks before a run step starts a pipeline (spec 5.2, 5.5).

Run steps (kinds starting with ``run_``: ``run_ci``, ``run_release``, ``run_redeploy``,
``run_initiate``) start a CI build or a release; they never change a definition. They
are checked by ``guard_run`` instead of the write guard (``core.guard.guard_step``
dispatches by kind), because the template's pipelines may be run although they are
never written. Definition writes keep ``guard_target`` and ``guard_not_template``.

Every run step carries in its params ``target`` (the canonical client name, equal to
``Step.target``), ``org``, ``project`` and ``definition_name``; ``run_initiate`` also
carries ``client_code``. ``guard_run`` fails closed (PermissionError) unless:

1. ``params["target"]`` is present and equals ``step.target``;
2. the target is a canonical client name (``PHR-ABC``);
3. ``org`` and ``project`` equal the current settings;
4. ``check_run_target`` accepts the target (the scope below);
5. the definition is the target's own: for ``run_ci``, ``run_release``, ``run_redeploy`` and
   ``run_first_ci`` (ADR-0029) ``definition_name`` equals the target (the client's CI definition
   and release definition are both named ``PHR-<CODE>``); for ``run_initiate``
   ``definition_name`` equals ``Settings.initiate_release``, which may not name a client
   or a template (``core.settings.initiate_release_problem``, checked again here because
   Settings can be changed after it is made), and ``client_code`` is the target's code in
   lower case. Any other run kind is refused.

Scope (ADR-0026, lifted by ADR-0028): ``RUN_SCOPE`` is a module constant, never a setting.
``RUN_SCOPE = "project"`` (since 0.12.0) accepts any canonical client, the templates included
(templates may be run, never written, ADR-0025). ``RUN_SCOPE = "template"`` is the test phase of
ADR-0026, kept so the scope can be narrowed again by a one-line code change: only the template's
pipelines may run, the target must equal both ``PHR_RELEASE_TEMPLATE`` and ``PHR_REPO_TEMPLATE``
(e.g. ``PHR-ABC``; the Onboarding release with ``client_code`` ``abc``), when the two settings name
different clients nothing may run, and every other target is refused with ``TEST_PHASE_MESSAGE``.
Plan builders call ``check_run_target`` too, so no plan outside the scope is saved.
"""
from __future__ import annotations

from typing import Any

from .naming import client_code, client_name
from .plans import Step
from .settings import Settings, _canon, initiate_release_problem

__all__ = ["RUN_SCOPE", "RUN_KIND_PREFIX", "TEST_PHASE_MESSAGE", "RUN_KINDS_OWN_DEFINITION",
           "RUN_INITIATE", "is_run_kind", "check_run_target", "template_code", "guard_run"]

RUN_SCOPE: str = "project"          # ADR-0028; "template" is the ADR-0026 test phase
RUN_KIND_PREFIX = "run_"
TEST_PHASE_MESSAGE = "run tools are in their test phase: only the template's pipelines may run"
RUN_KINDS_OWN_DEFINITION = ("run_ci", "run_release", "run_redeploy", "run_first_ci")   # definition named like the target
RUN_INITIATE = "run_initiate"


def is_run_kind(kind: str) -> bool:
    """True for a run step kind (``run_ci``); False for ``ensure_*`` and anything else."""
    return isinstance(kind, str) and kind.startswith(RUN_KIND_PREFIX)


def template_code(settings: Settings) -> str:
    """The release template's client code in lower case (``PHR-ABC`` -> ``abc``)."""
    return client_code(settings.release_template).lower()


def check_run_target(settings: Settings, target: Any) -> None:
    """Raise PermissionError unless a run may target client ``target`` (any case) under
    ``RUN_SCOPE``. Used by the run plan builders at plan time and by ``guard_run``."""
    try:
        canonical = client_name(target)
    except ValueError:
        canonical = None
    if canonical is None:
        raise PermissionError(f"run guard: {target!r} is not a client name")
    if RUN_SCOPE == "project":
        return
    if RUN_SCOPE == "template" and canonical == _canon(settings.release_template) \
            and canonical == _canon(settings.repo_template):
        return
    raise PermissionError(f"run guard: {canonical}: {TEST_PHASE_MESSAGE} (the target must be both "
                          "PHR_RELEASE_TEMPLATE and PHR_REPO_TEMPLATE)")


def _refuse(step: Step, why: str) -> PermissionError:
    return PermissionError(f"run guard: plan step {step.id} ({step.kind}) {why}; "
                           "the plan file is invalid, create a new plan")


def guard_run(step: Step, settings: Settings) -> None:
    """Raise PermissionError unless run step ``step`` may start (see the module docstring)."""
    params = step.params if isinstance(step.params, dict) else {}
    target = params.get("target")
    if not isinstance(target, str) or not target.strip():
        raise _refuse(step, "has no target param")
    if step.target != target:
        raise _refuse(step, f"names {step.target!r} but its target param is {target!r}")
    try:
        canonical = client_name(target)
    except ValueError:
        canonical = None
    if canonical != target:
        raise _refuse(step, f"target {target!r} is not a canonical client name (like PHR-ABC)")
    for key, want in (("org", settings.org), ("project", settings.project)):
        if params.get(key) != want:
            raise _refuse(step, f"was made for {key} {params.get(key)!r}, not {want!r}")
    check_run_target(settings, target)
    definition = params.get("definition_name")
    if step.kind in RUN_KINDS_OWN_DEFINITION:
        if definition != target:
            raise _refuse(step, f"names definition {definition!r}, which is not {target}'s own")
    elif step.kind == RUN_INITIATE:
        problem = initiate_release_problem(settings)
        if problem:
            raise PermissionError(f"run guard: {problem}; nothing was started")
        if definition != settings.initiate_release:
            raise _refuse(step, f"names definition {definition!r}, not the Onboarding release "
                                f"{settings.initiate_release!r} (PHR_INITIATE_RELEASE)")
        if params.get("client_code") != client_code(target).lower():
            raise _refuse(step, f"has client_code {params.get('client_code')!r}, not "
                                f"{client_code(target).lower()!r}")
    else:
        raise _refuse(step, "is not a known run kind")
