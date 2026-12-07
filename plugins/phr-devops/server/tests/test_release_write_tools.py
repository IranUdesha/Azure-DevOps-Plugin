"""MCP plan and apply tools (Phase 2, Task 4).

Every tool is called through ``server.call_tool`` with the release plans functions
monkeypatched. No network: ``get_ado`` returns a fake that fails on any use.
"""
import json
from typing import Any, Dict, List

import anyio
import pytest
from mcp.server.mcpserver.exceptions import UnexpectedToolError

from phr_devops import server
from phr_devops.core.guard import CONFIRM_MESSAGE
from phr_devops.core.plans import PlanStore, Step, new_plan
from phr_devops.core.settings import Settings
from phr_devops.mcp_support import PAT_MISSING_MESSAGE, WRITE, ToolError, run_tool
from phr_devops.toolsets import registry as combined
from phr_devops.toolsets.core_tools import tools as core_tools
from phr_devops.toolsets.release import plans as release_plans
from phr_devops.toolsets.release import tools as release_tools

DUMMY_PAT = "dummy-pat-not-a-token-0123456789"
PLAN_ID = "20261204-101500-a1b2c3"
PLAN_TOOLS = ["release_plan_create", "release_plan_sync", "release_plan_update", "release_plan_rollback"]


class _NoAdo:
    """A fake AdoClient: any use fails loudly (the plans functions are patched)."""

    def __getattr__(self, name):
        raise AssertionError(f"Azure DevOps touched: {name}")


class _ExplodingGetAdo:
    def __call__(self, s=None):
        raise AssertionError("get_ado must not be called")


@pytest.fixture
def srv(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY_PAT)
    monkeypatch.setattr(release_tools, "get_ado", lambda s=None: _NoAdo())
    monkeypatch.setattr(core_tools, "get_ado", lambda s=None: _NoAdo())
    return server.build_server()


def _call(srv, tool: str, args: Dict[str, Any]):
    async def go():
        return await srv.call_tool(tool, args)
    return anyio.run(go)


def _data(res) -> Dict[str, Any]:
    """The tool's returned dict (structured content of the CallToolResult)."""
    data = res.structured_content
    if data is None:   # plain-text result: the JSON the tool returned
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


def _result(plan_id: str = PLAN_ID, steps: int = 1, **extra) -> Dict[str, Any]:
    return {"plan_id": plan_id, "title": f"Release x: {steps} client(s)",
            "steps": [{"id": str(n), "kind": "ensure_release_synced", "target": "PHR-ZZTEST",
                       "summary": "sync PHR-ZZTEST: 1 change"} for n in range(1, steps + 1)],
            "warnings": {}, "unchanged": [], "step_errors": {}, "route": "local", **extra}


def _save_plan(targets: List[str], inputs: Dict[str, Any] = None) -> str:
    s = Settings.from_env()
    steps = [Step(id=str(n), kind="ensure_release_updated", target=t, summary=f"update {t}: 1 change",
                  permission=release_plans.PERMISSION,
                  params={"client": t, "target": t, "org": s.org, "project": s.project, "release_template": s.release_template,
                          "inputs": inputs or {"client": t}, "target_revision": 3, "body_hash": "ab" * 32})
             for n, t in enumerate(targets, 1)]
    plan = new_plan(f"Release update: {len(steps)} client(s)", steps, route="local", route_reason="r")
    PlanStore(s.plans_dir).save(plan)
    return plan.id


# ----------------------------------------------------------------- plan tools

def test_plan_create_forwards_every_input_and_saves_nothing_else(srv, monkeypatch):
    seen = {}

    def fake(ado, settings, inputs):
        seen.update(ado=ado, settings=settings, inputs=dict(inputs))
        return None, _result()
    monkeypatch.setattr(release_plans, "plan_create", fake)
    args = {"client": "zztest", "ci_definition": "PHR-ZZTEST", "path": "\\Clients",
            "deployment_group": 7, "trigger_branch": "main", "variables": {"site": "x"},
            "secrets": ["db_pw"], "approvals": {"Deploy": ["a@b.c"]}, "variable_groups": {"Deploy": ["g"]}}
    out = _data(_call(srv, "release_plan_create", args))
    assert seen["inputs"] == args
    assert isinstance(seen["ado"], _NoAdo) and isinstance(seen["settings"], Settings)
    assert out["plan_id"] == PLAN_ID and out["steps"][0]["target"] == "PHR-ZZTEST"
    assert PLAN_ID in out["next"] and "PHR-ZZTEST" in out["next"] and "the user types the plan id" in out["next"]
    assert '"<plan id> <n>"' in out["next"] and "Never fill in confirm yourself" in out["next"]
    assert f"{PLAN_ID} 1" not in out["next"]   # the confirmation is never pre-filled for the model


def test_plan_create_unset_inputs_are_none(srv, monkeypatch):
    seen = {}
    monkeypatch.setattr(release_plans, "plan_create",
                        lambda ado, s, inputs: (seen.update(inputs) or (None, _result())))
    _call(srv, "release_plan_create", {"client": "ZZTEST"})
    assert seen["client"] == "ZZTEST"
    assert all(v is None for k, v in seen.items() if k != "client")


def test_plan_sync_forwards_arguments(srv, monkeypatch):
    seen = {}
    batch_id = "B20261207-093000-d4e5f6"

    def fake(ado, settings, clients, *, allow_stage_removal=False, allow_sync_loss=False):
        seen.update(clients=clients, allow=allow_stage_removal, loss=allow_sync_loss)
        return None, {"batch_id": batch_id, "count": 2, "confirm_format": "<batch id> <count>"}
    monkeypatch.setattr(release_plans, "plan_sync", fake)
    out = _data(_call(srv, "release_plan_sync", {"clients": ["ZZTEST", "PHR-RIL"],
                                                 "allow_stage_removal": True}))
    assert seen == {"clients": ["ZZTEST", "PHR-RIL"], "allow": True, "loss": False}
    assert out["batch_id"] == batch_id and out["count"] == 2
    assert batch_id in out["next"] and '"<batch id> <count>"' in out["next"]
    assert f"{batch_id} 2" not in out["next"]   # the confirmation is never pre-filled for the model

    _call(srv, "release_plan_sync", {"clients": ["ZZTEST"], "allow_sync_loss": True})
    assert seen["loss"] is True

    msg = _err(srv, "release_plan_sync", {"all_clients": True})   # gone: clients is required
    assert "clients" in msg


def test_plan_update_forwards_inputs(srv, monkeypatch):
    seen = {}
    monkeypatch.setattr(release_plans, "plan_update",
                        lambda ado, s, inputs: (seen.update(inputs) or (None, _result())))
    _call(srv, "release_plan_update", {"client": "ZZTEST", "variables": {"site": "y"}, "secrets": ["api_key"]})
    assert seen["client"] == "ZZTEST" and seen["variables"] == {"site": "y"} and seen["secrets"] == ["api_key"]
    assert "ci_definition" not in seen and "path" not in seen   # update cannot re-point or move


def test_plan_with_no_steps_says_nothing_to_apply(srv, monkeypatch):
    monkeypatch.setattr(release_plans, "plan_update",
                        lambda ado, s, inputs: (None, _result(steps=0, unchanged=["PHR-ZZTEST"])))
    out = _data(_call(srv, "release_plan_update", {"client": "ZZTEST"}))
    assert out["steps"] == [] and "Nothing to change" in out["next"]


def test_plan_errors_are_tool_errors(srv, monkeypatch):
    def boom(ado, settings, inputs):
        raise ValueError("write guard: PHR-ABC may not be changed: it is the release template "
                         "(PHR_RELEASE_TEMPLATE), never a write target")
    monkeypatch.setattr(release_plans, "plan_create", boom)
    msg = _err(srv, "release_plan_create", {"client": "ABC"})
    assert "release template" in msg


def test_plan_tools_need_the_pat(monkeypatch):
    monkeypatch.delenv("ADO_PAT", raising=False)
    called = []
    for fn in ("plan_create", "plan_sync", "plan_update", "plan_rollback"):
        monkeypatch.setattr(release_plans, fn, lambda *a, **k: called.append(a))
    srv = server.build_server()
    assert PAT_MISSING_MESSAGE in _err(srv, "release_plan_create", {"client": "ZZTEST"})
    assert PAT_MISSING_MESSAGE in _err(srv, "release_plan_sync", {"clients": ["ZZTEST"]})
    assert called == []


# ------------------------------------------------------------------- rollback

def _make_backups(names: List[str]) -> None:
    folder = Settings.from_env().backup_dir / "PHR-ZZTEST"
    folder.mkdir(parents=True)
    for n in names:
        (folder / n).write_text(json.dumps({"name": "PHR-ZZTEST", "id": 9}), encoding="utf-8")


def test_plan_rollback_lists_backups_and_forwards_choice(srv, monkeypatch):
    _make_backups(["20261201-100000_rev3.json", "20261202-100000_rev4.json"])
    seen = {}

    def fake(ado, settings, client, backup_file):
        seen.update(client=client, backup_file=backup_file)
        return None, _result()
    monkeypatch.setattr(release_plans, "plan_rollback", fake)
    out = _data(_call(srv, "release_plan_rollback", {"client": "zztest", "backup": "20261201-100000_rev3.json"}))
    assert seen == {"client": "PHR-ZZTEST", "backup_file": "20261201-100000_rev3.json"}
    assert out["available_backups"] == ["20261201-100000_rev3.json", "20261202-100000_rev4.json"]
    assert PLAN_ID in out["next"]

    _call(srv, "release_plan_rollback", {"client": "ZZTEST"})
    assert seen["backup_file"] is None   # newest


def test_plan_rollback_without_backups_is_a_tool_error(srv, monkeypatch):
    monkeypatch.setattr(release_plans, "plan_rollback", lambda *a: pytest.fail("must not plan"))
    assert "no backups for PHR-ZZTEST" in _err(srv, "release_plan_rollback", {"client": "ZZTEST"})


def test_plan_rollback_invalid_client(srv):
    assert "Invalid client" in _err(srv, "release_plan_rollback", {"client": "bad name!"})


# ------------------------------------------------------------------ plan_show

def test_plan_show_leaves_out_input_values(srv):
    plan_id = _save_plan(["PHR-ZZTEST"], inputs={"client": "PHR-ZZTEST", "variables": {"site": "VISIBLE-VALUE"},
                                                 "secrets": ["db_pw"]})
    out = _data(_call(srv, "plan_show", {"plan_id": plan_id}))
    text = json.dumps(out)
    assert out["plan_id"] == plan_id and out["steps"][0]["target"] == "PHR-ZZTEST"
    assert out["steps"][0]["permission"] == release_plans.PERMISSION
    assert "VISIBLE-VALUE" not in text and "inputs" not in out["steps"][0]["params"]
    assert out["steps"][0]["params"]["target_revision"] == 3
    assert f"Plan {plan_id}" in out["text"]


@pytest.mark.parametrize("plan_id, expected", [("20261204-000000-000000", "not found"),
                                               ("../../etc", "Invalid plan id")])
def test_plan_show_unknown_or_invalid(srv, plan_id, expected):
    assert expected in _err(srv, "plan_show", {"plan_id": plan_id})


# ---------------------------------------------------------------------- apply

def test_apply_confirm_mismatch_touches_nothing(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY_PAT)
    monkeypatch.setattr(core_tools, "get_ado", _ExplodingGetAdo())
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    srv = server.build_server()
    plan_id = _save_plan(["PHR-ZZTEST"])
    # the plan id alone, the wrong count, extra words, another id: none is enough
    for confirm in ("", "yes", plan_id, f"{plan_id} 2", f"{plan_id} 0", f"{plan_id} 1 x", f"{PLAN_ID} 1",
                    f"{plan_id.upper()}x 1", "1"):
        msg = _err(srv, "apply", {"plan_id": plan_id, "confirm": confirm})
        assert msg.endswith(CONFIRM_MESSAGE), confirm


def test_mcp_apply_needs_count(srv, monkeypatch):
    plan_id = _save_plan(["PHR-ZZTEST", "PHR-ZZB", "PHR-ZZTEST"])   # 3 steps, 2 distinct clients
    calls = []
    monkeypatch.setattr(combined, "apply_plan", lambda ado, s, plan, **k: calls.append(plan.id) or [])
    assert _err(srv, "apply", {"plan_id": plan_id, "confirm": plan_id}).endswith(CONFIRM_MESSAGE)
    assert _err(srv, "apply", {"plan_id": plan_id, "confirm": f"{plan_id} 3"}).endswith(CONFIRM_MESSAGE)
    assert calls == []
    out = _data(_call(srv, "apply", {"plan_id": plan_id, "confirm": f" {plan_id}  2 "}))
    assert calls == [plan_id] and out["plan_id"] == plan_id


def test_apply_confirm_is_checked_before_the_pat(monkeypatch):
    monkeypatch.delenv("ADO_PAT", raising=False)
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    srv = server.build_server()
    plan_id = _save_plan(["PHR-ZZTEST"])
    assert _err(srv, "apply", {"plan_id": plan_id, "confirm": plan_id}).endswith(CONFIRM_MESSAGE)


def test_apply_without_pat(monkeypatch):
    monkeypatch.delenv("ADO_PAT", raising=False)
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    srv = server.build_server()
    plan_id = _save_plan(["PHR-ZZTEST"])
    assert _err(srv, "apply", {"plan_id": plan_id, "confirm": f"{plan_id} 1"}).endswith(PAT_MISSING_MESSAGE)


def test_apply_reports_status_detail_and_backups(srv, monkeypatch):
    plan_id = _save_plan(["PHR-ZZTEST"])
    seen = {}

    def fake(ado, settings, plan, *, continue_on_error=False):   # registry.apply_plan: the loaded plan
        seen.update(pid=plan.id, coe=continue_on_error, ado=ado)
        return [{"step_id": "1", "status": "changed", "detail": "update PHR-ZZTEST: 1 change",
                 "result": {"id": 9, "revision": 4, "backup": "/home/backups/PHR-ZZTEST/x_rev3.json"}}]
    monkeypatch.setattr(combined, "apply_plan", fake)
    out = _data(_call(srv, "apply", {"plan_id": plan_id, "confirm": f"{plan_id} 1"}))
    assert seen["pid"] == plan_id and seen["coe"] is False and isinstance(seen["ado"], _NoAdo)
    step = out["steps"][0]
    assert step == {"step_id": "1", "target": "PHR-ZZTEST", "kind": "ensure_release_updated",
                    "status": "changed", "detail": "update PHR-ZZTEST: 1 change",
                    "id": 9, "revision": 4, "backup": "/home/backups/PHR-ZZTEST/x_rev3.json"}
    assert out["backups"] == ["/home/backups/PHR-ZZTEST/x_rev3.json"]
    assert out["counts"] == {"changed": 1} and out["ok"] is True
    assert out["audit_dir"].endswith("audit")


def test_apply_failed_steps_are_returned_not_raised(srv, monkeypatch):
    plan_id = _save_plan(["PHR-ZZTEST", "PHR-ZZTEST2"])
    seen = {}

    def fake(ado, settings, plan, *, continue_on_error=False):
        seen["coe"] = continue_on_error
        return [{"step_id": "1", "status": "failed",
                 "detail": f"ValueError: PHR-ZZTEST changed since the plan was made; Authorization: Basic {DUMMY_PAT}",
                 "result": {}},
                {"step_id": "2", "status": "skipped", "detail": "an earlier step failed", "result": {}}]
    monkeypatch.setattr(combined, "apply_plan", fake)
    out = _data(_call(srv, "apply", {"plan_id": plan_id, "confirm": f"{plan_id} 2", "continue_on_error": True}))
    assert seen["coe"] is True
    assert [s["status"] for s in out["steps"]] == ["failed", "skipped"]
    assert "changed since the plan was made" in out["steps"][0]["detail"]
    assert out["ok"] is False and out["backups"] == []
    assert DUMMY_PAT not in json.dumps(out)


def test_apply_masks_secret_looking_result_keys(srv, monkeypatch):
    plan_id = _save_plan(["PHR-ZZTEST"])
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: [
        {"step_id": "1", "status": "changed", "detail": "", "result": {"id": 1, "db_password": "hunter2-value"}}])
    out = _data(_call(srv, "apply", {"plan_id": plan_id, "confirm": f"{plan_id} 1"}))
    assert "hunter2-value" not in json.dumps(out)


@pytest.mark.parametrize("target, why", [("PHR-ABC", "release template")])
def test_apply_write_guard_refuses_whole_plan(srv, monkeypatch, target, why):
    plan_id = _save_plan(["PHR-ZZTEST", target])
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    msg = _err(srv, "apply", {"plan_id": plan_id, "confirm": f"{plan_id} 1"})
    assert "write guard" in msg and target in msg and why in msg and "nothing was applied" in msg


@pytest.mark.parametrize("target", [123, None])
def test_apply_non_string_target_is_a_clean_refusal(srv, monkeypatch, target):
    """A hand-edited plan file with a non-string target: a write-guard refusal, not an
    unmapped exception, and nothing is applied."""
    plan_id = _save_plan(["PHR-ZZTEST"])
    path = Settings.from_env().plans_dir / f"{plan_id}.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["steps"][0]["target"] = target
    path.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    msg = _err(srv, "apply", {"plan_id": plan_id, "confirm": f"{plan_id} 1"})
    assert "write guard" in msg and "not a client name" in msg and "nothing was applied" in msg


def test_apply_unknown_plan(srv, monkeypatch):
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    pid = "20261204-000000-000000"
    assert "not found" in _err(srv, "apply", {"plan_id": pid, "confirm": pid})


def test_apply_end_to_end_without_patching_apply_plan_id(srv):
    """The real apply_plan_id runs: the ensurer reads through the fake (which fails),
    so the step fails and nothing is written. Output still has status and detail."""
    plan_id = _save_plan(["PHR-ZZTEST"])
    out = _data(_call(srv, "apply", {"plan_id": plan_id, "confirm": f"{plan_id} 1"}))
    assert out["steps"][0]["status"] == "failed"
    assert "Azure DevOps touched" in out["steps"][0]["detail"]
    assert out["ok"] is False
    audit = list((Settings.from_env().audit_dir).glob("audit-*.jsonl"))
    assert audit and plan_id in audit[0].read_text(encoding="utf-8")


# ----------------------------------------------------- run_tool, annotations, docs

def test_run_tool_maps_permission_error():
    def boom():
        raise PermissionError(f"write guard: PHR-RIL may not be changed {DUMMY_PAT}")
    with pytest.raises(ToolError) as ei:
        run_tool(boom)
    assert "write guard: PHR-RIL" in str(ei.value)
    assert ei.value.__cause__ is None


def test_write_annotations():
    assert WRITE.read_only_hint is False and WRITE.destructive_hint is True
    assert WRITE.idempotent_hint is True and WRITE.open_world_hint is True
    tools = {t.name: t for t in anyio.run(server.build_server().list_tools)}
    assert tools["apply"].annotations == WRITE
    for name in PLAN_TOOLS + ["plan_show"]:
        assert tools[name].annotations.read_only_hint is True, name


def test_docstrings_state_the_rules():
    tools = {t.name: t.description or "" for t in anyio.run(server.build_server().list_tools)}
    for name in PLAN_TOOLS + ["plan_show"]:
        assert "changes nothing" in tools[name], name
    for name in ("release_plan_create", "release_plan_update", "apply", "plan_show"):
        assert "never accepted as values" in tools[name], name
    assert "PRODUCTION" in tools["apply"] and "explicitly approved this exact plan id" in tools["apply"]
    assert "confirm" in tools["apply"]


def test_instructions_state_the_apply_rule():
    text = server.INSTRUCTIONS
    assert "apply is the only tool that changes PRODUCTION" in text
    assert "explicitly approves that plan id" in text
    assert "never accepted as values" in text
    assert '"<plan id> <n>"' in text and "never fill it in on your own" in text
    assert "no write tools" not in text


def test_create_docstring_requires_deployment_group():
    tools = {t.name: t.description or "" for t in anyio.run(server.build_server().list_tools)}
    assert "deployment_group" in tools["release_plan_create"]
    assert "refused" in tools["release_plan_create"]


def test_apply_refuses_plan_saved_without_target(srv, monkeypatch):
    """A plan saved before ADR-0018 has no params.target: the shared guard refuses it whole."""
    plan_id = _save_plan(["PHR-ZZTEST"])
    path = Settings.from_env().plans_dir / f"{plan_id}.json"
    raw = json.loads(path.read_text(encoding="utf-8"))
    del raw["steps"][0]["params"]["target"]
    path.write_text(json.dumps(raw), encoding="utf-8")
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    msg = _err(srv, "apply", {"plan_id": plan_id, "confirm": f"{plan_id} 1"})
    assert "create a new plan" in msg and "nothing was applied" in msg


def test_apply_refuses_repo_template_target(srv, monkeypatch):
    monkeypatch.setenv("PHR_REPO_TEMPLATE", "PHR-ZZTEST")
    plan_id = _save_plan(["PHR-ZZTEST"])
    monkeypatch.setattr(combined, "apply_plan", lambda *a, **k: pytest.fail("must not apply"))
    msg = _err(srv, "apply", {"plan_id": plan_id, "confirm": f"{plan_id} 1"})
    assert "repo template" in msg and "nothing was applied" in msg
