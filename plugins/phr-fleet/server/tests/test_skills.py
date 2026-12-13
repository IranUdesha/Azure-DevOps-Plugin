"""Every skill has front matter, starts with check_connection and holds no sample PAT or filled-in confirm."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[2] / "skills"
NAMES = ["setup", "bulk-change", "client-onboard", "client-change", "client-inspect", "client-members", "client-runs"]


def _text(name: str) -> str:
    return (SKILLS / name / "SKILL.md").read_text(encoding="utf-8")


def _front(text: str) -> dict:
    m = re.match(r"---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
    assert m, "no front matter"
    out = {}
    for line in m.group(1).splitlines():
        k, _, v = line.partition(":")
        out[k.strip()] = v.strip()
    return out


@pytest.mark.parametrize("name", NAMES)
def test_front_matter(name):
    front = _front(_text(name))
    assert front["name"] == name
    assert len(front["description"]) > 40


@pytest.mark.parametrize("name", NAMES)
def test_mentions_check_connection_before_other_tools(name):
    body = _text(name)
    assert "check_connection" in body
    if name != "setup":
        first = body.index("check_connection")
        for tool in ("batch_plan_from_sheet", "client_plan_onboard", "client_plan_change", "client_inspect`",
                     "group_plan_add_members", "group_plan_remove_members"):
            if tool in body:
                assert first < body.index(tool)


@pytest.mark.parametrize("name", NAMES)
def test_no_sample_pat_or_filled_confirm(name):
    body = _text(name)
    assert not re.search(r"\b[a-z0-9]{52}\b", body)            # PAT-shaped string
    assert not re.search(r"apply B\d{8}-\d{6}-[0-9a-f]{6}", body)
    assert not re.search(r'--confirm\s+"B?\d{8}', body)
    assert "PHR_WRITE_TARGETS" not in body or "ignored" in body


def test_bulk_change_covers_the_flow():
    body = _text("bulk-change")
    for word in ("batch_sheet_template", "batch_plan_from_sheet", "batch_show", "batch_plan_replace",
                 "allow_stage_removal", "allow_sync_loss", "PHR_MCP_BATCH_MAX", "<batch id> <count>"):
        assert word in body
    assert "--confirm" not in body
    assert "never run" in body.lower()


def test_setup_lists_batch_options():
    body = _text("setup")
    for word in ("PHR_BATCH_MAX", "PHR_APPLY_WORKERS", "PHR_MCP_BATCH_MAX"):
        assert word in body


@pytest.mark.parametrize("name", NAMES)
def test_never_tells_anyone_to_edit_a_template(name):
    """The plugin never writes the templates, and no skill asks a person to change one."""
    body = _text(name).lower()
    assert not re.search(r"\b(edit|change|modify|update|alter)\s+(the\s+)?(release\s+|repo\s+)?templates?\b", body)


def test_client_members_covers_add_and_remove():
    body = _text("client-members")
    front = _front(body)["description"].lower()
    assert "e-mail" in front and "add" in front and "remov" in front
    for phrase in ("group_plan_add_members", "group_plan_remove_members",
                   "invite them with the appropriate access level",
                   "Only an explicit yes in the user's own words counts",
                   "<plan id> <n>"):
        assert phrase in body
    assert "never offer" in body.lower()
    # the approval is asked BEFORE the removal tool is called
    remove = body[body.index("## Remove"):]
    assert remove.index("ask the user to approve removing exactly these people") < remove.index("Only then call `group_plan_remove_members`")


def test_only_client_members_names_the_remove_tool():
    for name in NAMES:
        if name != "client-members":
            assert "group_plan_remove_members" not in _text(name), name


def test_onboard_asks_for_members_as_step_8():
    body = _text("client-onboard")
    assert "step 8 of 10" in body
    assert "e-mail" in body
    assert "group_plan_add_members" in body
    assert "empty" in body
    assert "add members to the new groups" not in body


def test_bulk_change_covers_members():
    body = _text("bulk-change")
    assert "`members` column" in body
    assert "`members` action" in body
    assert "never removes" in body.lower()


def test_client_change_points_to_members_skill():
    body = _text("client-change")
    assert "client-members" in body
    assert "never add members" in body.lower()


@pytest.mark.parametrize("name", ["client-onboard", "bulk-change", "client-members"])
def test_member_steps_only_on_zztest_until_live_check(name):
    body = _text(name)
    assert "PHR-ZZTEST" in body and "live check" in body


def test_client_members_remove_names_the_group_and_compares_it():
    remove = _text("client-members")
    remove = remove[remove.index("## Remove"):]
    assert remove.index("`group_show`") < remove.index("Only then call `group_plan_remove_members`")
    assert "compare the group named in the plan" in remove


def test_client_members_explains_the_branch_policy_precondition():
    body = _text("client-members")
    assert "policy_plan_apply" in body and "branch policy" in body


RUN_TOOLS = ("run_list", "run_show", "run_status", "run_explain",
             "run_plan_ci", "run_plan_release", "run_plan_redeploy", "run_plan_initiate")


def test_onboard_has_steps_9_and_10():
    body = _text("client-onboard")
    for word in ("run_plan_initiate", "run_plan_ci", "run_status", "step 9", "step 10", "no_stages_selected",
                 "email", "default_schema", "skip_runs"):
        assert word in body, word
    assert "only after step 9 passed" in body


def test_onboard_runs_are_in_the_plan_and_approved_once():
    """ADR-0029: steps 9 and 10 are in the onboarding plan; one typed approval; the second apply
    goes without confirm and Claude never re-sends the typed text."""
    body = " ".join(_text("client-onboard").split())
    assert "approved once" in body.lower() and "ADR-0029" in body
    assert "same plan id and no `confirm`" in body and "never re-send their typed text" in body
    assert "`waiting`" in body and "Never fill it in yourself" in body


def test_onboard_never_asks_about_app_configuration_or_db_user_pw():
    """The provisioning login comes from a variable group and db_user_pw from App Configuration."""
    body = _text("client-onboard")
    assert "srv-" not in body
    assert "Do not ask the user to confirm App Configuration entries" in body
    assert "`db_user_pw` is not one to ask about" in body
    for name in ("db_server_ip", "dab_server_name", "web_server_name", "job_server_name", "site_name", "port"):
        assert f"`{name}`" in body, name


def test_client_runs_covers_the_flow():
    body = _text("client-runs")
    for tool in RUN_TOOLS:
        assert f"`{tool}`" in body, tool
    assert "30" in body
    assert "Never fill in the confirmation" in body
    assert "only the template's pipelines may run" not in body       # ADR-0028
    assert "Any client" in body and "ADR-0028" in body
    assert "log_tail" in body and "credentials" in body
    assert "<plan id> 1" in body
    assert "waiting_for_approval" in body and "unknown" in body


def test_runs_skills_never_offer_rotate_or_update_location():
    """The Onboarding release always runs with rotate_password and update_location off; no skill offers to change that."""
    for name in ("client-runs", "client-onboard"):
        body = _text(name)
        for line in body.splitlines():
            low = line.lower()
            if "rotate_password" in low or "update_location" in low:
                assert "never" in low or "always" in low or "false" in low, (name, line)
        assert not re.search(r"(set|pass|turn on|enable)\s+`?(rotate_password|update_location)", body, re.I)


def test_client_inspect_mentions_last_runs():
    body = _text("client-inspect")
    assert "last runs" in body and "client-runs" in body


def test_client_runs_outcome_unknown_guidance():
    body = _text("client-runs")
    assert "If `run_list` shows the run, poll it with `run_status`; do not make a new plan." in body
    assert "Make a new plan only when no run started." in body
    assert "partially_succeeded" in body and "who the stage waits on" in body


def test_onboard_run_steps_handle_approval_and_partial_success():
    body = _text("client-onboard")
    assert "partially_succeeded" in body
    assert body.count("waiting_for_approval") >= 2
    assert "If the user leaves" in body or "if the user leaves" in body


def test_setup_lists_initiate_release_option():
    body = _text("setup")
    assert "phr_initiate_release" in body and "ADR-0028" in body
