"""Plan/apply engine: plans of idempotent ``ensure_*`` steps, stored as JSON.

Library code only (no MCP). A plan is a list of Steps; each Step's ``kind`` picks
an Ensurer from a registry. ``execute`` runs a dry run by default: it only calls
``Ensurer.check``. ``Ensurer.apply`` runs only when the caller passes
``apply=True`` explicitly, and every Azure DevOps target is PRODUCTION.

Step params must never hold secrets: a key that looks like a secret name is
rejected (ValueError). The audit log records step metadata and status only,
never param values.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Tuple

from .ado import read_back
from .redact import SECRET_NAME_STRICT, SECRET_NAME_WIDE, scrub

__all__ = [
    "PLAN_ID_RE", "STATUSES", "Step", "Plan", "PlanStore", "Ensurer", "Pending", "Waiting", "WAITS",
    "StepResult", "new_plan", "new_plan_id", "validate_params", "mask_secret_keys", "execute",
    "pending_note", "without_pending_note", "StepSet", "compose", "affected_clients", "AUDIT_LOCK",
    "audit_event",
]

PLAN_ID_RE = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")   # always used with fullmatch
STATUSES = ("unchanged", "would_change", "pending", "changed", "failed", "skipped", "waiting")
WAITS = "an earlier step is waiting: apply the same plan again once it is done"


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_plan_id(now: Optional[datetime] = None) -> str:
    """``YYYYMMDD-HHMMSS-<6 hex>`` in UTC."""
    now = now or _utc_now()
    return f"{now:%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"


def validate_params(params: Any, path: str = "params") -> None:
    """Raise ValueError if any dict key, at any depth, looks like a secret name."""
    if isinstance(params, Mapping):
        for k, v in params.items():
            if isinstance(k, str) and SECRET_NAME_STRICT.search(k):
                raise ValueError(f"{path}.{k}: plan params must not contain secrets "
                                 f"(key looks like a secret name)")
            validate_params(v, f"{path}.{k}")
    elif isinstance(params, (list, tuple)):
        for i, v in enumerate(params):
            validate_params(v, f"{path}[{i}]")


MASK = "<masked>"
MAX_DETAIL_CHARS = 500


def mask_secret_keys(obj: Any) -> Any:
    """Deep copy of ``obj`` with the values of secret-looking keys (SECRET_NAME_WIDE:
    display masking) replaced by MASK."""
    if isinstance(obj, Mapping):
        return {k: (MASK if isinstance(k, str) and SECRET_NAME_WIDE.search(k) else mask_secret_keys(v))
                for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [mask_secret_keys(v) for v in obj]
    return obj


def _is_plan_id(value: Any) -> bool:
    return isinstance(value, str) and PLAN_ID_RE.fullmatch(value) is not None


@dataclass
class Step:
    id: str
    kind: str
    target: str
    summary: str
    permission: str
    params: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        validate_params(self.params, f"step {self.id} params")

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Step":
        return cls(id=d["id"], kind=d["kind"], target=d["target"], summary=d["summary"],
                   permission=d["permission"], params=dict(d.get("params") or {}))


@dataclass
class Plan:
    id: str
    title: str
    created: str
    steps: List[Step]
    route: Optional[str] = None
    route_reason: Optional[str] = None
    warnings: Dict[str, List[str]] = field(default_factory=dict)   # client -> warnings
    states: Dict[str, str] = field(default_factory=dict)           # step id -> plan-time state

    def validate(self) -> None:
        for s in self.steps:
            validate_params(s.params, f"step {s.id} params")

    def to_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {"id": self.id, "title": self.title, "created": self.created,
                             "route": self.route, "route_reason": self.route_reason,
                             "steps": [s.to_dict() for s in self.steps]}
        if self.warnings:
            d["warnings"] = {c: list(w) for c, w in self.warnings.items()}
        if self.states:
            d["states"] = dict(self.states)
        return d

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Plan":
        return cls(id=d["id"], title=d["title"], created=d["created"],
                   steps=[Step.from_dict(s) for s in d.get("steps") or []],
                   route=d.get("route"), route_reason=d.get("route_reason"),
                   warnings={c: list(w) for c, w in (d.get("warnings") or {}).items()},
                   states=dict(d.get("states") or {}))

    def render_text(self) -> str:
        lines = [f"Plan {self.id}: {self.title}", f"Created: {self.created}"]
        if self.route:
            lines.append(f"Route: {self.route}" + (f" ({self.route_reason})" if self.route_reason else ""))
        lines.append("")
        if not self.steps:
            lines.append("No changes.")
        for n, s in enumerate(self.steps, 1):
            lines.append(f"{n}. {s.summary}")
            lines.append(f"   Permission: {s.permission}")
        return "\n".join(lines)


def new_plan(title: str, steps: List[Step], *, route: Optional[str] = None,
             route_reason: Optional[str] = None) -> Plan:
    now = _utc_now()
    return Plan(id=new_plan_id(now), title=title,
                created=now.isoformat(timespec="seconds").replace("+00:00", "Z"),
                steps=list(steps), route=route, route_reason=route_reason)


class NotInOrgError(ValueError):
    """Some e-mail addresses are not users of the Azure DevOps organization. ``emails`` lists
    EVERY one; the message names them all and must never be truncated (callers re-raise it
    unchanged and the MCP layer gives it a large cap)."""

    def __init__(self, emails: List[str], org: str):
        self.emails = list(emails)
        super().__init__(f"{len(self.emails)} e-mail(s) are not users in the Azure DevOps organization "
                         f"{org}: {', '.join(self.emails)}. Invite them with the appropriate access "
                         "level first, then plan again.")


@dataclass
class StepSet:
    """What one toolset's ``collect_*`` builder returns: its steps plus the plan-time
    ``warnings``, per-step ``states`` (keyed by the step ids in ``steps``) and the
    descriptions of things already right (``unchanged``)."""
    steps: List[Step]
    warnings: List[str] = field(default_factory=list)
    states: Dict[str, str] = field(default_factory=dict)
    unchanged: List[str] = field(default_factory=list)


def compose(title: str, client: str, parts: Sequence[StepSet], *, route: str = "local",
            route_reason: str = "pipeline route arrives in Phase 7") -> Plan:
    """One plan from several StepSets: steps renumbered ``"1".."n"`` in order, each part's
    ``states`` keys remapped to the new ids, every part's warnings filed under ``client``."""
    steps: List[Step] = []
    states: Dict[str, str] = {}
    warnings: List[str] = []
    for part in parts:
        for step in part.steps:
            new_id = str(len(steps) + 1)
            if step.id in part.states:
                states[new_id] = part.states[step.id]
            steps.append(replace(step, id=new_id))
        warnings.extend(part.warnings)
    plan = new_plan(title, steps, route=route, route_reason=route_reason)
    plan.states = states
    if warnings:
        plan.warnings = {client: warnings}
    return plan


def affected_clients(plan: Plan) -> List[str]:
    """Sorted distinct step targets: the clients a plan touches."""
    return sorted({s.target for s in plan.steps})


class PlanStore:
    """Plans as ``<plans_dir>/<id>.json``. The directory is created on first save."""

    def __init__(self, plans_dir: Path):
        self.plans_dir = Path(plans_dir)

    def _path(self, plan_id: str) -> Path:
        if not _is_plan_id(plan_id):
            raise ValueError(f"Invalid plan id {plan_id!r}")
        return self.plans_dir / f"{plan_id}.json"

    def save(self, plan: Plan) -> Path:
        """Write the plan atomically. Plans are immutable once shown: an existing id
        raises FileExistsError."""
        plan.validate()
        path = self._path(plan.id)
        if path.exists():
            raise FileExistsError(f"Plan {plan.id} already exists")
        self.plans_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(plan.to_dict(), indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return path

    def load(self, plan_id: str) -> Plan:
        path = self._path(plan_id)
        if not path.is_file():
            raise ValueError(f"Plan {plan_id} not found")
        plan = Plan.from_dict(json.loads(path.read_text(encoding="utf-8")))
        if plan.id != plan_id:
            raise ValueError(f"Plan file {path.name} holds plan id {plan.id!r}, not {plan_id!r}")
        return plan

    def list(self) -> List[Tuple[str, str, str]]:
        """(id, title, created) for every readable plan, sorted by id."""
        out: List[Tuple[str, str, str]] = []
        if not self.plans_dir.is_dir():
            return out
        for f in sorted(self.plans_dir.glob("*.json")):
            if not _is_plan_id(f.stem):
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                out.append((d["id"], d["title"], d["created"]))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return out


class Pending(str):
    """What ``Ensurer.check`` returns when the step cannot be judged yet because a
    resource an EARLIER step creates does not exist (``Pending("needs repo PHR-X")``).

    Dry run: status ``pending``. Apply: by the time the step runs, the earlier step
    should have created it, so a check that still says pending makes the step
    ``failed`` ("dependency missing"), never ``unchanged``. A plain string starting
    with ``pending:`` is treated the same way.
    """


class Waiting(str):
    """What ``Ensurer.check`` returns when the step may not start YET because something an
    earlier step started (a pipeline run) has not finished: ``Waiting("waits for release 7")``.

    Status ``waiting`` in a dry run and at apply. It is not a failure: nothing was changed,
    the later steps of the plan are ``waiting`` too, and applying the same plan again
    later runs the step once its check no longer says waiting (ADR-0029)."""


# A summary cut to its length cap may have lost the closing bracket: match to the end then.
_PENDING_NOTE = re.compile(r"\s*\[pending: [^\]]*(?:\]|$)")


def pending_note(text: str) -> str:
    """The note a plan step's summary carries when, at plan time, it needed a resource an
    earlier step creates: `` [pending: needs repo PHR-X (created by an earlier step)]``.
    One format for every toolset; ``execute`` drops it from the detail of an applied step."""
    text = str(text)
    if text.lower().startswith("pending:"):
        text = text[len("pending:"):].strip()
    return f" [pending: {text.replace(']', ')')}]"


def without_pending_note(summary: str) -> str:
    """``summary`` without its plan-time pending note (the step has run since)."""
    return _PENDING_NOTE.sub("", summary or "")


def _is_pending(value: Any) -> bool:
    return isinstance(value, Pending) or (isinstance(value, str) and value.lower().startswith("pending:"))


class Ensurer(Protocol):
    def check(self, step: Step, ado: Any) -> Any:
        """Truthy when the target is already in the desired state. Must not write.
        A non-empty string counts as True and becomes the ``unchanged`` detail;
        a ``Pending`` (or a string starting with ``pending:``) means a dependency
        made by an earlier step is missing (see ``Pending``)."""

    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        """Bring the target to the desired state; idempotent."""


@dataclass
class StepResult:
    step_id: str
    status: str
    detail: str = ""
    result: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


AUDIT_LOCK = threading.Lock()   # held around each audit line write (apply may run clients in parallel)


def _audit_file(audit_dir: Path, now: Optional[datetime] = None) -> Path:
    return Path(audit_dir) / f"audit-{(now or _utc_now()):%Y%m%d}.jsonl"


def audit_event(audit_dir: Path, record: Mapping[str, Any]) -> None:
    """Append one JSON line (``time`` first, then ``record``) to the daily audit file, under
    AUDIT_LOCK so lines written by parallel clients never interleave. ``record`` holds
    metadata only (ids, names, statuses), never param values or secrets. OSError propagates."""
    now = _utc_now()
    line = {"time": now.isoformat(timespec="seconds").replace("+00:00", "Z"), **record}
    with AUDIT_LOCK:
        Path(audit_dir).mkdir(parents=True, exist_ok=True)
        with _audit_file(audit_dir, now).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(line) + "\n")


def _audit(audit_dir: Path, plan: Plan, step: Step, res: "StepResult") -> None:
    """One audit line. A run step (kind ``run_*``) that started a run also logs its
    ``run_id`` (an id only: never a log line, a detail or a link)."""
    record: Dict[str, Any] = {"plan_id": plan.id, "step_id": step.id, "kind": step.kind,
                              "target": step.target, "status": res.status}
    run_id = (res.result or {}).get("run_id") if isinstance(res.result, Mapping) else None
    if str(step.kind).startswith("run_") and isinstance(run_id, int) and not isinstance(run_id, bool):
        record["run_id"] = run_id
    audit_event(audit_dir, record)


PRIOR_FAILED = ("an earlier step did not succeed; group members are added, and pipeline runs started, only "
                "after every earlier step succeeds")


def _needs_prior_success(ensurer: Any) -> bool:
    """An ensurer sets ``requires_prior_success = True`` when its step may run only if every
    earlier step of the plan succeeded."""
    return bool(getattr(ensurer, "requires_prior_success", False))


def execute(plan: Plan, registry: Mapping[str, Ensurer], ado: Any, *, apply: bool = False,
            continue_on_error: bool = False, audit_dir: Optional[Path] = None) -> List[StepResult]:
    """Run every step: dry run (check only) unless ``apply=True``.

    Status per step: unchanged (already right), would_change (dry run), pending
    (dry run: needs something an earlier step creates), waiting (``Waiting``: a run an
    earlier step started has not finished; every later step is ``waiting`` too and nothing
    is a failure), changed (applied), failed
    (unknown kind, an exception, or still pending at apply), skipped (after a
    failure, unless ``continue_on_error``; a step whose ensurer sets
    ``requires_prior_success`` is skipped after ANY earlier failed or skipped step, even
    with ``continue_on_error``). With ``apply=True``, one JSON line per step goes
    to ``audit_dir/audit-YYYYMMDD.jsonl`` (no param values).

    Audit safety: every apply is logged, so ``apply=True`` without ``audit_dir``
    raises ValueError before any step runs. The audit file is opened for append
    before any step runs; if that fails, OSError propagates and nothing is
    applied. If an audit write fails after a step, that step's result keeps its
    status, its detail notes the failure, and every later step is ``skipped``
    ("skipped: audit log unavailable").
    """
    plan.validate()
    if apply and audit_dir is None:
        raise ValueError("apply requires an audit_dir")
    auditing = apply
    if auditing:
        Path(audit_dir).mkdir(parents=True, exist_ok=True)
        with _audit_file(audit_dir).open("a", encoding="utf-8"):
            pass
    results: List[StepResult] = []
    stop_reason: Optional[str] = None
    waiting = False
    for step in plan.steps:
        if waiting and not stop_reason:
            res = StepResult(step.id, "waiting", WAITS)
        elif stop_reason:
            res = StepResult(step.id, "skipped", stop_reason)
        elif _needs_prior_success(registry.get(step.kind)) and any(
                r.status in ("failed", "skipped") for r in results):
            res = StepResult(step.id, "skipped", PRIOR_FAILED)   # whatever continue_on_error says
        else:
            res = _run_step(step, registry, ado, apply)
            if res.status == "failed" and not continue_on_error:
                stop_reason = "an earlier step failed"
            elif res.status == "waiting":
                waiting = True
        results.append(res)
        if auditing:
            try:
                _audit(Path(audit_dir), plan, step, res)
            except OSError as e:
                note = f"audit write failed: {type(e).__name__}"
                res.detail = f"{res.detail}; {note}" if res.detail else note
                stop_reason = "skipped: audit log unavailable"
                auditing = False  # the log is broken; later steps are skipped anyway
    return results


def _run_step(step: Step, registry: Mapping[str, Ensurer], ado: Any, apply: bool) -> StepResult:
    ensurer = registry.get(step.kind)
    if ensurer is None:
        return StepResult(step.id, "failed", f"Unknown step kind {step.kind!r}")
    try:
        done = ensurer.check(step, ado)
        if isinstance(done, Waiting):
            return StepResult(step.id, "waiting", scrub(str(done), cap=MAX_DETAIL_CHARS))
        if apply and _is_pending(done):
            # An earlier step made the dependency; Azure DevOps may be slow to show it (spec 7.4).
            done = read_back(lambda: ensurer.check(step, ado), lambda v: not _is_pending(v))
        if _is_pending(done):
            detail = scrub(str(done), cap=MAX_DETAIL_CHARS)
            if not apply:
                return StepResult(step.id, "pending", detail)
            return StepResult(step.id, "failed", f"dependency missing: {detail}")
        if done:
            detail = scrub(done, cap=MAX_DETAIL_CHARS) if isinstance(done, str) else ""
            return StepResult(step.id, "unchanged", detail)
        if not apply:
            return StepResult(step.id, "would_change", step.summary)
        out = ensurer.apply(step, ado)
    except Exception as e:  # each step reports its own failure
        return StepResult(step.id, "failed", scrub(f"{type(e).__name__}: {e}", cap=MAX_DETAIL_CHARS))
    # apply() succeeded: shaping its result must never turn the step into "failed".
    if out is None:
        result: Dict[str, Any] = {}
    elif isinstance(out, Mapping):
        result = mask_secret_keys(dict(out))
    else:
        result = {"value": scrub(repr(out), cap=MAX_DETAIL_CHARS)}
    # The plan-time pending note is out of date once the step has applied.
    return StepResult(step.id, "changed", without_pending_note(step.summary), result)
