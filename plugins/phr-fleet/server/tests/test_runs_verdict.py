"""Run verdict (toolsets.runs.verdict): expected stages from build tags and stage conditions."""
import copy
import json
from pathlib import Path

import pytest

from phr_fleet.toolsets.runs.verdict import (
    StageView, Verdict, expected_stages, initiate_verdict, release_verdict)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
RELEASE = json.loads((FIXTURES / "runs" / "release_abc.json").read_text(encoding="utf-8"))
BOTH = {"dab", "customizations"}
DAB_STAGES = {"Deploy DB", "Deploy DAB", "Deploy Web App"}
CUST_STAGES = {"Deploy Scripts", "Deploy Alerts & Reports"}


def _release():
    return copy.deepcopy(RELEASE)


def _env(release, name):
    return next(e for e in release["environments"] if e["name"] == name)


def _by_name(stages):
    return {s.name: s for s in stages}


# ---- expected stages ----------------------------------------------------------------

def test_dab_tag_expects_only_dab_stages():
    stages = _by_name(expected_stages(_release(), {"dab"}))
    assert {n for n, s in stages.items() if s.expected} == DAB_STAGES
    for name in CUST_STAGES:
        assert stages[name].expected is False
        assert stages[name].reason


def test_stage_view_fields():
    stages = expected_stages(_release(), BOTH)
    assert [s.name for s in stages] == [
        "Deploy DB", "Deploy DAB", "Deploy Web App", "Deploy Scripts", "Deploy Alerts & Reports"]
    db = stages[0]
    assert isinstance(db, StageView)
    assert (db.env_id, db.status, db.expected, db.waiting_for_approval, db.attempt) == (
        1, "succeeded", True, False, 1)


def test_numeric_condition_types_from_definition_export():
    """The definition export (tests/fixtures/PHR-ABC.json) uses 1/2/4 for the condition types."""
    definition = json.loads((FIXTURES / "PHR-ABC.json").read_text(encoding="utf-8"))
    release = _release()
    for env in release["environments"]:
        real = next(d for d in definition["environments"] if d["name"] == env["name"])
        env["conditions"] = copy.deepcopy(real["conditions"])
    stages = _by_name(expected_stages(release, {"customizations"}))
    assert {n for n, s in stages.items() if s.expected} == CUST_STAGES
    assert release_verdict(release, BOTH).state == "passed"


@pytest.mark.parametrize("secondary", [
    {"alias": "_PHR-Pipelines", "type": "Build", "isPrimary": False},
    {"alias": "_PHR-Pipelines", "type": "Build"},          # the definition leaves isPrimary out
    {"alias": "_PHR-Pipelines", "type": "Build", "isPrimary": None},
])
def test_secondary_artifact_without_conditions_is_understood(secondary):
    """PHR-ABC has a second (non-primary) artifact, _PHR-Pipelines, that no stage
    condition names: the verdict is read from the primary artifact as before."""
    release = _release()
    release["artifacts"].append(secondary)
    stages = _by_name(expected_stages(release, {"dab"}))
    assert {n for n, s in stages.items() if s.expected} == DAB_STAGES
    assert release_verdict(release, BOTH).state == "passed"
    _env(release, "Deploy Scripts")["status"] = "rejected"
    assert release_verdict(release, BOTH).state == "failed"
    assert release_verdict(release, {"dab"}).state == "passed"


def test_successor_of_unexpected_stage_is_unexpected():
    release = _release()
    # Deploy Web App runs after Deploy DAB, which runs after Deploy DB (tag dab).
    stages = _by_name(expected_stages(release, {"customizations"}))
    assert stages["Deploy DAB"].expected is False
    assert stages["Deploy Web App"].expected is False
    assert "Deploy DAB" in stages["Deploy Web App"].reason


def test_manual_only_stage_not_expected():
    release = _release()
    _env(release, "Deploy Alerts & Reports")["conditions"] = []
    stages = _by_name(expected_stages(release, BOTH))
    assert stages["Deploy Alerts & Reports"].expected is False
    assert "manual" in stages["Deploy Alerts & Reports"].reason
    # A manual stage that never ran does not block the verdict.
    _env(release, "Deploy Alerts & Reports")["status"] = "notStarted"
    assert release_verdict(release, BOTH).state == "passed"


def test_tags_compare_case_insensitively_and_extra_tags_are_ignored():
    stages = _by_name(expected_stages(_release(), {"DAB", "phr-fleet-P123"}))
    assert {n for n, s in stages.items() if s.expected} == DAB_STAGES


# ---- release verdict ----------------------------------------------------------------

def test_both_tags_all_passed():
    verdict = release_verdict(_release(), BOTH)
    assert isinstance(verdict, Verdict)
    assert verdict.state == "passed"
    assert all(s.expected for s in verdict.stages)


@pytest.mark.parametrize("status", ["rejected", "partiallySucceeded", "canceled"])
def test_expected_stage_failure_fails(status):
    release = _release()
    _env(release, "Deploy DAB")["status"] = status
    verdict = release_verdict(release, BOTH)
    assert verdict.state == "failed"
    assert "Deploy DAB" in verdict.detail


def test_expected_stage_rejected_fails():
    release = _release()
    _env(release, "Deploy Scripts")["status"] = "rejected"
    verdict = release_verdict(release, BOTH)
    assert verdict.state == "failed"
    assert "Deploy Scripts" in verdict.detail


def test_expected_stage_partially_succeeded_fails():
    release = _release()
    _env(release, "Deploy Web App")["status"] = "partiallySucceeded"
    verdict = release_verdict(release, {"dab"})
    assert verdict.state == "failed"
    assert "Deploy Web App" in verdict.detail


def test_expected_stage_canceled_fails():
    release = _release()
    _env(release, "Deploy DB")["status"] = "canceled"
    verdict = release_verdict(release, {"dab"})
    assert verdict.state == "failed"
    assert "Deploy DB" in verdict.detail


def test_unexpected_stage_failure_is_ignored():
    release = _release()
    _env(release, "Deploy Scripts")["status"] = "rejected"
    _env(release, "Deploy Alerts & Reports")["status"] = "notStarted"
    verdict = release_verdict(release, {"dab"})
    assert verdict.state == "passed"
    stages = _by_name(verdict.stages)
    assert stages["Deploy Scripts"].expected is False     # listed for information


def test_pending_approval_gives_waiting():
    release = _release()
    env = _env(release, "Deploy Web App")
    env["status"] = "notStarted"
    env["deploySteps"] = []
    env["preDeployApprovals"] = [{"id": 903, "status": "pending", "isAutomated": False}]
    verdict = release_verdict(release, BOTH)
    assert verdict.state == "waiting_for_approval"
    assert "Deploy Web App" in verdict.detail
    stage = _by_name(verdict.stages)["Deploy Web App"]
    assert stage.waiting_for_approval is True
    assert stage.attempt == 0


def test_in_progress_gives_running():
    release = _release()
    _env(release, "Deploy DAB")["status"] = "inProgress"
    for name in ("Deploy Web App",):
        _env(release, name)["status"] = "notStarted"
        _env(release, name)["deploySteps"] = []
    verdict = release_verdict(release, BOTH)
    assert verdict.state == "running"


@pytest.mark.parametrize("status", ["notStarted", "queued", "scheduled", "undefined"])
def test_unfinished_statuses_give_running(status):
    release = _release()
    _env(release, "Deploy Scripts")["status"] = status
    assert release_verdict(release, BOTH).state == "running"


def test_unrecognised_status_never_passes():
    release = _release()
    _env(release, "Deploy DB")["status"] = "somethingNew"
    assert release_verdict(release, BOTH).state != "passed"


def test_failed_beats_waiting_and_running():
    release = _release()
    _env(release, "Deploy DB")["status"] = "rejected"
    _env(release, "Deploy Scripts")["status"] = "inProgress"
    env = _env(release, "Deploy Alerts & Reports")
    env["status"] = "notStarted"
    env["preDeployApprovals"] = [{"id": 911, "status": "pending"}]
    assert release_verdict(release, BOTH).state == "failed"


def test_waiting_beats_running():
    release = _release()
    _env(release, "Deploy Scripts")["status"] = "inProgress"
    env = _env(release, "Deploy Web App")
    env["status"] = "notStarted"
    env["preDeployApprovals"] = [{"id": 903, "status": "pending"}]
    assert release_verdict(release, BOTH).state == "waiting_for_approval"


def test_attempt_counts_deploy_steps():
    release = _release()
    env = _env(release, "Deploy DB")
    env["deploySteps"] = env["deploySteps"] + copy.deepcopy(env["deploySteps"])
    assert _by_name(expected_stages(release, BOTH))["Deploy DB"].attempt == 2


def test_no_tags_gives_no_stages_selected():
    verdict = release_verdict(_release(), set())
    assert verdict.state == "no_stages_selected"
    assert not any(s.expected for s in verdict.stages)
    assert verdict.detail


# ---- fail closed ------------------------------------------------------------------

def _art_value(tags):
    return json.dumps({"sourceBranch": "main", "tags": tags, "useBuildDefinitionBranch": False,
                       "createReleaseOnBuildTagging": False})


def _bad_condition_type(release):
    _env(release, "Deploy DAB")["conditions"].append(
        {"name": "Nightly", "conditionType": "schedule", "value": "", "result": None})
    return "Deploy DAB", "Nightly"


def _bad_numeric_condition_type(release):
    _env(release, "Deploy DAB")["conditions"].append(
        {"name": "Odd", "conditionType": 8, "value": "", "result": None})
    return "Deploy DAB", "Odd"


def _wildcard_tag(release):
    _env(release, "Deploy DB")["conditions"][1]["value"] = _art_value(["da*"])
    return "Deploy DB", "_PHR-ABC"


def _exclude_tag(release):
    _env(release, "Deploy Scripts")["conditions"][1]["value"] = _art_value(["-dab"])
    return "Deploy Scripts", "_PHR-ABC"


def _two_artifact_sources(release):
    _env(release, "Deploy Scripts")["conditions"].append(
        {"name": "_PHR-Pipelines", "conditionType": "artifact", "value": _art_value(["customizations"]),
         "result": None})
    return "Deploy Scripts", "_PHR-Pipelines"


def _unparsable_artifact_value(release):
    _env(release, "Deploy DB")["conditions"][1]["value"] = "not json"
    return "Deploy DB", "_PHR-ABC"


def _tags_not_a_list(release):
    _env(release, "Deploy DB")["conditions"][1]["value"] = json.dumps({"tags": "dab"})
    return "Deploy DB", "_PHR-ABC"


def _other_event(release):
    _env(release, "Deploy Scripts")["conditions"][0]["name"] = "SomethingElse"
    return "Deploy Scripts", "SomethingElse"


def _unknown_predecessor(release):
    _env(release, "Deploy DAB")["conditions"][0]["name"] = "Deploy Nowhere"
    return "Deploy DAB", "Deploy Nowhere"


def _schedule(release):
    _env(release, "Deploy Web App")["schedules"] = [{"startHours": 2, "startMinutes": 0}]
    return "Deploy Web App", "schedule"


def _secondary_artifact_alias(release):
    _env(release, "Deploy Scripts")["conditions"][1]["name"] = "_PHR-Pipelines"
    return "Deploy Scripts", "_PHR-Pipelines"


def _two_primary_artifacts(release):
    release["artifacts"].append({"alias": "_PHR-Pipelines", "type": "Build", "isPrimary": True})
    return "Deploy DB", "_PHR-ABC"


def _condition_on_existing_secondary_artifact(release):
    release["artifacts"].append({"alias": "_PHR-Pipelines", "type": "Build", "isPrimary": False})
    _env(release, "Deploy Scripts")["conditions"][1]["name"] = "_PHR-Pipelines"
    return "Deploy Scripts", "_PHR-Pipelines"


def _no_primary_artifact(release):
    release["artifacts"][0]["isPrimary"] = False
    return "Deploy DB", "_PHR-ABC"


def _artifact_only(release):
    _env(release, "Deploy Scripts")["conditions"].pop(0)
    return "Deploy Scripts", "_PHR-ABC"


@pytest.mark.parametrize("mutate", [
    _bad_condition_type, _bad_numeric_condition_type, _wildcard_tag, _exclude_tag,
    _two_artifact_sources, _unparsable_artifact_value, _tags_not_a_list, _other_event,
    _unknown_predecessor, _schedule, _artifact_only, _secondary_artifact_alias,
    _two_primary_artifacts, _condition_on_existing_secondary_artifact, _no_primary_artifact])
def test_unknown_condition_fails_closed(mutate):
    release = _release()
    stage, condition = mutate(release)
    for tags in (BOTH, {"dab"}, set()):
        verdict = release_verdict(release, tags)
        assert verdict.state == "unknown"
        assert stage in verdict.detail
        assert condition in verdict.detail


def test_unknown_beats_failed():
    release = _release()
    _bad_condition_type(release)
    _env(release, "Deploy Scripts")["status"] = "rejected"
    assert release_verdict(release, BOTH).state == "unknown"


def test_predecessor_cycle_is_unknown():
    release = _release()
    _env(release, "Deploy DB")["conditions"] = [
        {"name": "Deploy Web App", "conditionType": "environmentState", "value": "4", "result": None}]
    verdict = release_verdict(release, BOTH)
    assert verdict.state == "unknown"
    assert "Deploy DB" in verdict.detail


# ---- Onboarding --------------------------------------------------------------

def _job_steps(*statuses):
    return [{"id": 1, "attempt": 1, "status": "succeeded",
             "releaseDeployPhases": [{"name": "Agent job", "deploymentJobs": [
                 {"job": {"name": f"job {i}", "status": s}, "tasks": []}
                 for i, s in enumerate(statuses)]}]}]


def _initiate(run_dab="true", db_status="succeeded", dab_status="succeeded", dab_jobs=("succeeded",)):
    variables = {"client_code": {"value": "abc"}, "rotate_password": {"value": "false"},
                 "update_location": {"value": "false"}}
    if run_dab is not None:
        variables["run_dab"] = {"value": run_dab}
    return {
        "id": 7001, "name": "Release-7", "variables": variables,
        "environments": [
            {"id": 21, "name": "DB User", "rank": 1, "status": db_status,
             "conditions": [{"name": "ReleaseStarted", "conditionType": "event", "value": ""}],
             "preDeployApprovals": [], "deploySteps": _job_steps("succeeded")},
            {"id": 22, "name": "DAB", "rank": 2, "status": dab_status,
             "conditions": [{"name": "DB User", "conditionType": "environmentState", "value": "4"}],
             "preDeployApprovals": [], "deploySteps": _job_steps(*dab_jobs) if dab_jobs else []},
        ]}


def test_initiate_both_succeeded_passes():
    verdict = initiate_verdict(_initiate())
    assert verdict.state == "passed"
    assert [s.expected for s in verdict.stages] == [True, True]


def test_initiate_skipped_dab_init_passes():
    verdict = initiate_verdict(_initiate(run_dab="false", dab_jobs=("skipped",)))
    assert verdict.state == "passed"
    assert "skipped" in _by_name(verdict.stages)["DAB"].reason


def test_initiate_skipped_stage_named_dab_init_passes():
    # "DAB Init" (the design's name) is judged like "DAB" (the live name).
    release = _initiate(run_dab="false", dab_jobs=("skipped",))
    release["environments"][1]["name"] = "DAB Init"
    verdict = initiate_verdict(release)
    assert verdict.state == "passed"
    assert "skipped" in _by_name(verdict.stages)["DAB Init"].reason


@pytest.mark.parametrize("status", ["rejected", "partiallySucceeded"])
def test_initiate_skipped_dab_init_not_succeeded_fails(status):
    # Spec 5.8: judged by the status Azure DevOps reports; only `succeeded` may pass.
    verdict = initiate_verdict(_initiate(run_dab=" False ", dab_status=status,
                                         dab_jobs=("skipped", "skipped")))
    assert verdict.state == "failed"
    assert "DAB" in verdict.detail


def test_initiate_dab_init_failed_fails():
    verdict = initiate_verdict(_initiate(run_dab="true", dab_status="rejected", dab_jobs=("failed",)))
    assert verdict.state == "failed"
    assert "DAB" in verdict.detail


def test_initiate_dab_skipped_but_run_dab_true_fails():
    # A job skipped by its condition leaves the stage succeeded; with run_dab=true that is a failure.
    verdict = initiate_verdict(_initiate(run_dab="true", dab_status="succeeded", dab_jobs=("skipped",)))
    assert verdict.state == "failed"
    assert "DAB" in verdict.detail


def test_initiate_missing_run_dab_means_true():
    verdict = initiate_verdict(_initiate(run_dab=None, dab_jobs=("skipped",)))
    assert verdict.state == "failed"


def test_initiate_run_dab_false_but_job_ran_and_failed_fails():
    verdict = initiate_verdict(_initiate(run_dab="false", dab_status="rejected",
                                         dab_jobs=("skipped", "failed")))
    assert verdict.state == "failed"


def test_initiate_not_started_dab_init_without_jobs_does_not_pass():
    verdict = initiate_verdict(_initiate(run_dab="false", dab_status="notStarted", dab_jobs=()))
    assert verdict.state == "running"


def test_initiate_in_progress_with_skipped_jobs_is_running():
    verdict = initiate_verdict(_initiate(run_dab="false", dab_status="inProgress", dab_jobs=("skipped",)))
    assert verdict.state == "running"


def test_initiate_db_user_failed_fails():
    verdict = initiate_verdict(_initiate(db_status="rejected", dab_status="notStarted", dab_jobs=()))
    assert verdict.state == "failed"
    assert "DB User" in verdict.detail


def test_initiate_pending_approval_waits():
    release = _initiate(dab_status="notStarted", dab_jobs=())
    _env(release, "DAB")["preDeployApprovals"] = [{"id": 1, "status": "pending"}]
    assert initiate_verdict(release).state == "waiting_for_approval"


def test_initiate_without_stages_is_unknown():
    assert initiate_verdict({"id": 1, "environments": []}).state == "unknown"
