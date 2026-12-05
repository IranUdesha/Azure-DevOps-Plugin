"""client_inspect composes the read services; each section is independent (no network)."""
from types import SimpleNamespace

import pytest

from phr_devops.core.ado import AdoError
from phr_devops.toolsets.onboarding import service

SETTINGS = SimpleNamespace(release_template="PHR-ABC")
SECTIONS = ["repo", "ci", "policies", "groups", "release", "release_diff"]


@pytest.fixture
def patched(monkeypatch):
    calls = {}

    def rec(key, result):
        def fn(*a, **kw):
            calls[key] = a[1:]
            if isinstance(result, Exception):
                raise result
            return result
        return fn

    def setup(**overrides):
        res = {k: {"ok": k} for k in SECTIONS}
        res.update(overrides)
        monkeypatch.setattr(service.repos, "show_repo", rec("repo", res["repo"]))
        monkeypatch.setattr(service.pipelines, "show_ci", rec("ci", res["ci"]))
        monkeypatch.setattr(service.policies, "show_policies", rec("policies", res["policies"]))
        monkeypatch.setattr(service.security, "show_groups", rec("groups", res["groups"]))
        monkeypatch.setattr(service.release, "show_definition", rec("release", res["release"]))
        monkeypatch.setattr(service.release, "diff_definition", rec("release_diff", res["release_diff"]))
        return calls
    return setup


def test_all_sections(patched):
    calls = patched()
    out = service.inspect_client(object(), SETTINGS, "ril")
    assert out["client"] == "PHR-RIL"
    assert out["standards"] == "not yet defined (Phase 4)"
    for k in SECTIONS:
        assert out[k] == {"ok": k}
    assert out["warnings"] == []
    assert calls["release_diff"] == ("PHR-RIL", "PHR-ABC")
    assert calls["repo"] == ("PHR-RIL",)


def test_section_errors_are_isolated(patched):
    patched(repo=ValueError("repo missing"), ci=AdoError(404, "nope", "https://x"))
    out = service.inspect_client(object(), SETTINGS, "PHR-RIL")
    assert out["repo"] == {"error": "repo missing"}
    assert "error" in out["ci"]
    assert out["policies"] == {"ok": "policies"}
    assert out["release_diff"] == {"ok": "release_diff"}
    assert out["warnings"] == []


def test_auth_failures_add_warnings(patched):
    patched(groups=AdoError(403, "Forbidden", "https://x"), ci=AdoError(401, "Unauthorized", "https://y"))
    out = service.inspect_client(object(), SETTINGS, "ril")
    assert "error" in out["groups"] and "error" in out["ci"]
    assert len(out["warnings"]) == 2
    assert any(w.startswith("groups") and "missing scope?" in w for w in out["warnings"])
    assert any(w.startswith("ci") and "401" in w for w in out["warnings"])


def test_pat_masked_in_section_error(patched, monkeypatch):
    monkeypatch.setenv("ADO_PAT", "dummy-not-a-token")
    patched(repo=RuntimeError("boom dummy-not-a-token " + "x" * 1000))
    out = service.inspect_client(object(), SETTINGS, "ril")
    assert "dummy-not-a-token" not in out["repo"]["error"]
    assert len(out["repo"]["error"]) <= 300


def test_invalid_client_raises(patched):
    patched()
    with pytest.raises(ValueError):
        service.inspect_client(object(), SETTINGS, "bad name!")


def test_key_error_section_isolated(patched):
    patched(policies=KeyError("name"))
    out = service.inspect_client(object(), SETTINGS, "ril")
    assert "error" in out["policies"]
    for k in SECTIONS:
        if k != "policies":
            assert out[k] == {"ok": k}
