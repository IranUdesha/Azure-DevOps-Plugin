"""whoami: identity + PAT scope probes, against a fake ADO client (no network)."""
import json

import anyio
import pytest
import requests

from phr_fleet.core.ado import AdoError
from phr_fleet.core.settings import Settings
from phr_fleet.mcp_support import PAT_MISSING_MESSAGE, MCPServer, ToolError
from phr_fleet.toolsets.core_tools import service, tools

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
    "variable_groups": f"{CORE}/distributedtask/variablegroups",
}
BUILDS_URL = f"{CORE}/build/builds"
RELEASES_URL = f"{RM}/releases"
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
        URLS["variable_groups"]: {"count": 0, "value": []},
        BUILDS_URL: {"count": 1, "value": [{"id": 4001, "status": "completed"}]},
        RELEASES_URL: {"count": 1, "value": [{"id": 5001, "status": "active"}]},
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


SETTINGS = Settings(org=ORG, project=PROJECT, release_template="PHR-ABC", repo_template="PHR-ABC")


def test_all_ok():
    ado = FakeAdo()
    out = service.whoami(ado, SETTINGS)
    json.dumps(out)
    assert out["org"] == ORG and out["project"] == PROJECT and out["release_template"] == "PHR-ABC"
    assert out["project_id"] == PROJECT_ID
    assert out["user"] == {"status": "ok", "id": USER_ID, "name": "Dev Example",
                           "account": "dev@example.com"}
    scopes = out["scopes"]
    for key in ("code", "build", "release", "graph", "identity", "project", "deployment_groups",
                "variable_groups"):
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
    assert gets[URLS["variable_groups"]] == {"$top": 1}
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
    out = service.whoami(ado, Settings(org=ORG, project="My Project", release_template="PHR-ABC", repo_template="PHR-ABC"))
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


# --------------------------------------------------------- check_connection

SCOPE_NAMES = {
    "code": "Code (Read)", "build": "Build (Read)", "release": "Release (Read)",
    "graph": "Graph (Read)", "identity": "Identity (Read)",
    "project": "Project and Team (Read)", "deployment_groups": "Deployment Group (Read & manage)",
    "variable_groups": "Variable Groups (Read)",
}


def test_check_connection_ok():
    out = service.check_connection(FakeAdo(), SETTINGS)
    json.dumps(out)
    assert out["status"] == "OK"
    assert (out["org"], out["project"], out["user"]) == (ORG, PROJECT, "Dev Example")
    assert out["problems"] == []
    assert set(out["probes"]) == set(SCOPE_NAMES) | {"runs"}
    assert all(p == {"status": "ok"} for p in out["probes"].values())
    assert out["create_repository"] is True


def test_check_connection_scope_mapping():
    assert service.PROBE_SCOPES == SCOPE_NAMES


def test_check_connection_does_not_change_whoami_output():
    ado = FakeAdo()
    before = service.whoami(ado, SETTINGS)
    service.check_connection(FakeAdo(), SETTINGS)
    assert service.whoami(FakeAdo(), SETTINGS) == before
    assert set(before) == {"org", "project", "release_template", "repo_template", "project_id", "user", "scopes"}


def test_check_connection_missing_scope():
    resp = _ok_responses()
    resp[URLS["deployment_groups"]] = AdoError(403, "x", URLS["deployment_groups"])
    resp[URLS["graph"]] = AdoError(403, "x", URLS["graph"])
    out = service.check_connection(FakeAdo(resp), SETTINGS)
    assert out["status"] == "FAILED"
    dg = out["probes"]["deployment_groups"]
    assert dg["status"] == "missing" and dg["http"] == 403
    assert dg["scope"] == "Deployment Group (Read & manage)"
    assert "Add Deployment Group (Read & manage) to the PAT" in dg["fix"]
    assert "/phr-fleet:setup" in dg["fix"]
    assert out["probes"]["graph"]["scope"] == "Graph (Read)"
    assert out["probes"]["code"] == {"status": "ok"}
    assert len(out["problems"]) == 2
    assert any(p.startswith("deployment_groups: ") for p in out["problems"])


def test_check_connection_runs_probe_ok_and_403():
    ado = FakeAdo()
    out = service.check_connection(ado, SETTINGS)
    assert out["probes"]["runs"] == {"status": "ok"}
    # the probe lists one build and one release of the template, with reads only
    gets = [c for c in ado.calls if c[0] == "GET"]
    builds = [c for c in gets if c[1] == BUILDS_URL]
    releases = [c for c in gets if c[1] == RELEASES_URL]
    assert len(builds) == 1 and builds[0][2]["definitions"] == 1 and builds[0][2]["$top"] == 1
    assert len(releases) == 1 and releases[0][2]["definitionId"] == 1 and releases[0][2]["$top"] == 1
    assert [c for c in ado.calls if c[0] != "GET"] == [c for c in ado.calls if c[0] == "POST" and c[1] == PERM_URL]

    for url, scope in ((BUILDS_URL, "Build (Read)"), (RELEASES_URL, "Release (Read)")):
        resp = _ok_responses()
        resp[url] = AdoError(403, "x", url)
        out = service.check_connection(FakeAdo(resp), SETTINGS)
        assert out["status"] == "FAILED"
        runs = out["probes"]["runs"]
        assert runs["status"] == "missing" and runs["http"] == 403 and runs["scope"] == scope
        assert f"Add {scope} to the PAT" in runs["fix"] and "/phr-fleet:setup" in runs["fix"]
        assert [p for p in out["problems"] if p.startswith("runs: ")]
        assert out["probes"]["build"] == {"status": "ok"}        # the other probes are unchanged

    resp = _ok_responses()
    resp[BUILDS_URL] = AdoError(403, "x", BUILDS_URL)
    resp[RELEASES_URL] = AdoError(403, "x", RELEASES_URL)
    runs = service.check_connection(FakeAdo(resp), SETTINGS)["probes"]["runs"]
    assert runs["scope"] == "Build (Read) and Release (Read)"


def test_check_connection_runs_probe_other_failures():
    resp = _ok_responses()
    resp[BUILDS_URL] = requests.ConnectionError("no route")
    runs = service.check_connection(FakeAdo(resp), SETTINGS)["probes"]["runs"]
    assert runs["status"] == "error" and "Could not reach Azure DevOps" in runs["fix"]
    resp = _ok_responses()
    resp[RELEASES_URL] = AdoError(500, "x", RELEASES_URL)
    runs = service.check_connection(FakeAdo(resp), SETTINGS)["probes"]["runs"]
    assert runs["status"] == "error" and runs["http"] == 500 and runs["scope"] == "Release (Read)"
    # a template with no CI or release definition of that name is not a scope problem
    resp = _ok_responses()
    resp[URLS["build"]] = {"count": 0, "value": []}
    resp[URLS["release"]] = {"count": 0, "value": []}
    ado = FakeAdo(resp)
    assert service.check_connection(ado, SETTINGS)["probes"]["runs"] == {"status": "ok"}
    assert not [c for c in ado.calls if c[1] in (BUILDS_URL, RELEASES_URL)]


def test_check_connection_permission_evaluation_is_informational():
    out = service.check_connection(FakeAdo(perm_response=AdoError(403, "x", PERM_URL)), SETTINGS)
    assert out["status"] == "OK"
    assert out["create_repository"] is None


@pytest.mark.parametrize("status", [401, 203])
def test_check_connection_invalid_pat(status):
    resp = {url: AdoError(status, "x", url) for url in URLS.values()}
    out = service.check_connection(FakeAdo(resp), SETTINGS)
    assert out["status"] == "FAILED"
    assert out["user"] is None
    assert out["problems"] == ["PAT invalid or expired \u2013 create a new one and re-enter it "
                               "(see /phr-fleet:setup)"]


def test_check_connection_wrong_org_project_and_network():
    resp = _ok_responses()
    resp[URLS["connection"]] = AdoError(404, "x", URLS["connection"])
    out = service.check_connection(FakeAdo(resp), SETTINGS)
    assert out["status"] == "FAILED" and "ado_org_url" in out["problems"][0]

    resp = _ok_responses()
    resp[URLS["project"]] = AdoError(404, "x", URLS["project"])
    out = service.check_connection(FakeAdo(resp), SETTINGS)
    assert out["status"] == "FAILED"
    assert "ado_project" in out["probes"]["project"]["fix"]

    resp = {url: requests.ConnectionError("no route") for url in URLS.values()}
    out = service.check_connection(FakeAdo(resp), SETTINGS)
    assert out["status"] == "FAILED"
    assert out["problems"][0].startswith("Could not reach Azure DevOps (ConnectionError)")


def test_check_connection_output_never_contains_pat(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY_PAT)
    resp = _ok_responses()
    resp[URLS["code"]] = AdoError(401, f"echo {DUMMY_PAT}", URLS["code"])
    resp[URLS["release"]] = AdoError(403, f"echo {DUMMY_PAT}", URLS["release"])
    for r in (resp, {url: AdoError(401, DUMMY_PAT, url) for url in URLS.values()}):
        assert DUMMY_PAT not in json.dumps(service.check_connection(FakeAdo(r), SETTINGS))


def _call(srv, name, args=None):
    """The tool's JSON result as a dict."""
    async def go():
        return await srv.call_tool(name, args or {})
    result = anyio.run(go)
    return json.loads(result.content[0].text)


def test_check_connection_tool_read_only(monkeypatch):
    listed = anyio.run(_server().list_tools)
    (tool,) = [t for t in listed if t.name == "check_connection"]
    assert tool.annotations.read_only_hint is True and tool.annotations.open_world_hint is True


def test_check_connection_tool_without_pat_returns_failed(monkeypatch):
    monkeypatch.delenv("ADO_PAT", raising=False)
    result = _call(_server(), "check_connection")
    assert result["status"] == "FAILED"
    assert (result["org"], result["project"]) == ("test-org", "Test Project")
    assert result["problems"] == ["Azure DevOps PAT not configured. Run /phr-fleet:setup."]


def test_check_connection_tool_unexpanded_user_config_pat_counts_as_missing(monkeypatch):
    monkeypatch.setenv("ADO_PAT", "${user_config.ado_pat}")
    result = _call(_server(), "check_connection")
    assert result["status"] == "FAILED"
    assert result["problems"] == ["Azure DevOps PAT not configured. Run /phr-fleet:setup."]
    assert "user_config" not in json.dumps(result)


def test_check_connection_tool_ok_and_no_pat_in_output(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY_PAT)
    monkeypatch.setattr(tools, "get_ado", lambda s=None: FakeAdo())
    result = _call(_server(), "check_connection")
    assert result["status"] == "OK" and result["user"] == "Dev Example"
    assert DUMMY_PAT not in json.dumps(result)


def test_check_connection_tool_missing_settings_returns_failed(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY_PAT)
    monkeypatch.setenv("ADO_ORG", "${user_config.ado_org_url}")
    result = _call(_server(), "check_connection")
    assert result["status"] == "FAILED"
    assert "ADO_ORG" in result["problems"][0] and "/phr-fleet:setup" in result["problems"][0]


# --------------------------------------------------------- final review M-8: settings notices
def test_whoami_and_check_connection_show_the_write_targets_notice(monkeypatch):
    from phr_fleet.core.settings import WRITE_TARGETS_NOTICE
    monkeypatch.setenv("ADO_PAT", DUMMY_PAT)
    monkeypatch.setattr(tools, "get_ado", lambda s=None: FakeAdo())
    for name in ("whoami", "check_connection"):
        assert "notices" not in _call(_server(), name), name
    monkeypatch.setenv("PHR_WRITE_TARGETS", "PHR-ZZTEST")
    for name in ("whoami", "check_connection"):
        assert _call(_server(), name)["notices"] == [WRITE_TARGETS_NOTICE], name
    monkeypatch.delenv("ADO_PAT")
    monkeypatch.setattr(tools, "get_ado", lambda s=None: (_ for _ in ()).throw(ToolError(PAT_MISSING_MESSAGE)))
    failed = _call(_server(), "check_connection")
    assert failed["status"] == "FAILED" and failed["notices"] == [WRITE_TARGETS_NOTICE]


# --------------------------------------------------------- final review I-2: Variable Groups (Read)
def test_variable_groups_probe_names_its_scope():
    resp = _ok_responses()
    resp[URLS["variable_groups"]] = AdoError(403, "x", URLS["variable_groups"])
    out = service.check_connection(FakeAdo(resp), SETTINGS)
    vg = out["probes"]["variable_groups"]
    assert out["status"] == "FAILED" and vg["scope"] == "Variable Groups (Read)"
    assert "Add Variable Groups (Read) to the PAT" in vg["fix"]


def test_scope_hint_for_variable_groups():
    from phr_fleet.core.ado import scope_hint
    assert scope_hint("GET", f"{CORE}/distributedtask/variablegroups/7") == (
        "reading variable groups", "Variable Groups (Read)")
