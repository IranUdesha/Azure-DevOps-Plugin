"""Whole-client inspection: one call that composes the read services.

Read-only. Each section is built independently, so one failing section
(missing scope, not found) does not hide the others.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List

from ...core.ado import AdoError
from ...core.naming import client_code, client_name
from ...core.redact import scrub
from ..pipelines import service as pipelines
from ..policies import service as policies
from ..release import read as release
from ..repos import service as repos
from ..runs import initiate
from ..runs import service as runs
from ..security import service as security

STANDARDS_NOTE = "not yet defined (Phase 4)"
_MAX_ERROR = 300


def _section(fn: Callable[[], Dict[str, Any]], name: str, warnings: List[str]) -> Dict[str, Any]:
    try:
        return fn()
    except AdoError as e:
        if e.status in (401, 403, 203):
            warnings.append(f"{name}: HTTP {e.status} (missing scope?)")
        return {"error": scrub(str(e) or type(e).__name__, cap=_MAX_ERROR)}
    except Exception as e:  # noqa: BLE001 - one section must not sink the others
        return {"error": scrub(str(e) or type(e).__name__, cap=_MAX_ERROR)}


def _last_run(fn: Callable[[], Any], name: str, warnings: List[str]) -> Any:
    """One part of ``last_runs``. A failure is a note in ``warnings`` and ``None``: the inspect
    result must never fail, or lose its other sections, because runs could not be read."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - runs are an extra; any failure is only a note
        hint = f"HTTP {e.status} (missing scope?): " if isinstance(e, AdoError) and e.status in (401, 403, 203) else ""
        warnings.append(f"last_runs.{name}: {hint}{scrub(str(e) or type(e).__name__, cap=_MAX_ERROR)}")
        return None


def _last_runs(ado: Any, settings: Any, name: str, warnings: List[str]) -> Dict[str, Any]:
    """Latest CI build, latest release and Onboarding release state. Ids and states only: no free text."""
    def latest(kind: str) -> Any:
        runs_ = runs.run_list(ado, settings, client=name, kind=kind, top=1)["runs"]
        return runs_[0] if runs_ else None

    def ci() -> Any:
        b = latest("ci")
        return None if b is None else {"id": b.get("id"), "result": b.get("result"),
                                       "finished": b.get("finished")}

    def release_() -> Any:
        r = latest("release")
        return None if r is None else {"id": r.get("id"), "status": r.get("status")}

    def initiate_() -> Any:
        h = initiate.history(ado, settings, client_code(name).lower())
        return {"release_id": h.latest_release_id, "dab_init_succeeded": h.dab_init_succeeded} if h.found else None

    return {"ci": _last_run(ci, "ci", warnings), "release": _last_run(release_, "release", warnings),
            "client_initiate": _last_run(initiate_, "client_initiate", warnings)}


def inspect_client(ado: Any, settings: Any, client: str) -> Dict[str, Any]:
    """Facts about a client plus the release diff against the release template. No pass/fail."""
    name = client_name(client)  # ValueError for an invalid client: nothing to inspect
    warnings: List[str] = []
    out: Dict[str, Any] = {"client": name, "standards": STANDARDS_NOTE}
    out["repo"] = _section(lambda: repos.show_repo(ado, name), "repo", warnings)
    out["ci"] = _section(lambda: pipelines.show_ci(ado, name), "ci", warnings)
    out["policies"] = _section(lambda: policies.show_policies(ado, name), "policies", warnings)
    out["groups"] = _section(lambda: security.show_groups(ado, name), "groups", warnings)
    out["release"] = _section(lambda: release.show_definition(ado, name), "release", warnings)
    out["release_diff"] = _section(
        lambda: release.diff_definition(ado, name, settings.release_template), "release_diff", warnings)
    out["last_runs"] = _last_runs(ado, settings, name, warnings)
    out["warnings"] = warnings
    return out
