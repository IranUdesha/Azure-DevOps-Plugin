import copy
import json
from pathlib import Path

import pytest

from phr_fleet.toolsets.release.client_config import ClientConfig, StageApprovals
from phr_fleet.core.diff import unified
from phr_fleet.toolsets.release.transform import Context, primary_alias, render

FIXTURE = Path(__file__).parent / "fixtures" / "PHR-ABC.json"


@pytest.fixture
def template():
    return json.loads(FIXTURE.read_text(encoding="utf-8-sig"))


def cfg(**kw):
    base = dict(
        name="PHR-HNBA", ci_definition="PHR-HNBA",
        variables={"client_name": "hnba", "db_server_name": "hnba-db01", "dab_server_name": "hnba-dab01",
                   "web_server_name": "hnba-web01", "job_server_name": "hnba-job01", "db_name": "PHR_HNBA",
                   "db_server_ip": "10.0.0.7", "site_name": "hnba.peopleshr.com", "port": "4011"},
        secrets=["db_user_pw", "dab_db_user_pw", "api_key"],
    )
    base.update(kw)
    return ClientConfig(**base)


def ctx(**kw):
    c = Context(release_template_name="PHR-ABC", project_id="proj-guid", ci_definition_id=999,
                ci_definition_name="PHR-HNBA")
    for k, v in kw.items():
        setattr(c, k, v)
    return c


def test_create_renames_alias_everywhere(template):
    plan = render(template, cfg(), ctx(), "create")
    assert plan.ok, plan.errors
    b = plan.body
    assert primary_alias(b) == "_PHR-HNBA"
    assert b["name"] == "PHR-HNBA" and b["path"] == "\\PHR-HNBA"
    assert "id" not in b and "revision" not in b
    assert all(e["id"] == 0 for e in b["environments"])
    assert "PHR-ABC" not in json.dumps(b)
    prim = next(a for a in b["artifacts"] if a["isPrimary"])
    assert prim["sourceId"] == "proj-guid:999"
    assert "definitionId=999" in prim["definitionReference"]["artifactSourceDefinitionUrl"]["id"]
    # PHR-Pipelines artifact untouched
    assert any(a["alias"] == "_PHR-Pipelines" for a in b["artifacts"])


def test_create_makes_secrets_empty_and_warns(template):
    plan = render(template, cfg(), ctx(), "create")
    assert plan.ok, plan.errors
    v = plan.body["variables"]
    assert v["db_user_pw"] == {"value": "", "isSecret": True, "allowOverride": True}
    for name in ("api_key", "dab_db_user_pw"):
        assert v[name]["isSecret"] is True and v[name]["value"] == ""
    secret_names = {k for k, x in v.items() if x.get("isSecret")}
    assert {"db_user_pw", "dab_db_user_pw", "api_key"} <= secret_names
    for k in secret_names:
        assert v[k]["value"] == ""
        warning = f"secret variable '{k}' is created EMPTY: set its value in Azure DevOps before the first release"
        # db_user_pw is read from App Configuration at release time: nobody sets it (ADR-0029)
        assert (warning in plan.warnings) is (k != "db_user_pw")
    assert not any("not supplied" in e for e in plan.errors)


def test_create_secret_not_in_template_is_added_empty(template):
    plan = render(template, cfg(secrets=["brand_new_pw"]), ctx(), "create")
    assert plan.ok, plan.errors
    assert plan.body["variables"]["brand_new_pw"] == {"value": "", "isSecret": True}
    assert any("'brand_new_pw' is created EMPTY" in w for w in plan.warnings)


def test_sync_and_update_send_null_for_unset_secrets(template):
    target = _existing_client(template)
    for mode, src in (("sync", template), ("update", target)):
        plan = render(src, cfg(), ctx(), mode, target=target)
        assert plan.ok, plan.errors
        assert plan.body["variables"]["db_user_pw"]["value"] is None
        assert plan.body["variables"]["db_user_pw"]["isSecret"] is True
        assert not any("EMPTY" in w for w in plan.warnings)


def test_create_warns_inherited_template_values(template):
    plan = render(template, cfg(), ctx(), "create")
    inherited = [w for w in plan.warnings if w.startswith("inherited from release template")]
    assert inherited and "site_folder_path" in inherited[0] and "db_server_ip" not in inherited[0]


@pytest.mark.parametrize("name", ["db_server_name", "db_name", "db_server_ip", "dab_server_name",
                                  "web_server_name", "job_server_name", "site_name", "port"])
def test_create_refuses_a_client_value_left_to_the_template(template, name):
    """ADR-0029: a new client never inherits the template's servers, database or site."""
    c = cfg()
    del c.variables[name]
    plan = render(template, c, ctx(), "create")
    assert any(f"needs its own value for {name}" in e for e in plan.errors)
    c.variables[name] = "  "
    assert any(f"needs its own value for {name}" in e for e in render(template, c, ctx(), "create").errors)


def test_sync_and_update_do_not_require_client_values(template):
    c = cfg()
    del c.variables["db_server_ip"]
    client = render(template, cfg(), ctx(), "create").body
    client.update(id=7, revision=3)
    for mode in ("sync", "update"):
        base = template if mode == "sync" else client
        plan = render(base, c, ctx(), mode, target=client)
        assert not any("needs its own value" in e for e in plan.errors), mode


def test_create_sets_client_name_from_the_client_code(template):
    c = cfg()
    del c.variables["client_name"]
    plan = render(template, c, ctx(), "create")
    assert plan.ok, plan.errors
    assert plan.body["variables"]["client_name"]["value"] == "hnba"
    c.variables["client_name"] = "given"
    assert render(template, c, ctx(), "create").body["variables"]["client_name"]["value"] == "given"


def test_empty_machine_tag_variable_is_an_error(template):
    c = cfg()
    c.variables["db_server_name"] = ""
    plan = render(template, c, ctx(), "create")
    assert any("$(db_server_name)" in e for e in plan.errors)


def test_branch_change_updates_trigger_and_stage_filters(template):
    plan = render(template, cfg(trigger_branch="release"), ctx(), "create")
    b = plan.body
    assert b["triggers"][0]["triggerConditions"][0]["sourceBranch"] == "release"
    for env in b["environments"]:
        for c in env["conditions"]:
            if c["conditionType"] == 4:
                v = json.loads(c["value"])
                assert v["sourceBranch"] == "release" and c["name"] == "_PHR-HNBA"


def test_approvals(template):
    c = cfg(approvals={"Deploy DB": StageApprovals(pre=["a@x.com", "b@x.com"], mode="any")})
    plan = render(template, c, ctx(approver_ids={"a@x.com": "id-a", "b@x.com": "id-b"}), "create")
    env = next(e for e in plan.body["environments"] if e["name"] == "Deploy DB")
    appr = env["preDeployApprovals"]
    assert [a["approver"]["id"] for a in appr["approvals"]] == ["id-a", "id-b"]
    assert appr["approvalOptions"]["requiredApproverCount"] == 1


@pytest.mark.parametrize("mode, ranks, count", [
    ("any", [1, 1, 1], 1),          # "Any one user": same rank, one approval needed
    ("all", [1, 1, 1], 0),          # "Any order": same rank, 0 = all approvals required
    ("sequence", [1, 2, 3], 0),     # "In sequence": ranks 1..n, all required
])
def test_approval_modes_rank_and_count(template, mode, ranks, count):
    ids = {"a@x.com": "id-a", "b@x.com": "id-b", "c@x.com": "id-c"}
    c = cfg(approvals={"Deploy DB": StageApprovals(pre=list(ids), post=list(ids), mode=mode)})
    tenv = copy.deepcopy(next(e for e in template["environments"] if e["name"] == "Deploy DB"))
    plan = render(template, c, ctx(approver_ids=ids), "create")
    env = next(e for e in plan.body["environments"] if e["name"] == "Deploy DB")
    for key in ("preDeployApprovals", "postDeployApprovals"):
        block = env[key]
        assert [a["rank"] for a in block["approvals"]] == ranks
        assert all(a["isNotificationOn"] is False and a["isAutomated"] is False for a in block["approvals"])
        assert block["approvalOptions"]["requiredApproverCount"] == count
        # executionOrder is about gates, never touched by the approval mode
        assert block["approvalOptions"]["executionOrder"] == tenv[key]["approvalOptions"]["executionOrder"]


def test_automated_approvals_keep_null_count(template):
    plan = render(template, cfg(approvals={"Deploy DB": StageApprovals(pre=[], mode="any")}), ctx(), "create")
    block = next(e for e in plan.body["environments"] if e["name"] == "Deploy DB")["preDeployApprovals"]
    assert block["approvals"] == [{"rank": 1, "isAutomated": True, "isNotificationOn": False, "id": 0}]
    assert block["approvalOptions"]["requiredApproverCount"] is None


def test_create_warns_when_machine_tags_keep_template_values(template):
    template["variables"]["web_server_name"] = {"value": "abc-web01"}
    template["variables"]["db_server_name"] = {"value": "abc-db01"}
    variables = {k: v for k, v in cfg().variables.items() if k != "web_server_name"}
    plan = render(template, cfg(variables=variables), ctx(deployment_group_id=900), "create")
    [w] = [w for w in plan.warnings if "machine-tag" in w]
    assert "web_server_name" in w and "db_server_name" not in w and "PHR-ABC" in w
    assert "abc-web01" not in w     # names only
    assert not any("deployment group" in w for w in plan.warnings)


def test_create_no_machine_tag_warning_when_all_server_names_given(template):
    plan = render(template, cfg(), ctx(deployment_group_id=900), "create")
    assert not any("machine-tag" in w for w in plan.warnings)


def test_create_warns_when_deployment_group_is_the_templates(template):
    plan = render(template, cfg(), ctx(deployment_group_id=470), "create")
    assert any("deployment group 470 is the release template's (PHR-ABC)" in w for w in plan.warnings)


def test_unknown_stage_in_approvals_is_error(template):
    c = cfg(approvals={"Nope": StageApprovals(pre=[])})
    assert not render(template, c, ctx(), "create").ok


def _existing_client(template):
    """Simulate an existing client pipeline created earlier and customised in the UI."""
    t = render(template, cfg(), ctx(), "create").body
    t["id"], t["revision"] = 42, 7
    for i, env in enumerate(t["environments"]):
        env["id"] = 100 + i
    for v in t["variables"].values():                     # GET never returns secret values
        if v.get("isSecret"):
            v["value"] = None
    t["variables"]["site_name"]["value"] = "hnba.peopleshr.com"
    t["variables"]["client_only"] = {"value": "keep-me"}
    db = next(e for e in t["environments"] if e["name"] == "Deploy DB")
    db["preDeployApprovals"]["approvals"] = [{"rank": 1, "isAutomated": False, "id": 555,
                                              "approver": {"id": "human"}}]
    for ph in db["deployPhases"]:
        ph["deploymentInput"]["queueId"] = 777
    return t


def test_sync_keeps_client_values_and_ids(template):
    target = _existing_client(template)
    template["environments"][0]["deployPhases"][0]["workflowTasks"][0]["enabled"] = True  # template change
    plan = render(template, cfg(), ctx(), "sync", target=target)
    assert plan.ok, plan.errors
    b = plan.body
    assert b["id"] == 42 and b["revision"] == 7
    assert [e["id"] for e in b["environments"]] == [100, 101, 102, 103, 104]
    assert b["variables"]["site_name"]["value"] == "hnba.peopleshr.com"   # kept
    assert b["variables"]["client_only"]["value"] == "keep-me"            # kept
    assert b["variables"]["db_user_pw"]["value"] is None                  # preserved server-side
    db = next(e for e in b["environments"] if e["name"] == "Deploy DB")
    assert db["preDeployApprovals"]["approvals"][0]["approver"]["id"] == "human"
    assert db["deployPhases"][0]["deploymentInput"]["queueId"] == 777
    assert db["deployPhases"][0]["workflowTasks"][0]["enabled"] is True   # template change applied
    d = unified(target, b, "x")
    assert '-              "enabled": false' in d and '+              "enabled": true' in d
    assert "secret" not in d                                              # no secret noise


def test_sync_no_template_change_is_noop(template):
    target = _existing_client(template)
    target_vars = copy.deepcopy(target["variables"])
    plan = render(template, cfg(), ctx(), "sync", target=target)
    # only change: none (approvals/queue/vars all kept)
    assert plan.body["variables"] == target_vars
    assert unified(target, plan.body, "x") == ""


def test_sync_blocks_stage_removal(template):
    target = _existing_client(template)
    target["environments"].append(copy.deepcopy(target["environments"][0]) | {"name": "Extra", "id": 999})
    assert not render(template, cfg(), ctx(), "sync", target=target).ok
    assert render(template, cfg(), ctx(), "sync", target=target, allow_stage_removal=True).ok


def test_update_only_changes_config_values(template):
    target = _existing_client(template)
    c = cfg(variables={"port": "5000"})
    plan = render(target, c, ctx(), "update", target=target)
    assert plan.ok
    d = unified(target, plan.body, "x")
    assert '"value": "5000"' in d
    assert plan.body["id"] == 42


# ---- The REST API returns enums as names ("artifact"), not numbers like the UI export.
def _as_rest_api(d):
    d = copy.deepcopy(d)
    names = {1: "event", 2: "environmentState", 4: "artifact"}
    for env in d["environments"]:
        for c in env.get("conditions", []):
            c["conditionType"] = names[c["conditionType"]]
        for ph in env.get("deployPhases", []):
            if ph.get("phaseType") == 4:
                ph["phaseType"] = "machineGroupBasedDeployment"
    return d


def _artifact_filters(body):
    return {e["name"]: (c["name"], json.loads(c["value"])["tags"])
            for e in body["environments"] for c in e["conditions"]
            if c["conditionType"] in (4, "artifact")}


@pytest.mark.parametrize("rest", [False, True])
def test_stage_artifact_filters_follow_renamed_alias(template, rest):
    t = _as_rest_api(template) if rest else template
    plan = render(t, cfg(), ctx(), "create")
    assert plan.ok, plan.errors
    assert _artifact_filters(plan.body) == {
        "Deploy DB": ("_PHR-HNBA", ["dab"]),
        "Deploy Scripts": ("_PHR-HNBA", ["customizations"]),
    }


def test_rest_api_deployment_group_override_and_tag_check(template):
    t = _as_rest_api(template)
    plan = render(t, cfg(), ctx(deployment_group_id=777), "create")
    queues = {ph["deploymentInput"]["queueId"] for e in plan.body["environments"] for ph in e["deployPhases"]
              if ph["phaseType"] == "machineGroupBasedDeployment"}
    assert queues == {777}
    c = cfg()
    c.variables["db_server_name"] = ""
    assert any("$(db_server_name)" in e for e in render(t, c, ctx(), "create").errors)


def test_dangling_artifact_filter_is_an_error(template):
    t = copy.deepcopy(template)
    env = next(e for e in t["environments"] if e["name"] == "Deploy DB")
    next(c for c in env["conditions"] if c["conditionType"] == 4)["name"] = "_Nope"
    plan = render(t, cfg(), ctx(), "create")
    assert any("Deploy DB" in e and "_Nope" in e for e in plan.errors)


def test_sync_restores_missing_artifact_filters(template):
    # A client created by the buggy version: artifact filters were dropped by Azure DevOps.
    target = _as_rest_api(render(template, cfg(), ctx(), "create").body)
    target["id"], target["revision"] = 28, 2
    for i, e in enumerate(target["environments"]):
        e["id"] = 100 + i
        e["conditions"] = [c for c in e["conditions"] if c["conditionType"] != "artifact"]
    plan = render(_as_rest_api(template), cfg(), ctx(), "sync", target=target)
    assert plan.ok, plan.errors
    assert _artifact_filters(plan.body)["Deploy DB"] == ("_PHR-HNBA", ["dab"])
    assert _artifact_filters(plan.body)["Deploy Scripts"] == ("_PHR-HNBA", ["customizations"])
