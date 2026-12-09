"""Read tools of the runs toolset (toolsets.runs.service). No network: REST is faked."""
import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from phr_fleet.core.settings import Settings
from phr_fleet.toolsets.runs import logs, rest, service

FIXTURES = Path(__file__).resolve().parent / "fixtures"
RELEASE = json.loads((FIXTURES / "runs" / "release_abc.json").read_text(encoding="utf-8"))
SECRET = "fixture-secret-value"
NOW = datetime(2026, 12, 9, 12, 0, 0, tzinfo=timezone.utc)


def _settings():
    return Settings.from_env()


class Fake:
    """Fake REST layer for the read functions the service uses; records calls."""

    def __init__(self, monkeypatch, *, builds=None, build=None, tags=None, timeline=None,
                 releases=None, release=None, build_def=None, release_def=None):
        self.calls = []
        self.builds, self.releases = builds or [], releases or []
        self.build, self.release = build, release
        self.tags = tags if tags is not None else ["dab", "customizations"]
        self.timeline = timeline or {"records": []}
        self.build_def = build_def if build_def is not None else {"id": 11, "name": "PHR-ABC"}
        self.release_def = release_def if release_def is not None else {"id": 22, "name": "PHR-ABC"}

        def patch(name, fn):
            def f(ado, *a, **kw):
                self.calls.append((name, a, kw))
                return fn(*a, **kw)
            monkeypatch.setattr(rest, name, f)

        patch("get_build_definition_by_name", lambda name: self.build_def)
        patch("get_release_definition_by_name", lambda name: self.release_def)
        patch("list_builds", lambda definition_id, **kw: list(self.builds))
        patch("list_releases", lambda definition_id, **kw: list(self.releases))
        patch("get_build", lambda build_id: self.build)
        patch("get_build_tags", lambda build_id: list(self.tags))
        patch("get_build_timeline", lambda build_id: self.timeline)
        patch("get_release", lambda release_id: self.release)

    def names(self):
        return [c[0] for c in self.calls]

    def call(self, name):
        return next(c for c in self.calls if c[0] == name)


def _build(bid=4001, **kw):
    b = {"id": bid, "buildNumber": "20261209.1", "status": "completed", "result": "succeeded",
         "sourceBranch": "refs/heads/main", "sourceVersion": "0123456789abcdef0123456789abcdef01234567",
         "tags": ["dab"], "queueTime": "2026-12-09T10:00:00Z",
         "requestedFor": {"displayName": "Some Person"},
         "finishTime": "2026-12-09T10:05:00Z", "definition": {"id": 11, "name": "PHR-ABC"}}
    b.update(kw)
    return b


def _release(**kw):
    r = copy.deepcopy(RELEASE)
    r.update(kw)
    return r


# ------------------------------------------------------------------- run_list
def test_run_list_client_ci_and_release(monkeypatch):
    f = Fake(monkeypatch, builds=[_build(4002), _build(4001)],
             releases=[{"id": 5002, "name": "Release-2", "status": "active", "description": "by hand",
                        "createdOn": "2026-12-09T11:00:00Z", "createdBy": {"displayName": "Some Person"},
                        "_links": {"web": {"href": "https://x/r/5002"}}}])
    ci = service.run_list(None, _settings(), client="abc", top=2)
    assert ci["definition"] == "PHR-ABC" and ci["kind"] == "ci"
    assert [r["id"] for r in ci["runs"]] == [4002, 4001]
    first = ci["runs"][0]
    assert first["name"] == "20261209.1" and first["branch"] == "main" and first["commit"] == "01234567"
    assert first["tags"] == ["dab"] and first["requested_by"] == "Some Person"
    assert first["created"] == "2026-12-09T10:00:00Z"
    assert f.call("get_build_definition_by_name")[1] == ("PHR-ABC",)
    assert f.call("list_builds")[1] == (11,) and f.call("list_builds")[2]["top"] == 2

    rel = service.run_list(None, _settings(), client="PHR-abc", kind="release")
    assert rel["definition"] == "PHR-ABC" and rel["kind"] == "release"
    assert rel["runs"][0]["id"] == 5002 and rel["runs"][0]["created_by"] == "Some Person"
    assert rel["runs"][0]["web"] == "https://x/r/5002"
    assert f.call("get_release_definition_by_name")[1] == ("PHR-ABC",)

    named = service.run_list(None, _settings(), definition="Client-Initiate", kind="release")
    assert named["definition"] == "Client-Initiate"
    assert f.calls[-2][1] == ("Client-Initiate",)


def test_run_list_scrubs_free_text(monkeypatch):
    Fake(monkeypatch, releases=[{"id": 1, "name": "R", "status": "active",
                                 "description": f"deploy password={SECRET}"}])
    out = service.run_list(None, _settings(), client="abc", kind="release")
    assert SECRET not in json.dumps(out)


def test_run_list_status_filter(monkeypatch):
    # A result (failed) is filtered by Azure DevOps; a status (inProgress) is filtered here.
    f = Fake(monkeypatch, builds=[_build(1, result="failed")])
    out = service.run_list(None, _settings(), client="abc", status="Failed")
    assert f.call("list_builds")[2].get("result") == "failed"
    assert [r["id"] for r in out["runs"]] == [1]
    f.builds = [_build(1, result="failed"), _build(2, status="inProgress", result=None)]
    out = service.run_list(None, _settings(), client="abc", status="inProgress")
    assert f.calls[-1][2].get("result") is None
    assert [r["id"] for r in out["runs"]] == [2]


@pytest.mark.parametrize("kw", [{}, {"client": "abc", "definition": "X"}])
def test_run_list_needs_exactly_one_of_client_definition(monkeypatch, kw):
    Fake(monkeypatch)
    with pytest.raises(ValueError, match="exactly one of client or definition"):
        service.run_list(None, _settings(), **kw)


def test_run_list_validates_kind_top_and_missing_definition(monkeypatch):
    Fake(monkeypatch, build_def={})
    with pytest.raises(ValueError, match="kind"):
        service.run_list(None, _settings(), client="abc", kind="deploy")
    with pytest.raises(ValueError, match="top"):
        service.run_list(None, _settings(), client="abc", top=0)
    with pytest.raises(ValueError, match="no CI build definition named PHR-ABC"):
        service.run_list(None, _settings(), client="abc")


# ------------------------------------------------------------------- run_show
def test_run_show_release_includes_expected_stages_and_verdict(monkeypatch):
    rel = _release(description=f"api_key={SECRET}", variables={"secret_thing": {"value": SECRET}})
    rel["environments"][1]["status"] = "inProgress"
    rel["environments"][1]["preDeployApprovals"] = [
        {"id": 1, "status": "pending", "approver": {"displayName": "Some Approver"}}]
    f = Fake(monkeypatch, release=rel, tags=["dab"])
    out = service.run_show(None, _settings(), release_id=5001)
    assert out["release_id"] == 5001 and out["build_id"] == 4001 and out["build_tags"] == ["dab"]
    assert out["verdict"]["state"] == "waiting_for_approval"
    stages = {s["name"]: s for s in out["stages"]}
    assert stages["Deploy DB"]["expected"] is True and stages["Deploy DB"]["status"] == "succeeded"
    assert stages["Deploy Scripts"]["expected"] is False and stages["Deploy Scripts"]["reason"]
    assert stages["Deploy DAB"]["attempt"] == 1
    assert stages["Deploy DAB"]["pending_approvals"] == ["Some Approver"]
    text = json.dumps(out)
    assert SECRET not in text and "variables" not in out
    assert f.call("get_build_tags")[1] == (4001,)


def test_run_show_initiate_release_uses_initiate_verdict(monkeypatch):
    rel = _release(releaseDefinition={"id": 9, "name": "Client-Initiate"})
    f = Fake(monkeypatch, release=rel)
    out = service.run_show(None, _settings(), release_id=5001)
    assert "get_build_tags" not in f.names()
    assert out["build_id"] is None and out["verdict"]["state"] in {"passed", "failed", "running", "unknown",
                                                                   "waiting_for_approval"}
    assert all(s["expected"] for s in out["stages"])


def test_run_show_release_whose_build_is_gone_is_unknown(monkeypatch):
    rel = _release(artifacts=[])
    Fake(monkeypatch, release=rel)
    out = service.run_show(None, _settings(), release_id=5001)
    assert out["verdict"]["state"] == "unknown" and "build" in out["verdict"]["detail"]


def test_run_show_build(monkeypatch):
    timeline = {"records": [
        {"id": "s1", "type": "Stage", "name": "Build", "result": "succeeded", "state": "completed"},
        {"id": "t1", "type": "Task", "name": "Compile", "result": "failed", "state": "completed",
         "issues": [{"message": "x"}]}]}
    f = Fake(monkeypatch, build=_build(), tags=["dab"], timeline=timeline,
             releases=[{"id": 5001, "name": "Release-1", "status": "active"}])
    out = service.run_show(None, _settings(), build_id=4001)
    assert out["build_id"] == 4001 and out["tags"] == ["dab"] and out["result"] == "succeeded"
    assert out["commit"] == "01234567" and out["branch"] == "main"
    assert out["timeline"]["counts"] == {"Stage": {"succeeded": 1}, "Task": {"failed": 1}}
    assert out["releases"][0]["id"] == 5001
    assert f.call("list_releases")[1] == (22,) and f.call("list_releases")[2]["artifact_version_id"] == 4001


def test_run_show_needs_exactly_one_id(monkeypatch):
    Fake(monkeypatch)
    for kw in ({}, {"build_id": 1, "release_id": 2}, {"build_id": 0}, {"build_id": True}):
        with pytest.raises(ValueError):
            service.run_show(None, _settings(), **kw)


# ----------------------------------------------------------------- run_status
@pytest.mark.parametrize("status,result,state", [
    ("notStarted", None, "queued"), ("postponed", None, "queued"),
    ("inProgress", None, "running"), ("cancelling", None, "running"),
    ("completed", "failed", "failed"), ("completed", "canceled", "canceled"),
    ("completed", "partiallySucceeded", "partially_succeeded")])
def test_run_status_build_states(monkeypatch, status, result, state):
    f = Fake(monkeypatch, build=_build(status=status, result=result))
    out = service.run_status(None, _settings(), build_id=4001, now=NOW)
    assert out["state"] == state and out["detail"]
    assert "list_releases" not in f.names()


def test_run_status_build_waits_then_links_release(monkeypatch):
    f = Fake(monkeypatch, build=_build(finishTime="2026-12-09T11:56:00Z"))
    out = service.run_status(None, _settings(), build_id=4001, now=NOW)
    assert out["state"] == "waiting_for_release" and "release_id" not in out
    f.releases = [{"id": 5009, "name": "Release-9", "status": "active"}]
    out = service.run_status(None, _settings(), build_id=4001, now=NOW)
    assert out["state"] == "succeeded" and out["release_id"] == 5009
    assert "run_status" in out["detail"] and "5009" in out["detail"]
    assert f.call("list_releases")[2]["artifact_version_id"] == 4001


def test_run_status_no_release_after_10_minutes_fails(monkeypatch):
    assert service.WAIT_FOR_RELEASE_MINUTES == 10
    finish = NOW - timedelta(minutes=10, seconds=1)
    Fake(monkeypatch, build=_build(finishTime=finish.strftime("%Y-%m-%dT%H:%M:%SZ")))
    out = service.run_status(None, _settings(), build_id=4001, now=NOW)
    assert out["state"] == "failed"
    assert out["detail"] == "no release was created: check the CD trigger"


def test_run_status_build_without_release_definition_expects_no_release(monkeypatch):
    Fake(monkeypatch, build=_build(), release_def={})
    out = service.run_status(None, _settings(), build_id=4001, now=NOW)
    assert out["state"] == "succeeded" and "no release" in out["detail"]


def test_run_status_release_gives_verdict(monkeypatch):
    f = Fake(monkeypatch, release=_release(), tags=["dab", "customizations"])
    out = service.run_status(None, _settings(), release_id=5001)
    assert out["state"] == "passed" and out["verdict"] == "passed" and out["release_id"] == 5001
    assert f.call("get_build_tags")[1] == (4001,)
    f.release = _release(status="abandoned")
    assert service.run_status(None, _settings(), release_id=5001)["state"] == "canceled"


def test_run_status_initiate_uses_initiate_verdict(monkeypatch):
    rel = _release(releaseDefinition={"id": 9, "name": "client-initiate"})
    # DAB Init skipped with run_dab=false would pass; here every job of every stage succeeded.
    f = Fake(monkeypatch, release=rel)
    out = service.run_status(None, _settings(), release_id=5001)
    assert "get_build_tags" not in f.names()
    assert out["state"] == out["verdict"] and out["release_id"] == 5001
    # the CI verdict would have been decided by tags; the initiate verdict expects every stage
    from phr_fleet.toolsets.runs.verdict import initiate_verdict
    assert out["state"] == initiate_verdict(rel).state


def test_run_status_needs_exactly_one_id(monkeypatch):
    Fake(monkeypatch)
    with pytest.raises(ValueError):
        service.run_status(None, _settings())


# ---------------------------------------------------------------- run_explain
def test_run_explain_log_tail_warning(monkeypatch):
    seen = []

    def fake_build(ado, build_id, *, log_tail=False):
        seen.append(("build", build_id, log_tail))
        return {"build_id": build_id, "failures": [], "first_failure": None}

    def fake_release(ado, release_id, *, stage=None, log_tail=False):
        seen.append(("release", release_id, stage, log_tail))
        return {"release_id": release_id, "failures": [], "first_failure": None}

    monkeypatch.setattr(logs, "explain_build", fake_build)
    monkeypatch.setattr(logs, "explain_release", fake_release)
    plain = service.run_explain(None, _settings(), build_id=7)
    assert "warning" not in plain
    tail = service.run_explain(None, _settings(), release_id=8, stage="DB", log_tail=True)
    assert "credentials" in tail["warning"] and "best-effort" in tail["warning"]
    assert seen == [("build", 7, False), ("release", 8, "DB", True)]
    with pytest.raises(ValueError):
        service.run_explain(None, _settings(), build_id=1, release_id=2)
    with pytest.raises(ValueError, match="stage"):
        service.run_explain(None, _settings(), build_id=1, stage="DB")
