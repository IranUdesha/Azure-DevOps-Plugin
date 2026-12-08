"""Every skill has front matter, starts with check_connection and holds no sample PAT or filled-in confirm."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

SKILLS = Path(__file__).resolve().parents[2] / "skills"
NAMES = ["setup", "bulk-change", "client-onboard", "client-change", "client-inspect", "client-members"]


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
    assert "step 8 of 8" in body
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
