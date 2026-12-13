"""The first CI run of a new client inside its onboarding plan (ADR-0029): step kind
``run_first_ci``. No MCP code.

An onboarding plan (``clients.plans.plan_client_onboard``) ends with two run steps: the
Onboarding release (``run_initiate``, step 9) and the client's first CI build on ``main``
(``run_first_ci``, step 10). The user approves the whole plan once.

At plan time the client's CI definition does not exist yet (an earlier step of the same plan
creates it), so the step names it (``definition_name`` = the target) and resolves its id when
it runs. Params: ``target, org, project, definition_name, plan_id, branch, after_step``, where
``after_step`` is the id of the plan's ``run_initiate`` step.

Gate (``check``): the step starts only when the Onboarding release that ``after_step`` started
(its run record in ``~/.phr-fleet/runs/``, never "the latest release for the code") has the
verdict ``passed``. While that release is running or waits for an approval, ``check`` returns
``core.plans.Waiting``: status ``waiting``, nothing is a failure, and applying the same plan
again later starts the build. A release that failed (or any other final verdict) fails this
step, and the build is never queued.

The duplicate guard is ``RunEnsurer``'s: a run record written before the queue call, the
build tag ``phr-fleet-<plan id>-<step id>`` added after it, and a POST never retried.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional, Tuple

from ...core.plans import Pending, Step, Waiting
from ...core.redact import scrub
from ...core.settings import Settings
from . import rest
from .plans import (_BASE, TAGGED_BUILDS, RunEnsurer, _branch, _now, _started, marker)
from .records import RunRecord
from .verdict import PASSED, RUNNING, UNKNOWN, WAITING, initiate_verdict

__all__ = ["KINDS", "RUN_FIRST_CI", "REQUIRED_PARAMS", "PERMISSION", "FirstCiEnsurer", "registry"]

RUN_FIRST_CI = "run_first_ci"
KINDS: Tuple[str, ...] = (RUN_FIRST_CI,)
PERMISSION = "Build (Read & execute)"
REQUIRED_PARAMS: Dict[str, Tuple[str, ...]] = {
    RUN_FIRST_CI: tuple(k for k in _BASE if k != "definition_id") + ("branch", "after_step"),
}
# Not final yet: ``unknown`` may be a stage state not read yet or a release whose stages are not
# there yet; it is never treated as passed, and applying the plan again checks once more.
_NOT_YET = (RUNNING, WAITING, UNKNOWN)


class FirstCiEnsurer(RunEnsurer):
    """``run_first_ci``: resolve the CI definition by name, wait for the Onboarding release of
    the same plan to pass, then queue the build once."""

    required_params = REQUIRED_PARAMS

    def __init__(self, settings: Settings):
        super().__init__(settings)
        self._definition_ids: Dict[Tuple[str, str], int] = {}

    def _definition(self, step: Step, ado: Any) -> Optional[Dict[str, Any]]:
        """The ONE build definition named like the client (no id is pinned at plan time, so a
        second definition of that name in another folder is refused, never guessed)."""
        name = step.params["definition_name"]
        found = ado.get_json(f"{ado.core}/build/definitions", {"name": name}).get("value") or []
        same = [d for d in found if isinstance(d, dict) and str(d.get("name", "")).lower() == name.lower()]
        if len(same) > 1:
            raise RuntimeError(f"{len(same)} CI build definitions are named {name}: the first CI build is not "
                               "started until only one is left; nothing was started")
        ref = same[0] if same else None
        if ref and ref.get("id"):
            self._definition_ids[(step.params["plan_id"], step.id)] = int(ref["id"])
            return ref
        return None

    def _definition_id(self, step: Step) -> int:
        return self._definition_ids[(step.params["plan_id"], step.id)]

    def _save(self, step: Step, run_id: Optional[int], state: str) -> None:
        self.records.save(RunRecord(plan_id=step.params["plan_id"], step_id=step.id, kind=step.kind,
                                    definition_id=self._definition_id(step), run_id=run_id,
                                    state=state, created=_now()))

    def _create_unknown(self, step: Step) -> None:
        self.records.create(RunRecord(plan_id=step.params["plan_id"], step_id=step.id, kind=step.kind,
                                      definition_id=self._definition_id(step), run_id=None,
                                      state="unknown", created=_now()))

    # ------------------------------------------------------------------ gate
    def _gate(self, step: Step, ado: Any) -> Optional[Waiting]:
        """None when the Onboarding release of step ``after_step`` passed; ``Waiting`` while it
        has not finished; raises when it will never pass."""
        after = str(step.params["after_step"])
        rec = self.records.load(step.params["plan_id"], after)
        if rec is None:
            return Waiting(f"waits for step {after} (the Onboarding release) to start")
        if rec.state != "started" or not isinstance(rec.run_id, int):
            raise RuntimeError(f"step {after}: the outcome of the Onboarding release is unknown; the first CI "
                               "build is not started until it is found (see step "
                               f"{after}); nothing was started")
        verdict = initiate_verdict(rest.get_release(ado, rec.run_id))
        if verdict.state == PASSED:
            return None
        if verdict.state in _NOT_YET:
            return Waiting(f"waits for Onboarding release {rec.run_id} ({verdict.state}); apply the same "
                           "plan again once it passed")
        raise RuntimeError(scrub(f"Onboarding release {rec.run_id} (step {after}) did not pass "
                                 f"({verdict.state}: {verdict.detail}); the first CI build was not started. "
                                 "Use run_explain on that release", cap=400))

    # ----------------------------------------------------------------- check
    def check(self, step: Step, ado: Any):
        self._verify(step)
        rec = self._load(step)
        if rec is not None and rec.state == "started":
            return _started(step.kind, rec.run_id)
        if rec is not None:          # "unknown": apply refuses with where to look
            return False
        ref = self._definition(step, ado)
        if ref is None:
            return Pending(f"needs CI definition {step.params['definition_name']} (created by an earlier step)")
        found = self._search(step, ado)
        if found is not None:
            self._save(step, found, "started")
            return _started(step.kind, found)
        gate = self._gate(step, ado)
        return gate if gate is not None else False

    def _search(self, step: Step, ado: Any) -> Optional[int]:
        m = marker(step.params["plan_id"], step.id)
        for b in rest.list_builds(ado, self._definition_id(step), tag=m, top=TAGGED_BUILDS):
            if b.get("id") and ("tags" not in b or m in (b.get("tags") or [])):
                return int(b["id"])
        return None

    # ----------------------------------------------------------------- apply
    def _prepare(self, step: Step, ado: Any) -> Tuple[Callable[[], Any], Optional[str], Callable[[int], str]]:
        if step.kind != RUN_FIRST_CI:
            raise ValueError(f"unknown run step kind {step.kind!r}")
        ref = self._definition(step, ado)
        if ref is None:
            raise RuntimeError(f"there is no CI build definition named {step.params['definition_name']}; "
                               "nothing was started")
        if self._gate(step, ado) is not None:
            raise RuntimeError("the Onboarding release has not passed yet; nothing was started")
        branch = _branch(step.params["branch"])
        definition_id = int(ref["id"])
        m = marker(step.params["plan_id"], step.id)

        def finish(run_id: int) -> str:
            try:
                rest.add_build_tag(ado, run_id, m)
            except Exception as e:   # the run started; a missing tag is a note, not a failure
                return scrub(f"build {run_id} queued, but the tag {m} was not added "
                             f"({type(e).__name__}: {e}); the run record still prevents a second run",
                             cap=300)
            return ""
        return (lambda: rest.queue_build(ado, definition_id, branch)), None, finish


def registry(settings: Settings) -> Dict[str, FirstCiEnsurer]:
    ensurer = FirstCiEnsurer(settings)
    return {kind: ensurer for kind in KINDS}
