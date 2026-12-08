"""Generic read helpers on AdoClient, against a fake requests session (no network)."""
import pytest
import requests

from phr_fleet.core.ado import MAX_RETRY_SLEEP_S, AdoClient, AdoError, _retry_delay

DUMMY = "dummy-not-a-token"


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = {} if body is None else body
        self.headers = headers or {}
        self.text = str(self._body)

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, params=None, json=None, timeout=None):
        self.calls.append({"method": method, "url": url, "params": dict(params or {}), "json": json})
        nxt = self.responses.pop(0)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt


def client(responses):
    c = AdoClient("Org", "My Project", DUMMY)
    c.s = FakeSession(responses)
    return c


def test_base_urls():
    c = AdoClient("Org", "My Project", DUMMY)
    assert c.org_api == "https://dev.azure.com/Org/_apis"
    assert c.core == "https://dev.azure.com/Org/My%20Project/_apis"
    assert c.rm == "https://vsrm.dev.azure.com/Org/My%20Project/_apis/release"
    assert c.vssps == "https://vssps.dev.azure.com/Org/_apis"


def test_get_json_sends_api_version_and_params():
    c = client([FakeResponse(body={"id": 7})])
    assert c.get_json("https://x/a", {"q": 1}) == {"id": 7}
    call = c.s.calls[0]
    assert call["method"] == "GET"
    assert call["params"] == {"q": 1, "api-version": "7.1"}


def test_get_paged_follows_continuation_token():
    c = client([
        FakeResponse(body={"value": [1, 2]}, headers={"x-ms-continuationtoken": "t1"}),
        FakeResponse(body={"value": [3]}, headers={"x-ms-continuationtoken": "t2"}),
        FakeResponse(body={"value": [4]}),
    ])
    assert c.get_paged("https://x/list", {"$top": 2}) == [1, 2, 3, 4]
    tokens = [call["params"].get("continuationToken") for call in c.s.calls]
    assert tokens == [None, "t1", "t2"]
    assert all(call["params"]["$top"] == 2 for call in c.s.calls)


def test_get_paged_custom_key_and_missing_key():
    c = client([FakeResponse(body={"items": ["a"]})])
    assert c.get_paged("https://x/list", key="items") == ["a"]
    c = client([FakeResponse(body={"count": 0})])
    assert c.get_paged("https://x/list") == []


def test_get_paged_stops_on_repeated_token():
    c = client([
        FakeResponse(body={"value": [1]}, headers={"x-ms-continuationtoken": "same"}),
        FakeResponse(body={"value": [2]}, headers={"x-ms-continuationtoken": "same"}),
    ])
    assert c.get_paged("https://x/list") == [1, 2]
    assert len(c.s.calls) == 2


def test_post_query_posts_body_once_even_on_5xx():
    c = client([FakeResponse(status=503, body={"message": "busy"})])
    with pytest.raises(AdoError) as ei:
        c.post_query("https://x/query", {"evaluations": []})
    assert ei.value.status == 503
    assert len(c.s.calls) == 1
    assert c.s.calls[0]["method"] == "POST"
    assert c.s.calls[0]["json"] == {"evaluations": []}


def test_post_query_returns_json():
    c = client([FakeResponse(body={"evaluations": [{"value": True}]})])
    assert c.post_query("https://x/query", {}) == {"evaluations": [{"value": True}]}


def test_get_retries_on_503(monkeypatch):
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)
    c = client([FakeResponse(status=503, headers={"Retry-After": "0"}), FakeResponse(body={"ok": 1})])
    assert c.get_json("https://x/a") == {"ok": 1}
    assert len(c.s.calls) == 2


def test_403_on_unknown_url_gives_generic_scope_message():
    c = client([FakeResponse(status=403, body={"message": "raw server text"})])
    with pytest.raises(AdoError) as ei:
        c.get_json("https://x/secure")
    assert ei.value.status == 403
    assert ("PAT is missing a required scope or permission for this call. "
            "Check the PAT's scopes, see /phr-fleet:setup.") in str(ei.value)
    assert "raw server text" not in str(ei.value)
    assert DUMMY not in str(ei.value)


@pytest.mark.parametrize("status", [401, 203])
def test_401_and_203_say_pat_invalid_or_expired(status):
    c = client([FakeResponse(status=status)])
    with pytest.raises(AdoError) as ei:
        c.get_json("https://x/a")
    assert ei.value.status == status
    assert ("PAT invalid or expired – create a new one and re-enter it "
            "(see /phr-fleet:setup)") in str(ei.value)
    assert DUMMY not in str(ei.value)


def _forbidden(call):
    """Run ``call(client)`` against a 403 and return the AdoError."""
    c = client([FakeResponse(status=403, body={"message": "x"})])
    with pytest.raises(AdoError) as ei:
        call(c)
    assert ei.value.status == 403
    assert DUMMY not in str(ei.value)
    return str(ei.value)


@pytest.mark.parametrize("call, operation, scope", [
    (lambda c: c.get_json(f"{c.rm}/definitions"), "reading release definitions", "Release (Read)"),
    (lambda c: c.update_release_definition({"id": 1}), "writing release definitions",
     "Release (Read, write & execute)"),
    (lambda c: c.create_release_definition({"name": "x"}), "writing release definitions",
     "Release (Read, write & execute)"),
    (lambda c: c.get_json(f"{c.core}/build/definitions"), "reading build definitions", "Build (Read)"),
    (lambda c: c.get_json(f"{c.core}/pipelines/pipelinePermissions/repository/r1"),
     "reading pipeline permissions", "Build (Read)"),
    (lambda c: c.get_json(f"{c.core}/git/repositories"), "reading Git repositories", "Code (Read)"),
    (lambda c: c.get_json(f"{c.core}/distributedtask/deploymentgroups"), "reading deployment groups",
     "Deployment Group (Read & manage)"),
    (lambda c: c.get_json(f"{c.vssps}/identities"), "reading identities", "Identity (Read)"),
    (lambda c: c.get_json(f"{c.vssps}/graph/groups"), "reading security groups (Graph)", "Graph (Read)"),
    (lambda c: c.get_json(f"{c.org_api}/projects/p"), "reading projects", "Project and Team (Read)"),
])
def test_403_names_operation_and_likely_scope(call, operation, scope):
    msg = _forbidden(call)
    assert (f"PAT is missing a required scope for {operation} (likely: {scope}). "
            "Add it to the PAT, see /phr-fleet:setup.") in msg


def test_403_on_permission_evaluation_says_scope_unknown():
    msg = _forbidden(lambda c: c.post_query(f"{c.org_api}/security/permissionevaluationbatch", {}))
    assert "PAT is missing a required scope for permission evaluation" in msg
    assert "likely: unknown" in msg


def test_error_messages_never_contain_pat_or_auth_header(caplog):
    import logging
    c = AdoClient("Org", "P", DUMMY)
    c.s = FakeSession([FakeResponse(status=401), FakeResponse(status=403)])
    caplog.set_level(logging.DEBUG)
    msgs = []
    for _ in range(2):
        with pytest.raises(AdoError) as ei:
            c.get_json(f"{c.core}/git/repositories")
        msgs.append(str(ei.value))
    text = " ".join(msgs) + caplog.text
    assert DUMMY not in text
    assert "Authorization" not in text and "Basic " not in text


@pytest.mark.parametrize("body", [[1, 2], "text", 42, ValueError("not json")])
def test_get_json_rejects_non_object(body):
    c = client([FakeResponse(body=body)])
    with pytest.raises(AdoError) as ei:
        c.get_json("https://x/a")
    assert "Unexpected response shape" in str(ei.value)
    assert ei.value.status == 200


def test_post_query_rejects_non_object():
    c = client([FakeResponse(body=[1])])
    with pytest.raises(AdoError, match="Unexpected response shape"):
        c.post_query("https://x/q", {})


def test_get_paged_null_value_is_empty_and_non_list_is_error():
    c = client([FakeResponse(body={"value": None})])
    assert c.get_paged("https://x/list") == []
    c = client([FakeResponse(body={"value": {"not": "a list"}})])
    with pytest.raises(AdoError, match="Unexpected response shape"):
        c.get_paged("https://x/list")


@pytest.mark.parametrize("header, attempt, expected", [
    ("5", 0, 5),
    ("0", 1, 0),
    (None, 0, 2),
    (None, 1, 4),
    ("Wed, 21 Oct 2026 07:28:00 GMT", 0, 2),   # HTTP-date form: fall back to backoff
    ("1.5", 1, 4),
    ("-3", 0, 2),
    ("3600", 0, MAX_RETRY_SLEEP_S),
    (None, 10, MAX_RETRY_SLEEP_S),
])
def test_retry_delay(header, attempt, expected):
    assert _retry_delay(header, attempt) == expected
    assert MAX_RETRY_SLEEP_S == 30


def test_retry_after_date_header_does_not_crash(monkeypatch):
    slept = []
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", slept.append)
    c = client([FakeResponse(status=429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
                FakeResponse(status=503, headers={"Retry-After": "99999"}),
                FakeResponse(body={"ok": 1})])
    assert c.get_json("https://x/a") == {"ok": 1}
    assert slept == [2, 30]


def test_base_urls_quote_org_and_project_segments():
    from phr_fleet.core.ado import AdoClient, seg
    c = AdoClient("PeoplesHR", "My Project/x", "dummy-not-a-token")
    assert c.core == "https://dev.azure.com/PeoplesHR/My%20Project%2Fx/_apis"
    assert c.rm == "https://vsrm.dev.azure.com/PeoplesHR/My%20Project%2Fx/_apis/release"
    assert seg("a/b c") == "a%2Fb%20c" and seg(7) == "7"


def test_preview_api_versions_defined_once():
    from pathlib import Path
    from phr_fleet.core import ado
    assert ado.GRAPH_API_VERSION == ado.PIPELINE_PERMISSIONS_API_VERSION == "7.1-preview.1"
    pkg = Path(ado.__file__).resolve().parent.parent
    offenders = [str(f.relative_to(pkg)) for f in pkg.rglob("*.py")
                 if '"7.1-preview.1"' in f.read_text(encoding="utf-8") and f.name != "ado.py"]
    assert offenders == []


# ------------------------------------------------------------- generic writes
@pytest.mark.parametrize("name,method", [("post_json", "POST"), ("patch_json", "PATCH")])
def test_post_and_patch_are_sent_once_even_on_5xx(name, method):
    c = client([FakeResponse(status=503, body={"message": "busy"})])
    with pytest.raises(AdoError):
        getattr(c, name)("https://x/w", {"a": 1})
    assert len(c.s.calls) == 1
    assert c.s.calls[0]["method"] == method and c.s.calls[0]["json"] == {"a": 1}


def test_put_json_is_retried_and_returns_json(monkeypatch):
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)
    c = client([FakeResponse(status=503, headers={"Retry-After": "0"}), FakeResponse(body={"id": 1})])
    assert c.put_json("https://x/w", {"a": 1}, {"path": r"\F"}) == {"id": 1}
    assert [k["method"] for k in c.s.calls] == ["PUT", "PUT"]
    assert c.s.calls[0]["params"] == {"path": r"\F", "api-version": "7.1"}


def test_write_409_raises_revision_conflict():
    from phr_fleet.core.ado import RevisionConflict
    c = client([FakeResponse(status=409, body={"message": "conflict"})])
    with pytest.raises(RevisionConflict):
        c.post_json("https://x/w", {})


class BytesResponse(FakeResponse):
    def __init__(self, content, status=200):
        super().__init__(status=status)
        self.content = content


def test_get_bytes_returns_raw_body_and_enforces_cap():
    c = client([BytesResponse(b"\x00\x01bin")])
    assert c.get_bytes("https://x/blob", {"$format": "octetstream"}) == b"\x00\x01bin"
    c = client([BytesResponse(b"12345")])
    with pytest.raises(AdoError):
        c.get_bytes("https://x/blob", max_bytes=4)


def test_403_on_policy_configurations_names_code_scopes():
    from phr_fleet.core.ado import forbidden_message
    url = "https://dev.azure.com/O/P/_apis/policy/configurations"
    assert "Code (Read & write)" in forbidden_message("POST", url)
    assert "Code (Read)" in forbidden_message("GET", url + "?repositoryId=x")


@pytest.mark.parametrize("method,path,scope", [
    ("POST", "_apis/git/repositories", "Code (Read, write & manage)"),
    ("POST", "_apis/git/repositories/r/pushes", "Code (Read & write)"),
    ("POST", "_apis/build/definitions", "Build (Read & execute)"),
    ("PUT", "_apis/build/folders", "Build (Read & execute)"),
    ("PATCH", "_apis/pipelines/pipelinepermissions/repository/x", "Pipeline Resources (Use & manage)"),
    ("POST", "_apis/accesscontrolentries/ns", "Security (Manage)"),
])
def test_403_on_writes_names_the_write_scope(method, path, scope):
    from phr_fleet.core.ado import forbidden_message
    assert scope in forbidden_message(method, f"https://dev.azure.com/O/P/{path}")


def test_403_on_graph_group_create_names_graph_manage():
    from phr_fleet.core.ado import forbidden_message
    assert "Graph (Read & manage)" in forbidden_message("POST", "https://vssps.dev.azure.com/O/_apis/graph/groups")


def test_scope_hint_graph_delete_names_graph_manage():
    from phr_fleet.core.ado import SCOPE_GRAPH_MANAGE, scope_hint
    expected = ("creating security groups or changing group members (Graph)", SCOPE_GRAPH_MANAGE)
    for method in ("DELETE", "PUT", "POST"):
        assert scope_hint(method, "https://vssps.dev.azure.com/O/_apis/graph/memberships/u/g") == expected
    assert scope_hint("GET", "https://vssps.dev.azure.com/O/_apis/graph/groups")[1] == "Graph (Read)"


def test_delete_json_not_retried_and_returns_empty_on_204(monkeypatch):
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)
    c = client([FakeResponse(status=204)])
    url = "https://vssps.dev.azure.com/O/_apis/graph/memberships/u/g"
    assert c.delete_json(url, {"api-version": "7.1-preview.1"}) == {}
    assert c.s.calls == [{"method": "DELETE", "url": url, "json": None,
                          "params": {"api-version": "7.1-preview.1"}}]
    busy = client([FakeResponse(status=503, body={"message": "busy"}), FakeResponse(status=204)])
    with pytest.raises(AdoError):
        busy.delete_json(url)
    assert len(busy.s.calls) == 1 and busy.s.calls[0]["params"] == {"api-version": "7.1"}
    dropped = client([DROP, FakeResponse(status=204)])
    with pytest.raises(requests.ConnectionError):
        dropped.delete_json(url)
    assert len(dropped.s.calls) == 1


def test_delete_json_returns_object_body_and_raises_on_errors():
    assert client([FakeResponse(body={"ok": 1})]).delete_json("https://x/d") == {"ok": 1}
    with pytest.raises(AdoError):
        client([FakeResponse(status=404, body={"message": "no"})]).delete_json("https://x/d")


# ------------------------------------------- dropped connections (no status)
DROP = requests.ConnectionError("Remote end closed connection without response")


@pytest.mark.parametrize("exc", [DROP, requests.ReadTimeout("read timed out")])
def test_get_retries_on_dropped_connection(monkeypatch, exc):
    slept = []
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", slept.append)
    c = client([exc, FakeResponse(body={"ok": 1})])
    assert c.get_json("https://x/a") == {"ok": 1}
    assert len(c.s.calls) == 2 and slept == [2]


def test_get_paged_and_get_bytes_retry_on_dropped_connection(monkeypatch):
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)
    c = client([FakeResponse(body={"value": [1]}, headers={"x-ms-continuationtoken": "t"}),
                DROP, FakeResponse(body={"value": [2]})])
    assert c.get_paged("https://x/list") == [1, 2]
    blob = FakeResponse()
    blob.content = b"bytes"
    c = client([DROP, blob])
    assert c.get_bytes("https://x/blob") == b"bytes"


def test_get_gives_up_after_three_dropped_connections(monkeypatch):
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)
    c = client([DROP, DROP, DROP])
    with pytest.raises(requests.ConnectionError):
        c.get_json("https://x/a")
    assert len(c.s.calls) == 3


@pytest.mark.parametrize("call", ["post_json", "put_json", "patch_json", "post_query"])
def test_writes_are_never_retried_on_dropped_connection(monkeypatch, call):
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)
    c = client([DROP, FakeResponse(body={"id": 1})])
    with pytest.raises(requests.ConnectionError):
        getattr(c, call)("https://x/w", {"a": 1})
    assert len(c.s.calls) == 1
