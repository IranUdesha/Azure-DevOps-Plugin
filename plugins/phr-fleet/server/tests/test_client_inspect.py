"""client_inspect composes the read services; each section is independent (no network)."""
from types import SimpleNamespace

import pytest

from phr_fleet.core.ado import AdoError
from phr_fleet.toolsets.onboarding import service
from phr_fleet.toolsets.runs.initiate import History

SETTINGS = SimpleNamespace(release_template="PHR-ABC")
SECTIONS = ["repo", "ci", "policies", "groups", "release", "release_diff"]


def _fake_run_list(ci=None, release=None):
    """A run_list stand-in: ``ci`` / ``release`` are the single run (or an Exception) per kind."""
    def run_list(ado, settings, client=None, definition=None, kind="ci", top=10, status=None):
        one = ci if kind == "ci" else release
        if isinstance(one, Exception):
            raise one
        return {"definition": client, "kind": kind, "count": 0 if one is None else 1,
                "runs": [] if one is None else [one]}
    return run_list


@pytest.fixture
def patched(monkeypatch):
    calls = {}
    monkeypatch.setattr(service.runs, "run_list", _fake_run_list())
    monkeypatch.setattr(service.initiate, "history", lambda *a, **kw: History(False, False, None, None, None))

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


# ------------------------------------------------------------------ last runs
CI_RUN = {"id": 4001, "name": "20261209.1", "status": "completed", "result": "succeeded",
          "branch": "main", "tags": ["dab"], "created": "2026-12-09T10:00:00Z",
          "finished": "2026-12-09T10:05:00Z", "requested_by": "Some Person (free text)", "web": "https://x"}
REL_RUN = {"id": 5001, "name": "Release-1", "status": "active", "description": "free text",
           "created": "2026-12-09T11:00:00Z", "created_by": "Some Person", "web": "https://y"}


def test_inspect_shows_last_runs(patched, monkeypatch):
    patched()
    seen = {}

    def run_list(ado, settings, client=None, definition=None, kind="ci", top=10, status=None):
        seen[kind] = (client, top)
        return {"runs": [CI_RUN if kind == "ci" else REL_RUN]}

    def history(ado, settings, code):
        seen["history"] = code
        return History(True, True, 5555, "srv", "db")

    monkeypatch.setattr(service.runs, "run_list", run_list)
    monkeypatch.setattr(service.initiate, "history", history)
    out = service.inspect_client(object(), SETTINGS, "ril")
    assert out["last_runs"] == {
        "ci": {"id": 4001, "result": "succeeded", "finished": "2026-12-09T10:05:00Z"},
        "release": {"id": 5001, "status": "active"},
        "client_initiate": {"release_id": 5555, "dab_init_succeeded": True},
    }
    assert seen == {"ci": ("PHR-RIL", 1), "release": ("PHR-RIL", 1), "history": "ril"}
    assert out["warnings"] == []
    for k in SECTIONS:                       # the existing sections are untouched
        assert out[k] == {"ok": k}


def test_inspect_last_runs_none_when_no_runs(patched):
    patched()
    out = service.inspect_client(object(), SETTINGS, "ril")
    assert out["last_runs"] == {"ci": None, "release": None, "client_initiate": None}
    assert out["warnings"] == []


def test_inspect_runs_read_error_is_a_note(patched, monkeypatch):
    patched()
    monkeypatch.setattr(service.runs, "run_list",
                        _fake_run_list(ci=AdoError(403, "Forbidden", "https://x"), release=REL_RUN))
    monkeypatch.setattr(service.initiate, "history",
                        lambda *a, **kw: (_ for _ in ()).throw(ValueError("no Client-Initiate definition")))
    out = service.inspect_client(object(), SETTINGS, "ril")
    assert out["last_runs"] == {"ci": None, "release": {"id": 5001, "status": "active"},
                                "client_initiate": None}
    assert any(w.startswith("last_runs.ci") and "403" in w and "missing scope?" in w for w in out["warnings"])
    assert any(w.startswith("last_runs.client_initiate") and "no Client-Initiate definition" in w
               for w in out["warnings"])
    assert not any(w.startswith("last_runs.release") for w in out["warnings"])
    for k in SECTIONS:                       # a run-read failure never touches the sections
        assert out[k] == {"ok": k}


def test_inspect_runs_note_masks_pat(patched, monkeypatch):
    monkeypatch.setenv("ADO_PAT", "dummy-not-a-token")
    patched()
    monkeypatch.setattr(service.runs, "run_list",
                        _fake_run_list(ci=RuntimeError("boom dummy-not-a-token " + "x" * 1000)))
    out = service.inspect_client(object(), SETTINGS, "ril")
    joined = " ".join(out["warnings"])
    assert "dummy-not-a-token" not in joined
    assert all(len(w) <= 400 for w in out["warnings"])
