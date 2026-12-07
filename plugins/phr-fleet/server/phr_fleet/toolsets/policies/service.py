"""Read-only branch policy summaries (pure functions over an ADO-client-like object).

Uses ``GET {project}/_apis/git/policy/configurations?repositoryId=&refName=``
(api-version 7.1, scope vso.code), which returns the configurations that apply to
that branch of that repo; paging follows the ``x-ms-continuationtoken`` header.
The response shape is unverified until a live check, so the scope is also
checked client-side (``_applies``).
"""
from __future__ import annotations

from typing import Any, Dict, List

from ...core.ado import AdoError, seg
from ...core.naming import client_name

MAX_POLICIES = 100

_KEYS_BY_TYPE: Dict[str, List[str]] = {
    "Minimum number of reviewers": [
        "minimumApproverCount", "creatorVoteCounts", "resetOnSourcePush",
        "resetRejectionsOnSourcePush", "allowDownvotes", "requireVoteOnLastIteration",
        "blockLastPusherVote"],
    "Require a merge strategy": [
        "allowSquash", "allowNoFastForward", "allowRebase", "allowRebaseMerge",
        "useSquashMerge"],
    "Build": [
        "buildDefinitionId", "displayName", "validDuration", "queueOnSourceUpdateOnly",
        "manualQueueOnly", "filenamePatterns"],
    "Required reviewers": [
        "requiredReviewerIds", "minimumApproverCount", "message", "filenamePatterns"],
}


def _settings_summary(type_name: str, settings: Dict[str, Any]) -> Dict[str, Any]:
    keys = _KEYS_BY_TYPE.get(type_name)
    if keys is None:  # Comment requirements, Work item linking, unknown types: raw minus scope
        return {k: v for k, v in settings.items() if k != "scope"}
    return {k: settings[k] for k in keys if k in settings}


def _scope_summary(settings: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [{"refName": s.get("refName"), "matchKind": s.get("matchKind"),
             "repositoryId": s.get("repositoryId")} for s in settings.get("scope") or []]


def _applies(config: Dict[str, Any], repo_id: str, ref_name: str) -> bool:
    """Client-side safety net: does ``config`` apply to ``ref_name`` in ``repo_id``?

    Kept when it has no scope entries (project-wide), or when one scope entry has a
    ``repositoryId`` equal to the repo (or null) and a ``refName`` that matches:
    exact (``matchKind`` Exact), prefix (Prefix), or missing (repo-wide). An unknown
    ``matchKind`` (e.g. DefaultBranch) is kept: the server already filtered by ref.
    Comparisons ignore case (Azure Repos ref names are case-insensitive).
    """
    scopes = (config.get("settings") or {}).get("scope") or []
    if not scopes:
        return True
    ref = ref_name.lower()
    for sc in scopes:
        if not isinstance(sc, dict):
            continue
        rid = sc.get("repositoryId")
        if rid is not None and str(rid).lower() != str(repo_id).lower():
            continue
        rn = sc.get("refName")
        if rn is None:
            return True
        kind = str(sc.get("matchKind") or "exact").lower()
        if kind == "exact":
            if str(rn).lower() == ref:
                return True
        elif kind == "prefix":
            if ref.startswith(str(rn).lower()):
                return True
        else:
            return True
    return False


def show_policies(ado, repo: str, branch: str = "main") -> Dict[str, Any]:
    """Policies that apply to ``repo`` on ``branch`` (read-only)."""
    name = client_name(repo)
    branch = (branch or "main").strip()
    if branch.startswith("refs/heads/"):
        branch = branch[len("refs/heads/"):]
    if not branch:
        raise ValueError("branch must not be empty")
    try:
        repo_obj = ado.get_json(f"{ado.core}/git/repositories/{seg(name)}")
    except AdoError as e:
        if e.status == 404:
            raise ValueError(f"Repository {name} not found") from None
        raise
    repo_id = repo_obj.get("id")
    if not repo_id:
        raise ValueError(f"Repository {name} not found")
    ref_name = f"refs/heads/{branch}"
    configs = ado.get_paged(f"{ado.core}/git/policy/configurations",
                            {"repositoryId": repo_id, "refName": ref_name})
    configs = [c for c in configs if isinstance(c, dict) and _applies(c, repo_id, ref_name)]
    policies = []
    for c in configs[:MAX_POLICIES]:
        t = c.get("type") or {}
        type_name = t.get("displayName") or t.get("id") or "unknown"
        settings = c.get("settings") or {}
        policies.append({
            "id": c.get("id"),
            "type": type_name,
            "isEnabled": c.get("isEnabled"),
            "isBlocking": c.get("isBlocking"),
            "scope": _scope_summary(settings),
            "settings": _settings_summary(type_name, settings),
        })
    out: Dict[str, Any] = {"repo": name, "repositoryId": repo_id,
                           "branch": ref_name, "count": len(policies),
                           "policies": policies}
    if len(configs) > MAX_POLICIES:
        out["truncated"] = True
    return out
