import pytest

from phr_devops.core.ado import AdoError
from phr_devops.toolsets.policies import service


class FakeAdo:
    core = "https://x/core"

    def __init__(self, repo=True):
        self.repo = repo
        self.paged_calls = []

    def get_json(self, url, params=None):
        if url == f"{self.core}/git/repositories/PHR-RIL" and self.repo:
            return {"id": "repo-1", "name": "PHR-RIL"}
        raise AdoError(404, "nf", url)

    def get_paged(self, url, params=None, key="value"):
        self.paged_calls.append((url, params))
        scope = [{"repositoryId": "repo-1", "refName": "refs/heads/main", "matchKind": "Exact"}]
        return [
            {"id": 1, "isEnabled": True, "isBlocking": True,
             "type": {"id": "a", "displayName": "Minimum number of reviewers"},
             "settings": {"minimumApproverCount": 2, "creatorVoteCounts": False,
                          "resetOnSourcePush": True, "scope": scope}},
            {"id": 2, "isEnabled": True, "isBlocking": False,
             "type": {"id": "b", "displayName": "Build"},
             "settings": {"buildDefinitionId": 7, "displayName": "CI", "validDuration": 720,
                          "queueOnSourceUpdateOnly": True, "scope": scope}},
            {"id": 3, "isEnabled": False, "isBlocking": True,
             "type": {"id": "c", "displayName": "Work item linking"},
             "settings": {"scope": scope}},
            {"id": 4, "isEnabled": True, "isBlocking": True,
             "type": {"id": "d", "displayName": "Something new"},
             "settings": {"foo": 1, "scope": scope}},
        ]


def test_show_policies_summary():
    ado = FakeAdo()
    r = service.show_policies(ado, "ril")
    assert r["repo"] == "PHR-RIL" and r["count"] == 4
    assert ado.paged_calls == [(f"{FakeAdo.core}/git/policy/configurations",
                                {"repositoryId": "repo-1", "refName": "refs/heads/main"})]
    p = {x["id"]: x for x in r["policies"]}
    assert p[1]["settings"] == {"minimumApproverCount": 2, "creatorVoteCounts": False,
                                "resetOnSourcePush": True}
    assert p[2]["settings"]["buildDefinitionId"] == 7
    assert p[3]["isEnabled"] is False and p[3]["settings"] == {}
    assert p[4]["settings"] == {"foo": 1}


def test_branch_prefix_accepted():
    ado = FakeAdo()
    r = service.show_policies(ado, "PHR-RIL", "refs/heads/dev")
    assert r["branch"] == "refs/heads/dev" and r["count"] == 0  # fake scopes are all main
    assert ado.paged_calls[0][0] == f"{FakeAdo.core}/git/policy/configurations"
    assert ado.paged_calls[0][1] == {"repositoryId": "repo-1", "refName": "refs/heads/dev"}


def test_repo_not_found():
    with pytest.raises(ValueError, match="not found"):
        service.show_policies(FakeAdo(repo=False), "ril")


def test_no_display_name_and_truncation():
    class Many(FakeAdo):
        def get_paged(self, url, params=None, key="value"):
            return [{"id": i, "isEnabled": True, "isBlocking": True,
                     "type": {"id": "tid-%d" % i}, "settings": {"x": i}}
                    for i in range(service.MAX_POLICIES + 5)]

    r = service.show_policies(Many(), "ril")
    assert r["count"] == service.MAX_POLICIES and r["truncated"] is True
    assert r["policies"][0]["type"] == "tid-0"


def _cfg(i, *scope):
    return {"id": i, "isEnabled": True, "isBlocking": True, "type": {"displayName": "Build"},
            "settings": {"scope": list(scope)}}


def test_client_side_scope_filter():
    class Scoped(FakeAdo):
        def get_paged(self, url, params=None, key="value"):
            self.paged_calls.append((url, params))
            return [
                _cfg(1, {"repositoryId": "repo-1", "refName": "refs/heads/main", "matchKind": "Exact"}),
                _cfg(2, {"repositoryId": "REPO-1", "refName": "refs/heads/MAIN", "matchKind": "exact"}),
                _cfg(3, {"repositoryId": None, "refName": "refs/heads/", "matchKind": "Prefix"}),
                _cfg(4),                                                      # project-wide
                _cfg(5, {"repositoryId": "repo-1"}),                          # repo-wide
                _cfg(6, {"repositoryId": "other", "refName": "refs/heads/main", "matchKind": "Exact"}),
                _cfg(7, {"repositoryId": "repo-1", "refName": "refs/heads/dev", "matchKind": "Exact"}),
                _cfg(8, {"repositoryId": "repo-1", "refName": "refs/heads/rel", "matchKind": "Prefix"}),
                _cfg(9, {"repositoryId": "repo-1", "refName": "refs/heads/main", "matchKind": "Exact"},
                     {"repositoryId": "other", "refName": "refs/heads/x", "matchKind": "Exact"}),
                _cfg(10, {"repositoryId": "repo-1", "matchKind": "DefaultBranch"}),
            ]

    r = service.show_policies(Scoped(), "ril")
    assert [p["id"] for p in r["policies"]] == [1, 2, 3, 4, 5, 9, 10]
    assert r["count"] == 7
