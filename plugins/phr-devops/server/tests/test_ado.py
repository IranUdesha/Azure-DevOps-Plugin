"""Generic read helpers on AdoClient, against a fake requests session (no network)."""
import pytest

from phr_devops.core.ado import AdoClient, AdoError

DUMMY = "dummy-not-a-token"


class FakeResponse:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = {} if body is None else body
        self.headers = headers or {}
        self.text = str(self._body)

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, params=None, json=None, timeout=None):
        self.calls.append({"method": method, "url": url, "params": dict(params or {}), "json": json})
        return self.responses.pop(0)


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
    monkeypatch.setattr("phr_devops.core.ado.time.sleep", lambda s: None)
    c = client([FakeResponse(status=503, headers={"Retry-After": "0"}), FakeResponse(body={"ok": 1})])
    assert c.get_json("https://x/a") == {"ok": 1}
    assert len(c.s.calls) == 2


def test_403_maps_to_forbidden_message():
    c = client([FakeResponse(status=403, body={"message": "raw server text"})])
    with pytest.raises(AdoError) as ei:
        c.get_json("https://x/secure")
    assert ei.value.status == 403
    assert "Forbidden: the PAT lacks a scope or permission for this call" in str(ei.value)
    assert DUMMY not in str(ei.value)


def test_401_is_unauthorized():
    c = client([FakeResponse(status=401)])
    with pytest.raises(AdoError) as ei:
        c.get_json("https://x/a")
    assert ei.value.status == 401
