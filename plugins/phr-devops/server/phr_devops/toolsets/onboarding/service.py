"""Whole-client inspection: one call that composes the read services.

Read-only. Each section is built independently, so one failing section
(missing scope, not found) does not hide the others.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Dict, List

from ...core.ado import AdoError
from ...core.naming import client_name
from ..pipelines import service as pipelines
from ..policies import service as policies
from ..release import read as release
from ..repos import service as repos
from ..security import service as security

STANDARDS_NOTE = "not yet defined (Phase 4)"
_MAX_ERROR = 300


def _safe_message(exc: BaseException) -> str:
    text = str(exc) or exc.__class__.__name__
    pat = os.environ.get("ADO_PAT", "")
    if pat:
        text = text.replace(pat, "***")
    return text[:_MAX_ERROR]


def _section(fn: Callable[[], Dict[str, Any]], name: str, warnings: List[str]) -> Dict[str, Any]:
    try:
        return fn()
    except AdoError as e:
        if e.status in (401, 403, 203):
            warnings.append(f"{name}: HTTP {e.status} (missing scope?)")
        return {"error": _safe_message(e)}
    except Exception as e:  # noqa: BLE001 - one section must not sink the others
        return {"error": _safe_message(e)}


def inspect_client(ado: Any, settings: Any, client: str) -> Dict[str, Any]:
    """Facts about a client plus the release diff against the template. No pass/fail."""
    name = client_name(client)  # ValueError for an invalid client: nothing to inspect
    warnings: List[str] = []
    out: Dict[str, Any] = {"client": name, "standards": STANDARDS_NOTE}
    out["repo"] = _section(lambda: repos.show_repo(ado, name), "repo", warnings)
    out["ci"] = _section(lambda: pipelines.show_ci(ado, name), "ci", warnings)
    out["policies"] = _section(lambda: policies.show_policies(ado, name), "policies", warnings)
    out["groups"] = _section(lambda: security.show_groups(ado, name), "groups", warnings)
    out["release"] = _section(lambda: release.show_definition(ado, name), "release", warnings)
    out["release_diff"] = _section(
        lambda: release.diff_definition(ado, name, settings.template), "release_diff", warnings)
    out["warnings"] = warnings
    return out
