"""Repos read service: pure functions over an ADO-client-like object."""
from __future__ import annotations

from typing import Any, Dict
from urllib.parse import quote

from ...core.ado import AdoError
from ...core.diff import masked
from ...core.naming import client_name

DEFAULT_BRANCH = "main"


def show_repo(ado: Any, name: str, full: bool = False) -> Dict[str, Any]:
    """Summary of client repo ``name`` (``RIL``/``PHR-RIL``). Raises ValueError if not found."""
    name = client_name(name)
    try:
        repo = ado.get_json(f"{ado.core}/git/repositories/{quote(name, safe='')}")
    except AdoError as e:
        if e.status == 404:
            raise ValueError(f"Repository {name} not found") from None
        raise
    repo_id = repo.get("id")
    disabled = bool(repo.get("isDisabled", False))
    branches: list = []
    if not disabled:
        refs = ado.get_paged(f"{ado.core}/git/repositories/{repo_id}/refs", {"filter": "heads/"})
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
        "branches": branches,
        "has_main": DEFAULT_BRANCH in branches,
    }
    if disabled:
        out["branches_note"] = "repository is disabled"
        out["has_main"] = None
    if full:
        out["raw"] = masked(repo)
    return out
