import pytest

from phr_devops.core.ado import AdoError
from phr_devops.toolsets.repos import service

CORE = "https://dev.azure.com/o/p/_apis"


class FakeAdo:
    core = CORE

    def __init__(self, json=None, paged=None):
        self.json, self.paged = json or {}, paged or {}

    def get_json(self, url, params=None):
        if url not in self.json:
            raise AdoError(404, "nope", url)
        return self.json[url]

    def get_paged(self, url, params=None, key="value"):
        return self.paged[url]


def _ado(branches=("refs/heads/main", "refs/heads/dev")):
    return FakeAdo(
        {f"{CORE}/git/repositories/PHR-RIL": {
            "id": "r1", "name": "PHR-RIL", "defaultBranch": "refs/heads/main", "size": 10,
            "isDisabled": False, "webUrl": "https://x/PHR-RIL"}},
        {f"{CORE}/git/repositories/r1/refs": [{"name": b} for b in branches]})


def test_show_repo():
    out = service.show_repo(_ado(), "ril")
    assert out["id"] == "r1" and out["branches"] == ["dev", "main"] and out["has_main"] is True
    assert out["isDisabled"] is False and "raw" not in out


def test_no_main():
    assert service.show_repo(_ado(("refs/heads/dev",)), "PHR-RIL")["has_main"] is False


def test_not_found():
    with pytest.raises(ValueError, match="not found"):
        service.show_repo(FakeAdo(), "ZZZ")


def test_other_error_propagates():
    class Boom(FakeAdo):
        def get_json(self, url, params=None):
            raise AdoError(403, "no", url)
    with pytest.raises(AdoError):
        service.show_repo(Boom(), "ril")


def test_full_has_raw():
    assert service.show_repo(_ado(), "ril", full=True)["raw"]["id"] == "r1"


def test_disabled_repo_skips_refs():
    ado = FakeAdo({f"{CORE}/git/repositories/PHR-OFF": {"id": "r2", "name": "PHR-OFF", "isDisabled": True}})
    out = service.show_repo(ado, "off")  # get_paged would KeyError if called
    assert out["branches"] == [] and out["branches_note"] == "repository is disabled"
    assert out["isDisabled"] is True
    assert out["has_main"] is None


def test_branches_capped_but_has_main_uses_full_list():
    names = [f"refs/heads/feature/{i:04d}" for i in range(300)] + ["refs/heads/main"]
    out = service.show_repo(_ado(names), "ril")
    assert len(out["branches"]) == service.MAX_BRANCHES == 200
    assert "main" not in out["branches"] and out["has_main"] is True
    assert out["truncated"] == {"shown": 200, "total": 301}
    assert "truncated" not in service.show_repo(_ado(), "ril")
