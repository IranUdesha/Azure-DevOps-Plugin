"""Repos read service: pure functions over an ADO-client-like object."""
from __future__ import annotations

from typing import Any, Dict

from ...core.ado import AdoError, seg
from ...core.diff import masked
from ...core.naming import client_name

DEFAULT_BRANCH = "main"
MAX_BRANCHES = 200


def show_repo(ado: Any, name: str, full: bool = False) -> Dict[str, Any]:
    """Summary of client repo ``name`` (``RIL``/``PHR-RIL``). Raises ValueError if not found.

    ``branches`` is capped at MAX_BRANCHES (``truncated`` says so); ``has_main`` is
    computed from the full list, and is None (null) when the repo is disabled
    (its refs cannot be read).
    """
    name = client_name(name)
    try:
        repo = ado.get_json(f"{ado.core}/git/repositories/{seg(name)}")
    except AdoError as e:
        if e.status == 404:
            raise ValueError(f"Repository {name} not found") from None
        raise
    repo_id = repo.get("id")
    disabled = bool(repo.get("isDisabled", False))
    branches: list = []
    if not disabled:
        refs = ado.get_paged(f"{ado.core}/git/repositories/{seg(repo_id)}/refs", {"filter": "heads/"})
        prefix = "refs/heads/"
        branches = sorted(r["name"][len(prefix):] for r in refs
                          if str(r.get("name", "")).startswith(prefix))
    out: Dict[str, Any] = {
        "id": repo_id,
        "name": repo.get("name", name),
        "defaultBranch": repo.get("defaultBranch"),
        "size": repo.get("size"),
        "isDisabled": disabled,
        "webUrl": repo.get("webUrl"),
        "branches": branches[:MAX_BRANCHES],
        "has_main": DEFAULT_BRANCH in branches,
    }
    if len(branches) > MAX_BRANCHES:
        out["truncated"] = {"shown": MAX_BRANCHES, "total": len(branches)}
    if disabled:
        out["branches_note"] = "repository is disabled"
        out["has_main"] = None
    if full:
        out["raw"] = masked(repo)
    return out
