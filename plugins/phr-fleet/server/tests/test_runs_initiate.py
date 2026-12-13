"""Onboarding release plans (toolsets.runs.initiate): history, re-run rule (decision 6),
client database check (ADR-0028), the test-phase scope, prerequisites (5.3), apply with the duplicate guard."""
import copy

import pytest
import requests

from phr_fleet.core import runguard
from phr_fleet.core.ado import AdoError
from phr_fleet.core.plans import PlanStore, execute
from phr_fleet.core.runguard import TEST_PHASE_MESSAGE
from phr_fleet.core.settings import Settings
from phr_fleet.toolsets import registry as combined
from phr_fleet.toolsets.runs import initiate, plans, records

CORE = "https://dev.azure.com/o/p/_apis"
RM = "https://vsrm.dev.azure.com/o/p/_apis/release"
WRITES = ("POST", "PUT", "PATCH")
INIT_DEF_ID = 40
GROUP_ID = 7
SERVER = "sql-qa.hsenid.local"
DB = "PHR_ABC_QA"
# The six location/schema values (0.13.0): name -> the value the tests plan with.
LOCATION = {"default_schema": "Peopleshr", "db_server_ip": "10.56.3.6", "dab_server_name": "az-qa-u02",
            "web_server_name": "az-qa-web02", "job_server_name": "az-qa-job02", "port": "10001"}


def _env(eid, name, status, jobs):
    steps = []
    if jobs is not None:
        steps = [{"attempt": 1, "releaseDeployPhases": [
            {"deploymentJobs": [{"job": {"status": j}} for j in jobs]}]}]
    return {"id": eid, "name": name, "status": status, "rank": eid, "deploySteps": steps}


class FakeAdo:
    """Release definitions, Onboarding releases and deployment targets in memory."""

    core = CORE
    rm = RM

    def __init__(self):
        self.calls = []
        self.release_defs = {
            1: {"id": 1, "name": "PHR-ABC", "revision": 9,
                "variables": {"DB_Server_Name": {"value": SERVER}, "db_name": {"value": DB}},
                "environments": []},
            2: {"id": 2, "name": "PHR-RIL", "revision": 4, "variables": {}, "environments": []},
            INIT_DEF_ID: {"id": INIT_DEF_ID, "name": "Onboarding", "revision": 5,
                          "variables": {k: {"value": "", "allowOverride": True} for k in LOCATION},
                          "environments": [
                              {"id": 1, "name": "DB User", "deployPhases": [
                                  {"name": "Job 1", "phaseType": "machineGroupBasedDeployment",
                                   "deploymentInput": {"queueId": GROUP_ID, "tags": ["$(db_server_name)"]}}]},
                              {"id": 2, "name": "DAB", "deployPhases": [
                                  {"name": "Job 1", "phaseType": 4,
                                   "deploymentInput": {"queueId": GROUP_ID}}]}]},
        }
        self.targets = {GROUP_ID: [{"id": 1, "agent": {"name": "qa-1"}, "tags": [SERVER]}]}
        self.releases = {}
        self.next_id = 900
        self.post_raises = None

    def writes(self):
        return [c for c in self.calls if c[0] in WRITES]

    def add_initiate(self, rid, code, *, dab="succeeded", dab_jobs=("succeeded",), db_user="succeeded",
                     server=SERVER, db=DB, run_dab="true", description="manual"):
        variables = {"client_code": {"value": code}, "db_server_name": {"value": server},
                     "db_name": {"value": db}, "site_name": {"value": "site"},
                     "email": {"value": "ops@example.com"}, "run_dab": {"value": run_dab}}
        self.releases[rid] = {
            "id": rid, "name": f"Release-{rid}", "description": description,
            "releaseDefinition": {"id": INIT_DEF_ID, "name": "Onboarding"},
            "variables": variables,
            "environments": [_env(1, "DB User", db_user, ["succeeded"]),
                             _env(2, "DAB", dab, list(dab_jobs) if dab_jobs is not None else None)],
            "_links": {"web": {"href": f"https://web/release/{rid}"}}}
        return self.releases[rid]

    def _list(self, params):
        out = [r for r in self.releases.values() if r["releaseDefinition"]["id"] == params["definitionId"]]
        out.sort(key=lambda r: -r["id"])
        # The list omits variables and environments (as Releases - List does).
        return [{k: v for k, v in r.items() if k not in ("variables", "environments")} for r in out]

    def get_json(self, url, params=None):
        self.calls.append(("GET", url, copy.deepcopy(params)))
        params = params or {}
        if url == f"{RM}/definitions":
            return {"value": [{k: v for k, v in d.items() if k not in ("variables", "environments")}
                              for d in self.release_defs.values()
                              if d["name"].lower() == params["searchText"].lower()]}
        if url.startswith(f"{RM}/definitions/"):
            d = self.release_defs.get(int(url.rsplit("/", 1)[1]))
            if d is None:
                raise AdoError(404, "no definition", url)
            return copy.deepcopy(d)
        if url == f"{RM}/releases":
            return {"value": copy.deepcopy(self._list(params)[: params.get("$top", 50)])}
        if url.startswith(f"{RM}/releases/"):
            r = self.releases.get(int(url.rsplit("/", 1)[1]))
            if r is None:
                raise AdoError(404, "no release", url)
            return copy.deepcopy(r)
        if url.startswith(f"{CORE}/distributedtask/deploymentgroups/"):
            gid = int(url.split("/deploymentgroups/")[1].split("/")[0])
            want = [t for t in (params.get("tags") or "").split(",") if t]
            return {"value": [copy.deepcopy(t) for t in self.targets.get(gid, [])
                              if all(w in t["tags"] for w in want)]}
        raise AdoError(404, "unknown", url)

    def get_paged(self, url, params=None, key="value"):
        self.calls.append(("PAGED", url, copy.deepcopy(params)))
        assert url == f"{RM}/releases" and "$top" not in (params or {})
        return copy.deepcopy(self._list(params))

    def post_json(self, url, body, params=None):
        self.calls.append(("POST", url, copy.deepcopy(body)))
        assert url == f"{RM}/releases"
        if self.post_raises is not None:
            exc, self.post_raises = self.post_raises, None
            raise exc
        self.next_id += 1
        r = self.add_initiate(self.next_id, body["variables"]["client_code"]["value"], dab="inProgress",
                              dab_jobs=None, db_user="inProgress", description=body["description"])
        return copy.deepcopy(r)


@pytest.fixture
def settings(tmp_path):
    return Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=tmp_path / "home")


def _plan(ado, settings, client="abc", server=SERVER, db=DB, site="ABC Site", email="ops@example.com",
          **location):
    values = {**LOCATION, **location}
    return initiate.plan_run_initiate(ado, settings, client, server, db, site, email, **values)


def _apply(plan, settings, ado):
    return [r.to_dict() for r in execute(plan, combined.build_registry(settings, modules=(initiate,),
                                                                       plan_id=plan.id),
                                         ado, apply=True, audit_dir=settings.audit_dir)]


def _plan_files(settings):
    d = settings.plans_dir
    return sorted(d.glob("*.json")) if d.is_dir() else []


def _posts(ado):
    return [c for c in ado.calls if c[0] == "POST"]


# --------------------------------------------------------------- decide_run_dab
def test_decide_run_dab_three_cases():
    none = initiate.History(found=False, dab_init_succeeded=False, latest_release_id=None,
                            db_server_name=None, db_name=None)
    assert initiate.decide_run_dab(none) == (True, None)
    ok = initiate.History(found=True, dab_init_succeeded=True, latest_release_id=5,
                          db_server_name=SERVER, db_name=DB)
    assert initiate.decide_run_dab(ok) == (False, None)
    failed = initiate.History(found=True, dab_init_succeeded=False, latest_release_id=5,
                              db_server_name=SERVER, db_name=DB)
    run_dab, note = initiate.decide_run_dab(failed)
    assert run_dab is True
    assert note.startswith("attention: ") and "DAB" in note and "5" in note


# --------------------------------------------------------------------- history
def test_history_matches_client_code_and_reads_all_pages(settings):
    ado = FakeAdo()
    # 60 releases of other clients newer than the one match: past a first page of 50.
    ado.add_initiate(100, "abc", dab="failed", dab_jobs=("failed",), server="old-srv", db="OLD")
    ado.add_initiate(101, "abc", dab="succeeded", server=SERVER, db=DB)
    for i in range(60):
        ado.add_initiate(200 + i, f"zz{i}")
    ado.add_initiate(300, "abcd")                  # another client whose code starts with abc
    h = initiate.history(ado, settings, "abc")
    assert h.found and h.dab_init_succeeded
    assert h.latest_release_id == 101
    assert (h.db_server_name, h.db_name) == (SERVER, DB)
    assert any(c[0] == "PAGED" for c in ado.calls)          # top=None: every page
    assert ado.writes() == []

    none = initiate.history(ado, settings, "xyz")
    assert none == initiate.History(False, False, None, None, None)


def test_history_dab_init_skipped_is_not_succeeded(settings):
    ado = FakeAdo()
    ado.add_initiate(100, "abc", dab="succeeded", dab_jobs=("skipped",), run_dab="false")
    h = initiate.history(ado, settings, "abc")
    assert h.found and not h.dab_init_succeeded
    ado.add_initiate(101, "abc", dab="succeeded", dab_jobs=("skipped", "succeeded"))
    assert initiate.history(ado, settings, "abc").dab_init_succeeded


@pytest.mark.parametrize("stage", ["DAB", "DAB Init", " dab "])
def test_history_finds_dab_stage_by_either_name(settings, stage):
    # The live Onboarding release (definition 32) names its second stage "DAB"; the design
    # said "DAB Init". Both count: missing it would plan run_dab=true on a live client.
    ado = FakeAdo()
    rel = ado.add_initiate(100, "abc")
    rel["environments"][1]["name"] = stage
    assert initiate.history(ado, settings, "abc").dab_init_succeeded
    plan, _ = _plan(ado, settings)
    assert plan.steps[0].params["run_dab"] is False


def test_history_other_stage_name_is_not_dab(settings):
    ado = FakeAdo()
    rel = ado.add_initiate(100, "abc")
    rel["environments"][1]["name"] = "DAB Cleanup"
    assert not initiate.history(ado, settings, "abc").dab_init_succeeded


@pytest.mark.parametrize("stage", ["DAB", "DAB Init"])
def test_still_running_sees_dab_stage_by_either_name(settings, stage):
    ado = FakeAdo()
    rel = ado.add_initiate(100, "abc", dab="inProgress", dab_jobs=())
    rel["environments"][1]["name"] = stage
    assert initiate.history(ado, settings, "abc").running_release_id == 100


def test_history_refuses_without_initiate_definition(settings):
    ado = FakeAdo()
    del ado.release_defs[INIT_DEF_ID]
    with pytest.raises(ValueError, match="Onboarding"):
        initiate.history(ado, settings, "abc")


def test_history_unreadable_release_is_an_error(settings):
    ado = FakeAdo()
    ado.add_initiate(100, "abc")
    real = ado.get_json

    def flaky(url, params=None):
        if url.endswith("/releases/100"):
            raise AdoError(500, "boom", url)
        return real(url, params)
    ado.get_json = flaky
    with pytest.raises(AdoError):
        initiate.history(ado, settings, "abc")


def test_initiate_passed_uses_latest_release(settings):
    ado = FakeAdo()
    assert initiate.initiate_passed(ado, settings, "abc") is False
    ado.add_initiate(100, "abc")
    assert initiate.initiate_passed(ado, settings, "abc") is True
    ado.add_initiate(101, "abc", dab="failed", dab_jobs=("failed",))
    assert initiate.initiate_passed(ado, settings, "abc") is False
    # run_dab=false after an earlier succeeded DAB: skipped DAB passes (decision e)
    ado.add_initiate(102, "abc", dab="succeeded", dab_jobs=("skipped",), run_dab="false")
    assert initiate.initiate_passed(ado, settings, "abc") is True


def test_t5_refusal4_resolves_real_initiate_passed(settings):
    """T5's lazy import of initiate.initiate_passed resolves (not mocked here)."""
    ado = FakeAdo()
    ado.build_defs = {11: {"id": 11, "name": "PHR-ABC", "revision": 3}}

    def get_json(url, params=None, _real=ado.get_json):
        if url == f"{CORE}/build/definitions":
            return {"value": [ado.build_defs[11]]}
        if url == f"{CORE}/build/builds":
            return {"value": []}
        return _real(url, params)
    ado.get_json = get_json
    with pytest.raises(ValueError, match="run the Onboarding release first"):
        plans.plan_run_ci(ado, settings, "abc")
    ado.add_initiate(100, "abc")
    plan, _ = plans.plan_run_ci(ado, settings, "abc")
    assert plan.steps[0].kind == "run_ci"


# --------------------------------------------------------------- plan: refusals
def test_plan_refuses_other_client_in_test_phase(settings, monkeypatch):
    monkeypatch.setattr(runguard, "RUN_SCOPE", "template")
    ado = FakeAdo()
    with pytest.raises(PermissionError, match=TEST_PHASE_MESSAGE):
        _plan(ado, settings, client="PHR-RIL")
    assert ado.calls == []
    assert _plan_files(settings) == []


def test_scope_is_project_and_any_client_may_be_planned(settings):
    assert runguard.RUN_SCOPE == "project"
    ado = FakeAdo()
    ado.release_defs[2]["variables"] = {"db_server_name": {"value": SERVER}, "db_name": {"value": "PHR_RIL"}}
    plan, result = _plan(ado, settings, client="ril", db="PHR_RIL")
    s = plan.steps[0]
    assert s.target == "PHR-RIL" and s.params["client_code"] == "ril" and s.params["db_name"] == "PHR_RIL"
    assert plan.warnings == {} and result["warnings"] == {}


def test_client_db_check_reads_the_full_definition_not_the_list(settings):
    """The definitions list leaves variables out (as Azure DevOps does): the check must GET the
    definition, or a real client would never be checked."""
    ado = FakeAdo()
    assert initiate.client_db_reference(ado, "PHR-ABC") == {"db_server_name": SERVER, "db_name": DB}
    assert ("GET", f"{RM}/definitions/1", None) in ado.calls


def test_client_db_check_refuses_a_different_server_or_db(settings):
    ado = FakeAdo()
    ado.targets[GROUP_ID][0]["tags"].append("other-sql")
    cases = (("other-sql", DB, "db_server_name 'other-sql' is not"),
             (SERVER, "OTHER_DB", "db_name 'OTHER_DB' is not"),
             ("other-sql", "OTHER_DB", "db_server_name 'other-sql' is not"))
    for server, db, want in cases:
        with pytest.raises(PermissionError) as ei:
            _plan(ado, settings, server=server, db=db)
        msg = str(ei.value)
        assert msg.startswith("PHR-ABC: ") and want in msg and msg.endswith("nothing was planned")
    assert ado.writes() == [] and _plan_files(settings) == []


def test_client_db_check_server_ignores_case_db_name_does_not(settings):
    ado = FakeAdo()
    ado.release_defs[1]["variables"]["DB_Server_Name"] = {"value": SERVER.upper()}
    plan, _ = _plan(ado, settings)                       # the server matches in any case
    assert plan.warnings == {}
    with pytest.raises(PermissionError, match="db_name 'phr_abc_qa' is not"):
        _plan(ado, settings, db=DB.lower())


@pytest.mark.parametrize("var", [{"value": ""}, {"value": None, "isSecret": True},
                                 {"value": "$(SqlServer)"}, None])
def test_client_db_check_absent_secret_or_macro_is_not_compared(settings, var):
    ado = FakeAdo()
    if var is None:
        del ado.release_defs[1]["variables"]["DB_Server_Name"]
    else:
        ado.release_defs[1]["variables"]["DB_Server_Name"] = var
    ado.targets[GROUP_ID][0]["tags"].append("any-sql")
    plan, result = _plan(ado, settings, server="any-sql")
    [warn] = plan.warnings["PHR-ABC"]
    assert warn.startswith("attention: ") and "db_server_name was not checked" in warn
    assert warn in result["text"]
    with pytest.raises(PermissionError, match="db_name 'OTHER' is not"):   # db_name is still checked
        _plan(ado, settings, server="any-sql", db="OTHER")


def test_client_db_check_no_variables_warns_for_both(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings, client="ril", db="PHR_RIL")
    warns = plan.warnings["PHR-RIL"]
    assert len(warns) == 2
    assert "db_server_name was not checked" in warns[0] and "db_name was not checked" in warns[1]


def test_initiate_client_forms_and_value_validation(settings):
    ado = FakeAdo()
    for form in ("abc", "PHR-abc", "phr-ABC"):
        plan, _ = _plan(ado, settings, client=form)
        s = plan.steps[0]
        assert s.target == "PHR-ABC" and s.params["target"] == "PHR-ABC"
        assert s.params["client_code"] == "abc"
    n = len(_plan_files(settings))
    bad = [dict(server="SQL01"), dict(server="sql 01"), dict(server="sql_01"), dict(server=f"{SERVER}\n"),
           dict(server=""), dict(db=""), dict(db=" PHR"), dict(db="PHR "), dict(site=""), dict(site=" x"),
           dict(site="x "), dict(email="ops.example.com"), dict(email="a@b@c"), dict(server=None)]
    for kw in bad:
        with pytest.raises((ValueError, TypeError)):
            _plan(ado, settings, **kw)
    assert len(_plan_files(settings)) == n
    assert ado.writes() == []


def test_refuses_when_no_agent_tagged_db_server(settings):
    ado = FakeAdo()
    ado.targets[GROUP_ID] = [{"id": 1, "agent": {"name": "qa-1"}, "tags": ["some-other-sql"]}]
    with pytest.raises(ValueError) as ei:
        _plan(ado, settings)
    assert f"deployment group {GROUP_ID}" in str(ei.value) and SERVER in str(ei.value)
    assert _plan_files(settings) == []


def test_refuses_when_initiate_has_no_deployment_group_job(settings):
    ado = FakeAdo()
    for env in ado.release_defs[INIT_DEF_ID]["environments"]:
        for ph in env["deployPhases"]:
            ph["phaseType"] = "agentBasedDeployment"
    with pytest.raises(ValueError, match="deployment group"):
        _plan(ado, settings)


def test_refuses_when_client_release_definition_missing(settings, monkeypatch):
    monkeypatch.setattr(runguard, "RUN_SCOPE", "project")
    ado = FakeAdo()
    with pytest.raises(ValueError, match="PHR-XYZ"):
        _plan(ado, settings, client="xyz")
    assert _plan_files(settings) == []


def test_plan_refuses_initiate_definition_without_revision(settings):
    ado = FakeAdo()
    del ado.release_defs[INIT_DEF_ID]["revision"]
    with pytest.raises(ValueError, match="no revision"):
        _plan(ado, settings)


# ------------------------------------------------------------------ plan: content
def test_plan_params_text_and_run_dab_true_without_history(settings):
    ado = FakeAdo()
    plan, result = _plan(ado, settings)
    s = plan.steps[0]
    assert s.kind == "run_initiate"
    assert s.params == {"target": "PHR-ABC", "org": "o", "project": "p", "definition_name": "Onboarding",
                        "definition_id": INIT_DEF_ID, "definition_revision": 5, "client_code": "abc",
                        "db_server_name": SERVER, "db_name": DB, "site_name": "ABC Site",
                        "email": "ops@example.com", **LOCATION, "run_dab": True, "plan_id": plan.id}
    assert "rotate_password" not in s.params and "update_location" not in s.params
    text = result["text"]
    for value in ("client_code=abc", f"db_server_name={SERVER}", f"db_name={DB}", "site_name=ABC Site",
                  "email=ops@example.com", "run_dab=true", "rotate_password=false", "update_location=false",
                  *(f"{k}={v}" for k, v in LOCATION.items())):
        assert value in text
    # ADR-0029: the provisioning login comes from a variable group; the user is not asked to confirm
    # App Configuration entries or the database
    assert "srv-" not in text and "Confirm before applying" not in text
    assert plan.warnings == {}
    assert PlanStore(settings.plans_dir).load(plan.id).steps[0].params["run_dab"] is True
    assert ado.writes() == []


def test_plan_run_dab_false_after_succeeded_dab_init(settings):
    ado = FakeAdo()
    ado.add_initiate(100, "abc")
    plan, result = _plan(ado, settings)
    assert plan.steps[0].params["run_dab"] is False
    assert "run_dab=false" in result["text"]
    assert plan.warnings == {}


def test_run_dab_true_rerun_on_live_client_attention_warning(settings, monkeypatch):
    monkeypatch.setattr(runguard, "RUN_SCOPE", "project")
    ado = FakeAdo()
    ado.release_defs[2]["variables"] = {"db_server_name": {"value": "sql-prod1"}, "db_name": {"value": "PHR_RIL"}}
    ado.targets[GROUP_ID].append({"id": 2, "agent": {"name": "prod-1"}, "tags": ["sql-prod1"]})
    ado.add_initiate(150, "ril", dab="failed", dab_jobs=("failed",), server="sql-prod1", db="PHR_RIL")
    plan, result = _plan(ado, settings, client="ril", server="sql-prod1", db="PHR_RIL")
    s = plan.steps[0]
    assert s.target == "PHR-RIL" and s.params["client_code"] == "ril"
    assert s.params["run_dab"] is True
    warns = plan.warnings["PHR-RIL"]
    assert len(warns) == 1 and warns[0].startswith("attention: ") and "150" in warns[0]
    assert "attention" in s.summary
    assert warns[0] in result["text"]
    assert result["warnings"] == {"PHR-RIL": warns}


# ----------------------------------------------------------------------- apply
def test_apply_sends_rotate_and_update_false(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "changed", res
    posts = _posts(ado)
    assert len(posts) == 1
    body = posts[0][2]
    assert body["definitionId"] == INIT_DEF_ID
    assert body["variables"] == {
        "client_code": {"value": "abc"}, "db_server_name": {"value": SERVER}, "db_name": {"value": DB},
        "site_name": {"value": "ABC Site"}, "email": {"value": "ops@example.com"},
        "run_dab": {"value": "true"}, "rotate_password": {"value": "false"},
        "update_location": {"value": "false"}, **{k: {"value": v} for k, v in LOCATION.items()}}
    assert "artifacts" not in body                       # the definition's default artifacts
    assert body["description"].startswith(plans.marker(plan.id, "1") + ":")
    rec = records.RunRecords(settings.home / "runs").load(plan.id, "1")
    assert rec.state == "started" and rec.kind == "run_initiate" and rec.run_id == ado.next_id


def test_apply_refuses_when_history_changed(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)                       # no history: run_dab=true
    ado.add_initiate(100, "abc")                         # someone ran it meanwhile: now run_dab=false
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed"
    assert "Onboarding release history changed: make a new plan" in res[0]["detail"]
    assert _posts(ado) == []
    assert records.RunRecords(settings.home / "runs").load(plan.id, "1") is None


def test_apply_rechecks_client_db(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    ado.release_defs[1]["variables"]["db_name"] = {"value": "MOVED_DB"}
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed" and "db_name 'PHR_ABC_QA' is not 'MOVED_DB'" in res[0]["detail"]
    assert "nothing was started" in res[0]["detail"]
    assert _posts(ado) == []


def test_apply_refuses_a_client_db_variable_added_after_the_plan(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings, client="ril", db="PHR_RIL")      # no variables: planned with warnings
    ado.release_defs[2]["variables"] = {"db_server_name": {"value": "sql-prod9"}}
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed" and "db_server_name" in res[0]["detail"]
    assert _posts(ado) == []


def test_apply_refuses_stale_definition_revision(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    ado.release_defs[INIT_DEF_ID]["revision"] = 6
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed" and "revision 5 -> 6" in res[0]["detail"]
    assert _posts(ado) == []


def test_apply_refuses_edited_values(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    plan.steps[0].params["db_server_name"] = "SQL-PROD"
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed"
    assert _posts(ado) == []


def test_apply_refuses_edited_client_code(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    plan.steps[0].params["client_code"] = "ril"
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed" and "client_code" in res[0]["detail"]
    assert ado.writes() == []


def test_reapply_unchanged_by_description_marker(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    _apply(plan, settings, ado)
    assert len(_posts(ado)) == 1
    # Record lost: the release is found by its description marker; no second POST.
    (settings.home / "runs" / f"{plan.id}-1.json").unlink()
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "unchanged", res
    assert len(_posts(ado)) == 1
    rec = records.RunRecords(settings.home / "runs").load(plan.id, "1")
    assert rec.state == "started" and rec.run_id == ado.next_id
    res = _apply(plan, settings, ado)                   # with the record: unchanged too
    assert res[0]["status"] == "unchanged" and len(_posts(ado)) == 1


def test_timeout_keeps_unknown_record_and_refuses(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    ado.post_raises = requests.Timeout("read timed out")
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed"
    assert records.RunRecords(settings.home / "runs").load(plan.id, "1").state == "unknown"
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed" and "outcome unknown" in res[0]["detail"]
    assert len(_posts(ado)) == 1


def test_4xx_deletes_record(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    ado.post_raises = AdoError(400, "bad variable", f"{RM}/releases")
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed"
    assert records.RunRecords(settings.home / "runs").load(plan.id, "1") is None


def test_initiate_kind_is_in_the_combined_registry(settings):
    assert initiate in combined.TOOLSET_PLANS
    assert initiate.KINDS == ("run_initiate",)
    reg = combined.build_registry(settings)
    assert "run_initiate" in reg
    assert set(initiate.registry(settings)) == set(initiate.KINDS)


# ------------------------------------------------- final review: finding 1 (agents at apply)
def test_apply_rechecks_deployment_group_agent(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    ado.targets[GROUP_ID] = [{"id": 1, "agent": {"name": "qa-1"}, "tags": ["some-other-sql"]}]
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed"
    assert f"deployment group {GROUP_ID}" in res[0]["detail"] and "nothing was started" in res[0]["detail"]
    assert "nothing was planned" not in res[0]["detail"]
    assert _posts(ado) == []
    assert records.RunRecords(settings.home / "runs").load(plan.id, "1") is None


# ------------------------------------------- final review: finding 2 (earlier run still running)
def _running_cases():
    return {
        "dab-in-progress": dict(db_user="succeeded", dab="inProgress", dab_jobs=None),
        "dab-queued": dict(db_user="succeeded", dab="queued", dab_jobs=None),
        "dab-scheduled": dict(db_user="succeeded", dab="scheduled", dab_jobs=None),
        "dab-not-started-after-db-user": dict(db_user="succeeded", dab="notStarted", dab_jobs=None),
        "dab-undefined-after-db-user": dict(db_user="succeeded", dab="undefined", dab_jobs=None),
        "db-user-in-progress": dict(db_user="inProgress", dab="notStarted", dab_jobs=None),
        "db-user-not-started": dict(db_user="notStarted", dab="notStarted", dab_jobs=None),
        "db-user-queued": dict(db_user="queued", dab="notStarted", dab_jobs=None),
    }


@pytest.mark.parametrize("case", sorted(_running_cases()))
def test_plan_refuses_while_earlier_release_still_running(settings, case):
    """Probe: DB User succeeded + DAB inProgress gave (True, "attention: ...")."""
    ado = FakeAdo()
    ado.add_initiate(100, "abc", dab="failed", dab_jobs=("failed",))
    ado.add_initiate(101, "abc", **_running_cases()[case])
    with pytest.raises(ValueError) as ei:
        _plan(ado, settings)
    msg = str(ei.value)
    assert "an earlier Onboarding release 101 is still running: wait for it" in msg
    assert _plan_files(settings) == []
    assert ado.writes() == []


def test_plan_refuses_while_dab_init_waits_for_approval(settings):
    ado = FakeAdo()
    rel = ado.add_initiate(101, "abc", db_user="succeeded", dab="notStarted", dab_jobs=None)
    rel["environments"][0]["status"] = "succeeded"
    rel["environments"][1]["preDeployApprovals"] = [{"status": "pending"}]
    with pytest.raises(ValueError, match="release 101 is still running"):
        _plan(ado, settings)


def test_running_release_of_another_client_does_not_block(settings):
    ado = FakeAdo()
    ado.add_initiate(101, "ril", db_user="inProgress", dab="notStarted", dab_jobs=None)
    plan, _ = _plan(ado, settings)
    assert plan.steps[0].params["run_dab"] is True


def test_finished_releases_do_not_block(settings):
    ado = FakeAdo()
    # DB User failed: DAB never starts (final). Abandoned: never runs further.
    ado.add_initiate(100, "abc", db_user="rejected", dab="notStarted", dab_jobs=None)
    ado.add_initiate(101, "abc", db_user="inProgress", dab="notStarted", dab_jobs=None)
    ado.releases[101]["status"] = "abandoned"
    plan, _ = _plan(ado, settings)
    assert plan.steps[0].params["run_dab"] is True
    assert "attention" in plan.steps[0].summary


def test_apply_refuses_while_earlier_release_still_running(settings):
    ado = FakeAdo()
    ado.add_initiate(100, "abc", dab="failed", dab_jobs=("failed",))
    plan, _ = _plan(ado, settings)                       # run_dab=true (attention)
    ado.add_initiate(101, "abc", db_user="succeeded", dab="inProgress", dab_jobs=None)
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed"
    assert "release 101 is still running: wait for it" in res[0]["detail"]
    assert "nothing was started" in res[0]["detail"]
    assert _posts(ado) == []
    assert records.RunRecords(settings.home / "runs").load(plan.id, "1") is None


# ---------------------------------------- final review: finding 3 (no readable client_code)
@pytest.mark.parametrize("variables", [
    {},
    {"client_code": {"value": ""}},
    {"client_code": {"value": "   "}},
    {"client_code": {"isSecret": True}},
    {"client_code": {"value": "abc", "isSecret": True}},
    None,
])
def test_history_refuses_release_without_readable_client_code(settings, variables):
    """Probe: one release with variables {} and DAB succeeded gave (True, None)."""
    ado = FakeAdo()
    rel = ado.add_initiate(100, "abc")
    rel["variables"] = variables
    with pytest.raises(ValueError) as ei:
        _plan(ado, settings)
    assert "Onboarding release 100 has no readable client_code" in str(ei.value)
    assert _plan_files(settings) == []
    with pytest.raises(ValueError, match="release 100 has no readable client_code"):
        initiate.history(ado, settings, "abc")


def test_apply_refuses_release_without_readable_client_code(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    rel = ado.add_initiate(100, "zz")
    rel["variables"] = {}
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed"
    assert "release 100 has no readable client_code" in res[0]["detail"]
    assert _posts(ado) == []


# ------------------------------------------------- location and schema values (0.13.0)
def test_location_values_are_required(settings):
    ado = FakeAdo()
    for name in LOCATION:
        values = {k: v for k, v in LOCATION.items() if k != name}
        with pytest.raises(TypeError):
            initiate.plan_run_initiate(ado, settings, "abc", SERVER, DB, "ABC Site", "ops@example.com",
                                       **values)
    assert _plan_files(settings) == []


def test_default_schema_is_sent_as_typed(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings, default_schema="Peopleshr")
    assert plan.steps[0].params["default_schema"] == "Peopleshr"
    _apply(plan, settings, ado)
    assert _posts(ado)[0][2]["variables"]["default_schema"] == {"value": "Peopleshr"}


@pytest.mark.parametrize("kw", [
    dict(default_schema=""), dict(default_schema=" dbo"), dict(default_schema="dbo "),
    dict(default_schema="db\no"), dict(default_schema=None),
    dict(db_server_ip=""), dict(db_server_ip="10.56.3"), dict(db_server_ip="10.56.3.256"),
    dict(db_server_ip="10.56.03.6"), dict(db_server_ip=" 10.56.3.6"), dict(db_server_ip="az-qa-db02"),
    dict(dab_server_name=""), dict(dab_server_name="AZ-QA-U02"), dict(dab_server_name="az qa"),
    dict(web_server_name="az_qa_web02"), dict(web_server_name=""),
    dict(job_server_name="Az-qa-job02"), dict(job_server_name=""),
    dict(port=""), dict(port="0"), dict(port="65536"), dict(port="010001"), dict(port="10 001"),
    dict(port="abc"),
])
def test_location_values_are_validated(settings, kw):
    ado = FakeAdo()
    with pytest.raises((ValueError, TypeError)):
        _plan(ado, settings, **kw)
    assert _plan_files(settings) == []
    assert ado.writes() == []


def test_default_schema_newline_is_refused(settings):
    with pytest.raises(ValueError, match="default_schema"):
        _plan(FakeAdo(), settings, default_schema="dbo\n")


def test_port_accepts_an_integer(settings):
    plan, _ = _plan(FakeAdo(), settings, port=10001)
    assert plan.steps[0].params["port"] == "10001"


@pytest.mark.parametrize("name", list(LOCATION))
def test_plan_refuses_when_onboarding_lacks_the_variable(settings, name):
    ado = FakeAdo()
    del ado.release_defs[INIT_DEF_ID]["variables"][name]
    with pytest.raises(ValueError) as ei:
        _plan(ado, settings)
    assert name in str(ei.value) and "nothing was planned" in str(ei.value)
    assert _plan_files(settings) == []


def test_plan_refuses_when_the_variable_cannot_be_set_at_release_time(settings):
    ado = FakeAdo()
    ado.release_defs[INIT_DEF_ID]["variables"]["default_schema"] = {"value": "dbo"}
    with pytest.raises(ValueError, match="default_schema.*settable at release time"):
        _plan(ado, settings)


def test_definition_variable_names_match_ignoring_case(settings):
    ado = FakeAdo()
    v = ado.release_defs[INIT_DEF_ID]["variables"]
    v["Default_Schema"] = v.pop("default_schema")
    plan, _ = _plan(ado, settings)
    assert plan.steps[0].params["default_schema"] == "Peopleshr"


def test_apply_rechecks_the_onboarding_variables(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    del ado.release_defs[INIT_DEF_ID]["variables"]["port"]      # same revision: only the variable check sees it
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed" and "port" in res[0]["detail"]
    assert "nothing was started" in res[0]["detail"]
    assert _posts(ado) == []


def test_apply_refuses_edited_location_values(settings):
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    plan.steps[0].params["port"] = "99999"
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed" and "port" in res[0]["detail"]
    assert _posts(ado) == []


def test_apply_refuses_a_plan_saved_without_location_values(settings):
    """A plan saved by 0.12.0 has none of the six: apply refuses it (make a new plan)."""
    ado = FakeAdo()
    plan, _ = _plan(ado, settings)
    del plan.steps[0].params["default_schema"]
    res = _apply(plan, settings, ado)
    assert res[0]["status"] == "failed"
    assert _posts(ado) == []
