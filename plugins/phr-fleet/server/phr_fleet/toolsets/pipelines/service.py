"""Pipelines read service: pure functions over an ADO-client-like object."""
from __future__ import annotations

from typing import Any, Dict, List

from ...core.ado import PIPELINE_PERMISSIONS_API_VERSION, AdoError, seg
from ...core.naming import client_name
from ...core.redact import mask_definition

PIPELINES_REPO = "PHR-Pipelines"


def _triggers(defn: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    for t in defn.get("triggers") or []:
        item: Dict[str, Any] = {"type": t.get("triggerType")}
        if t.get("branchFilters") is not None:
            item["branchFilters"] = list(t.get("branchFilters") or [])
        if t.get("pathFilters"):
            item["pathFilters"] = list(t["pathFilters"])
        out.append(item)
    return out


def _variables(defn: Dict[str, Any]) -> List[Dict[str, Any]]:
    out = []
    variables = defn.get("variables") or {}
    for vname in sorted(variables, key=str.lower):
        v = variables[vname] or {}
        out.append({"name": vname, "isSecret": bool(v.get("isSecret", False))})
    return out


def _authorized_for_pipelines_repo(ado: Any, defn: Dict[str, Any]) -> Dict[str, Any]:
    """Whether definition ``defn`` may use the PHR-Pipelines repo: True/False/"unknown"."""
    project_id = (defn.get("project") or {}).get("id")
    try:
        repo = ado.get_json(f"{ado.core}/git/repositories/{seg(PIPELINES_REPO)}")
        if not project_id or not repo.get("id"):
            return {"pipelines_repo_authorized": "unknown",
                    "note": "Could not determine the project or repository id."}
        resource = f"{project_id}.{repo['id']}"
        perms = ado.get_json(f"{ado.core}/pipelines/pipelinePermissions/repository/{seg(resource)}",
                             {"api-version": PIPELINE_PERMISSIONS_API_VERSION})
    except AdoError as e:
        if e.status in (400, 403, 404):
            return {"pipelines_repo_authorized": "unknown",
                    "note": f"Could not read pipeline permissions for {PIPELINES_REPO} (HTTP {e.status})."}
        raise
    if (perms.get("allPipelines") or {}).get("authorized") is True:
        return {"pipelines_repo_authorized": True}
    for p in perms.get("pipelines") or []:
        if p.get("id") == defn.get("id") and p.get("authorized") is True:
            return {"pipelines_repo_authorized": True}
    return {"pipelines_repo_authorized": False}


def show_ci(ado: Any, name: str, full: bool = False) -> Dict[str, Any]:
    """Summary of the CI build definition named ``name``. ValueError if none; lists them if several."""
    name = client_name(name)
    found = ado.get_paged(f"{ado.core}/build/definitions", {"name": name})
    matches = [d for d in found if str(d.get("name", "")).lower() == name.lower()]
    if not matches:
        raise ValueError(f"CI build definition {name} not found")
    if len(matches) > 1:
        listing = ", ".join(f"{d.get('id')} ({d.get('path', '')})" for d in matches)
        raise ValueError(f"{len(matches)} CI build definitions are named {name}: {listing}")
    try:
        defn = ado.get_json(f"{ado.core}/build/definitions/{seg(matches[0]['id'])}")
    except AdoError as e:
        if e.status == 404:
            raise ValueError(f"CI build definition {name} not found") from None
        raise
    repo = defn.get("repository") or {}
    process = defn.get("process") or {}
    queue = defn.get("queue") or {}
    out: Dict[str, Any] = {
        "id": defn.get("id"),
        "name": defn.get("name"),
        "path": defn.get("path"),
        "repository": {"name": repo.get("name"), "type": repo.get("type"),
                       "defaultBranch": repo.get("defaultBranch")},
        "process": {"type": process.get("type"), "yamlFilename": process.get("yamlFilename")},
        "queue": queue.get("name") or (queue.get("pool") or {}).get("name"),
        "triggers": _triggers(defn),
        "variables": _variables(defn),
    }
    out.update(_authorized_for_pipelines_repo(ado, defn))
    if full:
        out["raw"] = mask_definition(defn)
    return out
