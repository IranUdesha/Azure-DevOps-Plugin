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
import re
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Protocol, Tuple

__all__ = [
    "SECRET_KEY_RE", "PLAN_ID_RE", "STATUSES", "Step", "Plan", "PlanStore", "Ensurer",
    "StepResult", "new_plan", "new_plan_id", "validate_params", "execute",
]

SECRET_KEY_RE = re.compile(r"(_pw|pwd|password|passwd|secret|token|api_?key)$", re.I)
PLAN_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
STATUSES = ("unchanged", "would_change", "changed", "failed", "skipped")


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
            if isinstance(k, str) and SECRET_KEY_RE.search(k):
                raise ValueError(f"{path}.{k}: plan params must not contain secrets "
                                 f"(key looks like a secret name)")
            validate_params(v, f"{path}.{k}")
    elif isinstance(params, (list, tuple)):
        for i, v in enumerate(params):
            validate_params(v, f"{path}[{i}]")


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

    def validate(self) -> None:
        for s in self.steps:
            validate_params(s.params, f"step {s.id} params")

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "title": self.title, "created": self.created,
                "route": self.route, "route_reason": self.route_reason,
                "steps": [s.to_dict() for s in self.steps]}

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Plan":
        return cls(id=d["id"], title=d["title"], created=d["created"],
                   steps=[Step.from_dict(s) for s in d.get("steps") or []],
                   route=d.get("route"), route_reason=d.get("route_reason"))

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


class PlanStore:
    """Plans as ``<plans_dir>/<id>.json``. The directory is created on first save."""

    def __init__(self, plans_dir: Path):
        self.plans_dir = Path(plans_dir)

    def _path(self, plan_id: str) -> Path:
        if not isinstance(plan_id, str) or not PLAN_ID_RE.match(plan_id):
            raise ValueError(f"Invalid plan id {plan_id!r}")
        return self.plans_dir / f"{plan_id}.json"

    def save(self, plan: Plan) -> Path:
        plan.validate()
        path = self._path(plan.id)
        self.plans_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(plan.to_dict(), indent=2), encoding="utf-8")
        return path

    def load(self, plan_id: str) -> Plan:
        path = self._path(plan_id)
        if not path.is_file():
            raise ValueError(f"Plan {plan_id} not found")
        return Plan.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def list(self) -> List[Tuple[str, str, str]]:
        """(id, title, created) for every readable plan, sorted by id."""
        out: List[Tuple[str, str, str]] = []
        if not self.plans_dir.is_dir():
            return out
        for f in sorted(self.plans_dir.glob("*.json")):
            if not PLAN_ID_RE.match(f.stem):
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                out.append((d["id"], d["title"], d["created"]))
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return out


class Ensurer(Protocol):
    def check(self, step: Step, ado: Any) -> bool:
        """True when the target is already in the desired state. Must not write."""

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


def _audit(audit_dir: Path, plan: Plan, step: Step, status: str) -> None:
    now = _utc_now()
    audit_dir.mkdir(parents=True, exist_ok=True)
    line = {"time": now.isoformat(timespec="seconds").replace("+00:00", "Z"),
            "plan_id": plan.id, "step_id": step.id, "kind": step.kind,
            "target": step.target, "status": status}
    with (audit_dir / f"audit-{now:%Y%m%d}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")


def execute(plan: Plan, registry: Mapping[str, Ensurer], ado: Any, *, apply: bool = False,
            continue_on_error: bool = False, audit_dir: Optional[Path] = None) -> List[StepResult]:
    """Run every step: dry run (check only) unless ``apply=True``.

    Status per step: unchanged (already right), would_change (dry run), changed
    (applied), failed (unknown kind or an exception), skipped (after a failure,
    unless ``continue_on_error``). With ``apply=True`` and ``audit_dir``, one JSON
    line per step goes to ``audit_dir/audit-YYYYMMDD.jsonl`` (no param values).
    """
    plan.validate()
    results: List[StepResult] = []
    stopped = False
    for step in plan.steps:
        if stopped:
            res = StepResult(step.id, "skipped", "an earlier step failed")
        else:
            res = _run_step(step, registry, ado, apply)
            if res.status == "failed" and not continue_on_error:
                stopped = True
        results.append(res)
        if apply and audit_dir is not None:
            _audit(Path(audit_dir), plan, step, res.status)
    return results


def _run_step(step: Step, registry: Mapping[str, Ensurer], ado: Any, apply: bool) -> StepResult:
    ensurer = registry.get(step.kind)
    if ensurer is None:
        return StepResult(step.id, "failed", f"Unknown step kind {step.kind!r}")
    try:
        if ensurer.check(step, ado):
            return StepResult(step.id, "unchanged")
        if not apply:
            return StepResult(step.id, "would_change", step.summary)
        out = ensurer.apply(step, ado)
        return StepResult(step.id, "changed", step.summary, dict(out or {}))
    except Exception as e:  # each step reports its own failure
        return StepResult(step.id, "failed", f"{type(e).__name__}: {e}"[:500])
