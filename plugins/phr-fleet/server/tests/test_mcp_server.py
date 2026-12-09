"""The MCP server starts over stdio without ADO_PAT and lists its tools.

Spawns the real server as a subprocess and talks MCP to it with the SDK's own
stdio client. No Azure DevOps calls are made.
"""
import os
import re
import sys
from pathlib import Path

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from phr_fleet import server
from phr_fleet.mcp_support import PAT_MISSING_MESSAGE, ToolError, get_ado, get_settings, run_tool
from phr_fleet.core.ado import AdoError
from phr_fleet.core.settings import ConfigError

PKG = Path(__file__).resolve().parent.parent / "phr_fleet"
SERVER_DIR = PKG.parent
DUMMY = "dummy-not-a-token"

# Tools the server must expose: 9 read-only (Phase 1) + 4 release plan tools,
# plan_show and apply (Phase 2) + check_connection (setup) + 5 provisioning plan
# tools (Phase 5) + 2 client plan tools and 6 batch tools (Phase 6) + 2 group member plan tools + 4 run read tools + 4 run plan tools. Only apply writes.
EXPECTED_TOOLS: list[str] = [
    "whoami", "check_connection", "release_list", "release_show", "release_diff", "repo_show",
    "ci_show", "policy_show", "group_show", "client_inspect",
    "release_plan_create", "release_plan_sync", "release_plan_update", "release_plan_rollback",
    "repo_plan_create", "group_plan_create", "permissions_plan_apply", "ci_plan_create",
    "policy_plan_apply", "access_plan_apply", "group_plan_add_members", "group_plan_remove_members",
    "client_plan_onboard", "client_plan_change",
    "batch_sheet_template", "batch_plan_from_sheet", "batch_show", "batch_plan_replace",
    "batch_plan_sync_all", "batch_plan_rollback",
    "run_list", "run_show", "run_status", "run_explain",
    "run_plan_ci", "run_plan_release", "run_plan_redeploy", "run_plan_initiate",
    "plan_show", "apply",
]
WRITE_TOOLS = {"apply"}

STARTUP_TIMEOUT_S = 60


def _child_env(tmp_path: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if k != "ADO_PAT"}
    env["PHR_FLEET_HOME"] = str(tmp_path / "home")
    return env


async def _list_tools(tmp_path: Path):
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "phr_fleet.server"],
        env=_child_env(tmp_path),
        cwd=str(SERVER_DIR),
    )
    errlog_path = tmp_path / "server-stderr.log"
    with errlog_path.open("w", encoding="utf-8") as errlog:
        with anyio.fail_after(STARTUP_TIMEOUT_S):
            async with stdio_client(params, errlog=errlog) as (read, write):
                async with ClientSession(read, write) as session:
                    init = await session.initialize()
                    tools = await session.list_tools()
    return init, tools


def test_server_starts_without_pat_and_lists_tools(tmp_path):
    try:
        init, tools = anyio.run(_list_tools, tmp_path)
    except BaseException:
        log = tmp_path / "server-stderr.log"
        if log.exists():
            sys.stderr.write(log.read_text(encoding="utf-8", errors="replace"))
        raise
    assert init.server_info.name == "phr-fleet"
    names = {t.name for t in tools.tools}
    assert names == set(EXPECTED_TOOLS)
    # Annotations survive the wire: every tool but apply is read-only; all are open-world.
    for t in tools.tools:
        assert t.annotations is not None, t.name
        assert t.annotations.read_only_hint is (t.name not in WRITE_TOOLS), t.name
        assert t.annotations.open_world_hint is True, t.name
    apply = next(t for t in tools.tools if t.name == "apply")
    assert apply.annotations.destructive_hint is True
    assert apply.annotations.idempotent_hint is True


def test_toolset_modules_all_register():
    srv = server.build_server()
    assert srv.name == "phr-fleet"
    assert len(server.TOOLSET_MODULES) == 10


# ------------------------------------------------------------- mcp_support

def test_get_ado_without_pat_raises_tool_error(monkeypatch):
    monkeypatch.delenv("ADO_PAT", raising=False)
    with pytest.raises(ToolError) as ei:
        get_ado()
    assert str(ei.value) == PAT_MISSING_MESSAGE


def test_get_ado_with_placeholder_pat_raises_tool_error(monkeypatch):
    monkeypatch.setenv("ADO_PAT", "${ADO_PAT}")
    with pytest.raises(ToolError) as ei:
        get_ado()
    assert str(ei.value) == PAT_MISSING_MESSAGE


def test_get_ado_with_pat(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY)
    ado = get_ado()
    assert ado.org == "test-org" and ado.project == "Test Project"


@pytest.mark.parametrize("name", ["ADO_ORG", "ADO_PROJECT", "PHR_RELEASE_TEMPLATE", "PHR_REPO_TEMPLATE"])
def test_get_settings_missing_target_is_a_tool_error(monkeypatch, name):
    monkeypatch.delenv(name)
    with pytest.raises(ToolError) as ei:
        get_settings()
    assert name in str(ei.value)


def test_tools_report_missing_target_variables(monkeypatch):
    """The server still builds without the target variables; each tool call says what is missing."""
    import anyio
    for name in ("ADO_ORG", "ADO_PROJECT", "PHR_RELEASE_TEMPLATE", "PHR_REPO_TEMPLATE"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("ADO_PAT", DUMMY)
    srv = server.build_server()

    async def call(tool, args):
        with pytest.raises(ToolError) as ei:
            await srv.call_tool(tool, args)
        return str(ei.value)

    for tool, args in [("whoami", {}), ("release_list", {}), ("release_show", {"client": "ABC"}),
                       ("client_inspect", {"client": "RIL"})]:
        msg = anyio.run(call, tool, args)
        assert "ADO_ORG" in msg and "ADO_PROJECT" in msg and "PHR_RELEASE_TEMPLATE" in msg, (tool, msg)
        assert "PHR_REPO_TEMPLATE" in msg, (tool, msg)


def test_run_tool_passes_result_through():
    assert run_tool(lambda a, b=0: a + b, 1, b=2) == 3


@pytest.mark.parametrize("exc, expected", [
    (AdoError(403, "PAT is missing a required scope for reading Git repositories (likely: Code (Read)). "
               "Add it to the PAT, see /phr-fleet:setup.", "https://x"),
     "HTTP 403: PAT is missing a required scope for reading Git repositories (likely: Code (Read))"),
    (ValueError("Invalid client 'x!'"), "Invalid client"),
    (ConfigError("Environment variable ADO_PAT is not set (Azure DevOps PAT)."), PAT_MISSING_MESSAGE),
])
def test_run_tool_converts_errors(exc, expected):
    def boom():
        raise exc
    with pytest.raises(ToolError) as ei:
        run_tool(boom)
    assert expected in str(ei.value)
    assert ei.value.__cause__ is None and ei.value.__suppress_context__


def test_run_tool_masks_pat_and_truncates(monkeypatch):
    monkeypatch.setenv("ADO_PAT", DUMMY)

    def boom():
        raise AdoError(500, f"echo {DUMMY} " + "x" * 2000, "https://x")
    with pytest.raises(ToolError) as ei:
        run_tool(boom)
    assert DUMMY not in str(ei.value)
    assert len(str(ei.value)) <= 510


def test_run_tool_keeps_long_not_in_org_error_whole():
    from phr_fleet.core.plans import NotInOrgError
    emails = [f"long-address-{i}@example-company.com" for i in range(100)]

    def boom():
        raise NotInOrgError(emails, "PeoplesHR")
    with pytest.raises(ToolError) as e:
        run_tool(boom)
    assert len(str(e.value)) > 500
    assert all(m in str(e.value) for m in emails)
    assert "Invite them with the appropriate access level" in str(e.value)


def test_run_tool_keeps_tool_error():
    def boom():
        raise ToolError("as is")
    with pytest.raises(ToolError, match="^as is$"):
        run_tool(boom)


# ------------------------------------------------------------- no stdout

STDOUT_USE = re.compile(r"print\s*\(|sys\.stdout")


def test_nothing_writes_stdout_in_server_reachable_code():
    files = sorted((PKG / "core").rglob("*.py")) + sorted((PKG / "toolsets").rglob("*.py"))
    files += [PKG / "server.py", PKG / "mcp_support.py", PKG / "__init__.py"]
    assert len(files) > 5
    offenders = [str(f.relative_to(PKG)) for f in files if STDOUT_USE.search(f.read_text(encoding="utf-8"))]
    assert offenders == []


# ------------------------------------------------- fix wave: tool errors and hints

CLIENT_TOOLS = ["release_show", "release_diff", "repo_show", "ci_show", "policy_show",
                "group_show", "client_inspect", "repo_plan_create", "group_plan_create",
                "permissions_plan_apply", "ci_plan_create", "policy_plan_apply"]


class _ExplodingAdo:
    """Any attribute access fails loudly: invalid names must be rejected before any call."""

    def __getattr__(self, name):
        raise AssertionError(f"Azure DevOps touched: {name}")


@pytest.mark.parametrize("tool", CLIENT_TOOLS)
def test_invalid_client_gives_naming_tool_error(tool, monkeypatch):
    import importlib

    from mcp.server.mcpserver.exceptions import UnexpectedToolError

    for mod in server.TOOLSET_MODULES:
        m = importlib.import_module(mod)
        if hasattr(m, "get_ado"):
            monkeypatch.setattr(m, "get_ado", lambda s=None: _ExplodingAdo())
    srv = server.build_server()

    async def call():
        return await srv.call_tool(tool, {"client": "bad name!"})

    with pytest.raises(ToolError) as ei:
        anyio.run(call)
    assert type(ei.value) is ToolError and not isinstance(ei.value, UnexpectedToolError)
    assert "Invalid client" in str(ei.value)


@pytest.mark.parametrize("exc", [KeyError("name"), TypeError("NoneType is not subscriptable")])
def test_run_tool_maps_shape_errors(exc):
    def boom():
        raise exc
    with pytest.raises(ToolError) as ei:
        run_tool(boom)
    assert str(ei.value) == f"Unexpected response shape from Azure DevOps: {type(exc).__name__}"


def test_all_tools_but_apply_annotated_read_only():
    tools = anyio.run(server.build_server().list_tools)
    assert len(EXPECTED_TOOLS) == 40
    assert {t.name for t in tools} == set(EXPECTED_TOOLS)
    for t in tools:
        assert t.annotations is not None, t.name
        assert t.annotations.read_only_hint is (t.name not in WRITE_TOOLS), t.name


PLUGIN_DIR = Path(__file__).resolve().parents[2]
USER_CONFIG_ENV = {"ADO_ORG": "ado_org_url", "ADO_PROJECT": "ado_project",
                   "PHR_RELEASE_TEMPLATE": "phr_release_template", "PHR_REPO_TEMPLATE": "phr_repo_template",
                   "ADO_PAT": "ado_pat"}
BATCH_ENV = {"PHR_BATCH_MAX": "batch_max", "PHR_APPLY_WORKERS": "apply_workers",
             "PHR_MCP_BATCH_MAX": "mcp_batch_max"}
BATCH_DEFAULTS = {"batch_max": "100", "apply_workers": "4", "mcp_batch_max": "20"}
RUN_ENV = {"PHR_INITIATE_RELEASE": "phr_initiate_release"}
OPTIONAL_ENV = {**BATCH_ENV, **RUN_ENV}   # optional plugin options (required: false)


def _load(rel):
    import json
    return json.loads((PLUGIN_DIR / rel).read_text(encoding="utf-8"))


def test_mcp_json_passes_every_setting_to_the_server():
    """The target and PAT come from plugin userConfig (ADR-0017); the rest stay ${VAR:-}."""
    from phr_fleet.core.settings import PAT_ENV, REQUIRED_ENV
    server_cfg = _load(".mcp.json")["mcpServers"]["phr-fleet"]
    env = server_cfg["env"]
    assert set(USER_CONFIG_ENV) == {*REQUIRED_ENV, PAT_ENV}
    for name, key in USER_CONFIG_ENV.items():
        assert env.get(name) == "${user_config." + key + "}", name
    for name, key in OPTIONAL_ENV.items():
        assert env.get(name) == "${user_config." + key + "}", name
    assert env.get("PHR_FLEET_HOME") == "${PHR_FLEET_HOME:-}"
    assert env.get("UV_LINK_MODE") == "copy"
    assert server_cfg["command"] == "uv"
    assert server_cfg["args"] == ["run", "--frozen", "--no-dev", "--quiet", "--project",
                                  "${CLAUDE_PLUGIN_ROOT}/server", "phr-fleet-mcp"]


def test_mcp_json_has_no_write_targets_and_batch_options_declared():
    """ADR-0020: PHR_WRITE_TARGETS is gone; the three batch settings are optional string options."""
    text = (PLUGIN_DIR / ".mcp.json").read_text(encoding="utf-8")
    assert "WRITE_TARGETS" not in text
    options = _load(".claude-plugin/plugin.json")["userConfig"]
    for key, default in BATCH_DEFAULTS.items():
        assert options[key]["type"] == "string" and options[key]["default"] == default, key
        assert options[key]["title"] and options[key]["description"], key
        assert options[key].get("required") is False, key


def test_mcp_json_user_config_keys_exist_in_plugin_json():
    """Every ${user_config.X} used by .mcp.json is declared; the PAT is sensitive and has no default."""
    import re as _re
    text = (PLUGIN_DIR / ".mcp.json").read_text(encoding="utf-8")
    used = set(_re.findall(r"\$\{user_config\.([A-Za-z0-9_]+)\}", text))
    options = _load(".claude-plugin/plugin.json")["userConfig"]
    assert used == set(USER_CONFIG_ENV.values()) | set(OPTIONAL_ENV.values())
    assert used <= set(options)
    for key, opt in options.items():
        assert opt["type"] == "string" and opt["title"] and opt["description"], key
        assert opt.get("required") is (key not in OPTIONAL_ENV.values()), key
    assert options["ado_pat"].get("sensitive") is True
    assert "default" not in options["ado_pat"]
    assert options["ado_org_url"]["default"] == "https://dev.azure.com/PeoplesHR"
    assert options["ado_project"]["default"] == "Production-Customizations"
    assert options["phr_repo_template"]["default"] == "PHR-ABC"
    assert options["phr_repo_template"]["title"] == "Template repository"
    assert options["phr_release_template"]["default"] == "PHR-ABC"
    assert options["phr_initiate_release"]["default"] == "Client-Initiate"
    assert options["phr_initiate_release"]["title"] == "Client-Initiate release pipeline"


def test_plugin_versions_match():
    from phr_fleet import __version__
    plugin = _load(".claude-plugin/plugin.json")
    market = _load("../../.claude-plugin/marketplace.json")
    (entry,) = [p for p in market["plugins"] if p["name"] == "phr-fleet"]
    assert plugin["version"] == entry["version"] == __version__
    assert plugin["author"]["name"] == "Iran Udesha"


def test_pat_missing_message_text():
    assert PAT_MISSING_MESSAGE == "Azure DevOps PAT not configured. Run /phr-fleet:setup."


def test_run_tool_never_logs_pat(monkeypatch, caplog):
    import logging
    monkeypatch.setenv("ADO_PAT", DUMMY)
    logger = logging.getLogger("phr_fleet")
    logger.addHandler(caplog.handler)
    caplog.set_level(logging.DEBUG, logger="phr_fleet")
    try:
        for exc in (AdoError(401, f"echo {DUMMY}", "https://x"),
                    AdoError(403, f"Authorization: Basic {DUMMY}", "https://x"),
                    ConfigError("Environment variable ADO_PAT is not set (Azure DevOps PAT).")):
            def boom(exc=exc):
                raise exc
            with pytest.raises(ToolError) as ei:
                run_tool(boom)
            assert DUMMY not in str(ei.value)
    finally:
        logger.removeHandler(caplog.handler)
    records = [r.getMessage() for r in caplog.records if r.name == "phr_fleet"]
    assert any("tool error" in m for m in records)
    assert all(DUMMY not in m for m in records)
    assert DUMMY not in caplog.text


RUN_READ_TOOLS = ["run_list", "run_show", "run_status", "run_explain"]


def test_mcp_lists_run_tools_read_only():
    tools = {t.name: t for t in anyio.run(server.build_server().list_tools)}
    for name in RUN_READ_TOOLS:
        t = tools[name]
        assert t.annotations.read_only_hint is True and t.annotations.open_world_hint is True, name
    assert "30" in tools["run_status"].description and "60" in tools["run_status"].description
    assert "phr_fleet.toolsets.runs.tools" in server.TOOLSET_MODULES
