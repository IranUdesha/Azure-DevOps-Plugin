"""Thin Azure DevOps REST client: generic read helpers plus classic release definitions."""
from __future__ import annotations

import time
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import requests

API_VERSION = "7.1"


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
        p = quote(project)
        self.rm = f"https://vsrm.dev.azure.com/{org}/{p}/_apis/release"
        self.core = f"https://dev.azure.com/{org}/{p}/_apis"
        self.vssps = f"https://vssps.dev.azure.com/{org}/_apis"
        self.org_api = f"https://dev.azure.com/{org}/_apis"

    # ------------------------------------------------------------------ http
    def _req(self, method: str, url: str, *, params=None, json=None, retries: int = 3) -> requests.Response:
        params = dict(params or {})
        params.setdefault("api-version", API_VERSION)
        # Never retry POST: a timeout after the server accepted it would create a duplicate.
        attempts = retries if method in ("GET", "PUT") else 1
        for i in range(attempts):
            r = self.s.request(method, url, params=params, json=json, timeout=self.timeout)
            if r.status_code in (429, 500, 502, 503, 504) and i < attempts - 1:
                time.sleep(int(r.headers.get("Retry-After", 2 ** (i + 1))))
                continue
            break
        if r.status_code in (401, 203):
            raise AdoError(r.status_code, "Unauthorized: check the PAT and its scopes", url)
        if r.status_code == 403:
            raise AdoError(403, "Forbidden: the PAT lacks a scope or permission for this call", url)
        if r.status_code == 409:
            raise RevisionConflict(409, _msg(r), url)
        if r.status_code >= 400:
            raise AdoError(r.status_code, _msg(r), url)
        return r

    # ------------------------------------------------------- generic reads
    def get_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """GET ``url`` and return the JSON body (retried on 429/5xx)."""
        return self._req("GET", url, params=params).json()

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
            out.extend(r.json().get(key, []) or [])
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
        return self._req("POST", url, json=body).json()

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
        return self._req("GET", f"{self.rm}/definitions/{definition_id}").json()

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


def _msg(r: requests.Response) -> str:
    try:
        return r.json().get("message") or r.text[:500]
    except ValueError:
        return r.text[:500]
