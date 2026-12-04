"""Release plans and ensurers on the core plan/apply engine (``core.plans``).

This is the only code path that writes release definitions. Every target is
PRODUCTION, so:

* Plan builders (``plan_create``/``plan_sync``/``plan_update``/``plan_rollback``)
  only read Azure DevOps and save a plan under ``settings.plans_dir``.
* A plan stores the inputs, the revisions it was rendered from and a hash of the
  rendered body (``body_hash``), never the body itself and never a secret value.
* ``apply_plan_id`` runs the saved plan through ``core.plans.execute`` with
  ``apply=True``. Each step re-checks the write guard (``Settings.can_write``),
  re-renders from live Azure DevOps and refuses to write when the target
  revision, template revision or body hash differs from the plan. Updates are
  backed up before the PUT (``service.apply_plan``); a 409 fails the step.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from ...core import backup
from ...core.ado import AdoError
from ...core.diff import normalize
from ...core.naming import client_name
from ...core.plans import Plan, PlanStore, Step, execute, new_plan
from ...core.redact import looks_secret_value, mask_definition, scrub
from ...core.settings import WRITE_TARGETS_ENV, Settings
from . import service
from .client_config import make_client_config
from .transform import Plan as RenderPlan

__all__ = ["KINDS", "PERMISSION", "ROUTE", "ROUTE_REASON", "MAX_SUMMARY", "body_hash",
           "describe_changes", "plan_create", "plan_sync", "plan_update", "plan_rollback",
           "ReleaseEnsurer", "registry", "apply_plan_id"]

KINDS = ("ensure_release_created", "ensure_release_synced",
         "ensure_release_updated", "ensure_release_restored")
CREATE, SYNC, UPDATE, RESTORE = KINDS

PERMISSION = "Release Management: Edit release pipeline"
ROUTE = "local"
ROUTE_REASON = "pipeline route arrives in Phase 7"
MAX_SUMMARY = 300
CLIENT_RE = re.compile(r"^PHR-")
INPUT_KEYS = frozenset({"client", "ci_definition", "path", "deployment_group", "trigger_branch",
                        "variables", "secrets", "approvals", "variable_groups"})


# ------------------------------------------------------------------- helpers
def body_hash(body: Mapping[str, Any]) -> str:
    """sha256 hex of the masked, normalized body (``core.redact.mask_definition``,
    which runs ``core.diff.normalize``), serialised with sorted keys. Secret values
    never feed the hash; volatile keys such as ``revision`` are ignored."""
    data = json.dumps(mask_definition(dict(body)), sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _guard(settings: Settings, name: str) -> None:
    if not settings.can_write(name):
        why = (f"it is the template, never a write target (even if listed in {WRITE_TARGETS_ENV})" if name.strip().upper() == settings.template.strip().upper()
               else f"it is not in {WRITE_TARGETS_ENV} ({', '.join(settings.write_targets)})")
        raise PermissionError(f"write guard: {name} may not be changed: {why}")


def _clean_inputs(inputs: Any) -> Dict[str, Any]:
    """Validate the make_client_config kwargs and return a JSON-safe copy."""
    if not isinstance(inputs, Mapping):
        raise ValueError("inputs must be a mapping of make_client_config arguments")
    unknown = sorted(set(inputs) - INPUT_KEYS)
    if unknown:
        raise ValueError(f"unknown input(s) {unknown} (allowed: {sorted(INPUT_KEYS)})")
    if "client" not in inputs:
        raise ValueError("inputs need a client")
    try:
        clean = json.loads(json.dumps({k: v for k, v in inputs.items() if v is not None}))
    except (TypeError, ValueError):
        raise ValueError("inputs must be JSON values (strings, numbers, lists, mappings)") from None
    variables = clean.get("variables")
    if isinstance(variables, Mapping):
        bad = sorted(k for k, v in variables.items() if looks_secret_value(str(v)))
        if bad:
            raise ValueError(f"variable value(s) of {bad} look like credentials: list them under "
                             "secrets (names only); values are set in Azure DevOps")
    return clean


def _config(inputs: Mapping[str, Any]):
    kw = dict(inputs)
    return make_client_config(kw.pop("client"), **kw)


def _envs(d: Mapping[str, Any]) -> Dict[str, Dict[str, Any]]:
    return {e.get("name", "?"): e for e in d.get("environments") or []}


def _tasks(env: Mapping[str, Any]) -> List[str]:
    return [t.get("name", "?") for ph in env.get("deployPhases") or []
            for t in ph.get("workflowTasks") or []]


def _without_tasks(env: Mapping[str, Any]) -> Dict[str, Any]:
    e = dict(env)
    e["deployPhases"] = [{k: v for k, v in ph.items() if k != "workflowTasks"}
                         for ph in env.get("deployPhases") or []]
    return e


def describe_changes(current: Optional[Mapping[str, Any]], body: Mapping[str, Any]) -> List[str]:
    """Short change descriptions (names only, never values) from ``current`` to ``body``.
    Empty exactly when the normalized definitions are equal."""
    a, b = normalize(dict(current or {})), normalize(dict(body))
    if a == b:
        return []
    out: List[str] = []
    ae, be = _envs(a), _envs(b)
    out += [f"stage {n}: added" for n in be if n not in ae]
    out += [f"stage {n}: removed" for n in ae if n not in be]
    for n in (n for n in be if n in ae):
        if ae[n] == be[n]:
            continue
        ta, tb = _tasks(ae[n]), _tasks(be[n])
        task_changes = []
        for t in tb:
            if t in ta:
                ta.remove(t)
            else:
                task_changes.append(f"stage {n}: task {t} added")
        task_changes += [f"stage {n}: task {t} removed" for t in ta]
        out += task_changes
        if _without_tasks(ae[n]) != _without_tasks(be[n]):
            out.append(f"stage {n}: settings changed")
        elif not task_changes:
            out.append(f"stage {n}: tasks changed")
    if [n for n in _envs(a)] != [n for n in _envs(b)] and set(ae) == set(be):
        out.append("stage order changed")
    va, vb = a.get("variables") or {}, b.get("variables") or {}
    out += [f"variable {k} added" for k in sorted(set(vb) - set(va))]
    out += [f"variable {k} removed" for k in sorted(set(va) - set(vb))]
    out += [f"variable {k} changed" for k in sorted(set(va) & set(vb)) if va[k] != vb[k]]
    for k in sorted((set(a) | set(b)) - {"environments", "variables"}):
        if a.get(k) != b.get(k):
            out.append(f"{k} changed")
    return out or ["definition changed"]


def _summary(text: str) -> str:
    return scrub(text, cap=MAX_SUMMARY)


def _changes_summary(mode: str, name: str, changes: List[str], extra: str = "") -> str:
    n = len(changes)
    return _summary(f"{mode} {name}{extra}: {n} change{'s' if n != 1 else ''} ({'; '.join(changes)})")


def _create_summary(name: str, template: str, body: Mapping[str, Any]) -> str:
    variables = body.get("variables") or {}
    secrets = sum(1 for v in variables.values() if isinstance(v, Mapping) and v.get("isSecret"))
    return _summary(f"create {name} from {template}: {len(body.get('environments') or [])} stage(s), "
                    f"{len(variables)} variable(s), {secrets} secret(s) created EMPTY")


def _backup_path(settings: Settings, name: str, backup_file: Optional[str]) -> Path:
    """Resolve a backup file; it must sit in ``backup_dir/<name>/``. None = newest."""
    folder = (Path(settings.backup_dir) / name).resolve()
    if not backup_file:
        files = backup.list_backups(settings.backup_dir, name)
        if not files:
            raise ValueError(f"no backups for {name} in {folder}")
        return files[-1].resolve()
    p = Path(backup_file).expanduser()
    if not p.is_absolute() and len(p.parts) == 1:
        p = folder / p
    p = p.resolve()
    if not p.is_relative_to(folder):
        raise ValueError(f"backup file must be in {folder}")
    if not p.is_file():
        raise ValueError(f"backup file {p} not found")
    return p


def _load_template(ado: Any, settings: Settings) -> Dict[str, Any]:
    tpl = ado.find_release_definition(settings.template)
    if not tpl:
        raise ValueError(f"template release definition {settings.template!r} not found")
    return tpl


@dataclass
class _Rendered:
    plan: RenderPlan
    template_revision: Optional[int] = None
    target_revision: Optional[int] = None
    changes: Optional[List[str]] = None

    @property
    def hash(self) -> str:
        return body_hash(self.plan.body)


def _render(ado: Any, settings: Settings, kind: str, params: Mapping[str, Any]) -> _Rendered:
    """Render one step from live Azure DevOps. Used at plan time and again at apply."""
    name = params["client"]
    if kind == RESTORE:
        sp = service.plan_rollback(ado, name, _backup_path(settings, name, params.get("backup_file")))
        if str(sp.body.get("name", "")).upper() != name.upper():
            raise ValueError(f"backup is for {sp.body.get('name')!r}, not {name}")
        r = _Rendered(sp, target_revision=(sp.current or {}).get("revision"))
    else:
        cfg = _config(params["inputs"])
        if cfg.name != name:
            raise ValueError(f"plan inputs name {cfg.name}, but the step targets {name}")
        if kind == CREATE:
            tpl = _load_template(ado, settings)
            sp = service.plan_create(ado, settings, cfg)
            r = _Rendered(sp, template_revision=tpl.get("revision"))
        elif kind == SYNC:
            tpl = _load_template(ado, settings)
            sp = service.plan_sync(ado, settings, cfg, template=tpl,
                                   allow_stage_removal=bool(params.get("allow_stage_removal")))
            r = _Rendered(sp, template_revision=tpl.get("revision"),
                          target_revision=(sp.current or {}).get("revision"))
        elif kind == UPDATE:
            sp = service.plan_update(ado, settings, cfg)
            r = _Rendered(sp, target_revision=(sp.current or {}).get("revision"))
        else:
            raise ValueError(f"unknown release step kind {kind!r}")
    if r.plan.ok and kind != CREATE:
        r.changes = describe_changes(r.plan.current, r.plan.body)
    return r


def _sync_inputs(target: Mapping[str, Any], name: str) -> Dict[str, Any]:
    """Sync keeps the client's identity: its CI definition, trigger branch and secret
    variable names come from the live definition, not from the template."""
    out: Dict[str, Any] = {"client": name}
    secrets = sorted(k for k, v in (target.get("variables") or {}).items()
                     if isinstance(v, Mapping) and v.get("isSecret"))
    if secrets:
        out["secrets"] = secrets
    prim = next((a for a in target.get("artifacts") or [] if a.get("isPrimary")), None) or {}
    ci = (((prim.get("definitionReference") or {}).get("definition")) or {}).get("name")
    if ci:
        out["ci_definition"] = ci
    for t in target.get("triggers") or []:
        if t.get("artifactAlias") != prim.get("alias"):
            continue
        branch = next((c.get("sourceBranch") for c in t.get("triggerConditions") or []
                       if c.get("sourceBranch")), None)
        if branch:
            out["trigger_branch"] = branch
            break
    return out


def _step(n: int, kind: str, name: str, summary: str, params: Dict[str, Any]) -> Step:
    return Step(id=str(n), kind=kind, target=name, summary=summary, permission=PERMISSION, params=params)


def _finish(settings: Settings, mode: str, steps: List[Step], warnings: Dict[str, List[str]],
            unchanged: List[str], step_errors: Dict[str, List[str]]) -> Tuple[Plan, Dict[str, Any]]:
    plan = new_plan(f"Release {mode}: {len(steps)} client(s)", steps, route=ROUTE, route_reason=ROUTE_REASON)
    PlanStore(settings.plans_dir).save(plan)
    result = {
        "plan_id": plan.id,
        "title": plan.title,
        "steps": [{"id": s.id, "kind": s.kind, "target": s.target, "summary": s.summary} for s in steps],
        "warnings": {k: [scrub(w) for w in v] for k, v in warnings.items() if v},
        "unchanged": unchanged,
        "step_errors": {k: [scrub(e) for e in v] for k, v in step_errors.items()},
        "route": ROUTE,
    }
    return plan, result


def _raise_errors(name: str, errors: List[str]) -> None:
    if errors:
        raise ValueError(f"{name}: " + "; ".join(scrub(e) for e in errors))


def _guard_or_value_error(settings: Settings, name: str) -> None:
    try:
        _guard(settings, name)
    except PermissionError as e:
        raise ValueError(str(e)) from None


# -------------------------------------------------------------- plan builders
def plan_create(ado: Any, settings: Settings, inputs: Mapping[str, Any]) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to create one client release definition from the template (POST at apply).
    Raises ValueError for invalid inputs, the write guard or any render error."""
    clean = _clean_inputs(inputs)
    name = _config(clean).name
    _guard_or_value_error(settings, name)
    params: Dict[str, Any] = {"client": name, "inputs": clean}
    r = _render(ado, settings, CREATE, params)
    _raise_errors(name, r.plan.errors)
    params.update(template_revision=r.template_revision, body_hash=r.hash)
    step = _step(1, CREATE, name, _create_summary(name, settings.template, r.plan.body), params)
    return _finish(settings, "create", [step], {name: r.plan.warnings}, [], {})


def plan_update(ado: Any, settings: Settings, inputs: Mapping[str, Any]) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to change one client's values (variables, approvals, deployment group,
    variable groups, branch) on its live definition. Raises ValueError on errors."""
    clean = _clean_inputs(inputs)
    name = _config(clean).name
    _guard_or_value_error(settings, name)
    params: Dict[str, Any] = {"client": name, "inputs": clean}
    r = _render(ado, settings, UPDATE, params)
    _raise_errors(name, r.plan.errors)
    if not r.changes:
        return _finish(settings, "update", [], {name: r.plan.warnings}, [name], {})
    params.update(target_revision=r.target_revision, body_hash=r.hash)
    step = _step(1, UPDATE, name, _changes_summary("update", name, r.changes), params)
    return _finish(settings, "update", [step], {name: r.plan.warnings}, [], {})


def plan_sync(ado: Any, settings: Settings, clients: Optional[List[str]], all_clients: bool,
              allow_stage_removal: bool) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to push the template onto clients. Continue-on-error: a client that fails
    the write guard or has errors is listed in ``step_errors`` and gets no step."""
    if bool(all_clients) == bool(clients):
        raise ValueError("give either a list of clients or all_clients, not both or neither")
    _load_template(ado, settings)   # fail fast: nothing can sync without the template
    if all_clients:
        tname = settings.template.strip().upper()
        raw = sorted({d["name"] for d in ado.list_release_definitions()
                      if CLIENT_RE.match(d.get("name") or "") and d["name"].upper() != tname})
    else:
        raw = list(clients or [])

    steps: List[Step] = []
    warnings: Dict[str, List[str]] = {}
    unchanged: List[str] = []
    step_errors: Dict[str, List[str]] = {}
    seen = set()
    for item in raw:
        key = str(item)
        try:
            name = client_name(key)
            key = name if not all_clients else key
            if name in seen:
                continue
            seen.add(name)
            _guard_or_value_error(settings, name)
            target = ado.find_release_definition(name)
            if not target:
                raise ValueError(f"release definition {name!r} does not exist; use create")
            if target.get("name") != name:
                key = target.get("name") or key
                raise ValueError(f"definition is named {target.get('name')!r}; sync would rename it "
                                 f"to {name!r}. Rename it in Azure DevOps first")
            params: Dict[str, Any] = {"client": name, "inputs": _sync_inputs(target, name),
                                      "allow_stage_removal": bool(allow_stage_removal)}
            r = _render(ado, settings, SYNC, params)
            if r.plan.errors:
                step_errors[key] = list(r.plan.errors)
                continue
            if r.plan.warnings:
                warnings[name] = r.plan.warnings
            if not r.changes:
                unchanged.append(name)
                continue
            params.update(template_revision=r.template_revision,
                          target_revision=r.target_revision, body_hash=r.hash)
            steps.append(_step(len(steps) + 1, SYNC, name, _changes_summary("sync", name, r.changes), params))
        except (ValueError, AdoError) as e:
            step_errors[key] = [scrub(str(e))]
    return _finish(settings, "sync", steps, warnings, unchanged, step_errors)


def plan_rollback(ado: Any, settings: Settings, client: str,
                  backup_file: Optional[str]) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to restore a client definition from a backup in ``backup_dir/<name>/``
    (the newest one when ``backup_file`` is None). Raises ValueError on errors."""
    name = client_name(client)
    _guard_or_value_error(settings, name)
    path = _backup_path(settings, name, backup_file)
    params: Dict[str, Any] = {"client": name, "backup_file": str(path)}
    try:
        r = _render(ado, settings, RESTORE, params)
    except AdoError as e:
        raise ValueError(f"{name}: {scrub(str(e))}") from None
    _raise_errors(name, r.plan.errors)
    if not r.changes:
        return _finish(settings, "rollback", [], {name: r.plan.warnings}, [name], {})
    params.update(target_revision=r.target_revision, body_hash=r.hash)
    step = _step(1, RESTORE, name, _changes_summary("rollback", name, r.changes, f" to {path.name}"), params)
    return _finish(settings, "rollback", [step], {name: r.plan.warnings}, [], {})


# ------------------------------------------------------------------ ensurers
class ReleaseEnsurer:
    """``core.plans.Ensurer`` for every kind in KINDS."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def check(self, step: Step, ado: Any) -> bool:
        """True when nothing is left to change. Reads only."""
        if step.kind == CREATE:
            return ado.find_release_definition(step.target) is not None
        r = _render(ado, self.settings, step.kind, step.params)
        _raise_errors(step.target, r.plan.errors)
        return not r.changes

    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        """Re-check the write guard and staleness, then write (backup before a PUT)."""
        name = step.target
        _guard(self.settings, name)
        if str(step.params.get("client", "")) != name:
            raise ValueError(f"step params name {step.params.get('client')!r}, not {name}")
        r = _render(ado, self.settings, step.kind, step.params)
        _raise_errors(name, r.plan.errors)
        reasons = []
        p = step.params
        if "target_revision" in p and r.target_revision != p["target_revision"]:
            reasons.append(f"target revision {p['target_revision']} -> {r.target_revision}")
        if "template_revision" in p and r.template_revision != p["template_revision"]:
            reasons.append(f"template revision {p['template_revision']} -> {r.template_revision}")
        if r.hash != p.get("body_hash"):
            reasons.append("rendered definition differs")
        if reasons:
            raise ValueError(f"{name} changed since the plan was made; create a new plan "
                             f"({'; '.join(reasons)})")
        res = service.apply_plan(ado, self.settings, r.plan)
        return {"id": res.get("id"), "revision": res.get("revision"), "backup": res.get("_backup")}


def registry(settings: Settings) -> Dict[str, ReleaseEnsurer]:
    ensurer = ReleaseEnsurer(settings)
    return {kind: ensurer for kind in KINDS}


def apply_plan_id(ado: Any, settings: Settings, plan_id: str, *,
                  continue_on_error: bool = False) -> List[Dict[str, Any]]:
    """Load a saved plan and APPLY it to PRODUCTION Azure DevOps (audited).
    Returns ``StepResult.to_dict()`` per step."""
    plan = PlanStore(settings.plans_dir).load(plan_id)
    results = execute(plan, registry(settings), ado, apply=True,
                      continue_on_error=continue_on_error, audit_dir=settings.audit_dir)
    return [r.to_dict() for r in results]
