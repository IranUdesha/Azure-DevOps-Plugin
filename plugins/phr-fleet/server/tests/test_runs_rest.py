"""REST helpers for builds and releases (toolsets.runs.rest): method, URL, params, body."""
import pytest
import requests

from phr_fleet.toolsets.runs import rest

CORE = "https://dev.azure.com/o/p/_apis"
RM = "https://vsrm.dev.azure.com/o/p/_apis/release"


class FakeAdo:
    """Records every call as (method, url, params, body); answers from queued replies."""

    core = CORE
    rm = RM

    def __init__(self, *replies, raises=None):
        self.calls = []
        self.replies = list(replies)
        self.raises = raises

    def _do(self, method, url, params=None, body=None):
        self.calls.append((method, url, params, body))
        if self.raises is not None:
            raise self.raises
        return self.replies.pop(0) if self.replies else {}

    def get_json(self, url, params=None):
        return self._do("GET", url, params)

    def get_paged(self, url, params=None, key="value"):
        out = []
        for page in self._do("GET-PAGED", url, params):
            out.extend(page)
        return out

    def get_bytes(self, url, params=None, max_bytes=None):
        return self._do("GET-BYTES", url, params)

    def post_json(self, url, body, params=None):
        return self._do("POST", url, params, body)

    def put_json(self, url, body, params=None):
        return self._do("PUT", url, params, body)

    def patch_json(self, url, body, params=None):
        return self._do("PATCH", url, params, body)


# ---------------------------------------------------------------- definitions
def test_get_build_definition_by_name_exact_case_insensitive():
    ado = FakeAdo({"value": [{"id": 5, "name": "PHR-ABC-CI-x"}, {"id": 6, "name": "phr-abc-ci"}]})
    assert rest.get_build_definition_by_name(ado, "PHR-ABC-CI") == {"id": 6, "name": "phr-abc-ci"}
    assert ado.calls == [("GET", f"{CORE}/build/definitions", {"name": "PHR-ABC-CI"}, None)]


def test_get_build_definition_by_name_none_when_absent():
    assert rest.get_build_definition_by_name(FakeAdo({"value": []}), "nope") is None


def test_get_release_definition_by_name_uses_exact_match_search():
    ado = FakeAdo({"value": [{"id": 1, "name": "PHR-ABC"}, {"id": 2, "name": "PHR-ABC2"}]})
    assert rest.get_release_definition_by_name(ado, "phr-abc") == {"id": 1, "name": "PHR-ABC"}
    method, url, params, _ = ado.calls[0]
    assert (method, url) == ("GET", f"{RM}/definitions")
    assert params == {"searchText": "phr-abc", "isExactNameMatch": "true"}


def test_get_release_definition_by_name_none_when_absent():
    assert rest.get_release_definition_by_name(FakeAdo({"value": []}), "x") is None


# --------------------------------------------------------------------- builds
def test_list_builds_defaults_newest_first():
    ado = FakeAdo({"value": [{"id": 9}, {"id": 8}]})
    assert rest.list_builds(ado, 12) == [{"id": 9}, {"id": 8}]
    method, url, params, _ = ado.calls[0]
    assert (method, url) == ("GET", f"{CORE}/build/builds")
    assert params == {"definitions": 12, "$top": 10, "queryOrder": "queueTimeDescending"}


def test_list_builds_filters():
    ado = FakeAdo({"value": []})
    rest.list_builds(ado, 12, branch="main", top=3, tag="dab", result="succeeded")
    params = ado.calls[0][2]
    assert params["branchName"] == "refs/heads/main"
    assert params["tagFilters"] == "dab"
    assert params["resultFilter"] == "succeeded"
    assert params["$top"] == 3 and params["queryOrder"] == "queueTimeDescending"


def test_get_build():
    ado = FakeAdo({"id": 7, "status": "completed"})
    assert rest.get_build(ado, 7) == {"id": 7, "status": "completed"}
    assert ado.calls == [("GET", f"{CORE}/build/builds/7", None, None)]


def test_get_build_tags():
    ado = FakeAdo({"count": 2, "value": ["dab", "customizations"]})
    assert rest.get_build_tags(ado, 7) == ["dab", "customizations"]
    assert ado.calls == [("GET", f"{CORE}/build/builds/7/tags", None, None)]


def test_get_build_timeline():
    ado = FakeAdo({"records": [{"id": "a"}]})
    assert rest.get_build_timeline(ado, 7) == {"records": [{"id": "a"}]}
    assert ado.calls == [("GET", f"{CORE}/build/builds/7/timeline", None, None)]


def test_get_build_log_lines_url():
    ado = FakeAdo(b"one\ntwo\n")
    assert rest.get_build_log_lines(ado, 7, 4, tail=10) == ["one", "two"]
    assert ado.calls[0][:2] == ("GET-BYTES", f"{CORE}/build/builds/7/logs/4")


def test_log_tail_returns_last_n_lines():
    text = "\n".join(f"line {i}" for i in range(1, 11)).encode()
    assert rest.get_build_log_lines(FakeAdo(text), 7, 4, tail=3) == ["line 8", "line 9", "line 10"]
    assert rest.get_release_task_log_lines(FakeAdo(text), 1, 2, 3, 4, tail=2) == ["line 9", "line 10"]


def test_log_tail_zero_or_negative_is_empty():
    assert rest.get_build_log_lines(FakeAdo(b"a\nb\n"), 7, 4, tail=0) == []
    assert rest.get_build_log_lines(FakeAdo(b"a\nb\n"), 7, 4, tail=-1) == []


def test_log_json_value_shape_and_crlf_are_handled():
    assert rest.get_build_log_lines(FakeAdo(b'{"count": 3, "value": ["a", "b", "c"]}'), 7, 4, tail=2) == ["b", "c"]
    assert rest.get_build_log_lines(FakeAdo(b"a\r\nb\r\n"), 7, 4, tail=5) == ["a", "b"]


# ------------------------------------------------------------------- releases
def test_list_releases_default_top():
    ado = FakeAdo({"value": [{"id": 3}]})
    assert rest.list_releases(ado, 1) == [{"id": 3}]
    method, url, params, _ = ado.calls[0]
    assert (method, url) == ("GET", f"{RM}/releases")
    assert params == {"definitionId": 1, "$top": 10, "queryOrder": "descending"}


def test_list_releases_artifact_version_id():
    ado = FakeAdo({"value": []})
    rest.list_releases(ado, 1, top=5, artifact_version_id=4321)
    params = ado.calls[0][2]
    assert params["artifactVersionId"] == 4321 and params["$top"] == 5


def test_list_releases_top_none_pages_all():
    ado = FakeAdo([[{"id": 3}, {"id": 2}], [{"id": 1}]])
    assert rest.list_releases(ado, 1, top=None) == [{"id": 3}, {"id": 2}, {"id": 1}]
    method, url, params, _ = ado.calls[0]
    assert (method, url) == ("GET-PAGED", f"{RM}/releases")
    assert "$top" not in params and params["definitionId"] == 1


def test_get_release():
    ado = FakeAdo({"id": 3, "environments": []})
    assert rest.get_release(ado, 3) == {"id": 3, "environments": []}
    assert ado.calls == [("GET", f"{RM}/releases/3", None, None)]


def test_get_release_task_log_lines_url():
    ado = FakeAdo(b"x\ny\nz\n")
    assert rest.get_release_task_log_lines(ado, 3, 10, 11, 12, tail=2) == ["y", "z"]
    assert ado.calls[0][:2] == (
        "GET-BYTES", f"{RM}/releases/3/environments/10/deployPhases/11/tasks/12/logs")


def test_list_deployment_targets():
    ado = FakeAdo({"value": [{"id": 1, "tags": ["abc"]}]})
    assert rest.list_deployment_targets(ado, 7, tags=["abc", "web"]) == [{"id": 1, "tags": ["abc"]}]
    method, url, params, _ = ado.calls[0]
    assert (method, url) == ("GET", f"{CORE}/distributedtask/deploymentgroups/7/targets")
    assert params == {"tags": "abc,web"}


# --------------------------------------------------------------------- writes
def test_queue_build():
    ado = FakeAdo({"id": 99})
    assert rest.queue_build(ado, 12, "main") == {"id": 99}
    assert ado.calls == [("POST", f"{CORE}/build/builds", None,
                          {"definition": {"id": 12}, "sourceBranch": "refs/heads/main"})]


def test_add_build_tag_encodes_the_tag_and_returns_none():
    ado = FakeAdo({})
    assert rest.add_build_tag(ado, 99, "a b/c") is None
    method, url, params, body = ado.calls[0]
    assert (method, url, body) == ("PUT", f"{CORE}/build/builds/99/tags/a%20b%2Fc", None)


def test_create_release_minimal():
    ado = FakeAdo({"id": 5})
    assert rest.create_release(ado, 1, description="why") == {"id": 5}
    method, url, params, body = ado.calls[0]
    assert (method, url) == ("POST", f"{RM}/releases")
    assert body["definitionId"] == 1 and body["description"] == "why"
    assert "artifacts" not in body and "variables" not in body


def test_create_release_artifacts_and_variables():
    ado = FakeAdo({"id": 5})
    arts = [{"alias": "_ci", "instanceReference": {"id": "99", "name": "99"}}]
    rest.create_release(ado, 1, description="d", artifacts=arts, variables={"client_code": "abc"})
    body = ado.calls[0][3]
    assert body["artifacts"] == arts
    assert body["variables"] == {"client_code": {"value": "abc"}}


def test_redeploy_stage_patch_and_preview_api_version():
    ado = FakeAdo({"id": 10, "status": "inProgress"})
    assert rest.redeploy_stage(ado, 3, 10, "redeploy dab") == {"id": 10, "status": "inProgress"}
    assert ado.calls == [("PATCH", f"{RM}/releases/3/environments/10",
                          {"api-version": "7.1-preview.7"},
                          {"status": "inProgress", "comment": "redeploy dab"})]


def test_writes_are_never_retried():
    # Real AdoClient over a fake session: a Timeout on the POST propagates after one call.
    from phr_fleet.core.ado import AdoClient

    class Session:
        def __init__(self):
            self.calls = []

        def request(self, method, url, params=None, json=None, timeout=None):
            self.calls.append((method, url))
            raise requests.Timeout("slow")

    ado = AdoClient("o", "p", "fixture-secret-value")
    ado.s = Session()
    with pytest.raises(requests.Timeout):
        rest.queue_build(ado, 12, "main")
    assert ado.s.calls == [("POST", f"{CORE}/build/builds")]
    ado.s.calls.clear()
    with pytest.raises(requests.Timeout):
        rest.redeploy_stage(ado, 3, 10, "c")
    assert len(ado.s.calls) == 1 and ado.s.calls[0][0] == "PATCH"
    ado.s.calls.clear()
    with pytest.raises(requests.Timeout):
        rest.create_release(ado, 1, description="d")
    assert len(ado.s.calls) == 1
