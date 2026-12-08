"""Thin Azure DevOps REST client: generic read helpers plus classic release definitions."""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, TypeVar
from urllib.parse import quote

import requests

API_VERSION = "7.1"
# Graph REST (groups, users, memberships, descriptors) exists only as 7.1-preview.1.
GRAPH_API_VERSION = "7.1-preview.1"
# Pipelines - Pipeline Permissions is preview-only at 7.1.
PIPELINE_PERMISSIONS_API_VERSION = "7.1-preview.1"
MAX_RETRY_SLEEP_S = 30
T = TypeVar("T")
# Read-back after a write: Azure DevOps can take a few seconds to show it (eventual
# consistency, seen live on ACE Set). Up to READBACK_ATTEMPTS reads, READBACK_DELAY_S apart.
READBACK_ATTEMPTS = 5
READBACK_DELAY_S = 3

# PAT scope names as the Azure DevOps "New Token" page shows them.
SCOPE_CODE_READ = "Code (Read)"
SCOPE_CODE_WRITE = "Code (Read & write)"
SCOPE_CODE_MANAGE = "Code (Read, write & manage)"
SCOPE_BUILD_EXECUTE = "Build (Read & execute)"
SCOPE_GRAPH_MANAGE = "Graph (Read & manage)"
SCOPE_SECURITY_MANAGE = "Security (Manage)"
SCOPE_PIPELINE_RESOURCES = "Pipeline Resources (Use & manage)"
SCOPE_BUILD_READ = "Build (Read)"
SCOPE_RELEASE_READ = "Release (Read)"
SCOPE_RELEASE_WRITE = "Release (Read, write & execute)"
SCOPE_GRAPH_READ = "Graph (Read)"
SCOPE_IDENTITY_READ = "Identity (Read)"
SCOPE_PROJECT_READ = "Project and Team (Read)"
SCOPE_DEPLOYMENT_GROUP = "Deployment Group (Read & manage)"
SCOPE_VARIABLE_GROUPS_READ = "Variable Groups (Read)"   # vso.variablegroups_read

UNAUTHORIZED_MESSAGE = ("PAT invalid or expired – create a new one and re-enter it "
                        "(see /phr-fleet:setup)")


def seg(value: Any) -> str:
    """One URL path segment: ``value`` quoted with nothing left unescaped (``/`` too)."""
    return quote(str(value), safe="")


class AdoError(Exception):
    def __init__(self, status: int, message: str, url: str = ""):
        super().__init__(f"HTTP {status}: {message} ({url})")
        self.status = status


class RevisionConflict(AdoError):
    """The definition changed since it was read (HTTP 409). Re-run plan."""


class AdoClient:
    def __init__(self, org: str, project: str, pat: str, timeout: int = 60):
        self.org, self.project = org, project
        self.timeout = timeout
        self.s = requests.Session()
        self.s.auth = ("", pat)
        self.s.headers.update({"Accept": "application/json"})
        o, p = seg(org), seg(project)
        self.rm = f"https://vsrm.dev.azure.com/{o}/{p}/_apis/release"
        self.core = f"https://dev.azure.com/{o}/{p}/_apis"
        self.vssps = f"https://vssps.dev.azure.com/{o}/_apis"
        self.org_api = f"https://dev.azure.com/{o}/_apis"

    # ------------------------------------------------------------------ http
    def _req(self, method: str, url: str, *, params=None, json=None, retries: int = 3) -> requests.Response:
        params = dict(params or {})
        params.setdefault("api-version", API_VERSION)
        # Never retry POST: a timeout after the server accepted it would create a duplicate.
        attempts = retries if method in ("GET", "PUT") else 1
        for i in range(attempts):
            try:
                r = self.s.request(method, url, params=params, json=json, timeout=self.timeout)
            except (requests.ConnectionError, requests.Timeout):
                # A dropped connection or timeout gives no status. Only a GET is retried:
                # for a write it cannot be told apart from "the server applied it".
                if method != "GET" or i >= attempts - 1:
                    raise
                time.sleep(_retry_delay(None, i))
                continue
            if r.status_code in (429, 500, 502, 503, 504) and i < attempts - 1:
                time.sleep(_retry_delay(r.headers.get("Retry-After"), i))
                continue
            break
        if r.status_code in (401, 203):
            raise AdoError(r.status_code, UNAUTHORIZED_MESSAGE, url)
        if r.status_code == 403:
            raise AdoError(403, forbidden_message(method, url), url)
        if r.status_code == 409:
            raise RevisionConflict(409, _msg(r), url)
        if r.status_code >= 400:
            raise AdoError(r.status_code, _msg(r), url)
        return r

    # ------------------------------------------------------- generic reads
    def get_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """GET ``url`` and return the JSON body (retried on 429/5xx)."""
        return _json_object(self._req("GET", url, params=params), url)

    def get_paged(self, url: str, params: Optional[Dict[str, Any]] = None,
                  key: str = "value") -> List[Any]:
        """GET every page of a list endpoint and return the concatenated ``key`` items.

        Follows the ``x-ms-continuationtoken`` response header by sending it back as
        the ``continuationToken`` query parameter.
        """
        out: List[Any] = []
        seen = set()
        token: Optional[str] = None
        while True:
            p = dict(params or {})
            if token:
                p["continuationToken"] = token
            r = self._req("GET", url, params=p)
            items = _json_object(r, url).get(key) or []
            if not isinstance(items, list):
                raise AdoError(r.status_code, "Unexpected response shape", url)
            out.extend(items)
            token = r.headers.get("x-ms-continuationtoken")
            if not token or token in seen:
                return out
            seen.add(token)

    def post_query(self, url: str, body: Any) -> Dict[str, Any]:
        """POST to a READ-ONLY query endpoint and return the JSON body.

        Use this only for endpoints that evaluate or query and change nothing
        (e.g. ``_apis/security/permissionevaluationbatch``). Never use it to create
        or update anything. POST is not retried.
        """
        return _json_object(self._req("POST", url, json=body), url)

    def get_bytes(self, url: str, params: Optional[Dict[str, Any]] = None,
                  max_bytes: Optional[int] = None) -> bytes:
        """GET ``url`` and return the raw body (e.g. Git Blobs ``$format=octetstream``).

        Retried on 429/5xx like every GET. Raises AdoError if the body is larger than
        ``max_bytes`` (when given).
        """
        r = self._req("GET", url, params=params)
        data = r.content
        if max_bytes is not None and len(data) > max_bytes:
            raise AdoError(r.status_code, f"Response larger than {max_bytes} bytes", url)
        return data

    # -------------------------------------------------------- generic writes
    # Only ensurers call these, inside apply, after the write guard. POST and PATCH
    # are never retried (a timeout after the server accepted the call would repeat
    # it); PUT is retried because it replaces the whole object. DELETE is never retried.
    def post_json(self, url: str, body: Any, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """WRITE: POST ``body`` and return the JSON object response. Not retried."""
        return _write_result(self._req("POST", url, params=params, json=body), url)

    def put_json(self, url: str, body: Any, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """WRITE: PUT ``body`` (full replace) and return the JSON object response."""
        return _write_result(self._req("PUT", url, params=params, json=body), url)

    def patch_json(self, url: str, body: Any, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """WRITE: PATCH ``body`` and return the JSON object response. Not retried."""
        return _write_result(self._req("PATCH", url, params=params, json=body), url)

    def delete_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """WRITE: DELETE ``url``; ``{}`` for 204 or an empty body. Not retried."""
        return _write_result(self._req("DELETE", url, params=params), url)

    # ---------------------------------------------------- release definitions
    def list_release_definitions(self, search: Optional[str] = None) -> List[Dict[str, Any]]:
        out, token = [], None
        while True:
            params = {"$top": 200, "queryOrder": "nameAscending"}
            if search:
                params["searchText"] = search
            if token:
                params["continuationToken"] = token
            r = self._req("GET", f"{self.rm}/definitions", params=params)
            out.extend(r.json().get("value", []))
            token = r.headers.get("x-ms-continuationtoken")
            if not token:
                return out

    def get_release_definition(self, definition_id: int) -> Dict[str, Any]:
        return self._req("GET", f"{self.rm}/definitions/{seg(definition_id)}").json()

    def find_release_definition(self, name: str) -> Optional[Dict[str, Any]]:
        """Full definition by exact name, or None."""
        r = self._req("GET", f"{self.rm}/definitions",
                      params={"searchText": name, "isExactNameMatch": "true"})
        matches = [d for d in r.json().get("value", []) if d["name"].lower() == name.lower()]
        if len(matches) > 1:
            raise AdoError(400, f"More than one release definition named {name!r}")
        return self.get_release_definition(matches[0]["id"]) if matches else None

    def create_release_definition(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return self._req("POST", f"{self.rm}/definitions", json=body).json()

    def update_release_definition(self, body: Dict[str, Any]) -> Dict[str, Any]:
        return self._req("PUT", f"{self.rm}/definitions", json=body).json()

    # ------------------------------------------------------------- lookups
    def get_build_definition(self, name: str) -> Dict[str, Any]:
        r = self._req("GET", f"{self.core}/build/definitions", params={"name": name})
        matches = [d for d in r.json().get("value", []) if d["name"].lower() == name.lower()]
        if len(matches) != 1:
            raise AdoError(404, f"Expected exactly one CI build definition named {name!r}, found {len(matches)}")
        return matches[0]

    def get_deployment_group(self, name: str) -> Dict[str, Any]:
        r = self._req("GET", f"{self.core}/distributedtask/deploymentgroups", params={"name": name})
        matches = r.json().get("value", [])
        if len(matches) != 1:
            raise AdoError(404, f"Expected exactly one deployment group named {name!r}, found {len(matches)}")
        return matches[0]

    def resolve_identity(self, email: str) -> str:
        r = self._req("GET", f"{self.vssps}/identities",
                      params={"searchFilter": "General", "filterValue": email, "queryMembership": "None"})
        vals = [v for v in r.json().get("value", []) if v.get("isActive", True)]
        if len(vals) != 1:
            raise AdoError(404, f"Could not resolve a single active identity for {email!r} (found {len(vals)})")
        return vals[0]["id"]


def scope_hint(method: str, url: str) -> Optional[tuple]:
    """(operation, likely PAT scope) for an Azure DevOps call, from its method and URL.

    The scope is None when Microsoft documents none for the call; the result is None
    when the URL is not recognised.
    """
    u = (url or "").lower().split("?", 1)[0]
    host = u.split("://", 1)[-1].split("/", 1)[0]
    method = (method or "GET").upper()
    if host.startswith("vsrm."):
        if method in ("POST", "PUT", "PATCH", "DELETE"):
            return "writing release definitions", SCOPE_RELEASE_WRITE
        return "reading release definitions", SCOPE_RELEASE_READ
    write = method in ("POST", "PUT", "PATCH", "DELETE")
    if "/security/permissionevaluationbatch" in u:
        return "permission evaluation", None
    if "/accesscontrolentries" in u or "/accesscontrollists" in u:
        if write:
            return "setting repo permissions", SCOPE_SECURITY_MANAGE
        return "reading repo permissions", None
    if "/pipelines/pipelinepermissions" in u:
        if write:
            return "authorizing a pipeline to use a resource", SCOPE_PIPELINE_RESOURCES
        return "reading pipeline permissions", SCOPE_BUILD_READ
    if "/distributedtask/deploymentgroups" in u:
        return "reading deployment groups", SCOPE_DEPLOYMENT_GROUP
    if "/distributedtask/variablegroups" in u and not write:
        return "reading variable groups", SCOPE_VARIABLE_GROUPS_READ
    if host.startswith("vssps."):
        if "/_apis/identities" in u:
            return "reading identities", SCOPE_IDENTITY_READ
        if "/_apis/graph" in u:
            if write:
                return "creating security groups or changing group members (Graph)", SCOPE_GRAPH_MANAGE
            return "reading security groups (Graph)", SCOPE_GRAPH_READ
    if "/_apis/build" in u:
        if write:
            return "creating build definitions or folders", SCOPE_BUILD_EXECUTE
        return "reading build definitions", SCOPE_BUILD_READ
    if "/_apis/policy/configurations" in u:
        if write:
            return "writing branch policies", SCOPE_CODE_WRITE
        return "reading branch policies", SCOPE_CODE_READ
    if "/_apis/git" in u:
        if write and u.rstrip("/").endswith("/git/repositories"):
            return "creating Git repositories", SCOPE_CODE_MANAGE
        if write:
            return "pushing to Git repositories", SCOPE_CODE_WRITE
        return "reading Git repositories", SCOPE_CODE_READ
    if "/_apis/projects" in u:
        return "reading projects", SCOPE_PROJECT_READ
    return None


def forbidden_message(method: str, url: str) -> str:
    """The 403 message: which operation failed and the PAT scope it most likely needs."""
    hint = scope_hint(method, url)
    if hint is None:
        return ("PAT is missing a required scope or permission for this call. "
                "Check the PAT's scopes, see /phr-fleet:setup.")
    operation, scope = hint
    if scope is None:
        return (f"PAT is missing a required scope for {operation} "
                "(likely: unknown, Microsoft documents no scope for this call). "
                "Check the PAT's scopes, see /phr-fleet:setup.")
    return (f"PAT is missing a required scope for {operation} (likely: {scope}). "
            "Add it to the PAT, see /phr-fleet:setup.")


def read_back(read: Callable[[], T], done: Callable[[T], bool], *,
              attempts: int = READBACK_ATTEMPTS, delay: float = READBACK_DELAY_S) -> T:
    """Read after a write until ``done(value)`` or ``attempts`` reads; return the last value.

    The caller decides what a value that is still not done means. It must not report the
    write as failed outright: the write was accepted and may only be slow to show."""
    value = read()
    for _ in range(attempts - 1):
        if done(value):
            break
        time.sleep(delay)
        value = read()
    return value


def _retry_delay(header: Optional[str], attempt: int) -> int:
    """Seconds to wait before retry ``attempt`` (0-based): Retry-After if it is a
    non-negative integer, else exponential backoff; never more than MAX_RETRY_SLEEP_S."""
    try:
        delay = int(header) if header is not None else -1
    except (TypeError, ValueError):
        delay = -1
    if delay < 0:
        delay = 2 ** (attempt + 1)
    return min(delay, MAX_RETRY_SLEEP_S)


def _json_object(r: requests.Response, url: str) -> Dict[str, Any]:
    """The response body as a JSON object, or AdoError("Unexpected response shape")."""
    try:
        body = r.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise AdoError(r.status_code, "Unexpected response shape", url)
    return body


def _msg(r: requests.Response) -> str:
    try:
        return r.json().get("message") or r.text[:500]
    except ValueError:
        return r.text[:500]


def _write_result(r: requests.Response, url: str) -> Dict[str, Any]:
    """A write's JSON object response; ``{}`` for 204 or an empty body. A non-object
    body raises AdoError saying the write may already have been applied."""
    if r.status_code == 204 or not (getattr(r, "text", "") or "").strip():
        return {}
    try:
        body = r.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        return body
    if isinstance(body, list):
        return {"value": body}
    raise AdoError(r.status_code, "Unexpected response shape (the write may already have been "
                   "applied; check Azure DevOps before retrying)", url)
