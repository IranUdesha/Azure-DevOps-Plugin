"""REST helpers for builds and classic releases (runs toolset). No MCP code, no policy.

Reads return parsed JSON (or log lines); the four writes (``queue_build``,
``add_build_tag``, ``create_release``, ``redeploy_stage``) are called only from the
ensurers inside apply, after the write guard. POST and PATCH are never retried (see
``AdoClient``); ``add_build_tag`` is a PUT and may be, which is safe (idempotent).

REST (learn.microsoft.com, azure-devops-rest-7.1):

* Build definitions - List: ``GET {core}/build/definitions?name=`` (7.1). The ``name``
  filter may be a prefix or wildcard match, so we compare names exactly, case-insensitively.
* Release definitions - List: ``GET {rm}/definitions?searchText=&isExactNameMatch=true`` (7.1).
* Builds - List: ``GET {core}/build/builds?definitions=&branchName=&tagFilters=&resultFilter=
  &$top=&queryOrder=queueTimeDescending`` (7.1); ``tagFilters`` is comma separated.
* Builds - Get, Get Build Tags (``.../builds/{id}/tags``, ``{count, value: [str]}``),
  Timeline - Get (``.../builds/{id}/timeline``): 7.1.
* Builds - Get Build Log: ``GET {core}/build/builds/{id}/logs/{logId}`` (7.1). The body
  is documented as text lines, or as JSON ``{count, value: [lines]}`` when the request says
  JSON, and the client's Accept header says JSON; the helper accepts both (LIVE CHECK).
* Builds - Queue: ``POST {core}/build/builds``, body ``{"definition": {"id"},
  "sourceBranch"}`` (7.1).
* Tags - Add Build Tag: ``PUT {core}/build/builds/{id}/tags/{tag}`` (7.1).
* Releases - List: ``GET {rm}/releases?definitionId=&artifactVersionId=&$top=&queryOrder=
  descending`` (7.1). The continuation token for ``top=None`` (every page) is followed through
  ``x-ms-continuationtoken``; paging on the releases list is NOT DOCUMENTED (LIVE CHECK).
* Releases - Get: ``GET {rm}/releases/{id}`` (7.1).
* Releases - Get Task Log: ``GET {rm}/releases/{id}/environments/{envId}/deployPhases/
  {phaseId}/tasks/{taskId}/logs`` (7.1), plain text; with Accept JSON the body shape is
  NOT DOCUMENTED (LIVE CHECK, handled like the build log).
* Releases - Create: ``POST {rm}/releases`` (7.1), body ``definitionId``, ``description``,
  ``reason``, ``isDraft``, ``artifacts`` (``alias`` + ``instanceReference``) and
  ``variables`` (``{"name": {"value"}}``). What happens to artifacts left out (default
  version) is NOT DOCUMENTED (LIVE CHECK).
* Release environments - Update: ``PATCH {rm}/releases/{id}/environments/{envId}``,
  api-version ``7.1-preview.7``, body ``{"status": "inProgress", "comment"}``. Redeploying
  a stage this way is NOT DOCUMENTED (LIVE CHECK).
* Deployment Groups - Targets - List: ``GET {core}/distributedtask/deploymentgroups/{id}/
  targets?tags=`` (7.1); ``tags`` is comma separated.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from ...core.ado import seg

# PATCH on a release environment exists only as a preview at 7.1.
RELEASE_ENVIRONMENT_API_VERSION = "7.1-preview.7"


# --------------------------------------------------------------------- reads
def get_build_definition_by_name(ado, name: str) -> Optional[Dict[str, Any]]:
    """The CI build definition named ``name`` (exact, case-insensitive) or None."""
    r = ado.get_json(f"{ado.core}/build/definitions", {"name": name})
    return _exact(r.get("value") or [], name)


def list_builds(ado, definition_id: int, *, branch: Optional[str] = None, top: int = 10,
                tag: Optional[str] = None, result: Optional[str] = None) -> List[Dict[str, Any]]:
    """Builds of a definition, newest queued first (at most ``top``)."""
    params: Dict[str, Any] = {"definitions": definition_id, "$top": top,
                              "queryOrder": "queueTimeDescending"}
    if branch:
        params["branchName"] = f"refs/heads/{branch}"
    if tag:
        params["tagFilters"] = tag
    if result:
        params["resultFilter"] = result
    return ado.get_json(f"{ado.core}/build/builds", params).get("value") or []


def get_build(ado, build_id: int) -> Dict[str, Any]:
    return ado.get_json(f"{ado.core}/build/builds/{seg(build_id)}")


def get_build_tags(ado, build_id: int) -> List[str]:
    return ado.get_json(f"{ado.core}/build/builds/{seg(build_id)}/tags").get("value") or []


def get_build_timeline(ado, build_id: int) -> Dict[str, Any]:
    return ado.get_json(f"{ado.core}/build/builds/{seg(build_id)}/timeline")


def get_build_log_lines(ado, build_id: int, log_id: int, *, tail: int) -> List[str]:
    """The last ``tail`` lines of one build log."""
    raw = ado.get_bytes(f"{ado.core}/build/builds/{seg(build_id)}/logs/{seg(log_id)}")
    return _tail(_log_lines(raw), tail)


def get_release_definition_by_name(ado, name: str) -> Optional[Dict[str, Any]]:
    """The release definition named ``name`` (exact, case-insensitive) or None."""
    r = ado.get_json(f"{ado.rm}/definitions", {"searchText": name, "isExactNameMatch": "true"})
    return _exact(r.get("value") or [], name)


def list_releases(ado, definition_id: int, *, top: Optional[int] = 10,
                  artifact_version_id: Optional[int] = None) -> List[Dict[str, Any]]:
    """Releases of a definition, newest first; ``top=None`` reads every page."""
    params: Dict[str, Any] = {"definitionId": definition_id, "queryOrder": "descending"}
    if artifact_version_id is not None:
        params["artifactVersionId"] = artifact_version_id
    if top is None:
        return ado.get_paged(f"{ado.rm}/releases", params)
    params["$top"] = top
    return ado.get_json(f"{ado.rm}/releases", params).get("value") or []


def get_release(ado, release_id: int) -> Dict[str, Any]:
    return ado.get_json(f"{ado.rm}/releases/{seg(release_id)}")


def get_release_task_log_lines(ado, release_id: int, env_id: int, phase_id: int,
                               task_id: int, *, tail: int) -> List[str]:
    """The last ``tail`` lines of one release task log."""
    raw = ado.get_bytes(f"{ado.rm}/releases/{seg(release_id)}/environments/{seg(env_id)}"
                        f"/deployPhases/{seg(phase_id)}/tasks/{seg(task_id)}/logs")
    return _tail(_log_lines(raw), tail)


def list_deployment_targets(ado, group_id: int, *, tags: List[str]) -> List[Dict[str, Any]]:
    """Targets of a deployment group that carry the given tags."""
    r = ado.get_json(f"{ado.core}/distributedtask/deploymentgroups/{seg(group_id)}/targets",
                     {"tags": ",".join(tags)})
    return r.get("value") or []


# -------------------------------------------------------------------- writes
def queue_build(ado, definition_id: int, branch: str) -> Dict[str, Any]:
    """WRITE: queue a build of ``definition_id`` on ``refs/heads/<branch>``. Not retried."""
    return ado.post_json(f"{ado.core}/build/builds",
                         {"definition": {"id": definition_id},
                          "sourceBranch": f"refs/heads/{branch}"})


def add_build_tag(ado, build_id: int, tag: str) -> None:
    """WRITE: add ``tag`` to a build (idempotent PUT)."""
    ado.put_json(f"{ado.core}/build/builds/{seg(build_id)}/tags/{seg(tag)}", None)


def create_release(ado, definition_id: int, *, description: str,
                   artifacts: Optional[List[Dict[str, Any]]] = None,
                   variables: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """WRITE: create (and start) a release. Not retried."""
    body: Dict[str, Any] = {"definitionId": definition_id, "description": description,
                            "reason": "manual", "isDraft": False}
    if artifacts:
        body["artifacts"] = artifacts
    if variables:
        body["variables"] = {k: {"value": v} for k, v in variables.items()}
    return ado.post_json(f"{ado.rm}/releases", body)


def redeploy_stage(ado, release_id: int, env_id: int, comment: str) -> Dict[str, Any]:
    """WRITE: start a release stage (environment) again. Not retried."""
    return ado.patch_json(f"{ado.rm}/releases/{seg(release_id)}/environments/{seg(env_id)}",
                          {"status": "inProgress", "comment": comment},
                          {"api-version": RELEASE_ENVIRONMENT_API_VERSION})


# ------------------------------------------------------------------- helpers
def _exact(items: List[Dict[str, Any]], name: str) -> Optional[Dict[str, Any]]:
    want = name.lower()
    return next((d for d in items if str(d.get("name", "")).lower() == want), None)


def _log_lines(raw: bytes) -> List[str]:
    """Lines of a log body, which is plain text or JSON ``{count, value: [lines]}``."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
    if text.lstrip().startswith("{"):
        try:
            body = json.loads(text)
        except ValueError:
            body = None
        if isinstance(body, dict) and isinstance(body.get("value"), list):
            return [str(x) for x in body["value"]]
    return text.splitlines()


def _tail(lines: List[str], n: int) -> List[str]:
    return lines[-n:] if n > 0 else []
