import pytest

from phr_devops.core.ado import AdoError
from phr_devops.toolsets.pipelines import service

CORE = "https://dev.azure.com/o/p/_apis"
DEFS = f"{CORE}/build/definitions"
PERM = f"{CORE}/pipelines/pipelinePermissions/repository/proj1.pr1"
FIXTURE_SECRET = "fixture-secret-value"


class FakeAdo:
    core = CORE

    def __init__(self, json, paged):
        self.json, self.paged, self.calls = json, paged, []

    def get_json(self, url, params=None):
        self.calls.append((url, params))
        v = self.json.get(url)
        if v is None:
            raise AdoError(404, "nope", url)
        if isinstance(v, AdoError):
            raise v
        return v

    def get_paged(self, url, params=None, key="value"):
        return self.paged[url]


def _defn():
    return {"id": 7, "name": "PHR-RIL", "path": "\\Clients", "project": {"id": "proj1"},
            "repository": {"name": "PHR-RIL", "type": "TfsGit", "defaultBranch": "refs/heads/main"},
            "process": {"type": 2, "yamlFilename": "azure-pipelines.yml"},
            "queue": {"name": "Azure Pipelines", "pool": {"name": "Azure Pipelines"}},
            "triggers": [{"triggerType": "continuousIntegration", "branchFilters": ["+main"]}],
            "variables": {"Zed": {"value": FIXTURE_SECRET, "isSecret": True},
                          "alpha": {"value": "1"}}}


def _ado(perm):
    return FakeAdo({f"{DEFS}/7": _defn(),
                    f"{CORE}/git/repositories/PHR-Pipelines": {"id": "pr1"},
                    PERM: perm},
                   {DEFS: [{"id": 7, "name": "PHR-RIL"}, {"id": 8, "name": "PHR-RILX"}]})


def test_summary_and_masking():
    out = service.show_ci(_ado({"pipelines": [{"id": 7, "authorized": True}]}), "ril")
    assert out["id"] == 7 and out["path"] == "\\Clients" and out["queue"] == "Azure Pipelines"
    assert out["repository"]["type"] == "TfsGit"
    assert out["process"] == {"type": 2, "yamlFilename": "azure-pipelines.yml"}
    assert out["triggers"] == [{"type": "continuousIntegration", "branchFilters": ["+main"]}]
    assert out["variables"] == [{"name": "alpha", "isSecret": False}, {"name": "Zed", "isSecret": True}]
    assert out["pipelines_repo_authorized"] is True
    assert FIXTURE_SECRET not in str(out)


def test_full_masks_secret():
    out = service.show_ci(_ado({"allPipelines": {"authorized": True}}), "ril", full=True)
    assert FIXTURE_SECRET not in str(out["raw"])


def test_not_authorized():
    out = service.show_ci(_ado({"pipelines": [{"id": 9, "authorized": True}]}), "ril")
    assert out["pipelines_repo_authorized"] is False


@pytest.mark.parametrize("status", [400, 403, 404])
def test_unknown_on_forbidden(status):
    out = service.show_ci(_ado(AdoError(status, "x")), "ril")
    assert out["pipelines_repo_authorized"] == "unknown" and out["note"]


def test_zero_matches():
    ado = FakeAdo({}, {DEFS: [{"id": 8, "name": "PHR-RILX"}]})
    with pytest.raises(ValueError, match="not found"):
        service.show_ci(ado, "ril")


def test_multiple_matches():
    ado = FakeAdo({}, {DEFS: [{"id": 1, "name": "PHR-RIL", "path": "\\a"},
                              {"id": 2, "name": "phr-ril", "path": "\\b"}]})
    with pytest.raises(ValueError, match="2 CI build definitions"):
        service.show_ci(ado, "PHR-RIL")


def test_permissions_call_uses_preview_api_version():
    ado = _ado({"allPipelines": {"authorized": True}})
    service.show_ci(ado, "ril")
    assert [p for u, p in ado.calls if u == PERM] == [{"api-version": "7.1-preview.1"}]


def test_full_masks_secret_looking_names_and_values():
    ado = _ado({"allPipelines": {"authorized": True}})
    defn = ado.json[f"{DEFS}/7"]
    defn["variables"]["db_password"] = {"value": "plain-pw-9"}
    defn["variables"]["conn"] = {"value": "Server=x;Password=conn-pw-8;"}
    out = service.show_ci(ado, "ril", full=True)
    text = str(out)
    assert "plain-pw-9" not in text and "conn-pw-8" not in text
    assert out["raw"]["variables"]["db_password"]["value"] == "<masked>"
    assert out["raw"]["variables"]["alpha"]["value"] == "1"
