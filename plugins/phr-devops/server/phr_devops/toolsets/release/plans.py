"""Release plans and ensurers on the core plan/apply engine (``core.plans``).

This is the only code path that writes release definitions. Every target is
PRODUCTION, so:

* Plan builders (``plan_create``/``plan_sync``/``plan_update``/``plan_rollback``)
  only read Azure DevOps and save a plan under ``settings.plans_dir``.
* A plan stores the inputs, the revisions it was rendered from and a hash of the
  rendered body (``body_hash``), never the body itself and never a secret value.
* ``apply_plan_id`` runs the saved plan through ``core.plans.execute`` with
  ``apply=True`` and the combined registry (``toolsets.registry``). Each step
  re-checks the shared write guard (``core.guard.guard_step`` on ``params.target``)
  and the target (org, project, release template), requires every stale-check key for
  its kind (fail closed), re-renders from live Azure DevOps and refuses to write
  when the target revision, release template revision, body hash or (rollback) backup
  file hash differs from the plan. Updates are backed up before the PUT
  (``service.apply_plan``); a 409 fails the step.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from ...core import backup
from ...core.ado import AdoError
from ...core.diff import normalize
from ...core.guard import TARGET_PARAM, guard_step, guard_target
from ...core.naming import client_name
from ...core.plans import Plan, PlanStore, Step, new_plan
from ...core.redact import looks_secret_value, mask_definition, scrub
from ...core.settings import Settings
from . import service
from .client_config import make_client_config
from .transform import Plan as RenderPlan

__all__ = ["KINDS", "PERMISSION", "ROUTE", "ROUTE_REASON", "MAX_SUMMARY", "REQUIRED_PARAMS",
           "EXISTS_DETAIL", "body_hash", "describe_changes", "plan_create", "plan_sync",
           "plan_update", "plan_rollback", "ReleaseEnsurer", "registry", "apply_plan_id"]

KINDS = ("ensure_release_created", "ensure_release_synced",
         "ensure_release_updated", "ensure_release_restored")
CREATE, SYNC, UPDATE, RESTORE = KINDS

PERMISSION = "Release Management: Edit release pipeline"
ROUTE = "local"
ROUTE_REASON = "pipeline route arrives in Phase 7"
MAX_SUMMARY = 300
EXISTS_DETAIL = "exists; not created by this apply"
CLIENT_RE = re.compile(r"^PHR-")
INPUT_KEYS = frozenset({"client", "ci_definition", "path", "deployment_group", "trigger_branch",
                        "variables", "secrets", "approvals", "variable_groups"})
_TARGET_KEYS = ("org", "project", "release_template")
REL_REV = "release_template_revision"
# Every step carries the client it writes as ``target`` (== ``client`` == ``Step.target``),
# the one param the shared write guard reads (ADR-0018).
_ID_KEYS = ("client", TARGET_PARAM)
NO_DEPLOYMENT_GROUP = ("{name}: create needs an explicit deployment_group (a name or id). Without one "
                       "the new pipeline would deploy to the release template's deployment group and servers; "
                       "nothing was planned")
# Stale-check keys every step of a kind must carry; a missing one fails the step (closed).
REQUIRED_PARAMS: Dict[str, Tuple[str, ...]] = {
    CREATE: (*_ID_KEYS, *_TARGET_KEYS, "inputs", REL_REV, "body_hash"),
    SYNC: (*_ID_KEYS, *_TARGET_KEYS, "inputs", "target_revision", REL_REV, "body_hash"),
    UPDATE: (*_ID_KEYS, *_TARGET_KEYS, "inputs", "target_revision", "body_hash"),
    RESTORE: (*_ID_KEYS, *_TARGET_KEYS, "backup_file", "backup_sha256", "target_revision", "body_hash"),
}


# ------------------------------------------------------------------- helpers
def _approval_sort_key(a: Any) -> Tuple[int, str, str]:
    if not isinstance(a, dict):
        return (0, "", json.dumps(a, sort_keys=True, default=str))
    rank = a.get("rank")
    return (rank if isinstance(rank, int) else 0, str(a.get("approver") or ""),
            json.dumps(a, sort_keys=True, default=str))


def _canon_approvals(d: Any) -> Any:
    """Make approval blocks comparable, so a definition read back from Azure DevOps
    compares equal to the body that was sent: drop server-assigned approval ids,
    reduce each approver to its id, sort approvals by (rank, approver id) (approvers
    of the same rank approve in parallel and may come back in any order), and treat
    ``requiredApproverCount`` null as 0 ("0 means all approvals required").
    Mutates ``d``: call it on a copy."""
    if not isinstance(d, dict):
        return d
    for env in d.get("environments") or []:
        if not isinstance(env, dict):
            continue
        for key in ("preDeployApprovals", "postDeployApprovals"):
            block = env.get(key)
            if not isinstance(block, dict) or not isinstance(block.get("approvals"), list):
                continue
            out = []
            for a in block["approvals"]:
                if not isinstance(a, dict):
                    out.append(a)
                    continue
                c = {k: v for k, v in a.items() if k not in ("id", "approver")}
                if a.get("approver") is not None:
                    ap = a["approver"]
                    c["approver"] = ap.get("id") if isinstance(ap, dict) else ap
                out.append(c)
            block["approvals"] = sorted(out, key=_approval_sort_key)
            opts = block.get("approvalOptions")
            if isinstance(opts, dict) and opts.get("requiredApproverCount") is None:
                opts["requiredApproverCount"] = 0
    return d


def _comparable(d: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    return _canon_approvals(normalize(json.loads(json.dumps(dict(d or {})))))


def body_hash(body: Mapping[str, Any]) -> str:
    """sha256 hex of the masked, normalized body (``core.redact.mask_definition``,
    which runs ``core.diff.normalize``; approvals reduced to rank/flags/approver id),
    serialised with sorted keys. Secret values never feed the hash; volatile keys
    such as ``revision`` are ignored."""
    data = json.dumps(_canon_approvals(mask_definition(dict(body))), sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _guard(settings: Settings, name: Any) -> None:
    """Kept for callers of the old private name; the shared guard is ``core.guard``."""
    guard_target(settings, name)


def _clean_inputs(inputs: Any) -> Dict[str, Any]:
    """Validate the make_client_config kwargs and return a JSON-safe copy."""
    if not isinstance(inputs, Mapping):
        raise ValueError("inputs must be a mapping of make_client_config arguments")
    unknown = sorted(set(inputs) - INPUT_KEYS)
    if unknown:
        raise ValueError(f"unknown input(s) {unknown} (allowed: {sorted(INPUT_KEYS)})")
    try:
        clean = json.loads(json.dumps({k: v for k, v in inputs.items() if v is not None}))
    except (TypeError, ValueError):
        raise ValueError("inputs must be JSON values (strings, numbers, lists, mappings)") from None
    if not isinstance(clean.get("client"), str) or not clean["client"].strip():
        raise ValueError("inputs need a client (a code like RIL or a name like PHR-RIL)")
    variables = clean.get("variables")
    if isinstance(variables, Mapping):
        bad = sorted(k for k, v in variables.items() if looks_secret_value(str(v)))
        if bad:
            raise ValueError(f"variable value(s) of {bad} look like credentials: list them under "
                             "secrets (names only); values are set in Azure DevOps")
    return clean


def _config(inputs: Mapping[str, Any]):
    kw = dict(inputs)
    client = kw.pop("client", None)
    if not isinstance(client, str) or not client.strip():
        raise ValueError("inputs need a client")
    return make_client_config(client, **kw)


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
    Empty exactly when the comparable forms (normalized, approvals canonical) are equal."""
    a, b = _comparable(current), _comparable(body)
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
        settings_changes = _stage_setting_changes(n, ae[n], be[n])
        out += settings_changes
        if not task_changes and not settings_changes:
            out.append(f"stage {n}: tasks changed")
    if list(ae) != list(be) and set(ae) == set(be):
        out.append("stage order changed")
    out += _variable_changes("", a.get("variables"), b.get("variables"))
    out += _group_changes("", a.get("variableGroups"), b.get("variableGroups"))
    out += _key_changes("", a, b, skip=("environments", "variables", "variableGroups"))
    return out or ["definition changed"]


def _variable_changes(prefix: str, va: Any, vb: Any) -> List[str]:
    """Variable NAMES added, removed or changed (never values)."""
    va = va if isinstance(va, Mapping) else {}
    vb = vb if isinstance(vb, Mapping) else {}
    out = [f"{prefix}variable {k} added" for k in sorted(set(vb) - set(va))]
    out += [f"{prefix}variable {k} removed" for k in sorted(set(va) - set(vb))]
    out += [f"{prefix}variable {k} changed" for k in sorted(set(va) & set(vb)) if va[k] != vb[k]]
    return out


def _group_changes(prefix: str, ga: Any, gb: Any) -> List[str]:
    """Variable group ids (ids are not secret)."""
    if (ga or []) == (gb or []):
        return []
    return [f"{prefix}variableGroups {list(ga or [])} -> {list(gb or [])}"]


def _key_changes(prefix: str, a: Mapping[str, Any], b: Mapping[str, Any],
                 skip: Tuple[str, ...] = ()) -> List[str]:
    """Differing keys by name, one level of sub-keys for mappings (never values)."""
    out: List[str] = []
    for k in sorted((set(a) | set(b)) - set(skip)):
        x, y = a.get(k), b.get(k)
        if x == y:
            continue
        if isinstance(x, Mapping) and isinstance(y, Mapping):
            subs = sorted(s for s in set(x) | set(y) if x.get(s) != y.get(s))
            out += [f"{prefix}{k}.{s} changed" for s in subs] or [f"{prefix}{k} changed"]
        else:
            out.append(f"{prefix}{k} changed")
    return out


def _stage_setting_changes(n: str, ea: Mapping[str, Any], eb: Mapping[str, Any]) -> List[str]:
    """What changes in one stage apart from its task list: variable names, variable
    groups, and the names of other differing settings (conditions, options ...)."""
    a, b = _without_tasks(ea), _without_tasks(eb)
    if a == b:
        return []
    p = f"stage {n}: "
    out = _variable_changes(p, a.get("variables"), b.get("variables"))
    out += _group_changes(p, a.get("variableGroups"), b.get("variableGroups"))
    out += _key_changes(p, a, b, skip=("variables", "variableGroups", "deployPhases"))
    pa = {ph.get("name", "?"): ph for ph in a.get("deployPhases") or []}
    pb = {ph.get("name", "?"): ph for ph in b.get("deployPhases") or []}
    out += [f"{p}phase {x} added" for x in pb if x not in pa]
    out += [f"{p}phase {x} removed" for x in pa if x not in pb]
    for x in (x for x in pb if x in pa):
        out += _key_changes(f"{p}phase {x}: ", pa[x], pb[x])
    if not out:
        out.append(f"{p}settings changed")
    return out


def _summary(text: str) -> str:
    return scrub(text, cap=MAX_SUMMARY)


def _changes_summary(mode: str, name: str, changes: List[str], extra: str = "") -> str:
    n = len(changes)
    return _summary(f"{mode} {name}{extra}: {n} change{'s' if n != 1 else ''} ({'; '.join(changes)})")


def _create_summary(name: str, release_template: str, body: Mapping[str, Any]) -> str:
    variables = body.get("variables") or {}
    secrets = sum(1 for v in variables.values() if isinstance(v, Mapping) and v.get("isSecret"))
    return _summary(f"create {name} from {release_template}: {len(body.get('environments') or [])} stage(s), "
                    f"{len(variables)} variable(s), {secrets} secret(s) created EMPTY")


def _backup_path(settings: Settings, name: str, backup_file: Optional[str]) -> Path:
    """Resolve a backup file; it must sit in ``backup_dir/<name>/`` (``name`` is the
    canonical client name). None = the newest backup there."""
    folder = (Path(settings.backup_dir) / name).resolve()
    if not backup_file:
        files = backup.list_backups(settings.backup_dir, name)
        if not files:
            raise ValueError(f"no backups for {name} in {folder}")
        p = Path(files[-1]).resolve()
    else:
        p = Path(backup_file).expanduser()
        if not p.is_absolute() and len(p.parts) == 1:
            p = folder / p
        p = p.resolve()
    if not p.is_relative_to(folder):
        raise ValueError(f"backup file must be in {folder}")
    if not p.is_file():
        raise ValueError(f"backup file {p} not found")
    return p


def _load_release_template(ado: Any, settings: Settings) -> Dict[str, Any]:
    release_tpl = ado.find_release_definition(settings.release_template)
    if not release_tpl:
        raise ValueError(f"release template definition {settings.release_template!r} not found")
    return release_tpl


def _non_canonical(live: str, name: str) -> str:
    return (f"definition is named {live!r}; writing it would rename it to {name!r}. "
            "Rename it in Azure DevOps first")


@dataclass
class _Rendered:
    plan: RenderPlan
    release_template_revision: Optional[int] = None
    target_revision: Optional[int] = None
    changes: Optional[List[str]] = None
    backup_sha256: Optional[str] = None
    warnings: List[str] = field(default_factory=list)

    @property
    def hash(self) -> str:
        return body_hash(self.plan.body)


def _render(ado: Any, settings: Settings, kind: str, params: Mapping[str, Any]) -> _Rendered:
    """Render one step from live Azure DevOps. Used at plan time and again at apply."""
    name = params["client"]
    if kind == RESTORE:
        path = _backup_path(settings, name, params.get("backup_file"))
        sha = _file_sha256(path)
        sp = service.plan_rollback(ado, name, path)
        if str(sp.body.get("name", "")) != name:
            raise ValueError(f"backup is for {sp.body.get('name')!r}, not {name}")
        r = _Rendered(sp, target_revision=(sp.current or {}).get("revision"), backup_sha256=sha)
    else:
        cfg = _config(params["inputs"])
        if cfg.name != name:
            raise ValueError(f"plan inputs name {cfg.name}, but the step targets {name}")
        if kind == CREATE:
            if cfg.deployment_group is None:
                raise ValueError(NO_DEPLOYMENT_GROUP.format(name=name))
            release_tpl = _load_release_template(ado, settings)
            sp = service.plan_create(ado, settings, cfg)
            r = _Rendered(sp, release_template_revision=release_tpl.get("revision"))
        elif kind == SYNC:
            release_tpl = _load_release_template(ado, settings)
            sp = service.plan_sync(ado, settings, cfg, release_template_def=release_tpl,
                                   allow_stage_removal=bool(params.get("allow_stage_removal")))
            r = _Rendered(sp, release_template_revision=release_tpl.get("revision"),
                          target_revision=(sp.current or {}).get("revision"))
        elif kind == UPDATE:
            sp = service.plan_update(ado, settings, cfg)
            r = _Rendered(sp, target_revision=(sp.current or {}).get("revision"))
        else:
            raise ValueError(f"unknown release step kind {kind!r}")
    live = (r.plan.current or {}).get("name")
    if live is not None and live != name:
        raise ValueError(_non_canonical(live, name))
    if r.plan.ok and kind != CREATE:
        r.changes = describe_changes(r.plan.current, r.plan.body)
    return r


def _sync_inputs(target: Mapping[str, Any], name: str) -> Tuple[Dict[str, Any], List[str]]:
    """Sync keeps the client's identity: its CI definition, trigger branch and secret
    variable names come from the live definition, not from the release template.
    Raises ValueError when the primary artifact names no CI definition."""
    out: Dict[str, Any] = {"client": name}
    warnings: List[str] = []
    prim = next((a for a in target.get("artifacts") or [] if a.get("isPrimary")), None) or {}
    ci = (((prim.get("definitionReference") or {}).get("definition")) or {}).get("name")
    if not ci:
        raise ValueError(f"{name}: the primary artifact names no CI build definition; "
                         "fix the release definition in Azure DevOps first")
    out["ci_definition"] = ci
    branch = None
    for t in target.get("triggers") or []:
        if t.get("artifactAlias") != prim.get("alias"):
            continue
        branch = next((c.get("sourceBranch") for c in t.get("triggerConditions") or []
                       if c.get("sourceBranch")), None)
        if branch:
            break
    if branch:
        out["trigger_branch"] = branch
    else:
        warnings.append(f"{name} has no trigger branch of its own; the release template's trigger is used")
    secrets = sorted(k for k, v in (target.get("variables") or {}).items()
                     if isinstance(v, Mapping) and v.get("isSecret"))
    if secrets:
        out["secrets"] = secrets
    return out, warnings


def _step(n: int, kind: str, name: str, summary: str, params: Dict[str, Any]) -> Step:
    return Step(id=str(n), kind=kind, target=name, summary=summary, permission=PERMISSION, params=params)


def _base_params(settings: Settings, name: str) -> Dict[str, Any]:
    return {"client": name, TARGET_PARAM: name, "org": settings.org, "project": settings.project,
            "release_template": settings.release_template}


def _finish(settings: Settings, mode: str, steps: List[Step], warnings: Dict[str, List[str]],
            unchanged: List[str], step_errors: Dict[str, List[str]]) -> Tuple[Plan, Dict[str, Any]]:
    plan = new_plan(f"Release {mode}: {len(steps)} client(s)", steps, route=ROUTE, route_reason=ROUTE_REASON)
    PlanStore(settings.plans_dir).save(plan)
    result = {
        "plan_id": plan.id,
        "title": plan.title,
        "steps": [{"id": s.id, "kind": s.kind, "target": s.target, "summary": s.summary,
                   **({"changes": s.params["changes"]} if s.params.get("changes") else {})}
                  for s in steps],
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
        guard_target(settings, name)
    except PermissionError as e:
        raise ValueError(str(e)) from None


# -------------------------------------------------------------- plan builders
def plan_create(ado: Any, settings: Settings, inputs: Mapping[str, Any]) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to create one client release definition from the release template (POST at apply).
    Raises ValueError for invalid inputs, the write guard or any render error."""
    clean = _clean_inputs(inputs)
    name = _config(clean).name
    _guard_or_value_error(settings, name)
    params: Dict[str, Any] = {**_base_params(settings, name), "inputs": clean}
    r = _render(ado, settings, CREATE, params)
    _raise_errors(name, r.plan.errors)
    params.update(release_template_revision=r.release_template_revision, body_hash=r.hash)
    step = _step(1, CREATE, name, _create_summary(name, settings.release_template, r.plan.body), params)
    return _finish(settings, "create", [step], {name: r.plan.warnings}, [], {})


def plan_update(ado: Any, settings: Settings, inputs: Mapping[str, Any]) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to change one client's values (variables, approvals, deployment group,
    variable groups, branch) on its live definition. Raises ValueError on errors."""
    clean = _clean_inputs(inputs)
    name = _config(clean).name
    _guard_or_value_error(settings, name)
    params: Dict[str, Any] = {**_base_params(settings, name), "inputs": clean}
    try:
        r = _render(ado, settings, UPDATE, params)
    except AdoError as e:
        raise ValueError(f"{name}: {scrub(str(e))}") from None
    _raise_errors(name, r.plan.errors)
    if not r.changes:
        return _finish(settings, "update", [], {name: r.plan.warnings}, [name], {})
    params.update(target_revision=r.target_revision, body_hash=r.hash, changes=r.changes)
    step = _step(1, UPDATE, name, _changes_summary("update", name, r.changes), params)
    return _finish(settings, "update", [step], {name: r.plan.warnings}, [], {})


def plan_sync(ado: Any, settings: Settings, clients: Optional[List[str]], all_clients: bool,
              allow_stage_removal: bool) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to push the release template onto clients. Continue-on-error: a client that fails
    the write guard or has errors is listed in ``step_errors`` and gets no step."""
    if bool(all_clients) == bool(clients):
        raise ValueError("give either a list of clients or all_clients, not both or neither")
    _load_release_template(ado, settings)   # fail fast: nothing can sync without it
    if all_clients:
        tname = settings.release_template.strip().upper()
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
                raise ValueError(_non_canonical(target.get("name"), name))
            sync_inputs, extra = _sync_inputs(target, name)
            params: Dict[str, Any] = {**_base_params(settings, name), "inputs": sync_inputs,
                                      "allow_stage_removal": bool(allow_stage_removal)}
            r = _render(ado, settings, SYNC, params)
            if r.plan.errors:
                step_errors[key] = list(r.plan.errors)
                continue
            already = set(sync_inputs.get("secrets") or [])
            w = [x for x in r.plan.warnings
                 if not any(x == f"variable '{k}' will be converted to a SECRET" for k in already)]
            if w + extra:
                warnings[name] = w + extra
            if not r.changes:
                unchanged.append(name)
                continue
            params.update(release_template_revision=r.release_template_revision,
                          target_revision=r.target_revision, body_hash=r.hash, changes=r.changes)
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
    params: Dict[str, Any] = {**_base_params(settings, name), "backup_file": str(path)}
    try:
        r = _render(ado, settings, RESTORE, params)
    except AdoError as e:
        raise ValueError(f"{name}: {scrub(str(e))}") from None
    _raise_errors(name, r.plan.errors)
    if not r.changes:
        return _finish(settings, "rollback", [], {name: r.plan.warnings}, [name], {})
    params.update(backup_sha256=r.backup_sha256, target_revision=r.target_revision, body_hash=r.hash,
                  changes=r.changes)
    step = _step(1, RESTORE, name, _changes_summary("rollback", name, r.changes, f" to {path.name}"), params)
    return _finish(settings, "rollback", [step], {name: r.plan.warnings}, [], {})


# ------------------------------------------------------------------ ensurers
class ReleaseEnsurer:
    """``core.plans.Ensurer`` for every kind in KINDS."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def _verify_step(self, step: Step) -> None:
        """Fail closed: every stale-check key present, and the same org/project/release template."""
        p = step.params
        required = REQUIRED_PARAMS.get(step.kind)
        if required is None:
            raise ValueError(f"unknown release step kind {step.kind!r}")
        missing = [k for k in required if p.get(k) is None]
        if missing:
            raise ValueError(f"plan step {step.id} is missing {missing}; create a new plan")
        if str(p["client"]) != step.target or p[TARGET_PARAM] != step.target:
            raise ValueError(f"step params name {p['client']!r} / target {p[TARGET_PARAM]!r}, "
                             f"not {step.target}")
        s = self.settings
        now = {"org": s.org, "project": s.project, "release_template": s.release_template}
        diff = [f"{k} {p[k]!r} (now {now[k]!r})" for k in _TARGET_KEYS if p[k] != now[k]]
        if diff:
            raise ValueError("plan was made for a different target: " + ", ".join(diff)
                             + "; create a new plan with the current settings")

    def check(self, step: Step, ado: Any):
        """True when nothing is left to change (for create, EXISTS_DETAIL, which is
        truthy: the definition exists and this apply does not create it). Reads only."""
        self._verify_step(step)
        if step.kind == CREATE:
            return EXISTS_DETAIL if ado.find_release_definition(step.target) is not None else False
        r = _render(ado, self.settings, step.kind, step.params)
        _raise_errors(step.target, r.plan.errors)
        return not r.changes

    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        """Re-check the write guard, target and staleness, then write (backup before a PUT)."""
        name = step.target
        guard_step(step, self.settings)
        self._verify_step(step)
        r = _render(ado, self.settings, step.kind, step.params)
        _raise_errors(name, r.plan.errors)
        p = step.params
        reasons = []
        if "target_revision" in REQUIRED_PARAMS[step.kind] and r.target_revision != p["target_revision"]:
            reasons.append(f"target revision {p['target_revision']} -> {r.target_revision}")
        if (REL_REV in REQUIRED_PARAMS[step.kind]
                and r.release_template_revision != p[REL_REV]):
            reasons.append(f"release template revision {p[REL_REV]} -> {r.release_template_revision}")
        if step.kind == RESTORE and r.backup_sha256 != p["backup_sha256"]:
            reasons.append("backup file changed")
        if r.hash != p["body_hash"]:
            reasons.append("rendered definition differs")
        if reasons:
            raise ValueError(f"{name} changed since the plan was made; create a new plan "
                             f"({'; '.join(reasons)})")
        body = r.plan.body
        if body.get("name") != name:
            raise ValueError(f"rendered body is named {body.get('name')!r}, not {name}")
        if step.kind != CREATE and body.get("id") != (r.plan.current or {}).get("id"):
            raise ValueError(f"rendered body id {body.get('id')} is not {name}'s id "
                             f"{(r.plan.current or {}).get('id')}")
        res = service.apply_plan(ado, self.settings, r.plan)
        return {"id": res.get("id"), "revision": res.get("revision"), "backup": res.get("_backup")}


def registry(settings: Settings) -> Dict[str, ReleaseEnsurer]:
    ensurer = ReleaseEnsurer(settings)
    return {kind: ensurer for kind in KINDS}


def apply_plan_id(ado: Any, settings: Settings, plan_id: str, *,
                  continue_on_error: bool = False) -> List[Dict[str, Any]]:
    """Load a saved plan and APPLY it to PRODUCTION Azure DevOps (audited), every step
    kind through the combined registry (``toolsets.registry.apply_plan_id``).
    Returns ``StepResult.to_dict()`` per step. Kept here because the MCP and CLI
    ``apply`` call it by this name."""
    from .. import registry as combined   # import here: toolsets.registry imports this module
    return combined.apply_plan_id(ado, settings, plan_id, continue_on_error=continue_on_error)
