"""Core toolset service: ``whoami`` (identity and PAT scope probes) and
``check_connection`` (the same probes as a pass/fail with fixes). Read-only.

Every probe is a cheap read. The one POST, ``_apis/security/permissionevaluationbatch``,
only evaluates the caller's own permissions and changes nothing. Each probe catches
its own error and reports ``ok``, ``missing`` (401/203/403) or ``error``. The PAT is
never part of the output.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

import requests

from ..runs import rest as runs_rest

from ...core.ado import (GRAPH_API_VERSION, SCOPE_BUILD_READ, SCOPE_CODE_READ,
                         SCOPE_DEPLOYMENT_GROUP, SCOPE_GRAPH_READ, SCOPE_IDENTITY_READ,
                         SCOPE_PROJECT_READ, SCOPE_RELEASE_READ, SCOPE_VARIABLE_GROUPS_READ,
                         UNAUTHORIZED_MESSAGE, AdoError, seg)

# Git Repositories security namespace and its CreateRepository bit. Verified against
# learn.microsoft.com: namespace-reference (id, token format) and the REST 7.1
# Security Namespaces - Query sample (bit 256 = "CreateRepository").
GIT_NAMESPACE_ID = "2e9eb7ed-3c0a-47d4-87c1-0ffdd275fd87"
GIT_CREATE_REPOSITORY_BIT = 256
GIT_PROJECT_TOKEN = "repoV2/{project_id}"

# GRAPH_API_VERSION (7.1-preview.1, Graph Groups - List) comes from core.ado.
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
    scopes["project"], proj = _probe(lambda: ado.get_json(f"{ado.org_api}/projects/{seg(ado.project)}"))
    project_id = (proj or {}).get("id") if isinstance(proj, dict) else None
    scopes["deployment_groups"], _ = _probe(lambda: ado.get_json(
        f"{ado.core}/distributedtask/deploymentgroups", {"$top": 1}))
    # The batch sheet's VariableGroups tab reads variable groups by id (Variable Groups (Read)).
    scopes["variable_groups"], _ = _probe(lambda: ado.get_json(
        f"{ado.core}/distributedtask/variablegroups", {"$top": 1}))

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
        "release_template": settings.release_template,
        "repo_template": settings.repo_template,
        "project_id": project_id,
        "user": user,
        "scopes": scopes,
    }


# ------------------------------------------------------------ check_connection

# whoami probe -> PAT scope name as the Azure DevOps "New Token" page shows it.
PROBE_SCOPES: Dict[str, str] = {
    "code": SCOPE_CODE_READ,
    "build": SCOPE_BUILD_READ,
    "release": SCOPE_RELEASE_READ,
    "graph": SCOPE_GRAPH_READ,
    "identity": SCOPE_IDENTITY_READ,
    "project": SCOPE_PROJECT_READ,
    "deployment_groups": SCOPE_DEPLOYMENT_GROUP,
    "variable_groups": SCOPE_VARIABLE_GROUPS_READ,
}
SETUP_HINT = "see /phr-fleet:setup"


def _network_fix(error: str) -> str:
    return (f"Could not reach Azure DevOps ({error}): check the network, VPN or proxy, "
            "then try again.")


def _probe_result(name: str, st: Dict[str, Any], settings: Any,
                  scope: Optional[str] = None) -> Dict[str, Any]:
    """One probe for check_connection: its status plus, when not ok, scope and fix."""
    status = st.get("status")
    out: Dict[str, Any] = {"status": status}
    if "http" in st:
        out["http"] = st["http"]
    if status == "ok":
        return out
    scope = scope or PROBE_SCOPES[name]
    out["scope"] = scope
    if status == "missing":
        if st.get("http") in (401, 203):
            out["fix"] = UNAUTHORIZED_MESSAGE
        else:
            out["fix"] = (f"Add {scope} to the PAT (edit the token in Azure DevOps, or create "
                          f"a new one and re-enter it; {SETUP_HINT}).")
    elif status == "skipped":
        out["fix"] = f"Not checked: {st.get('reason', 'an earlier probe failed')}."
    elif "error" in st:
        out["fix"] = _network_fix(st["error"])
    elif name == "project" and st.get("http") == 404:
        out["fix"] = (f"Project {settings.project!r} was not found: check the project option "
                      f"(ado_project; {SETUP_HINT}).")
    else:
        out["fix"] = (f"Azure DevOps returned HTTP {st.get('http')}: check the organization "
                      f"and project options ({SETUP_HINT}).")
    return out


def _runs_probe(ado: Any, settings: Any) -> Dict[str, Any]:
    """The runs toolset's reads: one build and one release of the release template (read only).

    The two reads are separate so a 403 names the scope that is missing (Build (Read) or
    Release (Read)). A template with no CI or release definition of that name proves the
    definition read worked, so that half counts as ok (the template check is elsewhere).
    """
    name = settings.release_template

    def builds() -> None:
        d = runs_rest.get_build_definition_by_name(ado, name)
        if d and d.get("id"):
            runs_rest.list_builds(ado, int(d["id"]), top=1)

    def releases() -> None:
        d = runs_rest.get_release_definition_by_name(ado, name)
        if d and d.get("id"):
            runs_rest.list_releases(ado, int(d["id"]), top=1)

    failed = []
    for scope, read in ((SCOPE_BUILD_READ, builds), (SCOPE_RELEASE_READ, releases)):
        st, _ = _probe(read)
        if st["status"] != "ok":
            failed.append((scope, st))
    if not failed:
        return {"status": "ok"}
    st = next((f[1] for f in failed if f[1]["status"] == "missing"), failed[0][1])
    return _probe_result("runs", st, settings, scope=" and ".join(f[0] for f in failed))


def check_connection(ado: Any, settings: Any) -> Dict[str, Any]:
    """Run whoami's probes and report OK/FAILED with a scope and a fix per failed probe.

    OK needs the identity call, every probe in PROBE_SCOPES and the runs probe (one build and
    one release of the release template, read only) to succeed. The
    permission-evaluation probe (no documented scope) is informational only. The PAT
    is never part of the output.
    """
    who = whoami(ado, settings)
    user = who.get("user") or {}
    problems: List[str] = []
    if user.get("status") != "ok":
        http = user.get("http")
        if http in (401, 203):
            problems.append(UNAUTHORIZED_MESSAGE)
        elif "error" in user:
            problems.append(_network_fix(user["error"]))
        elif http == 404:
            problems.append(f"Organization {settings.org!r} was not found: check the organization "
                            f"option (ado_org_url; {SETUP_HINT}).")
        else:
            problems.append(f"Could not identify the PAT's user (HTTP {http}): check the "
                            f"organization option and the PAT ({SETUP_HINT}).")
    probes: Dict[str, Dict[str, Any]] = {}
    scopes = who.get("scopes") or {}
    for name in PROBE_SCOPES:
        probes[name] = _probe_result(name, scopes.get(name) or {"status": "skipped"}, settings)
    if user.get("status") == "ok":
        probes["runs"] = _runs_probe(ado, settings)
    else:
        probes["runs"] = _probe_result("runs", {"status": "skipped", "reason": "the PAT's user is unknown"},
                                       settings, scope=f"{SCOPE_BUILD_READ} and {SCOPE_RELEASE_READ}")
    if not problems:
        problems.extend(f"{name}: {p['fix']}" for name, p in probes.items() if p["status"] != "ok")
    pe = scopes.get("permission_evaluation") or {}
    return {
        "status": "OK" if not problems else "FAILED",
        "org": settings.org,
        "project": settings.project,
        "user": user.get("name"),
        "probes": probes,
        "problems": problems,
        "create_repository": pe.get("create_repository"),
    }
