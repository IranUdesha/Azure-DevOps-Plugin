"""Release read tools against a fake ADO client (no network)."""
import copy
import json
from pathlib import Path

import pytest

from phr_devops.toolsets.release import read

FIXTURE = Path(__file__).parent / "fixtures" / "PHR-ABC.json"
SECRET = "s3cr3t-value-xyz"


def _template():
    d = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
    d["variables"]["db_user_pw"]["value"] = SECRET
    return d


def _client(tpl):
    c = copy.deepcopy(tpl)
    c["id"], c["name"] = 2, "PHR-XYZ"
    s = json.dumps(c).replace("_PHR-ABC", "_PHR-XYZ")
    return json.loads(s)


class FakeAdo:
    def __init__(self, *defs):
        self.defs = {d["name"]: d for d in defs}

    def list_release_definitions(self, search=None):
        return [{"id": d["id"], "name": d["name"], "path": d["path"], "extra": 1}
                for d in self.defs.values() if not search or search.lower() in d["name"].lower()]

    def find_release_definition(self, name):
        d = self.defs.get(name)
        return copy.deepcopy(d) if d else None


def _tasks(d, stage="Deploy DB"):
    env = next(e for e in d["environments"] if e["name"] == stage)
    return env["deployPhases"][0]["workflowTasks"]


@pytest.fixture
def ado():
    tpl = _template()
    return FakeAdo(tpl, _client(tpl))


def test_list(ado):
    out = read.list_definitions(ado)
    assert out["count"] == 2
    assert out["definitions"][0] == {"id": 1, "name": "PHR-ABC", "path": "\\PHR-ABC"}
    assert read.list_definitions(ado, "xyz")["count"] == 1


def test_show_summary_masks_secrets(ado):
    out = read.show_definition(ado, "PHR-ABC")
    assert out["name"] == "PHR-ABC"
    assert out["primary_artifact"]["alias"] == "_PHR-ABC"
    assert out["primary_artifact"]["definition"] == "PHR-ABC"
    assert [s["rank"] for s in out["stages"]] == sorted(s["rank"] for s in out["stages"])
    assert out["stages"][0]["pre_approvals"] == ["automated"]
    assert out["stages"][0]["phases"][0]["queueId"] == 470
    assert out["triggers"][0]["tags"] == ["dab", "customizations"]
    assert out["variables"]["db_user_pw"] == "<secret>"
    assert SECRET not in json.dumps(out)
    assert "definition" not in out


def test_show_full_is_masked(ado):
    out = read.show_definition(ado, "PHR-ABC", full=True)
    assert out["definition"]["name"] == "PHR-ABC"
    assert SECRET not in json.dumps(out)


def test_show_not_found(ado):
    with pytest.raises(ValueError, match="not found"):
        read.show_definition(ado, "PHR-NOPE")


def test_diff_identical_after_alias_rename(ado):
    out = read.diff_definition(ado, "PHR-XYZ", "PHR-ABC")
    assert out["identical"] is True and out["differences"] == []
    assert out["release_template"] == "PHR-ABC" and out["client"] == "PHR-XYZ"


def test_diff_ignores_client_values_and_variable_values():
    tpl = _template()
    c = _client(tpl)
    c["variables"]["db_user_pw"]["value"] = "other-secret"
    c["variables"]["api_key"]["value"] = "abc"
    # Same literal-valued input on both sides, differing only in a secret-looking key.
    _tasks(tpl)[0]["inputs"]["password"] = "tplpw"
    _tasks(c)[0]["inputs"]["password"] = "clientpw"
    out = read.diff_definition(FakeAdo(tpl, c), "PHR-XYZ", "PHR-ABC")
    assert out["identical"] is True
    assert "tplpw" not in json.dumps(out) and "clientpw" not in json.dumps(out)


def test_diff_reports_structural_changes():
    tpl = _template()
    c = _client(tpl)
    tasks = _tasks(c)
    dropped = tasks.pop(1)                       # drop the 2nd task
    tasks[0]["enabled"] = not tasks[0]["enabled"]
    _tasks(tpl)[0]["inputs"]["plainKey"] = "A"   # literal differing value
    _tasks(c)[0]["inputs"]["plainKey"] = "B"
    _tasks(c)[0]["inputs"]["extraKey"] = "x"
    c["variables"]["new_var"] = {"value": "v"}
    c["variables"]["db_user_pw"]["isSecret"] = False
    del c["variables"]["api_key"]
    out = read.diff_definition(FakeAdo(tpl, c), "PHR-XYZ", "PHR-ABC")
    assert out["identical"] is False
    by = {(d["path"], d["kind"]): d for d in out["differences"]}
    base = "stage[Deploy DB]/phase[Deploy Scripts]"
    first = f"{base}/task[1:{tasks[0]['name']}]"
    assert (f"{first}/enabled", "task changed") in by
    d = by[(f"{first}/input[plainKey]", "input value differs")]
    assert (d["release_template"], d["client"]) == (None, None)
    assert (f"{first}/input[extraKey]", "input added") in by
    removed = [d for d in out["differences"] if d["kind"] == "task removed"]
    assert [d["path"] for d in removed] == [f"{base}/task[2:{dropped['name']}]"]
    assert not [d for d in out["differences"] if d["kind"] == "task added"]
    # no cascade: only the first task (enabled) is reported as changed
    assert [d["path"] for d in out["differences"] if d["kind"] == "task changed"] == [f"{first}/enabled"]
    assert ("variable[new_var]", "variable extra in client") in by
    assert ("variable[api_key]", "variable missing in client") in by
    assert ("variable[db_user_pw]/isSecret", "secret flag differs") in by
    assert SECRET not in json.dumps(out)
    assert '"A"' not in json.dumps(out) and '"B"' not in json.dumps(out)


def test_diff_replaced_task_and_added_task():
    tpl = _template()
    c = _client(tpl)
    tasks = _tasks(c)
    tasks[1]["taskId"] = "00000000-0000-0000-0000-000000000001"
    tasks[1]["name"] = "Brand New"
    tasks.append({**copy.deepcopy(tasks[0]), "taskId": "00000000-0000-0000-0000-000000000002",
                  "name": "Tail"})
    out = read.diff_definition(FakeAdo(tpl, c), "PHR-XYZ", "PHR-ABC")
    kinds = [(d["kind"], d["path"].rsplit("/", 1)[-1]) for d in out["differences"]]
    old_name = _tasks(tpl)[1]["name"]
    assert ("task removed", f"task[2:{old_name}]") in kinds
    assert ("task added", "task[2:Brand New]") in kinds
    assert ("task added", f"task[{len(tasks)}:Tail]") in kinds


def test_diff_never_prints_differing_argument_values():
    tpl = _template()
    c = _client(tpl)
    _tasks(tpl)[0]["inputs"]["arguments"] = "-user bob -password hunter1"
    _tasks(c)[0]["inputs"]["arguments"] = "-user bob -password hunter2"
    out = read.diff_definition(FakeAdo(tpl, c), "PHR-XYZ", "PHR-ABC")
    assert any(d["kind"] == "input value differs" and d["path"].endswith("input[arguments]")
               for d in out["differences"])
    text = json.dumps(out)
    assert "hunter2" not in text and "hunter1" not in text


def test_show_masks_secret_looking_names_and_inputs():
    tpl = _template()
    tpl["variables"]["admin_password"] = {"value": "visible-pw-1"}
    tpl["variables"]["site_name"] = {"value": "keepme"}
    tpl["environments"][0]["variables"] = {"stage_token": {"value": "visible-tok-2"}}
    t0 = _tasks(tpl)[0]
    t0["inputs"]["db_pw"] = "visible-in-3"
    t0["inputs"]["arguments"] = "--server x -password hunter2"
    t0["inputs"]["note"] = "plain text"
    ado = FakeAdo(tpl)
    summ = read.show_definition(ado, "PHR-ABC")
    assert summ["variables"]["admin_password"] == "<masked>"
    assert summ["variables"]["site_name"] == "keepme"
    full = read.show_definition(ado, "PHR-ABC", full=True)
    text = json.dumps(full)
    for leak in ("visible-pw-1", "visible-tok-2", "visible-in-3", "hunter2", SECRET):
        assert leak not in text
    fd = full["definition"]
    assert fd["variables"]["site_name"]["value"] == "keepme"
    assert fd["environments"][0]["variables"]["stage_token"]["value"] == "<masked>"
    inputs = fd["environments"][0]["deployPhases"][0]["workflowTasks"][0]["inputs"]
    assert inputs["note"] == "plain text"
    assert inputs["db_pw"] == "<masked>" and inputs["arguments"] == "<masked>"


def test_diff_stage_and_phase_changes():
    tpl = _template()
    c = _client(tpl)
    removed = c["environments"].pop()            # last stage
    c["environments"][0]["deployPhases"].append(
        {**copy.deepcopy(c["environments"][0]["deployPhases"][0]), "name": "Extra"})
    c["environments"].append({**copy.deepcopy(removed), "name": "Deploy Extra", "rank": 9})
    out = read.diff_definition(FakeAdo(tpl, c), "PHR-XYZ", "PHR-ABC")
    kinds = {(d["path"], d["kind"]) for d in out["differences"]}
    assert (f"stage[{removed['name']}]", "stage missing in client") in kinds
    assert ("stage[Deploy Extra]", "stage extra in client") in kinds
    assert ("stage[Deploy DB]/phase[Extra]", "phase extra in client") in kinds


def test_diff_template_missing():
    tpl = _template()
    c = _client(tpl)
    with pytest.raises(ValueError, match="not found"):
        read.diff_definition(FakeAdo(c), "PHR-XYZ", "PHR-ABC")


def test_tools_register_and_names():
    import anyio
    from phr_devops.mcp_support import MCPServer
    from phr_devops.toolsets.release import tools

    server = MCPServer("t")
    tools.register(server)
    names = {t.name for t in anyio.run(server.list_tools)}
    assert {"release_list", "release_show", "release_diff"} <= names


def test_tool_wrappers_use_client_naming(monkeypatch):
    import anyio
    from phr_devops import mcp_support
    from phr_devops.mcp_support import MCPServer
    from phr_devops.toolsets.release import tools

    tpl = _template()
    fake = FakeAdo(tpl, _client(tpl))
    monkeypatch.setattr(tools, "get_ado", lambda s=None: fake)
    server = MCPServer("t")
    tools.register(server)

    async def call(name, args):
        return await server.call_tool(name, args)

    res = anyio.run(call, "release_diff", {"client": "xyz"})
    assert "identical" in json.dumps(res, default=str)
    res = anyio.run(call, "release_show", {"client": "abc"})
    assert "PHR-ABC" in json.dumps(res, default=str)
    assert SECRET not in json.dumps(res, default=str)
    assert mcp_support  # imported for monkeypatch clarity


def test_show_masks_db_password_and_connection_string():
    tpl = _template()
    tpl["variables"]["db_password"] = {"value": "plain-pw-9"}      # not isSecret
    tpl["variables"]["conn"] = {"value": "Server=x;Password=conn-pw-8;"}
    ado = FakeAdo(tpl)
    summ = read.show_definition(ado, "PHR-ABC")
    assert summ["variables"]["db_password"] == "<masked>"
    assert summ["variables"]["conn"] == "<masked>"
    full = read.show_definition(ado, "PHR-ABC", full=True)
    text = json.dumps(full)
    assert "plain-pw-9" not in text and "conn-pw-8" not in text
    assert full["definition"]["variables"]["db_password"]["value"] == "<masked>"
    assert full["definition"]["variables"]["conn"]["value"] == "<masked>"


def test_diff_still_compares_path_inputs():
    tpl = _template()
    c = _client(tpl)
    _tasks(tpl)[0]["inputs"]["scriptPath"] = "a.ps1"
    _tasks(c)[0]["inputs"]["scriptPath"] = "b.ps1"
    out = read.diff_definition(FakeAdo(tpl, c), "PHR-XYZ", "PHR-ABC")
    assert any(d["path"].endswith("input[scriptPath]") for d in out["differences"])


def test_list_capped_with_total_count():
    tpl = _template()
    defs = [{**copy.deepcopy(tpl), "id": i, "name": f"PHR-C{i:04d}"} for i in range(read.MAX_DEFINITIONS + 3)]
    out = read.list_definitions(FakeAdo(*defs))
    assert out["count"] == read.MAX_DEFINITIONS + 3
    assert len(out["definitions"]) == read.MAX_DEFINITIONS == 500
    assert out["truncated"] == {"shown": 500, "total": 503}
    assert "truncated" not in read.list_definitions(FakeAdo(tpl))


def test_diff_capped():
    tpl = _template()
    c = _client(tpl)
    for i in range(read.MAX_DIFFERENCES + 10):
        c["variables"][f"extra_{i:04d}"] = {"value": "v"}
    out = read.diff_definition(FakeAdo(tpl, c), "PHR-XYZ", "PHR-ABC")
    assert out["identical"] is False
    assert len(out["differences"]) == read.MAX_DIFFERENCES == 200
    assert out["truncated"] == {"shown": 200, "total": 210}


def test_diff_tolerates_missing_stage_and_phase_names():
    tpl = _template()
    c = _client(tpl)
    del c["environments"][0]["name"]
    del c["environments"][1]["deployPhases"][0]["name"]
    out = read.diff_definition(FakeAdo(tpl, c), "PHR-XYZ", "PHR-ABC")
    assert ("stage[?]", "stage extra in client") in {(d["path"], d["kind"]) for d in out["differences"]}
