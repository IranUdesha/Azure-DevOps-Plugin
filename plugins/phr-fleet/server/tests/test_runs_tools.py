"""Run plan tools over MCP (toolsets.runs.tools) and run plans through ``apply`` (MCP and CLI).

Wiring tests patch the plan builders; end-to-end tests run the real builders and the real apply
against the in-memory fake Azure DevOps of ``test_runs_plans`` (no network).
"""
import json
from typing import Any, Dict

import anyio
import pytest
from mcp.server.mcpserver.exceptions import UnexpectedToolError

from phr_fleet import cli, server
from phr_fleet.core import runguard
from phr_fleet.core.plans import PlanStore, Step, new_plan
from phr_fleet.core.runguard import TEST_PHASE_MESSAGE
from phr_fleet.core.settings import Settings
from phr_fleet.mcp_support import READ_ONLY, ToolError
from phr_fleet.toolsets.core_tools import tools as core_tools
from phr_fleet.toolsets.runs import initiate as runs_initiate
from phr_fleet.toolsets.runs import plans as runs_plans
from phr_fleet.toolsets.runs import tools as runs_tools
from test_runs_plans import FakeAdo

PLAN_ID = "20261209-101500-a1b2c3"
PLAN_TOOLS = ("run_plan_ci", "run_plan_release", "run_plan_redeploy", "run_plan_initiate")
ARGS = {
    "run_plan_ci": {"client": "abc"},
    "run_plan_release": {"client": "abc"},
    "run_plan_redeploy": {"client": "abc", "release_id": 7, "stage": "Customizations"},
    "run_plan_initiate": {"client": "abc", "db_server_name": "sql-qa", "db_name": "phr_abc_qa",
                          "site_name": "abc", "email": "a@b.lk", "default_schema": "Peopleshr",
                          "db_server_ip": "10.56.3.6", "dab_server_name": "az-qa-u02",
                          "web_server_name": "az-qa-web02", "job_server_name": "az-qa-job02", "port": "10001"},
}
# tool -> (module holding the builder, builder name)
BUILDERS = {
    "run_plan_ci": (runs_plans, "plan_run_ci"),
    "run_plan_release": (runs_plans, "plan_run_release"),
    "run_plan_redeploy": (runs_plans, "plan_run_redeploy"),
    "run_plan_initiate": (runs_initiate, "plan_run_initiate"),
}


class _NoAdo:
    def __getattr__(self, name):
        raise AssertionError(f"Azure DevOps touched: {name}")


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


def _patch_ado(monkeypatch, ado):
    for mod in (runs_tools, core_tools):
        monkeypatch.setattr(mod, "get_ado", lambda s=None: ado)
    monkeypatch.setattr(cli, "_client", lambda settings: ado)


def _result() -> Dict[str, Any]:
    return {"plan_id": PLAN_ID, "title": "Run: PHR-ABC",
            "steps": [{"id": "1", "kind": "run_ci", "target": "PHR-ABC", "summary": "queue"}],
            "warnings": {}, "text": "plan text"}


@pytest.fixture
def srv(monkeypatch):
    monkeypatch.setenv("ADO_PAT", "dummy-pat-not-a-token-0123456789")
    _patch_ado(monkeypatch, _NoAdo())
    return server.build_server()


@pytest.fixture
def env(monkeypatch):
    """Real builders and apply against the fake Azure DevOps (template client ABC, a CI build exists)."""
    monkeypatch.setenv("ADO_PAT", "dummy-pat-not-a-token-0123456789")
    ado = FakeAdo()
    ado.add_build(100)
    _patch_ado(monkeypatch, ado)
    return ado, server.build_server()


# --------------------------------------------------------------- tool wiring
def test_plan_tools_registered_read_only():
    tools = {t.name: t for t in anyio.run(server.build_server().list_tools)}
    for name in PLAN_TOOLS:
        assert tools[name].annotations == READ_ONLY, name
        assert tools[name].annotations.open_world_hint is True, name
    assert set(tools["run_plan_ci"].input_schema["properties"]) == {"client", "branch"}
    assert set(tools["run_plan_release"].input_schema["properties"]) == {"client", "build_id"}
    assert set(tools["run_plan_redeploy"].input_schema["properties"]) == {"client", "release_id", "stage"}
    assert set(tools["run_plan_initiate"].input_schema["properties"]) == {
        "client", "db_server_name", "db_name", "site_name", "email", "default_schema", "db_server_ip",
        "dab_server_name", "web_server_name", "job_server_name", "port"}
    assert tools["run_plan_ci"].input_schema["properties"]["branch"]["default"] == "main"


def test_plan_tool_docstrings_state_production_and_apply():
    tools = {t.name: t.description or "" for t in anyio.run(server.build_server().list_tools)}
    for name in PLAN_TOOLS:
        doc = " ".join(tools[name].split())
        assert "PRODUCTION" in doc and "changes nothing" in doc, name
        assert "test phase" not in doc.lower(), name
        assert "apply(plan_id, confirm)" in doc and "types the plan id" in doc, name
        assert "and 1" in doc, name


@pytest.mark.parametrize("tool", PLAN_TOOLS)
def test_tool_forwards_arguments_and_adds_next(srv, monkeypatch, tool):
    mod, builder = BUILDERS[tool]
    seen = {}

    def fake(ado, settings, *args, **kwargs):
        seen.update(ado=ado, settings=settings, args=args, kwargs=kwargs)
        return None, _result()
    monkeypatch.setattr(mod, builder, fake)
    out = _data(_call(srv, tool, ARGS[tool]))
    assert isinstance(seen["ado"], _NoAdo) and isinstance(seen["settings"], Settings)
    assert out["plan_id"] == PLAN_ID and out["steps"][0]["kind"] == "run_ci"
    assert PLAN_ID in out["next"] and "approves" in out["next"]
    values = list(seen["args"]) + list(seen["kwargs"].values())
    for k, v in ARGS[tool].items():
        assert v in values, (k, v)
    if tool == "run_plan_ci":
        assert "main" in values                       # the default branch
    if tool == "run_plan_release":
        assert None in values                         # no build id: the newest succeeded main build


@pytest.mark.parametrize("tool", PLAN_TOOLS)
@pytest.mark.parametrize("exc, expected", [
    (ValueError("no succeeded CI build"), "no succeeded CI build"),
    (PermissionError(TEST_PHASE_MESSAGE), "only the template's pipelines may run"),
])
def test_builder_refusals_are_clear_tool_errors(srv, monkeypatch, tool, exc, expected):
    mod, builder = BUILDERS[tool]

    def boom(*a, **k):
        raise exc
    monkeypatch.setattr(mod, builder, boom)
    assert expected in _err(srv, tool, ARGS[tool])


@pytest.mark.parametrize("tool", PLAN_TOOLS)
def test_builder_error_messages_are_scrubbed(srv, monkeypatch, tool):
    mod, builder = BUILDERS[tool]
    pat = "dummy-pat-not-a-token-0123456789"

    def boom(*a, **k):
        raise ValueError(f"bad response; Authorization: Basic {pat}")
    monkeypatch.setattr(mod, builder, boom)
    assert pat not in _err(srv, tool, ARGS[tool])


def test_real_builder_refuses_a_client_outside_the_test_phase_without_reading(monkeypatch):
    monkeypatch.setattr(runguard, "RUN_SCOPE", "template")     # the ADR-0026 test phase
    monkeypatch.setenv("ADO_PAT", "dummy-pat-not-a-token-0123456789")
    _patch_ado(monkeypatch, _NoAdo())             # any read would fail loudly
    srv = server.build_server()
    for tool in PLAN_TOOLS:
        args = dict(ARGS[tool], client="ril")
        assert "only the template's pipelines may run" in _err(srv, tool, args), tool


# ------------------------------------------------- end to end: plan, then apply
def test_plan_tool_saves_a_plan_and_changes_nothing(env):
    ado, srv = env
    out = _data(_call(srv, "run_plan_ci", {"client": "abc"}))
    assert [s["kind"] for s in out["steps"]] == ["run_ci"] and out["steps"][0]["target"] == "PHR-ABC"
    assert "PRODUCTION" in out["text"] and out["plan_id"] in out["next"]
    assert ado.writes() == [] and sorted(ado.builds) == [100]


def test_apply_run_plan_for_template_with_confirm_id_1(env):
    ado, srv = env
    pid = _data(_call(srv, "run_plan_ci", {"client": "abc"}))["plan_id"]
    # a wrong count (or no count) is refused and starts nothing
    for bad in (f"{pid} 2", f"{pid} 0", pid, "yes"):
        assert "confirm must be" in _err(srv, "apply", {"plan_id": pid, "confirm": bad})
    assert ado.writes() == [] and sorted(ado.builds) == [100]
    res = _data(_call(srv, "apply", {"plan_id": pid, "confirm": f"{pid} 1"}))
    assert res["ok"] is True and res["counts"] == {"changed": 1}
    step = res["steps"][0]
    assert step["kind"] == "run_ci" and step["target"] == "PHR-ABC"
    assert step["run_id"] in ado.builds and step["run_id"] != 100
    assert step["web_url"] == f"https://web/build/{step['run_id']}"
    assert len(ado.builds) == 2
    again = _data(_call(srv, "apply", {"plan_id": pid, "confirm": f"{pid} 1"}))
    assert again["counts"] == {"unchanged": 1} and len(ado.builds) == 2   # never a second run


def test_apply_refuses_a_run_plan_edited_to_another_client(env, monkeypatch):
    monkeypatch.setattr(runguard, "RUN_SCOPE", "template")     # the ADR-0026 test phase
    ado, srv = env
    pid = _data(_call(srv, "run_plan_ci", {"client": "abc"}))["plan_id"]
    path = Settings.from_env().plans_dir / f"{pid}.json"
    d = json.loads(path.read_text(encoding="utf-8"))
    d["steps"][0]["target"] = "PHR-RIL"
    d["steps"][0]["params"].update(target="PHR-RIL", definition_name="PHR-RIL", definition_id=12)
    path.write_text(json.dumps(d), encoding="utf-8")
    err = _err(srv, "apply", {"plan_id": pid, "confirm": f"{pid} 1"})
    assert "nothing was applied" in err and "only the template's pipelines may run" in err
    assert ado.writes() == [] and len(ado.builds) == 1


def test_cli_apply_run_plan(env, monkeypatch, capsys):
    ado, srv = env
    pid = _data(_call(srv, "run_plan_ci", {"client": "abc"}))["plan_id"]
    asked = []

    def answer(prompt=""):
        asked.append(prompt)
        return f"{pid} 1"
    monkeypatch.setattr("builtins.input", answer)
    assert cli.main(["apply", pid]) == 0
    out = capsys.readouterr().out
    assert "step 1: changed" in out and "1 ok, 0 failed" in out
    assert "1 client(s)" in asked[0] and "PHR-ABC" in asked[0]
    assert len(ado.builds) == 2
    # a wrong answer aborts and starts nothing
    pid2 = _data(_call(srv, "run_plan_ci", {"client": "abc"}))["plan_id"]
    monkeypatch.setattr("builtins.input", lambda prompt="": f"{pid2} 2")
    assert cli.main(["apply", pid2]) == 1
    assert "Aborted" in capsys.readouterr().out and len(ado.builds) == 2


def test_cli_apply_refuses_a_run_plan_for_another_client(env, monkeypatch, capsys):
    monkeypatch.setattr(runguard, "RUN_SCOPE", "template")     # the ADR-0026 test phase
    ado, _ = env
    settings = Settings.from_env()
    plan = new_plan("Run: PHR-RIL", [Step("1", "run_ci", "PHR-RIL", "queue", "Build (Read & execute)",
                                          {"target": "PHR-RIL", "org": settings.org, "project": settings.project,
                                           "definition_name": "PHR-RIL", "definition_id": 12})])
    PlanStore(settings.plans_dir).save(plan)
    monkeypatch.setattr("builtins.input", lambda prompt="": pytest.fail("must not prompt"))
    assert cli.main(["apply", plan.id]) == 1
    assert "only the template's pipelines may run" in capsys.readouterr().err
    assert ado.writes() == [] and len(ado.builds) == 1


# ------------------------------------------------------- final review: findings 8 and 9
def _audit_lines():
    lines = []
    for f in Settings.from_env().audit_dir.glob("audit-*.jsonl"):
        lines += [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]
    return lines


def test_apply_shows_tag_failure_detail_and_audits_run_id(env):
    from phr_fleet.core.ado import AdoError
    ado, srv = env
    pid = _data(_call(srv, "run_plan_ci", {"client": "abc"}))["plan_id"]
    ado.tag_raises = AdoError(500, "tag service down", "builds")
    res = _data(_call(srv, "apply", {"plan_id": pid, "confirm": f"{pid} 1"}))
    step = res["steps"][0]
    assert step["status"] == "changed" and isinstance(step["run_id"], int)
    assert "was not added" in step["detail"] and "tag" in step["detail"]
    [line] = [ln for ln in _audit_lines() if ln.get("plan_id") == pid]
    assert line["run_id"] == step["run_id"] and line["status"] == "changed" and line["kind"] == "run_ci"
    assert "detail" not in line and "web_url" not in line            # ids and statuses only


def test_audit_has_no_run_id_for_other_kinds(tmp_path):
    from phr_fleet.core.plans import execute

    class Ens:
        def check(self, step, ado):
            return False

        def apply(self, step, ado):
            return {"run_id": 5, "id": 1}
    plan = new_plan("t", [Step("1", "ensure_thing", "PHR-RIL", "s", "perm", {})])
    execute(plan, {"ensure_thing": Ens()}, None, apply=True, audit_dir=tmp_path)
    [f] = list(tmp_path.glob("audit-*.jsonl"))
    assert "run_id" not in json.loads(f.read_text(encoding="utf-8").splitlines()[0])


def test_cli_apply_prints_run_id_link_and_detail(env, monkeypatch, capsys):
    from phr_fleet.core.ado import AdoError
    ado, srv = env
    pid = _data(_call(srv, "run_plan_ci", {"client": "abc"}))["plan_id"]
    ado.tag_raises = AdoError(500, "tag service down", "builds")
    monkeypatch.setattr("builtins.input", lambda prompt="": f"{pid} 1")
    assert cli.main(["apply", pid]) == 0
    out = capsys.readouterr().out
    run_id = max(ado.builds)
    assert f"run id: {run_id}" in out and f"https://web/build/{run_id}" in out
    assert "note:" in out and "was not added" in out
