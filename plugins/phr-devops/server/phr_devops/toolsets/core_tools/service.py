"""Core toolset service: ``whoami`` (identity and PAT scope probes). Read-only.

Every probe is a cheap read. The one POST, ``_apis/security/permissionevaluationbatch``,
only evaluates the caller's own permissions and changes nothing. Each probe catches
its own error and reports ``ok``, ``missing`` (401/203/403) or ``error``. The PAT is
never part of the output.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional
from urllib.parse import quote

import requests

from ...core.ado import AdoError

# Git Repositories security namespace and its CreateRepository bit. Verified against
# learn.microsoft.com: namespace-reference (id, token format) and the REST 7.1
# Security Namespaces - Query sample (bit 256 = "CreateRepository").
GIT_NAMESPACE_ID = "2e9eb7ed-3c0a-47d4-87c1-0ffdd275fd87"
GIT_CREATE_REPOSITORY_BIT = 256
GIT_PROJECT_TOKEN = "repoV2/{project_id}"

# Graph Groups - List exists only as 7.1-preview.1 (learn.microsoft.com).
GRAPH_API_VERSION = "7.1-preview.1"
# connectionData is not in the public REST reference: path, api-version and response
# shape (authenticatedUser.id / providerDisplayName / properties.Account) are
# UNVERIFIED until a live check.
CONNECTION_DATA_PATH = "connectionData"
CONNECTION_DATA_API_VERSION = "7.1-preview"  # UNVERIFIED until live check

MISSING_STATUSES = (401, 203, 403)


def _probe(fn: Callable[[], Any]) -> tuple[Dict[str, Any], Any]:
    """Run one read; return (status dict, body or None). Never raises for API errors."""
    try:
        return {"status": "ok"}, fn()
    except AdoError as e:
        status = "missing" if e.status in MISSING_STATUSES else "error"
        return {"status": status, "http": e.status}, None
    except requests.RequestException as e:
        return {"status": "error", "error": type(e).__name__}, None


def _account(user: Dict[str, Any]) -> Optional[str]:
    acct = (user.get("properties") or {}).get("Account")
    if isinstance(acct, dict):
        acct = acct.get("$value")
    return acct if isinstance(acct, str) and acct else None


def whoami(ado: Any, settings: Any) -> Dict[str, Any]:
    """Who the PAT belongs to and which scopes it has. Read-only."""
    scopes: Dict[str, Dict[str, Any]] = {}

    # identity
    st, cd = _probe(lambda: ado.get_json(f"{ado.org_api}/{CONNECTION_DATA_PATH}",
                                         {"api-version": CONNECTION_DATA_API_VERSION}))
    user: Dict[str, Any] = dict(st)
    display_name: Optional[str] = None
    if cd is not None:
        au = cd.get("authenticatedUser") or {}
        display_name = au.get("providerDisplayName")
        user.update({"id": au.get("id"), "name": display_name})
        acct = _account(au)
        if acct:
            user["account"] = acct

    # scope probes (cheap reads)
    scopes["code"], _ = _probe(lambda: ado.get_json(f"{ado.core}/git/repositories"))
    scopes["build"], _ = _probe(lambda: ado.get_json(f"{ado.core}/build/definitions", {"$top": 1}))
    scopes["release"], _ = _probe(lambda: ado.get_json(f"{ado.rm}/definitions", {"$top": 1}))
    scopes["graph"], _ = _probe(lambda: ado.get_json(f"{ado.vssps}/graph/groups",
                                                     {"api-version": GRAPH_API_VERSION}))
    if display_name:
        scopes["identity"], _ = _probe(lambda: ado.get_json(
            f"{ado.vssps}/identities",
            {"searchFilter": "General", "filterValue": display_name, "queryMembership": "None"}))
    else:
        scopes["identity"] = {"status": "skipped", "reason": "user display name unknown"}
    scopes["project"], proj = _probe(lambda: ado.get_json(f"{ado.org_api}/projects/{quote(ado.project)}"))
    project_id = (proj or {}).get("id") if isinstance(proj, dict) else None
    scopes["deployment_groups"], _ = _probe(lambda: ado.get_json(
        f"{ado.core}/distributedtask/deploymentgroups", {"$top": 1}))

    # permission evaluation (read-only POST): can the caller create repositories?
    if project_id:
        body = {
            "alwaysAllowAdministrators": False,
            "evaluations": [{
                "securityNamespaceId": GIT_NAMESPACE_ID,
                "token": GIT_PROJECT_TOKEN.format(project_id=project_id),
                "permissions": GIT_CREATE_REPOSITORY_BIT,
            }],
        }
        st, resp = _probe(lambda: ado.post_query(f"{ado.org_api}/security/permissionevaluationbatch", body))
        pe: Dict[str, Any] = dict(st)
        value = None
        if resp is not None:
            evals = resp.get("evaluations") or []
            if evals and isinstance(evals[0], dict) and isinstance(evals[0].get("value"), bool):
                value = evals[0]["value"]
        pe["create_repository"] = value
        scopes["permission_evaluation"] = pe
    else:
        scopes["permission_evaluation"] = {"status": "skipped", "reason": "project id unknown",
                                           "create_repository": None}

    return {
        "org": settings.org,
        "project": settings.project,
        "template": settings.template,
        "project_id": project_id,
        "user": user,
        "scopes": scopes,
    }
