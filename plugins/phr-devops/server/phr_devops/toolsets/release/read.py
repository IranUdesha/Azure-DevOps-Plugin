"""Read-only release definition tools: list, show, structural diff.

Pure functions over an ADO-client-like object (see tests for the fake). No MCP
code and no writes. Secrets are never returned: variables show ``<secret>``
and full JSON goes through ``core.diff.masked``.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from ...core.diff import masked
from .transform import primary_alias

SECRET_MARK = "<secret>"
_SECRET_KEY = re.compile(
    r"pass|pwd|secret|token|credential|api[_-]?key|(^|[^a-z0-9])(pw|key|pat)([^a-z0-9]|$)", re.I)
_PHASE_TYPES = {"1": "agentbaseddeployment", "2": "runonserver", "4": "machinegroupbaseddeployment"}


def list_definitions(ado, search: Optional[str] = None) -> Dict[str, Any]:
    defs = ado.list_release_definitions(search)
    out = [{"id": d.get("id"), "name": d.get("name"), "path": d.get("path")} for d in defs]
    return {"count": len(out), "definitions": out}


def _load(ado, name: str) -> Dict[str, Any]:
    d = ado.find_release_definition(name)
    if not d:
        raise ValueError(f"Release definition {name!r} not found")
    return d


def _primary_artifact(d: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    for a in d.get("artifacts", []):
        if a.get("isPrimary"):
            ref = (a.get("definitionReference") or {}).get("definition") or {}
            return {"alias": a.get("alias"), "type": a.get("type"),
                    "sourceId": a.get("sourceId"), "definition": ref.get("name")}
    return None


def _approvers(block: Optional[Dict[str, Any]]) -> List[str]:
    out: List[str] = []
    for a in (block or {}).get("approvals", []) or []:
        if a.get("isAutomated"):
            out.append("automated")
        else:
            ap = a.get("approver") or {}
            out.append(ap.get("displayName") or ap.get("uniqueName") or ap.get("id") or "unknown")
    return out or ["automated"]


def show_definition(ado, name: str, full: bool = False) -> Dict[str, Any]:
    d = _load(ado, name)
    stages = []
    for env in sorted(d.get("environments", []), key=lambda e: e.get("rank", 0)):
        phases = []
        for ph in env.get("deployPhases", []) or []:
            di = ph.get("deploymentInput") or {}
            phases.append({"name": ph.get("name"), "queueId": di.get("queueId"),
                           "tags": list(di.get("tags") or []),
                           "tasks": len(ph.get("workflowTasks") or [])})
        stages.append({"name": env.get("name"), "rank": env.get("rank"),
                       "pre_approvals": _approvers(env.get("preDeployApprovals")),
                       "variable_groups": list(env.get("variableGroups") or []),
                       "phases": phases})
    triggers = []
    for t in d.get("triggers", []) or []:
        for c in t.get("triggerConditions") or [{}]:
            triggers.append({"alias": t.get("artifactAlias"), "branch": c.get("sourceBranch"),
                             "tags": list(c.get("tags") or [])})
    variables = {k: (SECRET_MARK if v.get("isSecret") else v.get("value"))
                 for k, v in (d.get("variables") or {}).items()}
    out: Dict[str, Any] = {"id": d.get("id"), "name": d.get("name"), "revision": d.get("revision"),
                           "path": d.get("path"), "primary_artifact": _primary_artifact(d),
                           "triggers": triggers, "stages": stages, "variables": variables}
    if full:
        out["definition"] = masked(d)
    return out


# ------------------------------------------------------------------------ diff
def _sub(obj: Any, old: str, new: str) -> Any:
    if isinstance(obj, str):
        return obj.replace(old, new)
    if isinstance(obj, dict):
        return {k: _sub(v, old, new) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sub(v, old, new) for v in obj]
    return obj


def _phase_type(v: Any) -> str:
    s = str(v).strip().lower()
    return _PHASE_TYPES.get(s, s)


def _is_secret_key(k: str) -> bool:
    return bool(_SECRET_KEY.search(k))


def _diff_task(path: str, t: Optional[Dict], c: Optional[Dict], out: List[Dict]) -> None:
    def add(p, kind, tv=None, cv=None):
        out.append({"path": p, "kind": kind, "template": tv, "client": cv})
    if c is None:
        return add(path, "task removed", t.get("name"), None)
    if t is None:
        return add(path, "task added", None, c.get("name"))
    for f in ("taskId", "version", "enabled", "name"):
        if t.get(f) != c.get(f):
            add(f"{path}/{f}", "task changed", t.get(f), c.get(f))
    ti, ci = t.get("inputs") or {}, c.get("inputs") or {}
    for k in sorted(set(ti) - set(ci)):
        add(f"{path}/input[{k}]", "input removed")
    for k in sorted(set(ci) - set(ti)):
        add(f"{path}/input[{k}]", "input added")
    for k in sorted(set(ti) & set(ci)):
        tv, cv = ti[k], ci[k]
        if _is_secret_key(k) or "$(" in str(tv) or "$(" in str(cv):
            continue
        if tv != cv:
            add(f"{path}/input[{k}]", "input value differs", tv, cv)


def diff_definition(ado, name: str, template: str) -> Dict[str, Any]:
    client = _load(ado, name)
    tpl = _load(ado, template)
    tpl = _sub(tpl, primary_alias(tpl), primary_alias(client))
    diffs: List[Dict[str, Any]] = []

    def add(path, kind, tv=None, cv=None):
        diffs.append({"path": path, "kind": kind, "template": tv, "client": cv})

    te = {e["name"]: e for e in tpl.get("environments", [])}
    ce = {e["name"]: e for e in client.get("environments", [])}
    for n in te:
        if n not in ce:
            add(f"stage[{n}]", "stage missing in client")
    for n in ce:
        if n not in te:
            add(f"stage[{n}]", "stage extra in client")
    common = set(te) & set(ce)
    to = [n for n in sorted(te, key=lambda n: te[n].get("rank", 0)) if n in common]
    co = [n for n in sorted(ce, key=lambda n: ce[n].get("rank", 0)) if n in common]
    if to != co:
        add("stages", "stage order differs", to, co)

    for n in to:
        tp = {p["name"]: p for p in te[n].get("deployPhases", []) or []}
        cp = {p["name"]: p for p in ce[n].get("deployPhases", []) or []}
        for pn in tp:
            if pn not in cp:
                add(f"stage[{n}]/phase[{pn}]", "phase missing in client")
        for pn in cp:
            if pn not in tp:
                add(f"stage[{n}]/phase[{pn}]", "phase extra in client")
        for pn in tp:
            if pn not in cp:
                continue
            base = f"stage[{n}]/phase[{pn}]"
            a, b = _phase_type(tp[pn].get("phaseType")), _phase_type(cp[pn].get("phaseType"))
            if a != b:
                add(f"{base}/phaseType", "phase type differs", a, b)
            tt = tp[pn].get("workflowTasks") or []
            ct = cp[pn].get("workflowTasks") or []
            for i in range(max(len(tt), len(ct))):
                t = tt[i] if i < len(tt) else None
                c = ct[i] if i < len(ct) else None
                label = (t or c).get("name")
                _diff_task(f"{base}/task[{i + 1}:{label}]", t, c, diffs)

    tv, cv = tpl.get("variables") or {}, client.get("variables") or {}
    for k in sorted(set(tv) - set(cv)):
        add(f"variable[{k}]", "variable missing in client")
    for k in sorted(set(cv) - set(tv)):
        add(f"variable[{k}]", "variable extra in client")
    for k in sorted(set(tv) & set(cv)):
        a, b = bool(tv[k].get("isSecret")), bool(cv[k].get("isSecret"))
        if a != b:
            add(f"variable[{k}]/isSecret", "secret flag differs", a, b)

    return {"template": template, "client": name, "identical": not diffs, "differences": diffs}
