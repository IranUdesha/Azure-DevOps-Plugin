"""Onboarding plan steps 9 and 10 in one plan, approved once (ADR-0029): run_first_ci, the
``waiting`` status, the run steps of client_plan_onboard and the approval record."""
import copy
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote

import pytest

from phr_fleet.core import approvals
from phr_fleet.core.guard import CONFIRM_MESSAGE
from phr_fleet.core.plans import Plan, PlanStore, Step, StepSet, Waiting, execute
from phr_fleet.core.runguard import guard_run
from phr_fleet.core.settings import Settings
from phr_fleet.toolsets import registry as combined
from phr_fleet.toolsets.clients import plans as cp
from phr_fleet.toolsets.core_tools import tools as core_tools
from phr_fleet.toolsets.runs import first_ci, records
from phr_fleet.toolsets.runs.plans import runs_dir
from phr_fleet.toolsets.runs.plans import RunEnsurer
from test_runs_initiate import CORE, DB, LOCATION, SERVER, FakeAdo as InitiateFakeAdo, _env

BUILDS = f"{CORE}/build/builds"
CI_DEF_ID = 12
CLIENT = "PHR-RIL"
EMAIL = "ops@example.com"
VARIABLES = {"db_server_name": SERVER, "db_name": DB, "site_name": "ril.peopleshr.com",
             **{k: v for k, v in LOCATION.items() if k != "default_schema"}}
RUNS = {"email": EMAIL, "default_schema": LOCATION["default_schema"]}


class FakeAdo(InitiateFakeAdo):
    """The Onboarding fake plus the client's CI definition and its builds."""

    def __init__(self, ci=True):
        super().__init__()
        self.release_defs[2]["variables"] = {"db_server_name": {"value": SERVER}, "db_name": {"value": DB}}
        self.build_defs = {CI_DEF_ID: {"id": CI_DEF_ID, "name": CLIENT, "revision": 2}} if ci else {}
        self.builds = {}

    def pass_release(self, rid, dab="succeeded", db_user="succeeded"):
        r = self.releases[rid]
        r["environments"] = [_env(1, "DB User", db_user, ["succeeded"]), _env(2, "DAB", dab, ["succeeded"])]

    def get_json(self, url, params=None):
        params = params or {}
        if url == f"{CORE}/build/definitions":
            self.calls.append(("GET", url, copy.deepcopy(params)))
            return {"value": [copy.deepcopy(d) for d in self.build_defs.values()
                              if d["name"].lower() == params["name"].lower()]}
        if url == BUILDS:
            self.calls.append(("GET", url, copy.deepcopy(params)))
            out = [b for b in self.builds.values() if b["definition"]["id"] == params["definitions"]]
            if params.get("tagFilters"):
                out = [b for b in out if params["tagFilters"] in b["tags"]]
            return {"value": copy.deepcopy(out)}
        return super().get_json(url, params)

    def post_json(self, url, body, params=None):
        if url == BUILDS:
            self.calls.append(("POST", url, copy.deepcopy(body)))
            self.next_id += 1
            self.builds[self.next_id] = {"id": self.next_id, "tags": [], "definition": {"id": body["definition"]["id"]},
                                         "sourceBranch": body["sourceBranch"],
                                         "_links": {"web": {"href": f"https://web/build/{self.next_id}"}}}
            return copy.deepcopy(self.builds[self.next_id])
        return super().post_json(url, body, params)

    def put_json(self, url, body, params=None):
        self.calls.append(("PUT", url, body))
        assert url.startswith(BUILDS + "/") and "/tags/" in url
        self.builds[int(url[len(BUILDS) + 1:].split("/", 1)[0])]["tags"].append(unquote(url.rsplit("/", 1)[1]))
        return {}


@pytest.fixture
def settings(tmp_path):
    return Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=tmp_path / "home")


def _onboard(ado, settings, monkeypatch, *, variables=None, runs=None, earlier=("ensure_repo",)):
    """An onboarding plan whose setup part is faked (``earlier`` step kinds) and whose run part is real."""
    steps = [Step(str(i), k, CLIENT, f"{k} {CLIENT}", "p", {"target": CLIENT}) for i, k in enumerate(earlier, 1)]
    monkeypatch.setattr(cp, "collect_client_onboard", lambda *a, **k: [StepSet(steps, [], {})])
    inputs = {"client": "ril", "deployment_group": "dg", "variables": dict(VARIABLES if variables is None else variables)}
    return cp.plan_client_onboard(ado, settings, inputs, runs=RUNS if runs is None else runs)


def _apply(plan, settings, ado):
    """Apply only the run steps (the faked setup steps are not registered)."""
    runs_only = Plan(plan.id, plan.title, plan.created, [s for s in plan.steps if s.kind.startswith("run_")])
    return {r.step_id: r for r in execute(runs_only, combined.build_registry(settings, plan_id=plan.id), ado,
                                          apply=True, audit_dir=settings.audit_dir)}


def _build_posts(ado):
    return [c for c in ado.calls if c[0] == "POST" and c[1] == BUILDS]


# ------------------------------------------------------------------- planning
def test_onboarding_plan_ends_with_both_runs_linked(settings, monkeypatch):
    ado = FakeAdo()
    plan, result = _onboard(ado, settings, monkeypatch)
    assert [s.kind for s in plan.steps] == ["ensure_repo", "run_initiate", "run_first_ci"]
    init, ci = plan.steps[1], plan.steps[2]
    assert init.params["plan_id"] == plan.id and ci.params["plan_id"] == plan.id
    assert ci.params["after_step"] == init.id == "2"
    assert ci.params["definition_name"] == CLIENT and ci.params["branch"] == "main"
    assert "definition_id" not in ci.params                       # resolved by name when it runs
    assert init.params["db_server_ip"] == LOCATION["db_server_ip"] and init.params["email"] == EMAIL
    assert result["steps"][2]["state"].startswith("pending")
    assert result["clients"] == [CLIENT] and result["confirm_format"] == "<plan id> 1"
    assert f"db_server_ip={LOCATION['db_server_ip']}" in result["onboarding_release_values"]
    assert any("PRODUCTION" in w for w in result["warnings"][CLIENT])
    assert PlanStore(settings.plans_dir).load(plan.id).steps[2].params["after_step"] == "2"
    assert ado.writes() == []


def test_onboarding_runs_do_not_need_the_client_release_yet(settings, monkeypatch):
    ado = FakeAdo()
    del ado.release_defs[2]                                         # an earlier step creates it
    plan, _ = _onboard(ado, settings, monkeypatch)
    assert plan.steps[-1].kind == "run_first_ci"


@pytest.mark.parametrize("missing", ["db_server_name", "db_name", "site_name", "db_server_ip", "dab_server_name",
                                     "web_server_name", "job_server_name", "port"])
def test_onboarding_runs_need_every_client_value(settings, monkeypatch, missing):
    variables = {k: v for k, v in VARIABLES.items() if k != missing}
    with pytest.raises(ValueError, match=f"needs the client's {missing}"):
        _onboard(FakeAdo(), settings, monkeypatch, variables=variables)
    assert not settings.plans_dir.exists() or not list(settings.plans_dir.glob("*.json"))


@pytest.mark.parametrize("runs", [{"email": EMAIL}, {"default_schema": "x"}, {"email": " ", "default_schema": "x"}])
def test_onboarding_runs_need_email_and_default_schema(settings, monkeypatch, runs):
    with pytest.raises(ValueError, match="Onboarding release needs"):
        _onboard(FakeAdo(), settings, monkeypatch, runs=runs)


def test_onboarding_runs_validate_values_as_the_onboarding_release(settings, monkeypatch):
    with pytest.raises(ValueError, match="db_server_name"):
        _onboard(FakeAdo(), settings, monkeypatch, variables={**VARIABLES, "db_server_name": "AZ-QA-DB02"})


def test_plan_without_runs_has_no_run_steps(settings, monkeypatch):
    steps = [Step("1", "ensure_repo", CLIENT, "s", "p", {"target": CLIENT})]
    monkeypatch.setattr(cp, "collect_client_onboard", lambda *a, **k: [StepSet(steps, [], {})])
    plan, result = cp.plan_client_onboard(FakeAdo(), settings, {"client": "ril", "deployment_group": "dg"})
    assert [s.kind for s in plan.steps] == ["ensure_repo"] and "onboarding_release_values" not in result


# ---------------------------------------------------------------------- apply
def test_first_ci_waits_for_the_onboarding_release_then_starts_once(settings, monkeypatch):
    ado = FakeAdo()
    plan, _ = _onboard(ado, settings, monkeypatch)
    first = _apply(plan, settings, ado)
    assert first["2"].status == "changed" and first["3"].status == "waiting"
    assert "waits for Onboarding release" in first["3"].detail and _build_posts(ado) == []
    rid = first["2"].result["run_id"]

    again = _apply(plan, settings, ado)                              # still running
    assert again["2"].status == "unchanged" and again["3"].status == "waiting" and _build_posts(ado) == []

    ado.pass_release(rid)
    done = _apply(plan, settings, ado)
    assert done["3"].status == "changed" and len(_build_posts(ado)) == 1
    body = _build_posts(ado)[0][2]
    assert body["definition"]["id"] == CI_DEF_ID and body["sourceBranch"] == "refs/heads/main"
    bid = done["3"].result["run_id"]
    assert f"phr-fleet-{plan.id}-3" in ado.builds[bid]["tags"]

    last = _apply(plan, settings, ado)
    assert last["3"].status == "unchanged" and len(_build_posts(ado)) == 1


@pytest.mark.parametrize("db_user, dab", [("failed", "notStarted"), ("succeeded", "failed"), ("rejected", "notStarted")])
def test_first_ci_fails_when_the_onboarding_release_did_not_pass(settings, monkeypatch, db_user, dab):
    ado = FakeAdo()
    plan, _ = _onboard(ado, settings, monkeypatch)
    rid = _apply(plan, settings, ado)["2"].result["run_id"]
    ado.pass_release(rid, dab=dab, db_user=db_user)
    out = _apply(plan, settings, ado)
    assert out["3"].status == "failed" and "did not pass" in out["3"].detail and _build_posts(ado) == []


def test_first_ci_gates_on_its_own_plans_release_not_the_latest(settings, monkeypatch):
    ado = FakeAdo()
    plan, _ = _onboard(ado, settings, monkeypatch)
    rid = _apply(plan, settings, ado)["2"].result["run_id"]
    ado.add_initiate(rid + 50, "ril")                                # a newer release that passed
    assert _apply(plan, settings, ado)["3"].status == "waiting"


def test_first_ci_dry_run_before_anything_started(settings, monkeypatch):
    ado = FakeAdo(ci=False)
    plan, _ = _onboard(ado, settings, monkeypatch)
    step = plan.steps[-1]
    assert first_ci.FirstCiEnsurer(settings).check(step, ado).startswith("needs CI definition")
    ado.build_defs[CI_DEF_ID] = {"id": CI_DEF_ID, "name": CLIENT, "revision": 1}
    out = first_ci.FirstCiEnsurer(settings).check(step, ado)
    assert isinstance(out, Waiting) and "step 2" in out


def test_onboarding_release_waits_for_the_new_client_release_to_show(settings, monkeypatch):
    """Step 3 has just created PHR-RIL; until Azure DevOps lists it, step 9 is pending (read again),
    then fails without starting anything, and step 10 is skipped."""
    ado = FakeAdo()
    plan, _ = _onboard(ado, settings, monkeypatch)
    monkeypatch.setattr("phr_fleet.core.ado.READBACK_DELAY_S", 0, raising=False)
    monkeypatch.setattr("phr_fleet.core.plans.read_back",
                        lambda read, done, **k: read())             # one read, no waiting
    hidden = ado.release_defs.pop(2)
    out = _apply(plan, settings, ado)
    assert out["2"].status == "failed" and "needs release definition PHR-RIL" in out["2"].detail
    assert out["3"].status == "skipped" and [c for c in ado.calls if c[0] == "POST"] == []
    ado.release_defs[2] = hidden
    assert _apply(plan, settings, ado)["2"].status == "changed"


def test_first_ci_treats_an_unknown_verdict_as_not_final(settings, monkeypatch):
    ado = FakeAdo()
    plan, _ = _onboard(ado, settings, monkeypatch)
    rid = _apply(plan, settings, ado)["2"].result["run_id"]
    ado.releases[rid]["environments"] = []                            # no stages yet: verdict unknown
    assert _apply(plan, settings, ado)["3"].status == "waiting" and _build_posts(ado) == []


def test_first_ci_refuses_two_definitions_of_the_same_name(settings, monkeypatch):
    ado = FakeAdo()
    plan, _ = _onboard(ado, settings, monkeypatch)
    rid = _apply(plan, settings, ado)["2"].result["run_id"]
    ado.pass_release(rid)
    ado.build_defs[99] = {"id": 99, "name": CLIENT.lower(), "revision": 1}
    out = _apply(plan, settings, ado)
    assert out["3"].status == "failed" and "2 CI build definitions" in out["3"].detail and _build_posts(ado) == []


def test_runs_follow_only_a_fully_successful_plan():
    assert RunEnsurer.requires_prior_success is True and first_ci.FirstCiEnsurer.requires_prior_success is True


def test_run_guard_takes_first_ci_on_the_clients_own_definition(settings, monkeypatch):
    plan, _ = _onboard(FakeAdo(), settings, monkeypatch)
    step = plan.steps[-1]
    guard_run(step, settings)
    step.params["definition_name"] = "PHR-ABC"
    with pytest.raises(PermissionError, match="not PHR-RIL's own"):
        guard_run(step, settings)


# ------------------------------------------------------------- waiting (core)
class _Ok:
    def check(self, step, ado):
        return False

    def apply(self, step, ado):
        return {}


class _Wait:
    def check(self, step, ado):
        return Waiting("waits for release 7")

    def apply(self, step, ado):
        raise AssertionError("a waiting step never applies")


def _plan(*kinds):
    return Plan("20261213-120000-abcdef", "t", "now", [Step(str(i), k, CLIENT, k, "p", {}) for i, k in enumerate(kinds, 1)])


@pytest.mark.parametrize("apply", [False, True])
def test_waiting_is_no_failure_and_holds_the_later_steps(tmp_path, apply):
    reg = {"a": _Ok(), "w": _Wait()}
    res = execute(_plan("a", "w", "a"), reg, None, apply=apply, audit_dir=tmp_path)
    assert [r.status for r in res] == ["changed" if apply else "would_change", "waiting", "waiting"]
    assert res[1].detail == "waits for release 7"


# ------------------------------------------------------------------ approvals
def _saved(settings, *kinds):
    plan = Plan("20261213-120000-abcdef", "t", "now",
                [Step(str(i), k, CLIENT, k, "p", {"target": CLIENT}) for i, k in enumerate(kinds, 1)])
    PlanStore(settings.plans_dir).save(plan)
    return plan


def _started(settings, plan, step_id, state="started"):
    records.RunRecords(runs_dir(settings)).create(records.RunRecord(
        plan_id=plan.id, step_id=step_id, kind="run_initiate", definition_id=40,
        run_id=901 if state == "started" else None, state=state, created="2026-12-13T00:00:00Z"))


def test_onboarding_plan_is_approved_once(settings, monkeypatch):
    monkeypatch.setattr(core_tools, "guard_plan", lambda *a, **k: None)
    plan = _saved(settings, "ensure_repo", "run_initiate", "run_first_ci")
    with pytest.raises(PermissionError, match="confirm"):
        core_tools._preflight(settings, plan.id, "")                 # nothing typed yet
    core_tools._preflight(settings, plan.id, f"{plan.id} 1")         # the user typed it
    with pytest.raises(PermissionError, match="confirm"):
        core_tools._preflight(settings, plan.id, "")                 # step 2 (Onboarding) has not started
    _started(settings, plan, "2")
    assert core_tools._preflight(settings, plan.id, "").id == plan.id
    with pytest.raises(PermissionError):
        core_tools._preflight(settings, plan.id, f"{plan.id} 2")     # a wrong typed text is still refused


def test_an_unknown_onboarding_start_needs_the_typed_confirmation(settings, monkeypatch):
    monkeypatch.setattr(core_tools, "guard_plan", lambda *a, **k: None)
    plan = _saved(settings, "ensure_repo", "run_initiate", "run_first_ci")
    core_tools._preflight(settings, plan.id, f"{plan.id} 1")
    _started(settings, plan, "2", state="unknown")
    with pytest.raises(PermissionError, match="confirm"):
        core_tools._preflight(settings, plan.id, "")


def test_other_plans_need_the_typed_confirmation_every_time(settings, monkeypatch):
    monkeypatch.setattr(core_tools, "guard_plan", lambda *a, **k: None)
    plan = _saved(settings, "ensure_repo", "run_initiate")
    core_tools._preflight(settings, plan.id, f"{plan.id} 1")
    assert not (settings.home / "approvals").exists()
    approvals.record(settings.home, plan)                            # even a planted record
    with pytest.raises(PermissionError) as e:
        core_tools._preflight(settings, plan.id, "")
    assert str(e.value) == CONFIRM_MESSAGE


def test_approval_expires_and_names_its_plan(settings):
    plan = _saved(settings, "run_initiate", "run_first_ci")
    now = datetime.now(timezone.utc)
    approvals.record(settings.home, plan, now=now)
    assert approvals.is_approved(settings.home, plan, now=now + timedelta(hours=23))
    assert not approvals.is_approved(settings.home, plan, now=now + timedelta(hours=25))
    assert not approvals.is_approved(settings.home, plan, now=now - timedelta(minutes=1))
    other = Plan("20261213-120000-fedcba", "t", "now", plan.steps)
    assert not approvals.is_approved(settings.home, other, now=now)
