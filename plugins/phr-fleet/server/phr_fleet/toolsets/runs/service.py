"""Read side of the runs toolset: list, show, poll and explain builds and releases.

Everything here only reads Azure DevOps (no MCP code). Free text that came from Azure DevOps
(names, descriptions, tags, branches, display names, approver names) goes through
``logs.scrub_lines`` before it is returned; release variables are never returned.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional, Set

from ...core.ado import AdoError
from ...core.naming import client_name
from ...core.settings import Settings
from . import logs, rest, verdict

WAIT_FOR_RELEASE_MINUTES = 10
MAX_TOP = 100
MAX_RELEASES_SEARCHED = 50
NO_RELEASE = "no release was created: check the CD trigger"
NON_MAIN_NOTE = "builds on branches other than main may not trigger a release"
LOG_WARNING = ("log_tail shows raw task log lines: release logs are known to print credentials. Lines are "
               "masked on a best-effort basis (known patterns and secret variable values), so some may "
               "still leak. Treat the output as sensitive and do not paste it elsewhere.")

_KINDS = ("ci", "release")
_BUILD_RESULTS = {r.lower(): r for r in ("succeeded", "failed", "canceled", "partiallySucceeded")}
_QUEUED = {"notstarted", "postponed"}
_RUNNING = {"inprogress", "cancelling"}


# ------------------------------------------------------------------- helpers
def _s(text: Any) -> str:
    """One free-text value from Azure DevOps with credentials masked and capped."""
    return logs.scrub_lines([str(text if text is not None else "")], set())[0]


def _opt(text: Any) -> Optional[str]:
    return None if text is None else _s(text)


def _person(obj: Any) -> Optional[str]:
    if isinstance(obj, Mapping):
        return _opt(obj.get("displayName"))     # never uniqueName: it is an e-mail address
    return None


def _id(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{what} must be a positive whole number, not {value!r}")
    return value


def _one_of(build_id: Any, release_id: Any) -> str:
    """Validate that exactly one id was given; return which (``build`` / ``release``)."""
    if (build_id is None) == (release_id is None):
        raise ValueError("give exactly one of build_id or release_id")
    if build_id is not None:
        _id(build_id, "build_id")
        return "build"
    _id(release_id, "release_id")
    return "release"


def _short_branch(ref: Any) -> Optional[str]:
    if not ref:
        return None
    ref = str(ref)
    return ref[len("refs/heads/"):] if ref.startswith("refs/heads/") else ref


def _commit(build: Mapping[str, Any]) -> Optional[str]:
    sha = build.get("sourceVersion")
    return str(sha)[:8] if sha else None


def _web(obj: Mapping[str, Any]) -> Optional[str]:
    return ((obj.get("_links") or {}).get("web") or {}).get("href")


def _parse_time(text: Any) -> Optional[datetime]:
    if not isinstance(text, str) or not text:
        return None
    try:
        t = datetime.fromisoformat(text.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _build_item(b: Mapping[str, Any]) -> Dict[str, Any]:
    return {"id": b.get("id"), "name": _opt(b.get("buildNumber")), "status": b.get("status"),
            "result": b.get("result"), "branch": _opt(_short_branch(b.get("sourceBranch"))),
            "commit": _commit(b), "tags": [_s(t) for t in b.get("tags") or []],
            "created": b.get("queueTime"), "finished": b.get("finishTime"),
            "requested_by": _person(b.get("requestedFor")) or _person(b.get("requestedBy")),
            "web": _web(b)}


def _release_item(r: Mapping[str, Any]) -> Dict[str, Any]:
    return {"id": r.get("id"), "name": _opt(r.get("name")), "status": r.get("status"),
            "description": _opt(r.get("description")), "created": r.get("createdOn"),
            "created_by": _person(r.get("createdBy")), "web": _web(r)}


def _release_definition_of(ado: Any, name: str) -> Optional[Dict[str, Any]]:
    d = rest.get_release_definition_by_name(ado, name)
    return d if d and d.get("id") else None


def _primary_build_id(release: Mapping[str, Any]) -> Optional[int]:
    """The id of the build the release's primary artifact came from, or None."""
    arts = [a for a in release.get("artifacts") or [] if isinstance(a, dict)]
    primary = next((a for a in arts if a.get("isPrimary")), None)
    if primary is None and len(arts) == 1:
        primary = arts[0]
    raw = (((primary or {}).get("definitionReference") or {}).get("version") or {}).get("id")
    try:
        value = int(str(raw))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _is_initiate(release: Mapping[str, Any], settings: Settings) -> bool:
    name = (release.get("releaseDefinition") or {}).get("name")
    return str(name or "").lower() == settings.initiate_release.lower()


def _verdict_of(ado: Any, settings: Settings, release: Dict[str, Any]) -> Dict[str, Any]:
    """The verdict of a release plus what it was judged from: ``{verdict, build_id, tags}``."""
    if _is_initiate(release, settings):
        return {"verdict": verdict.initiate_verdict(release), "build_id": None, "tags": None}
    build_id = _primary_build_id(release)
    tags: Optional[List[str]] = None
    if build_id is not None:
        try:
            tags = list(rest.get_build_tags(ado, build_id))
        except AdoError as e:
            if e.status != 404:
                raise
    if tags is None:
        v = verdict.Verdict(verdict.UNKNOWN, verdict.expected_stages(release, set()),
                            "the build this release came from cannot be found, so its tags are unknown")
        return {"verdict": v, "build_id": build_id, "tags": None}
    return {"verdict": verdict.release_verdict(release, set(tags)), "build_id": build_id, "tags": tags}


# ------------------------------------------------------------------- run_list
def run_list(ado: Any, settings: Settings, client: Optional[str] = None, definition: Optional[str] = None,
             kind: str = "ci", top: int = 10, status: Optional[str] = None) -> Dict[str, Any]:
    """Recent builds (``kind="ci"``) or releases (``kind="release"``), newest first."""
    if (client is None) == (definition is None):
        raise ValueError("give exactly one of client or definition")
    if kind not in _KINDS:
        raise ValueError(f"kind must be 'ci' or 'release', not {kind!r}")
    if isinstance(top, bool) or not isinstance(top, int) or not 1 <= top <= MAX_TOP:
        raise ValueError(f"top must be a whole number from 1 to {MAX_TOP}, not {top!r}")
    name = client_name(client) if client is not None else str(definition).strip()
    if not name:
        raise ValueError("definition must not be empty")
    want = (status or "").strip().lower() or None
    if kind == "ci":
        d = rest.get_build_definition_by_name(ado, name)
        if not d or not d.get("id"):
            raise ValueError(f"there is no CI build definition named {name}")
        by_result = want in _BUILD_RESULTS      # a result is filtered by Azure DevOps
        builds = rest.list_builds(ado, int(d["id"]), top=top, result=_BUILD_RESULTS[want] if by_result else None)
        if want and not by_result:              # a status such as inProgress: filter what was read
            builds = [b for b in builds if str(b.get("status") or "").lower() == want]
        runs = [_build_item(b) for b in builds]
    else:
        d = _release_definition_of(ado, name)
        if d is None:
            raise ValueError(f"there is no release definition named {name}")
        releases = rest.list_releases(ado, int(d["id"]), top=top)
        if want:
            releases = [r for r in releases if str(r.get("status") or "").lower() == want]
        runs = [_release_item(r) for r in releases]
    return {"definition": name, "kind": kind, "count": len(runs), "runs": runs}


# ------------------------------------------------------------------- run_show
def _timeline_summary(timeline: Mapping[str, Any]) -> Dict[str, Any]:
    counts: Dict[str, Dict[str, int]] = {}
    stages: List[Dict[str, Any]] = []
    for r in (timeline or {}).get("records") or []:
        if not isinstance(r, dict):
            continue
        outcome = str(r.get("result") or r.get("state") or "unknown")
        per_type = counts.setdefault(str(r.get("type")), {})
        per_type[outcome] = per_type.get(outcome, 0) + 1
        if r.get("type") == "Stage":
            stages.append({"name": _opt(r.get("name")), "state": r.get("state"), "result": r.get("result")})
    return {"counts": counts, "stages": stages}


def _build_show(ado: Any, build_id: int) -> Dict[str, Any]:
    build = rest.get_build(ado, build_id) or {}
    tags = [_s(t) for t in rest.get_build_tags(ado, build_id)]
    timeline = _timeline_summary(rest.get_build_timeline(ado, build_id))
    releases: List[Dict[str, Any]] = []
    name = (build.get("definition") or {}).get("name")
    d = _release_definition_of(ado, name) if name else None
    if d is not None:
        releases = [_release_item(r) for r in
                    rest.list_releases(ado, int(d["id"]), top=5, artifact_version_id=build_id)]
    out = _build_item(build)
    out.update({"build_id": build_id, "definition": _opt(name), "tags": tags,
                "started": build.get("startTime"), "finished": build.get("finishTime"),
                "timeline": timeline, "releases": releases})
    return out


def _stage_item(view: verdict.StageView, env: Mapping[str, Any]) -> Dict[str, Any]:
    steps = [s for s in env.get("deploySteps") or [] if isinstance(s, dict)]
    last = max(steps, key=lambda s: s.get("attempt") if isinstance(s.get("attempt"), int) else 0,
               default={})
    pending = []
    for block in ("preDeployApprovals", "postDeployApprovals"):
        for a in env.get(block) or []:
            if isinstance(a, dict) and str(a.get("status") or "").lower() == "pending":
                pending.append(_person(a.get("approver")) or "unknown approver")
    return {"name": _s(view.name), "status": view.status, "attempt": view.attempt,
            "expected": view.expected, "reason": _s(view.reason),
            "waiting_for_approval": view.waiting_for_approval, "pending_approvals": pending,
            "started": last.get("queuedOn"), "last_modified": last.get("lastModifiedOn")}


def _verdict_dict(v: verdict.Verdict) -> Dict[str, Any]:
    return {"state": v.state, "detail": _s(v.detail)}


def _release_show(ado: Any, settings: Settings, release_id: int) -> Dict[str, Any]:
    release = rest.get_release(ado, release_id) or {}
    judged = _verdict_of(ado, settings, release)
    v = judged["verdict"]
    envs = {int(e.get("id") or 0): e for e in release.get("environments") or [] if isinstance(e, dict)}
    return {"release_id": release_id, "name": _opt(release.get("name")), "status": release.get("status"),
            "definition": _opt((release.get("releaseDefinition") or {}).get("name")),
            "description": _opt(release.get("description")), "created": release.get("createdOn"),
            "created_by": _person(release.get("createdBy")), "web": _web(release),
            "build_id": judged["build_id"],
            "build_tags": None if judged["tags"] is None else [_s(t) for t in judged["tags"]],
            "stages": [_stage_item(s, envs.get(s.env_id, {})) for s in v.stages],
            "verdict": _verdict_dict(v)}


def run_show(ado: Any, settings: Settings, build_id: Optional[int] = None,
             release_id: Optional[int] = None) -> Dict[str, Any]:
    """One build or one release in full (no release variables)."""
    if _one_of(build_id, release_id) == "build":
        return _build_show(ado, build_id)
    return _release_show(ado, settings, release_id)


# ----------------------------------------------------------------- run_status
def _is_client_name(name: Any) -> bool:
    try:
        return client_name(str(name)) == name
    except ValueError:
        return False


def _automatic_release(ado: Any, definition_id: int, build_id: int) -> Optional[int]:
    """The oldest release of the definition whose primary artifact is this build, or None.
    A later manual release from the same build never replaces the automatic one."""
    listed = rest.list_releases(ado, definition_id, top=MAX_RELEASES_SEARCHED, artifact_version_id=build_id)
    for item in sorted((r for r in listed if r.get("id")), key=lambda r: int(r["id"])):
        release = rest.get_release(ado, int(item["id"])) or {}
        if _primary_build_id(release) == build_id and any(
                isinstance(a, dict) and a.get("isPrimary") for a in release.get("artifacts") or []):
            return int(item["id"])
    return None


def _branch_note(build: Dict[str, Any]) -> str:
    """``"; builds on branches other than main ..."`` for a build not on main, else ``""``."""
    branch = str(build.get("sourceBranch") or "")
    return "" if branch in ("refs/heads/main", "main") else f"; {NON_MAIN_NOTE} (this build is on " \
        f"{branch[len('refs/heads/'):] if branch.startswith('refs/heads/') else branch or 'an unknown branch'})"


def _build_status(ado: Any, build_id: int, now: Optional[datetime]) -> Dict[str, Any]:
    build = rest.get_build(ado, build_id) or {}
    status = str(build.get("status") or "").lower()
    result = str(build.get("result") or "").lower()
    if status in _QUEUED:
        return {"state": "queued", "detail": "the build is waiting to start"}
    if status in _RUNNING or status != "completed":
        return {"state": "running", "detail": f"the build is {build.get('status') or 'in progress'}"}
    if result == "failed":
        return {"state": "failed", "detail": "the build failed: run_explain shows why"}
    if result == "canceled":
        return {"state": "canceled", "detail": "the build was canceled"}
    partial = result == "partiallysucceeded"
    if not partial and result != "succeeded":
        return {"state": "failed", "detail": f"the build finished with result {build.get('result')!r}"}
    ok = "partially_succeeded" if partial else "succeeded"
    what = "partially succeeded: run_explain shows what failed" if partial else "succeeded"
    name = (build.get("definition") or {}).get("name")
    d = _release_definition_of(ado, name) if name else None
    if d is None:
        if _is_client_name(name):
            return {"state": ok if partial else "failed",
                    "detail": f"no release definition {name}: nothing deploys this build"}
        return {"state": ok, "detail": f"no release definition named {name}: no release expected"}
    rid = _automatic_release(ado, int(d["id"]), build_id)
    if rid is not None:
        return {"state": ok, "release_id": rid,
                "detail": f"the build {what}; release {rid} was created: poll it with "
                          f"run_status(release_id={rid})"}
    if partial:
        return {"state": ok, "detail": f"the build {what}; no release was created from it"}
    now = now or datetime.now(timezone.utc)
    finished = (_parse_time(build.get("finishTime")) or _parse_time(build.get("startTime"))
                or _parse_time(build.get("queueTime")))
    if finished is None:
        return {"state": "failed", "detail": f"{NO_RELEASE} (finish time unknown, so the wait for "
                                             f"a release cannot be timed){_branch_note(build)}"}
    if now - finished >= timedelta(minutes=WAIT_FOR_RELEASE_MINUTES):
        return {"state": "failed", "detail": NO_RELEASE + _branch_note(build)}
    return {"state": "waiting_for_release",
            "detail": f"the build succeeded; waiting for its release (up to {WAIT_FOR_RELEASE_MINUTES} minutes "
                      "after the build finished)"}


def _release_status(ado: Any, settings: Settings, release_id: int) -> Dict[str, Any]:
    release = rest.get_release(ado, release_id) or {}
    if str(release.get("status") or "").lower() == "abandoned":
        return {"state": "canceled", "release_id": release_id, "detail": "the release was abandoned"}
    v = _verdict_of(ado, settings, release)["verdict"]
    return {"state": v.state, "verdict": v.state, "release_id": release_id, "detail": _s(v.detail)}


def run_status(ado: Any, settings: Settings, build_id: Optional[int] = None,
               release_id: Optional[int] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The short form for polling: ``{"state", "verdict"?, "release_id"?, "detail"}``."""
    if _one_of(build_id, release_id) == "build":
        return _build_status(ado, build_id, now)
    return _release_status(ado, settings, release_id)


# ---------------------------------------------------------------- run_explain
def run_explain(ado: Any, settings: Settings, build_id: Optional[int] = None,
                release_id: Optional[int] = None, stage: Optional[str] = None,
                log_tail: bool = False) -> Dict[str, Any]:
    """Why a build or release failed (issues; scrubbed log tails with ``log_tail``)."""
    which = _one_of(build_id, release_id)
    if which == "build":
        if stage is not None:
            raise ValueError("stage applies to a release only; leave it out for a build")
        out = logs.explain_build(ado, build_id, log_tail=log_tail)
    else:
        out = logs.explain_release(ado, release_id, stage=stage, log_tail=log_tail)
    out = dict(out)
    if log_tail:
        out["warning"] = LOG_WARNING
    return out
