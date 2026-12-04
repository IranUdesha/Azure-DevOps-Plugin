"""whoami: identity + PAT scope probes, against a fake ADO client (no network)."""
import json

import anyio
import pytest
import requests

from phr_devops.core.ado import AdoError
from phr_devops.core.settings import Settings
from phr_devops.mcp_support import PAT_MISSING_MESSAGE, MCPServer, ToolError
from phr_devops.toolsets.core_tools import service, tools

ORG, PROJECT = "PeoplesHR", "Production-Customizations"
CORE = f"https://dev.azure.com/{ORG}/{PROJECT}/_apis"
ORG_API = f"https://dev.azure.com/{ORG}/_apis"
RM = f"https://vsrm.dev.azure.com/{ORG}/{PROJECT}/_apis/release"
VSSPS = f"https://vssps.dev.azure.com/{ORG}/_apis"
PROJECT_ID = "00001111-aaaa-2222-bbbb-3333cccc4444"
USER_ID = "81fa6389-0872-6fdd-a451-7ba7880f566a"
DUMMY_PAT = "dummy-not-a-token"

CONNECTION_DATA = {
    "authenticatedUser": {
        "id": USER_ID,
        "descriptor": "Microsoft.IdentityModel.Claims.ClaimsIdentity;tenant\\dev@example.com",
        "subjectDescriptor": "aad.MDA0",
        "providerDisplayName": "Dev Example",
        "isActive": True,
        "properties": {"Account": {"$type": "System.String", "$value": "dev@example.com"}},
    },
    "authorizedUser": {"id": USER_ID, "providerDisplayName": "Dev Example"},
    "instanceId": "e26baa74-481c-42bc-a78c-f2a89decc807",
}

URLS = {
    "connection": f"{ORG_API}/connectionData",
    "code": f"{CORE}/git/repositories",
    "build": f"{CORE}/build/definitions",
    "release": f"{RM}/definitions",
    "graph": f"{VSSPS}/graph/groups",
    "identity": f"{VSSPS}/identities",
    "project": f"{ORG_API}/projects/{PROJECT}",
    "deployment_groups": f"{CORE}/distributedtask/deploymentgroups",
}
PERM_URL = f"{ORG_API}/security/permissionevaluationbatch"


def _ok_responses():
    return {
        URLS["connection"]: CONNECTION_DATA,
        URLS["code"]: {"count": 1, "value": [{"id": "r1", "name": "PHR-ABC"}]},
        URLS["build"]: {"count": 1, "value": [{"id": 1, "name": "PHR-ABC"}]},
        URLS["release"]: {"count": 1, "value": [{"id": 1, "name": "PHR-ABC"}]},
        URLS["graph"]: {"count": 1, "value": [{"subjectKind": "group", "displayName": "Contributors"}]},
        URLS["identity"]: {"count": 1, "value": [{"id": USER_ID, "providerDisplayName": "Dev Example"}]},
        URLS["project"]: {"id": PROJECT_ID, "name": PROJECT, "state": "wellFormed"},
        URLS["deployment_groups"]: {"count": 0, "value": []},
    }


class FakeAdo:
    def __init__(self, responses=None, perm_response=None):
        self.org, self.project = ORG, PROJECT
        self.core, self.org_api, self.rm, self.vssps = CORE, ORG_API, RM, VSSPS
        self.responses = _ok_responses() if responses is None else responses
        self.perm_response = perm_response if perm_response is not None else {
            "evaluations": [{"securityNamespaceId": service.GIT_NAMESPACE_ID,
                             "token": f"repoV2/{PROJECT_ID}",
                             "permissions": service.GIT_CREATE_REPOSITORY_BIT, "value": True}]}
        self.calls = []

    def get_json(self, url, params=None):
        self.calls.append(("GET", url, dict(params or {})))
        r = self.responses[url]
        if isinstance(r, Exception):
            raise r
        return r

    def post_query(self, url, body):
        self.calls.append(("POST", url, body))
        if isinstance(self.perm_response, Exception):
            raise self.perm_response
        return self.perm_response

    def __getattr__(self, name):  # any other method would be a bug (possibly a write)
        raise AssertionError(f"whoami must not call ado.{name}")


SETTINGS = Settings(org=ORG, project=PROJECT, template="PHR-ABC")


def test_all_ok():
    ado = FakeAdo()
    out = service.whoami(ado, SETTINGS)
    json.dumps(out)
    assert out["org"] == ORG and out["project"] == PROJECT and out["template"] == "PHR-ABC"
    assert out["project_id"] == PROJECT_ID
    assert out["user"] == {"status": "ok", "id": USER_ID, "name": "Dev Example",
                           "account": "dev@example.com"}
    scopes = out["scopes"]
    for key in ("code", "build", "release", "graph", "identity", "project", "deployment_groups"):
        assert scopes[key]["status"] == "ok", key
    pe = scopes["permission_evaluation"]
    assert pe["status"] == "ok" and pe["create_repository"] is True


def test_only_one_post_with_exact_body_rest_are_gets():
    ado = FakeAdo()
    service.whoami(ado, SETTINGS)
    posts = [c for c in ado.calls if c[0] == "POST"]
    assert posts == [("POST", PERM_URL, {
        "alwaysAllowAdministrators": False,
        "evaluations": [{
            "securityNamespaceId": "2e9eb7ed-3c0a-47d4-87c1-0ffdd275fd87",
            "token": f"repoV2/{PROJECT_ID}",
            "permissions": 256,
        }],
    })]
    gets = {c[1]: c[2] for c in ado.calls if c[0] == "GET"}
    assert set(gets) == set(URLS.values())
    assert gets[URLS["build"]] == {"$top": 1}
    assert gets[URLS["release"]] == {"$top": 1}
    assert gets[URLS["deployment_groups"]] == {"$top": 1}
    # Graph REST is preview-only at 7.1 (learn.microsoft.com); plain 7.1 would 400.
    assert gets[URLS["graph"]] == {"api-version": "7.1-preview.1"}
    assert service.GRAPH_API_VERSION == "7.1-preview.1"
    # connectionData is undocumented: its version lives in an UNVERIFIED constant.
    assert gets[URLS["connection"]] == {"api-version": service.CONNECTION_DATA_API_VERSION}
    # Identities, projects, git, build, release and deployment groups are GA 7.1:
    # no override, so AdoClient's default api-version=7.1 applies.
    for key in ("code", "build", "release", "identity", "project", "deployment_groups"):
        assert "api-version" not in gets[URLS[key]], key
    assert gets[URLS["identity"]] == {"searchFilter": "General", "filterValue": "Dev Example",
                                      "queryMembership": "None"}


def test_project_name_is_url_quoted():
    ado = FakeAdo()
    ado.project = "My Project"
    resp = _ok_responses()
    resp[f"{ORG_API}/projects/My%20Project"] = resp.pop(URLS["project"])
    ado.responses = resp
    out = service.whoami(ado, Settings(org=ORG, project="My Project", template="PHR-ABC"))
    assert out["scopes"]["project"]["status"] == "ok"


def test_missing_scopes_reported_per_probe():
    resp = _ok_responses()
    resp[URLS["graph"]] = AdoError(401, "Unauthorized", URLS["graph"])
    resp[URLS["release"]] = AdoError(403, "Forbidden", URLS["release"])
    resp[URLS["deployment_groups"]] = AdoError(500, "oops", URLS["deployment_groups"])
    resp[URLS["build"]] = requests.ConnectionError("no route")
    ado = FakeAdo(resp, perm_response=AdoError(403, "Forbidden", PERM_URL))
    out = service.whoami(ado, SETTINGS)
    s = out["scopes"]
    assert s["graph"] == {"status": "missing", "http": 401}
    assert s["release"] == {"status": "missing", "http": 403}
    assert s["deployment_groups"] == {"status": "error", "http": 500}
    assert s["build"]["status"] == "error" and "ConnectionError" in s["build"]["error"]
    assert s["code"]["status"] == "ok"
    assert s["permission_evaluation"] == {"status": "missing", "http": 403, "create_repository": None}


def test_permission_false_is_reported_separately_from_scope():
    ado = FakeAdo(perm_response={"evaluations": [{"value": False}]})
    pe = service.whoami(ado, SETTINGS)["scopes"]["permission_evaluation"]
    assert pe == {"status": "ok", "create_repository": False}


def test_permission_eval_skipped_when_project_unknown():
    resp = _ok_responses()
    resp[URLS["project"]] = AdoError(404, "not found", URLS["project"])
    ado = FakeAdo(resp)
    out = service.whoami(ado, SETTINGS)
    assert out["scopes"]["project"] == {"status": "error", "http": 404}
    assert out["project_id"] is None
    pe = out["scopes"]["permission_evaluation"]
    assert pe["status"] == "skipped" and pe["create_repository"] is None
    assert not [c for c in ado.calls if c[0] == "POST"]


def test_identity_unknown_skips_identity_probe():
    resp = _ok_responses()
    resp[URLS["connection"]] = AdoError(401, "Unauthorized", URLS["connection"])
    ado = FakeAdo(resp)
    out = service.whoami(ado, SETTINGS)
    assert out["user"] == {"status": "missing", "http": 401}
    assert out["scopes"]["identity"]["status"] == "skipped"
    assert URLS["identity"] not in [c[1] for c in ado.calls]


def test_account_as_plain_string_and_absent():
    cd = json.loads(json.dumps(CONNECTION_DATA))
    cd["authenticatedUser"]["properties"] = {"Account": "plain@example.com"}
    resp = _ok_responses()
    resp[URLS["connection"]] = cd
    assert service.whoami(FakeAdo(resp), SETTINGS)["user"]["account"] == "plain@example.com"
    del cd["authenticatedUser"]["properties"]
    assert "account" not in service.whoami(FakeAdo(resp), SETTINGS)["user"]


def test_output_never_contains_pat(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY_PAT)
    resp = _ok_responses()
    resp[URLS["code"]] = AdoError(401, "Unauthorized", URLS["code"])
    out = service.whoami(FakeAdo(resp), SETTINGS)
    assert DUMMY_PAT not in json.dumps(out)


# ------------------------------------------------------------------- tool

def _server():
    srv = MCPServer("t")
    tools.register(srv)
    return srv


def test_whoami_tool_registered_read_only():
    listed = anyio.run(_server().list_tools)
    (tool,) = [t for t in listed if t.name == "whoami"]
    assert "read-only" in (tool.description or "")


def test_whoami_tool_without_pat_reports_missing_pat(monkeypatch):
    monkeypatch.delenv("ADO_PAT", raising=False)
    srv = _server()

    async def call():
        return await srv.call_tool("whoami", {})

    with pytest.raises(ToolError) as ei:
        anyio.run(call)
    assert PAT_MISSING_MESSAGE in str(ei.value)


def test_whoami_tool_calls_service(monkeypatch):
    fake = FakeAdo()
    monkeypatch.setattr(tools, "get_ado", lambda s=None: fake)
    srv = _server()

    async def call():
        return await srv.call_tool("whoami", {})

    result = anyio.run(call)
    assert any(c[0] == "POST" for c in fake.calls)
    assert result is not None
