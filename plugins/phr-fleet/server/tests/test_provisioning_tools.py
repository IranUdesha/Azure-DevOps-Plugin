"""Provisioning plan tools (Phase 5 Task 5): repo_plan_create, group_plan_create,
permissions_plan_apply, ci_plan_create, policy_plan_apply, and apply / plan_show /
the CLI for their step kinds.

Wiring tests patch the plan builders. End-to-end tests run the real builders and the
real apply against the toolsets' fake Azure DevOps (no network).
"""
import json
from typing import Any, Dict

import anyio
import pytest
from mcp.server.mcpserver.exceptions import UnexpectedToolError

from phr_fleet import cli, server
from phr_fleet.core.ado import AdoError
from phr_fleet.core.plans import PlanStore, Step, new_plan
from phr_fleet.core.settings import Settings
from phr_fleet.mcp_support import (MAX_LIST_ITEMS, NO_STEPS, READ_ONLY, ToolError, cap_lists,
                                    with_next)
from phr_fleet.toolsets.core_tools import tools as core_tools
from phr_fleet.toolsets.pipelines import plans as ci_plans
from phr_fleet.toolsets.pipelines import tools as ci_tools
from phr_fleet.toolsets.policies import plans as policy_plans
from phr_fleet.toolsets.policies import tools as policy_tools
from phr_fleet.toolsets.repos import plans as repo_plans
from phr_fleet.toolsets.repos import tools as repo_tools
from phr_fleet.toolsets.security import access as security_access
from phr_fleet.toolsets.security import members as security_members
from phr_fleet.toolsets.security import plans as security_plans
from phr_fleet.toolsets.security import tools as security_tools
from test_repos_plans import FakeAdo as RepoFakeAdo
from test_security_plans import FakeAdo as SecurityFakeAdo

PLAN_ID = "20261205-101500-a1b2c3"
SECRET = "S3cret-value-never-shown-0123"

# tool name -> (tools module, plans module, builder name)
TOOLS = {
    "repo_plan_create": (repo_tools, repo_plans, "plan_repo_create"),
    "group_plan_create": (security_tools, security_plans, "plan_group_create"),
    "permissions_plan_apply": (security_tools, security_plans, "plan_permissions_apply"),
    "ci_plan_create": (ci_tools, ci_plans, "plan_ci_create"),
    "policy_plan_apply": (policy_tools, policy_plans, "plan_policy_apply"),
    "access_plan_apply": (security_tools, security_access, "plan_access_apply"),
}
ORDER = "repo -> CI -> release -> groups -> permissions -> policies -> access -> members"
STEP = {"repo_plan_create": "repo", "ci_plan_create": "ci", "release_plan_create": "release",
        "group_plan_create": "groups", "permissions_plan_apply": "permissions",
        "policy_plan_apply": "policies", "access_plan_apply": "access",
        "group_plan_add_members": "members"}


class _NoAdo:
    """Any use fails loudly."""

    def __getattr__(self, name):
        raise AssertionError(f"Azure DevOps touched: {name}")


class _NotFoundAdo:
    """Every read is a 404; any write fails loudly."""
    core = org_api = vssps = vsrm = "https://x"
    project = "p"

    def get_json(self, url, params=None):
        raise AdoError(404, "not found", url)

    def get_paged(self, url, params=None, key="value"):
        raise AdoError(404, "not found", url)

    def __getattr__(self, name):
        raise AssertionError(f"write attempted: {name}")


def _patch_ado(monkeypatch, ado):
    for mod in (repo_tools, security_tools, ci_tools, policy_tools, core_tools):
        monkeypatch.setattr(mod, "get_ado", lambda s=None: ado)
    monkeypatch.setattr(cli, "_client", lambda settings: ado)


def _call(srv, tool: str, args: Dict[str, Any]):
    async def go():
        return await srv.call_tool(tool, args)
    return anyio.run(go)


def _data(res) -> Dict[str, Any]:
    data = res.structured_content
    if data is None:
        data = json.loads(res.content[0].text)
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    assert isinstance(data, dict), res
    return data


def _err(srv, tool: str, args: Dict[str, Any]) -> str:
    with pytest.raises(ToolError) as ei:
        _call(srv, tool, args)
    assert not isinstance(ei.value, UnexpectedToolError), repr(ei.value.__cause__)
    return str(ei.value)


def _result(steps=1, **extra) -> Dict[str, Any]:
    return {"plan_id": PLAN_ID, "title": "Repo create: PHR-ZZTEST",
            "steps": [{"id": str(n), "kind": "ensure_repo", "target": "PHR-ZZTEST",
                       "summary": f"step {n}"} for n in range(1, steps + 1)],
            "warnings": {}, "unchanged": [], "step_errors": {}, "route": "local", **extra}


@pytest.fixture
def srv(monkeypatch):
    monkeypatch.setenv("ADO_PAT", "dummy-pat-not-a-token-0123456789")
    _patch_ado(monkeypatch, _NoAdo())
    return server.build_server()


# --------------------------------------------------------------- tool wiring

def test_tools_are_registered_read_only_open_world():
    tools = {t.name: t for t in anyio.run(server.build_server().list_tools)}
    for name in TOOLS:
        assert tools[name].annotations == READ_ONLY, name
        assert tools[name].annotations.open_world_hint is True
        assert set(tools[name].input_schema["properties"]) == {"client"}, name


def test_docstrings_state_template_copy_order_and_apply():
    tools = {t.name: t.description or "" for t in anyio.run(server.build_server().list_tools)}
    for name in TOOLS:
        doc = " ".join(tools[name].split())   # docstrings wrap lines
        assert "changes nothing" in doc, name
        assert "repo template" in doc and "PHR_REPO_TEMPLATE" in doc, name
        assert "Never copied" in doc and "members" in doc and "secret values" in doc, name
        assert ORDER in doc, name
        assert "apply(plan_id, confirm)" in doc and "types the plan id" in doc, name
        assert "PRODUCTION" in doc, name


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_tool_forwards_client_and_adds_next(srv, monkeypatch, tool):
    _tools_mod, plans_mod, builder = TOOLS[tool]
    seen = {}

    def fake(ado, settings, client):
        seen.update(ado=ado, settings=settings, client=client)
        return None, _result()
    monkeypatch.setattr(plans_mod, builder, fake)
    out = _data(_call(srv, tool, {"client": "zztest"}))
    assert seen["client"] == "zztest" and isinstance(seen["ado"], _NoAdo)
    assert isinstance(seen["settings"], Settings)
    assert out["plan_id"] == PLAN_ID and out["steps"][0]["kind"] == "ensure_repo"
    assert PLAN_ID in out["next"] and "approves" in out["next"]
    assert "truncated" not in out


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_no_steps_says_nothing_to_apply(srv, monkeypatch, tool):
    _t, plans_mod, builder = TOOLS[tool]
    monkeypatch.setattr(plans_mod, builder, lambda *a: (None, _result(steps=0, unchanged=["PHR-ZZTEST"])))
    assert _data(_call(srv, tool, {"client": "zztest"}))["next"] == NO_STEPS


@pytest.mark.parametrize("tool", sorted(TOOLS))
@pytest.mark.parametrize("exc, expected", [
    (ValueError("template changed: create a new plan"), "template changed: create a new plan"),
    (PermissionError("write guard: PHR-X may not be changed: it is the repo template"),
     "it is the repo template"),
    (AdoError(403, "forbidden", "https://x"), "403"),
])
def test_builder_refusals_are_clear_tool_errors(srv, monkeypatch, tool, exc, expected):
    _t, plans_mod, builder = TOOLS[tool]

    def boom(*a):
        raise exc
    monkeypatch.setattr(plans_mod, builder, boom)
    assert expected in _err(srv, tool, {"client": "zztest"})


@pytest.mark.parametrize("tool", sorted(TOOLS))
def test_builder_error_messages_are_scrubbed(srv, monkeypatch, tool):
    _t, plans_mod, builder = TOOLS[tool]
    pat = "dummy-pat-not-a-token-0123456789"

    def boom(*a):
        raise ValueError(f"bad response; Authorization: Basic {pat}")
    monkeypatch.setattr(plans_mod, builder, boom)
    assert pat not in _err(srv, tool, {"client": "zztest"})


@pytest.mark.parametrize("tool", sorted(TOOLS))
@pytest.mark.parametrize("client, why", [
    ("ABC", "repo template (PHR_REPO_TEMPLATE)"),
    ("REL", "release template (PHR_RELEASE_TEMPLATE)")])
def test_real_builders_refuse_guarded_clients_without_writing(monkeypatch, tool, client, why):
    """The plan-time write guard of every builder reaches the model as a plain ToolError,
    before any read (the fake would answer 404)."""
    monkeypatch.setenv("PHR_RELEASE_TEMPLATE", "PHR-REL")
    _patch_ado(monkeypatch, _NotFoundAdo())
    msg = _err(server.build_server(), tool, {"client": client})
    assert why in msg
    assert "never a" in msg   # "never a target" / "never a write target"
    assert "404" not in msg and "not found" not in msg


def test_pending_steps_get_the_earlier_step_note(srv, monkeypatch):
    res = _result(steps=3)
    res["steps"][1]["state"] = "pending: needs repo PHR-ZZTEST (created by an earlier step)"
    res["steps"][2]["summary"] = "ensure CI ... [pending: needs repo PHR-ZZTEST]"
    monkeypatch.setattr(ci_plans, "plan_ci_create", lambda *a: (None, res))
    nxt = _data(_call(srv, "ci_plan_create", {"client": "zztest"}))["next"]
    assert PLAN_ID in nxt and "Step(s) 2, 3 are pending" in nxt and "earlier" in nxt
    assert with_next(_result())["next"].count("pending") == 0


def test_long_lists_are_capped_but_steps_never(srv, monkeypatch):
    res = _result(steps=MAX_LIST_ITEMS + 5,
                  files_mentioning_template=[{"path": f"/f{i}", "where": ["content"]} for i in range(500)])
    res["steps"][0]["aces"] = [{"group": f"g{i}"} for i in range(300)]
    monkeypatch.setattr(repo_plans, "plan_repo_create", lambda *a: (None, res))
    out = _data(_call(srv, "repo_plan_create", {"client": "zztest"}))
    assert len(out["steps"]) == MAX_LIST_ITEMS + 5
    assert len(out["files_mentioning_template"]) == MAX_LIST_ITEMS
    assert len(out["steps"][0]["aces"]) == MAX_LIST_ITEMS
    assert out["truncated"] == {"files_mentioning_template": 500, "steps[0].aces": 300}


def test_cap_lists_leaves_small_results_alone():
    res = _result(warnings={"PHR-ZZTEST": ["w"]})
    assert cap_lists(res) == res


def test_instructions_list_tools_order_and_apply_rule():
    text = server.INSTRUCTIONS
    for name in TOOLS:
        assert name in text, name
    assert ("repo_plan_create -> group_plan_create -> permissions_plan_apply -> ci_plan_create -> "
            "policy_plan_apply -> release_plan_create -> access_plan_apply") in text
    assert "Every plan tool is safe" in text
    assert "apply is the only tool that changes PRODUCTION" in text
    assert '"<plan id> <n>"' in text and "typing it" in text
    assert "pending" in text and "earlier step" in text
    assert "EMPTY" in text and "never copied" in text
    assert "group_plan_add_members" in text and "last onboarding step" in text
    assert "repo -> CI -> release -> groups -> permissions -> policies -> access -> members" in text
    assert "add members in Azure DevOps" not in text


# ---------------------------------------------- end to end: repo plan

@pytest.fixture
def repo_env(monkeypatch):
    monkeypatch.setenv("ADO_ORG", "o")
    monkeypatch.setenv("ADO_PROJECT", "p")
    monkeypatch.setenv("ADO_PAT", "dummy-pat-not-a-token-0123456789")
    ado = RepoFakeAdo()
    _patch_ado(monkeypatch, ado)
    return ado, server.build_server()


def test_repo_plan_show_and_mcp_apply_end_to_end(repo_env):
    ado, srv = repo_env
    out = _data(_call(srv, "repo_plan_create", {"client": "zztest"}))
    assert ado.writes == []
    assert [s["kind"] for s in out["steps"]] == ["ensure_repo", "ensure_repo_seed"]
    assert out["files_mentioning_template"] and out["warnings"]
    pid = out["plan_id"]
    assert "Step(s) 2 are pending" in out["next"]   # the seed needs the repo step 1 creates

    shown = _data(_call(srv, "plan_show", {"plan_id": pid}))
    assert [s["kind"] for s in shown["steps"]] == ["ensure_repo", "ensure_repo_seed"]
    assert shown["steps"][1]["params"]["template_commit"] and "seed PHR-ZZTEST" in shown["text"]
    assert "not saved" in shown["note"]

    res = _data(_call(srv, "apply", {"plan_id": pid, "confirm": f"{pid} 1"}))
    assert res["ok"] is True and res["counts"] == {"changed": 2}
    assert [s["kind"] for s in res["steps"]] == ["ensure_repo", "ensure_repo_seed"]
    assert res["steps"][0]["created"] is True and res["steps"][0]["name"] == "PHR-ZZTEST"
    assert res["steps"][1]["tree_matches_template"] is True and res["steps"][1]["branch"]
    assert "content" not in json.dumps(res)
    assert len(ado.writes) == 2

    again = _data(_call(srv, "apply", {"plan_id": pid, "confirm": f"{pid} 1"}))
    assert again["counts"] == {"unchanged": 2} and len(ado.writes) == 2
    replan = _data(_call(srv, "repo_plan_create", {"client": "PHR-ZZTEST"}))
    assert replan["steps"] == [] and replan["unchanged"] == ["PHR-ZZTEST"] and replan["next"] == NO_STEPS


def test_repo_plan_cli_apply_confirm_end_to_end(repo_env, capsys):
    ado, srv = repo_env
    pid = _data(_call(srv, "repo_plan_create", {"client": "zztest"}))["plan_id"]
    assert cli.main(["plans"]) == 0
    assert pid in capsys.readouterr().out
    assert cli.main(["plan-show", pid]) == 0
    shown = capsys.readouterr().out
    assert "ensure_repo_seed" in shown and "template_commit" in shown
    assert cli.main(["apply", pid, "--confirm", f"{pid} 1"]) == 0
    out = capsys.readouterr().out
    assert "step 1: changed" in out and "step 2: changed" in out and "2 ok, 0 failed" in out
    assert len(ado.writes) == 2
    assert cli.main(["apply", pid, "--confirm", f"{pid} 1"]) == 0
    assert "step 2: unchanged" in capsys.readouterr().out and len(ado.writes) == 2


# --------------------------------------------- end to end: group plan

@pytest.fixture
def group_env(monkeypatch):
    monkeypatch.setenv("ADO_ORG", "o")
    monkeypatch.setenv("ADO_PROJECT", "Proj")
    monkeypatch.setenv("ADO_PAT", "dummy-pat-not-a-token-0123456789")
    ado = SecurityFakeAdo()
    _patch_ado(monkeypatch, ado)
    return ado, server.build_server()


def test_group_plan_mcp_apply_end_to_end(group_env):
    ado, srv = group_env
    out = _data(_call(srv, "group_plan_create", {"client": "zztest"}))
    assert ado.writes == []
    assert [s["group"] for s in out["steps"]] == ["PHR-ZZTEST Approvers", "PHR-ZZTEST Developers"]
    assert all(s["members"] == "none (created empty)" for s in out["steps"])
    pid = out["plan_id"]
    shown = _data(_call(srv, "plan_show", {"plan_id": pid}))
    assert [s["params"]["group_name"] for s in shown["steps"]] == ["PHR-ZZTEST Approvers",
                                                                     "PHR-ZZTEST Developers"]
    res = _data(_call(srv, "apply", {"plan_id": pid, "confirm": f"{pid} 1"}))
    assert res["ok"] is True and res["counts"] == {"changed": 2}
    assert [s["group"] for s in res["steps"]] == ["PHR-ZZTEST Approvers", "PHR-ZZTEST Developers"]
    assert all(s["created"] is True for s in res["steps"])
    posts = [w for w in ado.writes if w[0].endswith("/graph/groups")]
    assert len(posts) == 2 and all("members" not in p[1] for p in posts)
    again = _data(_call(srv, "apply", {"plan_id": pid, "confirm": f"{pid} 1"}))
    assert again["counts"] == {"unchanged": 2} and len(ado.writes) == 2


def test_permissions_plan_pending_then_applies_after_groups_and_repo(group_env, monkeypatch):
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)   # apply re-checks pending
    ado, srv = group_env
    out = _data(_call(srv, "permissions_plan_apply", {"client": "zztest"}))
    assert out["steps"][0]["state"].startswith("pending") and "are pending" in out["next"]
    pending = _data(_call(srv, "apply", {"plan_id": out["plan_id"], "confirm": f'{out["plan_id"]} 1'}))
    assert pending["ok"] is False and pending["steps"][0]["status"] == "failed"
    assert "dependency missing" in pending["steps"][0]["detail"] and ado.writes == []

    ado.add_repo("PHR-ZZTEST")
    gid = _data(_call(srv, "group_plan_create", {"client": "zztest"}))["plan_id"]
    assert _data(_call(srv, "apply", {"plan_id": gid, "confirm": f"{gid} 1"}))["ok"] is True
    perm = _data(_call(srv, "permissions_plan_apply", {"client": "zztest"}))
    assert "are pending" not in perm["next"]
    assert perm["steps"][0]["aces"] and perm["steps"][0]["state"].startswith("would change")
    res = _data(_call(srv, "apply", {"plan_id": perm["plan_id"], "confirm": f'{perm["plan_id"]} 1'}))
    assert res["ok"] is True and res["counts"] == {"changed": 1}


def test_group_plan_cli_apply_confirm_end_to_end(group_env, capsys):
    ado, srv = group_env
    pid = _data(_call(srv, "group_plan_create", {"client": "zztest"}))["plan_id"]
    assert cli.main(["apply", pid, "--confirm", f"{pid} 1"]) == 0
    out = capsys.readouterr().out
    assert "step 1: changed" in out and "step 2: changed" in out
    assert len([w for w in ado.writes if w[0].endswith("/graph/groups")]) == 2


# ------------------------------------- write guard at apply, new kinds

NEW_KINDS = ["ensure_repo", "ensure_repo_seed", "ensure_group", "ensure_repo_permissions",
             "ensure_build_folder", "ensure_ci_definition", "ensure_pipelines_repo_permission",
             "ensure_branch_policy"]


def _save(kind: str, target: str) -> str:
    s = Settings.from_env()
    step = Step(id="1", kind=kind, target=target, summary=f"{kind} {target}", permission="p",
                params={"client": target, "target": target, "repo_name": target, "org": s.org,
                        "project": s.project, "repo_template": s.repo_template})
    plan = new_plan(f"{kind}: {target}", [step])
    PlanStore(s.plans_dir).save(plan)
    return plan.id


@pytest.fixture
def guard_env(monkeypatch):
    # The repo template differs from the release template, so the refusal for PHR-ABC
    # can only come from the repo-template rule.
    monkeypatch.setenv("PHR_RELEASE_TEMPLATE", "PHR-REL")
    monkeypatch.setenv("ADO_PAT", "dummy-pat-not-a-token-0123456789")
    _patch_ado(monkeypatch, _NoAdo())
    return server.build_server()


def test_registry_covers_every_new_kind():
    from phr_fleet.toolsets.registry import build_registry
    assert set(NEW_KINDS) <= set(build_registry(Settings.from_env()))


@pytest.mark.parametrize("kind", NEW_KINDS)
@pytest.mark.parametrize("target, why", [("PHR-REL", "release template"), ("PHR-ABC", "repo template")])
def test_mcp_apply_guard_refuses_new_kinds(guard_env, kind, target, why):
    pid = _save(kind, target)
    msg = _err(guard_env, "apply", {"plan_id": pid, "confirm": f"{pid} 1"})
    assert why in msg and "nothing was applied" in msg


@pytest.mark.parametrize("kind", NEW_KINDS)
@pytest.mark.parametrize("target, why", [("PHR-REL", "release template"), ("PHR-ABC", "repo template")])
def test_cli_apply_guard_refuses_new_kinds(guard_env, capsys, kind, target, why):
    pid = _save(kind, target)
    assert cli.main(["apply", pid, "--confirm", f"{pid} 1"]) == 1
    err = capsys.readouterr().err
    assert why in err and "nothing was applied" in err


def _save_policy_plan() -> str:
    s = Settings.from_env()
    step = Step(id="1", kind="ensure_branch_policy", target="PHR-ZZTEST",
                summary="update branch policy Build on PHR-ZZTEST main", permission="p",
                params={"client": "PHR-ZZTEST", "target": "PHR-ZZTEST", "repo_name": "PHR-ZZTEST",
                        "org": s.org, "project": s.project, "repo_template": s.repo_template,
                        "changes": ["isBlocking: false -> true"], "pending": "needs CI definition PHR-ZZTEST",
                        "planned_action": "update",
                        "aces": [{"group": f"g{i}"} for i in range(MAX_LIST_ITEMS + 1)]})
    plan = new_plan("Branch policies apply: PHR-ZZTEST", [step])
    PlanStore(s.plans_dir).save(plan)
    return plan.id


def test_plan_show_lifts_changes_pending_and_action(srv):
    pid = _save_policy_plan()
    out = _data(_call(srv, "plan_show", {"plan_id": pid}))
    step = out["steps"][0]
    assert step["changes"] == ["isBlocking: false -> true"]
    assert step["pending"] == "needs CI definition PHR-ZZTEST" and step["planned_action"] == "update"
    assert len(step["params"]["aces"]) == MAX_LIST_ITEMS
    assert out["truncated"] == {"steps[0].params.aces": MAX_LIST_ITEMS + 1}


def test_cli_plan_show_prints_changes_pending_and_action(capsys):
    pid = _save_policy_plan()
    assert cli.main(["plan-show", pid]) == 0
    out = capsys.readouterr().out
    assert "update branch policy Build on PHR-ZZTEST main" in out
    assert "isBlocking: false -> true" in out and "needs CI definition PHR-ZZTEST" in out
    assert '"planned_action": "update"' in out and "not saved in the plan file" in out


def test_apply_result_shows_only_scalar_allow_listed_fields(guard_env, monkeypatch):
    from phr_fleet.toolsets import registry as combined
    pid = _save("ensure_repo_seed", "PHR-ZZTEST")
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: [
        {"step_id": "1", "status": "changed", "detail": "", "result": {
            "commitId": "c1", "branch": "refs/heads/main", "tree_matches_template": False,
            "warning": "executable bit lost", "files": [{"content": SECRET}], "client_secret": SECRET}}])
    out = _data(_call(guard_env, "apply", {"plan_id": pid, "confirm": f"{pid} 1"}))
    step = out["steps"][0]
    assert step["commitId"] == "c1" and step["warning"] == "executable bit lost"
    assert step["tree_matches_template"] is False and "files" not in step
    assert SECRET not in json.dumps(out)


# --------------------------------------------------------------- final review I-1: plan_show
def _save_composed_plan() -> str:
    from phr_fleet.core.plans import StepSet, compose
    s = Settings.from_env()
    base = {"client": "PHR-ZZTEST", "target": "PHR-ZZTEST", "org": s.org, "project": s.project}
    a = StepSet([Step("1", "ensure_repo", "PHR-ZZTEST", "create repo PHR-ZZTEST", "p", dict(base))],
                ["machine tag db_server_name keeps the template's value"], {"1": "would_change"})
    b = StepSet([Step("1", "ensure_repo_acl", "PHR-ZZTEST", "set ACL", "p", dict(base))],
                [], {"1": "blocked: an explicit Deny for Readers"})
    plan = compose("Onboard client: PHR-ZZTEST", "PHR-ZZTEST", [a, b])
    PlanStore(s.plans_dir).save(plan)
    return plan.id


def test_plan_show_shows_saved_warnings_and_states(srv):
    pid = _save_composed_plan()
    out = _data(_call(srv, "plan_show", {"plan_id": pid}))
    assert out["warnings"] == {"PHR-ZZTEST": ["machine tag db_server_name keeps the template's value"]}
    assert out["states"] == {"1": "would_change", "2": "blocked: an explicit Deny for Readers"}
    assert out["steps"][1]["state"] == "blocked: an explicit Deny for Readers"
    assert "not saved" not in out["note"] and "saved" in out["note"]


def test_plan_show_note_for_a_plan_without_saved_warnings(srv):
    pid = _save_policy_plan()
    out = _data(_call(srv, "plan_show", {"plan_id": pid}))
    assert out["warnings"] == {} and out["states"] == {}
    assert "per-area" in out["note"] and "make the plan again" in out["note"].lower()


def test_cli_plan_show_prints_saved_warnings_and_states(capsys):
    pid = _save_composed_plan()
    assert cli.main(["plan-show", pid]) == 0
    out = capsys.readouterr().out
    assert "machine tag db_server_name keeps the template's value" in out
    assert "blocked: an explicit Deny for Readers" in out
    assert "not saved in the plan file" not in out


# --------------------------------------------------------------- final review: single-plan apply
def test_apply_runs_the_preflighted_plan_object_not_a_reload(guard_env, monkeypatch):
    """MCP and CLI apply load the plan once, guard and confirm it, and apply that object."""
    from phr_fleet.toolsets import registry as combined
    pid = _save("ensure_repo_seed", "PHR-ZZTEST")
    loads, seen = [], []
    real_load = PlanStore.load
    monkeypatch.setattr(PlanStore, "load", lambda self, i: loads.append(i) or real_load(self, i))
    real_guard = core_tools.guard_plan

    def guard(plan, s):
        seen.append(("guarded", plan))
        return real_guard(plan, s)
    monkeypatch.setattr(core_tools, "guard_plan", guard)
    monkeypatch.setattr(combined, "apply_plan", lambda ado, s, plan, continue_on_error=False: seen.append(
        ("applied", plan)) or [{"step_id": "1", "status": "changed", "detail": "", "result": {}}])
    out = _data(_call(guard_env, "apply", {"plan_id": pid, "confirm": f"{pid} 1"}))
    assert out["ok"] and loads == [pid]
    assert [k for k, _ in seen] == ["guarded", "applied"] and seen[0][1] is seen[1][1]

    loads.clear()
    seen.clear()
    monkeypatch.setattr(cli, "guard_plan", guard)
    assert cli.main(["apply", pid, "--confirm", f"{pid} 1"]) == 0
    assert loads == [pid]
    assert [k for k, _ in seen] == ["guarded", "applied"] and seen[0][1] is seen[1][1]


# --------------------------------------------------------------- final review: template after planning
@pytest.mark.parametrize("env, why", [("PHR_RELEASE_TEMPLATE", "release template"),
                                      ("PHR_REPO_TEMPLATE", "repo template")])
def test_apply_refuses_a_client_that_became_a_template_after_planning(guard_env, monkeypatch, capsys, env, why):
    from phr_fleet.toolsets import registry as combined
    pid = _save("ensure_repo_seed", "PHR-ZZTEST")              # planned while PHR-ZZTEST was a client
    monkeypatch.setenv(env, "PHR-ZZTEST")                       # the setting now names it a template
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    msg = _err(server.build_server(), "apply", {"plan_id": pid, "confirm": f"{pid} 1"})
    assert why in msg and "nothing was applied" in msg
    assert cli.main(["apply", pid, "--confirm", f"{pid} 1"]) == 1
    err = capsys.readouterr().err
    assert why in err and "nothing was applied" in err


def test_docstring_step_numbers_follow_onboard_order():
    from phr_fleet.toolsets.clients.plans import ONBOARD_ORDER
    tools = {t.name: " ".join((t.description or "").split())
             for t in anyio.run(server.build_server().list_tools)}
    for name, area in STEP.items():
        n = ONBOARD_ORDER.index(area) + 1
        assert f"Onboarding step {n} of 8 (order: {ORDER})" in tools[name], name


def test_pending_note_states_new_order():
    from phr_fleet.mcp_support import PENDING_NOTE
    assert ORDER in " ".join(PENDING_NOTE.split())


# ------------------------------------------------------------ group member plan tools
# Not in TOOLS/STEP above: they take ``emails`` as well as ``client``, and the "of 8" step
# numbers of the older tools are Task 5 of the members work.

MEMBER_TOOLS = {"group_plan_add_members": "plan_group_add_members",
                "group_plan_remove_members": "plan_group_remove_members"}
ORDER8 = ORDER   # already ends with "-> members"


def test_member_tools_registered_read_only_with_client_and_emails():
    tools = {t.name: t for t in anyio.run(server.build_server().list_tools)}
    for name in MEMBER_TOOLS:
        assert tools[name].annotations == READ_ONLY, name
        assert tools[name].annotations.read_only_hint is True
        assert set(tools[name].input_schema["properties"]) == {"client", "emails"}, name
        assert set(tools[name].input_schema["required"]) == {"client", "emails"}, name
        assert tools[name].input_schema["properties"]["emails"]["type"] == "array", name


def test_member_tool_docstrings():
    tools = {t.name: " ".join((t.description or "").split())
             for t in anyio.run(server.build_server().list_tools)}
    add = tools["group_plan_add_members"]
    assert add.startswith("Plan adding users (by e-mail) to the client's security group (PRODUCTION). "
                          "This tool changes nothing.")
    assert f"Onboarding step 8 of 8 (order: {ORDER8})" in add
    assert "never adds anyone to the Azure DevOps organization" in add.replace("Never adds", "never adds")
    assert "invite" in add and "plan again" in add and "unchanged" in add
    assert "never removes anyone" in add.lower() and "100" in add
    assert "apply(plan_id, confirm)" in add and '"<plan id> <n>"' in add and "never fill confirm" in add.lower()
    rem = tools["group_plan_remove_members"]
    assert rem.startswith("Plan REMOVING users from the client's security group (PRODUCTION). "
                          "This tool changes nothing.")
    assert "explicitly approved" in rem and "never on your own initiative" in rem
    assert "onboarding" in rem and "sync" in rem and "100" in rem
    assert "only removals" in rem and "unchanged" in rem
    assert "apply(plan_id, confirm)" in rem and '"<plan id> <n>"' in rem
    assert "Onboarding step" not in rem


@pytest.mark.parametrize("tool, builder", sorted(MEMBER_TOOLS.items()))
def test_member_tool_forwards_args_and_adds_next(srv, monkeypatch, tool, builder):
    seen = {}

    def fake(ado, settings, client, emails):
        seen.update(ado=ado, settings=settings, client=client, emails=emails)
        return None, _result()
    monkeypatch.setattr(security_members, builder, fake)
    out = _data(_call(srv, tool, {"client": "zztest", "emails": ["a@x.com", "b@x.com"]}))
    assert seen["client"] == "zztest" and seen["emails"] == ["a@x.com", "b@x.com"]
    assert isinstance(seen["ado"], _NoAdo) and isinstance(seen["settings"], Settings)
    assert out["plan_id"] == PLAN_ID and PLAN_ID in out["next"] and "approves" in out["next"]
    assert "truncated" not in out


@pytest.mark.parametrize("tool, builder", sorted(MEMBER_TOOLS.items()))
def test_member_tool_no_steps_and_refusals(srv, monkeypatch, tool, builder):
    monkeypatch.setattr(security_members, builder, lambda *a: (None, _result(steps=0, unchanged=["a@x.com"])))
    assert _data(_call(srv, tool, {"client": "zztest", "emails": ["a@x.com"]}))["next"] == NO_STEPS

    def boom(*a):
        raise ValueError("a@x.com is not a user in the Azure DevOps organization o: invite them first")
    monkeypatch.setattr(security_members, builder, boom)
    assert "is not a user" in _err(srv, tool, {"client": "zztest", "emails": ["a@x.com"]})


@pytest.mark.parametrize("tool", sorted(MEMBER_TOOLS))
def test_member_tool_emails_as_one_string_is_refused_before_any_read(srv, tool):
    with pytest.raises(Exception) as ei:   # schema validation: emails must be a list
        _call(srv, tool, {"client": "zztest", "emails": "a@x.com;b@x.com"})
    assert "list" in str(ei.value).lower()   # _NoAdo would have raised AssertionError on any read
