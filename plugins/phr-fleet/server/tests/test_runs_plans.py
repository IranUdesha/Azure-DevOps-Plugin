"""Run plans (toolsets.runs.plans, records): run_ci, run_release, run_redeploy, duplicate guard."""
import copy
import json
from urllib.parse import unquote

import pytest
import requests

from phr_fleet.core import runguard
from phr_fleet.core.ado import AdoError
from phr_fleet.core.plans import PlanStore, execute
from phr_fleet.core.runguard import TEST_PHASE_MESSAGE
from phr_fleet.core.settings import Settings
from phr_fleet.toolsets import registry as combined
from phr_fleet.toolsets.runs import plans, records

CORE = "https://dev.azure.com/o/p/_apis"
RM = "https://vsrm.dev.azure.com/o/p/_apis/release"
BUILDS = f"{CORE}/build/builds"
WRITES = ("POST", "PUT", "PATCH")
CI_DEF_ID = 11
REL_DEF_ID = 1


class FakeAdo:
    """Builds, release definitions and releases in memory. POST of a build or release
    creates it (or raises ``post_raises``; ``create_on_raise`` models a POST the server
    accepted although the client timed out)."""

    core = CORE
    rm = RM

    def __init__(self):
        self.calls = []
        self.build_defs = {CI_DEF_ID: {"id": CI_DEF_ID, "name": "PHR-ABC", "revision": 3, "path": "\\PHR-ABC"},
                           12: {"id": 12, "name": "PHR-RIL", "revision": 2, "path": "\\PHR-RIL"}}
        self.release_defs = {REL_DEF_ID: _release_def(REL_DEF_ID, "PHR-ABC", 9),
                             2: _release_def(2, "PHR-RIL", 4)}
        self.builds = {}
        self.releases = {}
        self.next_id = 500
        self.post_raises = None
        self.create_on_raise = False
        self.tag_raises = None

    def writes(self):
        return [c for c in self.calls if c[0] in WRITES]

    def add_build(self, bid, *, definition_id=CI_DEF_ID, result="succeeded", status="completed",
                  branch="main", tags=()):
        d = self.build_defs[definition_id]
        self.builds[bid] = {"id": bid, "buildNumber": f"2026.{bid}", "status": status, "result": result,
                            "sourceBranch": f"refs/heads/{branch}", "tags": list(tags),
                            "definition": {"id": definition_id, "name": d["name"]},
                            "_links": {"web": {"href": f"https://web/build/{bid}"}}}
        return self.builds[bid]

    def add_release(self, rid, *, definition_id=REL_DEF_ID, stage_status="succeeded", attempts=1,
                    description="manual"):
        envs = [{"id": 70 + i, "name": n, "status": stage_status if n == "Customizations" else "succeeded",
                 "deploySteps": [{"attempt": a + 1} for a in range(attempts)]}
                for i, n in enumerate(("Customizations", "DAB"))]
        self.releases[rid] = {"id": rid, "name": f"Release-{rid}", "description": description,
                              "releaseDefinition": {"id": definition_id,
                                                    "name": self.release_defs[definition_id]["name"]},
                              "environments": envs,
                              "_links": {"web": {"href": f"https://web/release/{rid}"}}}
        return self.releases[rid]

    # ------------------------------------------------------------------ reads
    def get_json(self, url, params=None):
        self.calls.append(("GET", url, copy.deepcopy(params)))
        params = params or {}
        if url == f"{CORE}/build/definitions":
            return {"value": [copy.deepcopy(d) for d in self.build_defs.values()
                              if d["name"].lower() == params["name"].lower()]}
        if url == BUILDS:
            out = [b for b in self.builds.values() if b["definition"]["id"] == params["definitions"]]
            if params.get("branchName"):
                out = [b for b in out if b["sourceBranch"] == params["branchName"]]
            if params.get("tagFilters"):
                out = [b for b in out if params["tagFilters"] in b["tags"]]
            if params.get("resultFilter"):
                out = [b for b in out if b["result"] == params["resultFilter"]]
            out.sort(key=lambda b: -b["id"])
            return {"value": copy.deepcopy(out[: params.get("$top", 10)])}
        if url.startswith(BUILDS + "/"):
            b = self.builds.get(int(url.rsplit("/", 1)[1]))
            if b is None:
                raise AdoError(404, "no build", url)
            return copy.deepcopy(b)
        if url == f"{RM}/definitions":
            return {"value": [{k: v for k, v in d.items() if k != "artifacts"}
                              for d in self.release_defs.values()
                              if d["name"].lower() == params["searchText"].lower()]}
        if url.startswith(f"{RM}/definitions/"):
            d = self.release_defs.get(int(url.rsplit("/", 1)[1]))
            if d is None:
                raise AdoError(404, "no definition", url)
            return copy.deepcopy(d)
        if url == f"{RM}/releases":
            out = [r for r in self.releases.values() if r["releaseDefinition"]["id"] == params["definitionId"]]
            out.sort(key=lambda r: -r["id"])
            return {"value": copy.deepcopy(out[: params.get("$top", 50)])}
        if url.startswith(f"{RM}/releases/"):
            r = self.releases.get(int(url.rsplit("/", 1)[1]))
            if r is None:
                raise AdoError(404, "no release", url)
            return copy.deepcopy(r)
        raise AdoError(404, "unknown", url)

    def get_paged(self, url, params=None, key="value"):
        return self.get_json(url, params).get("value") or []

    # ----------------------------------------------------------------- writes
    def _maybe_raise(self, create):
        if self.post_raises is not None:
            exc, self.post_raises = self.post_raises, None
            if self.create_on_raise:
                create()
            raise exc

    def post_json(self, url, body, params=None):
        self.calls.append(("POST", url, copy.deepcopy(body)))
        if url == BUILDS:
            def create():
                self.next_id += 1
                return self.add_build(self.next_id, definition_id=body["definition"]["id"], result=None,
                                      status="notStarted", branch=body["sourceBranch"][len("refs/heads/"):])
            self._maybe_raise(create)
            return copy.deepcopy(create())
        if url == f"{RM}/releases":
            def create():
                self.next_id += 1
                r = self.add_release(self.next_id, definition_id=body["definitionId"], stage_status="inProgress",
                                     description=body["description"])
                return r
            self._maybe_raise(create)
            return copy.deepcopy(create())
        raise AssertionError(url)

    def put_json(self, url, body, params=None):
        self.calls.append(("PUT", url, body))
        assert url.startswith(BUILDS + "/") and "/tags/" in url
        if self.tag_raises is not None:
            raise self.tag_raises
        bid = int(url[len(BUILDS) + 1:].split("/", 1)[0])
        self.builds[bid]["tags"].append(unquote(url.rsplit("/", 1)[1]))
        return {}

    def patch_json(self, url, body, params=None):
        self.calls.append(("PATCH", url, copy.deepcopy(body)))
        rid, env_id = int(url.split("/releases/")[1].split("/")[0]), int(url.rsplit("/", 1)[1])

        def create():
            env = next(e for e in self.releases[rid]["environments"] if e["id"] == env_id)
            env["status"] = "inProgress"
            env["deploySteps"].append({"attempt": len(env["deploySteps"]) + 1})
            return copy.deepcopy(env)
        self._maybe_raise(create)
        return create()


def _release_def(did, name, revision):
    return {"id": did, "name": name, "revision": revision, "path": "\\",
            "artifacts": [{"alias": "_other", "type": "Git", "isPrimary": False},
                          {"alias": f"_{name}", "type": "Build", "isPrimary": True}],
            "environments": [{"id": 1, "name": "Customizations"}, {"id": 2, "name": "DAB"}]}


@pytest.fixture
def settings(tmp_path):
    return Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=tmp_path / "home")


@pytest.fixture
def initiate(monkeypatch):
    """Onboarding release history (T7) is mocked: the default answer is 'passed'."""
    state = {"passed": True, "calls": 0}

    def fake(ado, settings, code):
        state["calls"] += 1
        state["code"] = code
        return state["passed"]
    monkeypatch.setattr(plans, "_initiate_passed", fake)
    return state


def _apply(plan, settings, ado):
    return [r.to_dict() for r in execute(plan, combined.build_registry(settings, modules=(plans,)), ado,
                                         apply=True, audit_dir=settings.audit_dir)]


def _plan_files(settings):
    d = settings.plans_dir
    return sorted(d.glob("*.json")) if d.is_dir() else []


def _record(settings, plan):
    return records.RunRecords(settings.home / "runs").load(plan.id, plan.steps[0].id)


def _posts(ado):
    return [c for c in ado.calls if c[0] in ("POST", "PATCH")]


# ------------------------------------------------------------------ run_ci planning
def test_marker_format():
    assert plans.marker("20261209-120000-abcdef", "1") == "phr-fleet-20261209-120000-abcdef-1"
    assert plans.KINDS == ("run_ci", "run_release", "run_redeploy")


def test_plan_ci_refused_for_client_in_test_phase(settings, initiate, monkeypatch):
    monkeypatch.setattr(runguard, "RUN_SCOPE", "template")     # the ADR-0026 test phase
    ado = FakeAdo()
    with pytest.raises(PermissionError) as ei:
        plans.plan_run_ci(ado, settings, "PHR-RIL")
    assert TEST_PHASE_MESSAGE in str(ei.value)
    assert _plan_files(settings) == []
    assert ado.calls == []


def test_plan_ci_text_warns_production(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, res = plans.plan_run_ci(ado, settings, "abc")
    assert "on main this creates a release and deploys to the client's servers (PRODUCTION)" in res["text"]
    assert set(res) >= {"plan_id", "steps", "warnings", "text"}
    assert res["plan_id"] == plan.id and len(plan.steps) == 1
    s = plan.steps[0]
    assert s.kind == "run_ci" and s.target == "PHR-ABC"
    p = s.params
    assert p["target"] == "PHR-ABC" and p["org"] == "o" and p["project"] == "p"
    assert p["definition_name"] == "PHR-ABC" and p["definition_id"] == CI_DEF_ID
    assert p["definition_revision"] == 3 and p["branch"] == "main" and p["plan_id"] == plan.id
    assert PlanStore(settings.plans_dir).load(plan.id).to_dict() == plan.to_dict()
    assert ado.writes() == []
    assert initiate["calls"] == 0      # a succeeded main build exists: the Onboarding release not asked


def test_refusal4_without_initiate_or_builds(settings, initiate):
    ado = FakeAdo()
    ado.add_build(90, result="failed")
    ado.add_build(91, branch="dev")           # succeeded, but not on main
    initiate["passed"] = False
    with pytest.raises(ValueError) as ei:
        plans.plan_run_ci(ado, settings, "PHR-ABC")
    assert "run the Onboarding release first (run_plan_initiate)" in str(ei.value)
    assert initiate["code"] == "abc"
    assert _plan_files(settings) == []
    initiate["passed"] = True                 # the Onboarding release passed: allowed without builds
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    assert plan.steps[0].kind == "run_ci"


def test_plan_ci_refuses_missing_definition(settings, initiate):
    ado = FakeAdo()
    del ado.build_defs[CI_DEF_ID]
    with pytest.raises(ValueError):
        plans.plan_run_ci(ado, settings, "PHR-ABC")
    assert _plan_files(settings) == []


# ------------------------------------------------------------------ run_ci apply
def test_apply_queues_once_and_records(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "changed", r
    run_id = r["result"]["run_id"]
    assert r["result"]["web_url"] == f"https://web/build/{run_id}"
    posts = _posts(ado)
    assert len(posts) == 1 and posts[0][2] == {"definition": {"id": CI_DEF_ID}, "sourceBranch": "refs/heads/main"}
    assert plans.marker(plan.id, "1") in ado.builds[run_id]["tags"]
    rec = _record(settings, plan)
    assert rec.state == "started" and rec.run_id == run_id and rec.kind == "run_ci"
    assert rec.definition_id == CI_DEF_ID and rec.plan_id == plan.id and rec.step_id == "1"


def test_reapply_is_unchanged_no_second_post(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    [r1] = _apply(plan, settings, ado)
    [r2] = _apply(plan, settings, ado)
    assert r2["status"] == "unchanged"
    assert r2["detail"] == f"already started: run_ci run {r1['result']['run_id']}"
    assert len(_posts(ado)) == 1


def test_run_ci_timeout_then_reapply_never_double_queues(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    ado.post_raises = requests.Timeout("read timed out")
    ado.create_on_raise = True                 # the server queued it, but the client never heard
    [r1] = _apply(plan, settings, ado)
    assert r1["status"] == "failed" and "Timeout" in r1["detail"]
    assert _record(settings, plan).state == "unknown"
    assert len(_posts(ado)) == 1
    queued = max(ado.builds)
    assert plans.marker(plan.id, "1") not in ado.builds[queued]["tags"]   # never tagged

    [r2] = _apply(plan, settings, ado)          # no tagged build: refuse, never POST again
    assert r2["status"] == "failed"
    assert ("outcome unknown: the earlier apply may have started this run; look at run_list; "
            "if the run is there, poll it with run_status; make a new plan only if no run started") in r2["detail"]
    assert len(_posts(ado)) == 1

    ado.builds[queued]["tags"].append(plans.marker(plan.id, "1"))   # the user's run_list shows it
    [r3] = _apply(plan, settings, ado)
    assert r3["status"] == "unchanged" and r3["detail"] == f"already started: run_ci run {queued}"
    assert len(_posts(ado)) == 1
    assert _record(settings, plan).state == "started" and _record(settings, plan).run_id == queued


def test_connection_error_also_records_unknown(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    ado.post_raises = requests.ConnectionError("dropped")
    [r1] = _apply(plan, settings, ado)
    assert r1["status"] == "failed"
    assert _record(settings, plan).state == "unknown"
    [r2] = _apply(plan, settings, ado)
    assert "outcome unknown" in r2["detail"] and len(_posts(ado)) == 1


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_server_error_after_queue_is_outcome_unknown(settings, initiate, status):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    ado.post_raises = AdoError(status, "gateway", BUILDS)
    ado.create_on_raise = True                 # the gateway failed after the build was queued
    [r1] = _apply(plan, settings, ado)
    assert r1["status"] == "failed" and _record(settings, plan).state == "unknown"
    [r2] = _apply(plan, settings, ado)
    assert r2["status"] == "failed" and "outcome unknown" in r2["detail"]
    assert len(_posts(ado)) == 1


def test_post_without_run_id_is_outcome_unknown(settings, initiate, monkeypatch):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    monkeypatch.setattr(ado, "post_json", lambda url, body, params=None: ado.calls.append(("POST", url, body)) or {})
    [r1] = _apply(plan, settings, ado)
    assert r1["status"] == "failed" and "outcome unknown" in r1["detail"]
    assert _record(settings, plan).state == "unknown"


def test_record_save_failure_still_tags_the_build(settings, initiate, monkeypatch):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    real = records.RunRecords.save

    def broken(self, rec):
        if rec.state == "started":
            raise OSError("disk full")
        return real(self, rec)
    monkeypatch.setattr(records.RunRecords, "save", broken)
    [r1] = _apply(plan, settings, ado)
    assert r1["status"] == "failed"
    monkeypatch.setattr(records.RunRecords, "save", real)
    [r2] = _apply(plan, settings, ado)          # found by its tag: never queued twice
    assert r2["status"] == "unchanged" and len(_posts(ado)) == 1


# ------------------------------------------------------------------ write-ahead record (fix round 1)
def test_interrupt_during_post_then_reapply_never_double_queues(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    ado.post_raises = KeyboardInterrupt()
    ado.create_on_raise = True                 # Ctrl-C after the server queued the build
    with pytest.raises(KeyboardInterrupt):
        _apply(plan, settings, ado)
    assert _record(settings, plan).state == "unknown"
    [r2] = _apply(plan, settings, ado)
    assert r2["status"] == "failed" and "outcome unknown" in r2["detail"]
    assert len(_posts(ado)) == 1


def test_write_ahead_record_failure_means_no_post(settings, initiate, monkeypatch):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")

    def broken(self, rec):
        raise OSError("disk full")
    monkeypatch.setattr(records.RunRecords, "create", broken)
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and "disk full" in r["detail"]
    assert _posts(ado) == [] and _record(settings, plan) is None


def test_existing_unknown_record_blocks_post(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    records.RunRecords(settings.home / "runs").save(records.RunRecord(
        plan_id=plan.id, step_id="1", kind="run_ci", definition_id=CI_DEF_ID, run_id=None,
        state="unknown", created="2026-12-09T12:00:00Z"))
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and "outcome unknown" in r["detail"] and _posts(ado) == []


def test_concurrent_apply_sees_write_ahead_record(settings, initiate):
    """A second apply whose check ran before the first apply's record existed must not POST."""
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    ens = plans.RunEnsurer(settings)
    step = plan.steps[0]
    assert ens.check(step, ado) is False        # both applies checked: nothing yet
    store = records.RunRecords(settings.home / "runs")
    store.create(records.RunRecord(plan_id=plan.id, step_id="1", kind="run_ci", definition_id=CI_DEF_ID,
                                   run_id=None, state="unknown", created="2026-12-09T12:00:00Z"))
    with pytest.raises(RuntimeError) as ei:     # the other apply wrote its record first
        ens.apply(step, ado)
    assert "outcome unknown" in str(ei.value) and _posts(ado) == []


def test_race_between_load_and_create_is_refused(settings, initiate, monkeypatch):
    """The other apply writes its record after ours loaded none: the exclusive create refuses."""
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    real = records.RunRecords.create

    def racing(self, rec):
        real(self, rec)                         # the other apply got there first
        return real(self, rec)
    monkeypatch.setattr(records.RunRecords, "create", racing)
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and "outcome unknown" in r["detail"] and _posts(ado) == []


def test_records_create_is_exclusive(tmp_path):
    store = records.RunRecords(tmp_path / "runs")
    rec = records.RunRecord(plan_id="20261209-120000-abcdef", step_id="1", kind="run_ci", definition_id=11,
                            run_id=None, state="unknown", created="x")
    store.create(rec)
    with pytest.raises(FileExistsError):
        store.create(rec)
    store.delete("20261209-120000-abcdef", "1")
    assert store.load("20261209-120000-abcdef", "1") is None
    store.delete("20261209-120000-abcdef", "1")   # absent: no error


def test_4xx_leaves_no_record_and_reapply_can_post(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    ado.post_raises = AdoError(403, "missing scope", BUILDS)
    [r1] = _apply(plan, settings, ado)
    assert r1["status"] == "failed" and _record(settings, plan) is None
    [r2] = _apply(plan, settings, ado)
    assert r2["status"] == "changed" and len(_posts(ado)) == 2


# ------------------------------------------------------------------ plan_id check (fix round 1)
def _edit_step_params(settings, plan, **over):
    path = settings.plans_dir / f"{plan.id}.json"
    d = json.loads(path.read_text(encoding="utf-8"))
    d["steps"][0]["params"].update(over)
    path.write_text(json.dumps(d), encoding="utf-8")


@pytest.mark.parametrize("bad", ["20261209-120000-ffffff", "../x", None])
def test_apply_refuses_step_plan_id_not_the_plans(settings, initiate, bad):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    _edit_step_params(settings, plan, plan_id=bad)
    ado.calls.clear()
    [r] = combined.apply_plan_id(ado, settings, plan.id)
    assert r["status"] == "failed" and "make a new plan" in r["detail"]
    assert ado.calls == []


def test_verify_refuses_malformed_plan_id_without_plan_context(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    plan.steps[0].params["plan_id"] = "../evil"
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and ado.writes() == []


# ------------------------------------------------------------------ revision required (fix round 1)
def test_plan_ci_refuses_definition_without_revision(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    del ado.build_defs[CI_DEF_ID]["revision"]
    with pytest.raises(ValueError) as ei:
        plans.plan_run_ci(ado, settings, "PHR-ABC")
    assert "revision" in str(ei.value) and _plan_files(settings) == []


def test_plan_release_refuses_definition_without_revision(settings):
    ado = FakeAdo()
    ado.add_build(100)
    del ado.release_defs[REL_DEF_ID]["revision"]
    with pytest.raises(ValueError) as ei:
        plans.plan_run_release(ado, settings, "PHR-ABC")
    assert "revision" in str(ei.value) and _plan_files(settings) == []


def test_http_error_on_post_records_nothing(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    ado.post_raises = AdoError(400, "bad request", BUILDS)
    [r1] = _apply(plan, settings, ado)
    assert r1["status"] == "failed"
    assert _record(settings, plan) is None


def test_record_missing_but_tagged_build_found_is_unchanged(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    ado.add_build(150, result=None, status="inProgress", tags=[plans.marker(plan.id, "1")])
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "unchanged" and r["detail"] == "already started: run_ci run 150"
    assert ado.writes() == []
    rec = _record(settings, plan)
    assert rec.state == "started" and rec.run_id == 150


def test_tag_failure_is_not_a_step_failure(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    ado.tag_raises = AdoError(500, "tag service down", BUILDS)
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "changed"
    assert "tag" in r["result"]["detail"]
    assert _record(settings, plan).state == "started"
    [r2] = _apply(plan, settings, ado)          # the record still prevents a second queue
    assert r2["status"] == "unchanged" and len(_posts(ado)) == 1


def test_stale_definition_revision_refuses(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    ado.build_defs[CI_DEF_ID]["revision"] = 4
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and "revision" in r["detail"] and "new plan" in r["detail"]
    assert ado.writes() == []
    assert _record(settings, plan) is None


def test_apply_refuses_plan_edited_to_other_client(settings, initiate, monkeypatch):
    monkeypatch.setattr(runguard, "RUN_SCOPE", "template")     # the ADR-0026 test phase
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    path = settings.plans_dir / f"{plan.id}.json"
    d = json.loads(path.read_text(encoding="utf-8"))
    s = d["steps"][0]
    s["target"] = "PHR-RIL"
    s["params"].update(target="PHR-RIL", definition_name="PHR-RIL", definition_id=12, definition_revision=2)
    path.write_text(json.dumps(d), encoding="utf-8")
    ado.calls.clear()
    [r] = combined.apply_plan_id(ado, settings, plan.id)
    assert r["status"] == "failed" and TEST_PHASE_MESSAGE in r["detail"]
    assert ado.writes() == []
    assert ado.calls == []                     # refused before any read
    assert not (settings.home / "runs").exists() or not any((settings.home / "runs").iterdir())


def test_runs_kinds_are_in_the_combined_registry(settings):
    reg = combined.build_registry(settings)
    for kind in plans.KINDS:
        assert kind in reg


# ------------------------------------------------------------------ run_release
def test_plan_release_defaults_to_latest_succeeded_main_build(settings):
    ado = FakeAdo()
    ado.add_build(100)
    ado.add_build(101)
    ado.add_build(102, result="failed")
    ado.add_build(103, branch="dev")
    plan, res = plans.plan_run_release(ado, settings, "PHR-ABC")
    p = plan.steps[0].params
    assert plan.steps[0].kind == "run_release"
    assert p["build_id"] == 101 and p["branch"] == "main" and p["ci_definition_id"] == CI_DEF_ID
    assert p["definition_name"] == "PHR-ABC" and p["definition_id"] == REL_DEF_ID
    assert p["definition_revision"] == 9 and p["artifact_alias"] == "_PHR-ABC"
    assert "PRODUCTION" in res["text"]
    assert ado.writes() == []


def test_plan_release_refuses_without_succeeded_main_build(settings):
    ado = FakeAdo()
    ado.add_build(102, result="failed")
    with pytest.raises(ValueError):
        plans.plan_run_release(ado, settings, "PHR-ABC")
    assert _plan_files(settings) == []


def test_plan_release_refuses_build_of_another_definition_or_failed(settings):
    ado = FakeAdo()
    ado.add_build(200, definition_id=12)
    ado.add_build(201, result="failed")
    for bid in (200, 201, 999):
        with pytest.raises(ValueError):
            plans.plan_run_release(ado, settings, "PHR-ABC", build_id=bid)
    assert _plan_files(settings) == []


def test_plan_release_refused_for_client_in_test_phase(settings, monkeypatch):
    monkeypatch.setattr(runguard, "RUN_SCOPE", "template")     # the ADR-0026 test phase
    ado = FakeAdo()
    with pytest.raises(PermissionError) as ei:
        plans.plan_run_release(ado, settings, "PHR-RIL")
    assert TEST_PHASE_MESSAGE in str(ei.value) and _plan_files(settings) == []


def test_release_description_carries_marker(settings):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_release(ado, settings, "PHR-ABC")
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "changed", r
    [post] = _posts(ado)
    body = post[2]
    m = plans.marker(plan.id, "1")
    assert body["definitionId"] == REL_DEF_ID and body["description"].startswith(m + ":")
    assert body["artifacts"] == [{"alias": "_PHR-ABC",
                                  "instanceReference": {"id": "100", "name": "2026.100"}}]
    rid = r["result"]["run_id"]
    assert r["result"]["web_url"] == f"https://web/release/{rid}"
    assert _record(settings, plan).state == "started"
    [r2] = _apply(plan, settings, ado)
    assert r2["status"] == "unchanged" and r2["detail"] == f"already started: run_release run {rid}"
    assert len(_posts(ado)) == 1


def test_release_timeout_then_found_by_description(settings):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_release(ado, settings, "PHR-ABC")
    ado.post_raises = requests.Timeout("t")
    ado.create_on_raise = True
    [r1] = _apply(plan, settings, ado)
    assert r1["status"] == "failed" and _record(settings, plan).state == "unknown"
    [r2] = _apply(plan, settings, ado)          # the release carries the marker: found
    assert r2["status"] == "unchanged" and len(_posts(ado)) == 1


def test_release_marker_match_is_exact(settings):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_release(ado, settings, "PHR-ABC")
    ado.add_release(400, description=plans.marker(plan.id, "10") + ": other step")
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "changed"


def test_release_stale_when_build_no_longer_succeeded(settings):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_release(ado, settings, "PHR-ABC")
    ado.builds[100]["result"] = "failed"
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and ado.writes() == []


def test_release_stale_when_build_definition_id_differs(settings):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_release(ado, settings, "PHR-ABC")
    ado.builds[100]["definition"]["id"] = 99     # same name, other definition
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and "not a build of" in r["detail"] and ado.writes() == []


def test_release_stale_definition_revision_refuses(settings):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_release(ado, settings, "PHR-ABC")
    ado.release_defs[REL_DEF_ID]["revision"] = 10
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and "revision" in r["detail"] and ado.writes() == []


# ------------------------------------------------------------------ run_redeploy
def test_plan_redeploy_params_and_warning(settings):
    ado = FakeAdo()
    ado.add_release(300, attempts=2)
    plan, res = plans.plan_run_redeploy(ado, settings, "PHR-ABC", 300, "customizations")
    p = plan.steps[0].params
    assert plan.steps[0].kind == "run_redeploy"
    assert p["release_id"] == 300 and p["env_id"] == 70 and p["stage"] == "Customizations"
    assert p["attempt_at_plan"] == 2 and p["definition_id"] == REL_DEF_ID
    assert p["definition_name"] == "PHR-ABC"
    assert "a redeploy reuses the variables copied when the release was created" in res["text"]
    assert ado.writes() == []


@pytest.mark.parametrize("status", ["inProgress", "queued", "notStarted"])
def test_redeploy_refuses_in_progress_and_not_started(settings, status):
    ado = FakeAdo()
    ado.add_release(300, stage_status=status)
    with pytest.raises(ValueError) as ei:
        plans.plan_run_redeploy(ado, settings, "PHR-ABC", 300, "Customizations")
    assert status in str(ei.value)
    assert _plan_files(settings) == []


@pytest.mark.parametrize("status", ["succeeded", "partiallySucceeded", "rejected", "canceled"])
def test_redeploy_allowed_statuses(settings, status):
    ado = FakeAdo()
    ado.add_release(300, stage_status=status)
    plan, _ = plans.plan_run_redeploy(ado, settings, "PHR-ABC", 300, "Customizations")
    assert plan.steps[0].params["env_id"] == 70


def test_redeploy_refuses_release_of_another_definition_and_unknown_stage(settings):
    ado = FakeAdo()
    ado.add_release(300, definition_id=2)
    with pytest.raises(ValueError):
        plans.plan_run_redeploy(ado, settings, "PHR-ABC", 300, "Customizations")
    ado.add_release(301)
    with pytest.raises(ValueError):
        plans.plan_run_redeploy(ado, settings, "PHR-ABC", 301, "Nope")
    assert _plan_files(settings) == []


def test_redeploy_apply_then_reapply_unchanged(settings):
    ado = FakeAdo()
    ado.add_release(300)
    plan, _ = plans.plan_run_redeploy(ado, settings, "PHR-ABC", 300, "Customizations")
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "changed", r
    [patch] = _posts(ado)
    assert patch[1] == f"{RM}/releases/300/environments/70"
    assert patch[2]["status"] == "inProgress" and patch[2]["comment"].startswith(plans.marker(plan.id, "1"))
    assert r["result"] == {"run_id": 300, "web_url": "https://web/release/300"}
    [r2] = _apply(plan, settings, ado)
    assert r2["status"] == "unchanged" and r2["detail"] == "already started: run_redeploy run 300"
    assert len(_posts(ado)) == 1


def test_redeploy_reapply_unchanged_when_attempt_grew(settings):
    ado = FakeAdo()
    ado.add_release(300)
    plan, _ = plans.plan_run_redeploy(ado, settings, "PHR-ABC", 300, "Customizations")
    ado.post_raises = requests.Timeout("t")
    ado.create_on_raise = True
    [r1] = _apply(plan, settings, ado)
    assert r1["status"] == "failed" and _record(settings, plan).state == "unknown"
    [r2] = _apply(plan, settings, ado)          # attempt 2 > attempt_at_plan 1: started
    assert r2["status"] == "unchanged" and len(_posts(ado)) == 1
    assert _record(settings, plan).state == "started"


def test_redeploy_stale_when_stage_now_in_progress(settings):
    ado = FakeAdo()
    ado.add_release(300)
    plan, _ = plans.plan_run_redeploy(ado, settings, "PHR-ABC", 300, "Customizations")
    ado.releases[300]["environments"][0]["status"] = "inProgress"
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and ado.writes() == []


# ------------------------------------------------------------------ records
def test_records_roundtrip_and_atomic(tmp_path):
    store = records.RunRecords(tmp_path / "runs")
    assert store.load("20261209-120000-abcdef", "1") is None
    rec = records.RunRecord(plan_id="20261209-120000-abcdef", step_id="1", kind="run_ci", definition_id=11,
                            run_id=5, state="started", created="2026-12-09T12:00:00Z")
    store.save(rec)
    assert (tmp_path / "runs" / "20261209-120000-abcdef-1.json").is_file()
    assert store.load("20261209-120000-abcdef", "1") == rec
    assert not list((tmp_path / "runs").glob("*.tmp"))


def test_records_refuse_bad_ids_and_corrupt_files(tmp_path):
    store = records.RunRecords(tmp_path / "runs")
    with pytest.raises(ValueError):
        store.load("../evil", "1")
    with pytest.raises(ValueError):
        store.load("20261209-120000-abcdef", "../1")
    with pytest.raises(ValueError):
        records.RunRecord(plan_id="20261209-120000-abcdef", step_id="1", kind="run_ci", definition_id=1,
                          run_id=None, state="weird", created="x")
    (tmp_path / "runs").mkdir()
    (tmp_path / "runs" / "20261209-120000-abcdef-1.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        store.load("20261209-120000-abcdef", "1")


# ------------------------------------------------ final review: findings 5, 6, 7, 10
def _unknown_record(settings, plan):
    records.RunRecords(settings.home / "runs").create(records.RunRecord(
        plan_id=plan.id, step_id="1", kind=plan.steps[0].kind,
        definition_id=int(plan.steps[0].params["definition_id"]), run_id=None, state="unknown",
        created="2026-12-10T00:00:00Z"))


def test_outcome_unknown_names_where_to_look_for_ci(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    _unknown_record(settings, plan)
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and plans.OUTCOME_UNKNOWN in r["detail"]
    assert 'run_list(client="PHR-ABC", kind="ci")' in r["detail"]


def test_outcome_unknown_names_where_to_look_for_release(settings):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_release(ado, settings, "PHR-ABC")
    _unknown_record(settings, plan)
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed" and plans.OUTCOME_UNKNOWN in r["detail"]
    assert 'run_list(client="PHR-ABC", kind="release")' in r["detail"]
    st = plan.steps[0]
    st.kind = "run_redeploy"
    assert plans.where_to_look(st) == 'run_list(client="PHR-ABC", kind="release")'
    st.kind = "run_initiate"
    st.params["definition_name"] = "Onboarding"
    assert plans.where_to_look(st) == 'run_list(definition="Onboarding", kind="release")'


def test_unreadable_run_record_uses_poll_first_wording(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    plan, _ = plans.plan_run_ci(ado, settings, "PHR-ABC")
    d = settings.home / "runs"
    d.mkdir(parents=True)
    (d / f"{plan.id}-1.json").write_text("{not json", encoding="utf-8")
    [r] = _apply(plan, settings, ado)
    assert r["status"] == "failed"
    assert "then make a new plan" not in r["detail"]
    assert "poll it with run_status; make a new plan only if no run started" in r["detail"]
    assert 'run_list(client="PHR-ABC", kind="ci")' in r["detail"]
    assert _posts(ado) == []
    with pytest.raises(ValueError) as ei:
        _record(settings, plan)
    assert "make a new plan only if no run started" in str(ei.value)


def test_apply_release_refuses_hand_edited_ci_definition(settings):
    """A plan edited to release another client's build (build 200 of PHR-RIL's CI)."""
    ado = FakeAdo()
    ado.add_build(100)
    ado.add_build(200, definition_id=12)
    plan, _ = plans.plan_run_release(ado, settings, "PHR-ABC")
    _edit_step_params(settings, plan, build_id=200, ci_definition_id=12)
    [r] = combined.apply_plan_id(ado, settings, plan.id)
    assert r["status"] == "failed" and "CI definition" in r["detail"] and "nothing was started" in r["detail"]
    assert ado.writes() == []


def test_plan_ci_on_other_branch_says_no_release_may_follow(settings, initiate):
    ado = FakeAdo()
    ado.add_build(100)
    _, res = plans.plan_run_ci(ado, settings, "PHR-ABC", branch="feature/x")
    assert plans.NON_MAIN_CI in res["text"]
    assert "branches other than main may not trigger a release" in plans.NON_MAIN_CI
    _, res = plans.plan_run_ci(ado, settings, "PHR-ABC")
    assert plans.NON_MAIN_CI not in res["text"]
