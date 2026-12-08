"""Sync batches, sync-all with a canary, batch rollback, MCP batch tools and CLI (Phase 6 Task 9).

Fakes and tmp_path only: no network. The end-to-end tests use the stateful release FakeAdo
of test_release_plans and the real ``apply_batch`` (one worker: that fake is not thread-safe).
"""
import json
from concurrent.futures import wait

import anyio
import pytest

from phr_fleet import cli, server
from phr_fleet.core import backup
from phr_fleet.core.plans import Step, StepSet
from phr_fleet.core.settings import Settings
from phr_fleet.mcp_support import ToolError
from phr_fleet.toolsets.batch import apply as bapply
from phr_fleet.toolsets.batch import batches as bt
from phr_fleet.toolsets.batch import tools as batch_tools
from phr_fleet.toolsets.release import plans
from phr_fleet.toolsets.release import tools as release_tools
from test_release_plans import SECRET_VALUE, FakeAdo, _with_stage_secret, created

BATCH_TOOLS = ["batch_sheet_template", "batch_plan_from_sheet", "batch_show", "batch_plan_replace",
               "batch_plan_sync_all", "batch_plan_rollback"]


@pytest.fixture
def settings(tmp_path):
    return Settings(org="test-org", project="Test Project", release_template="PHR-ABC",
                    repo_template="PHR-ABC", home=tmp_path / "home")


@pytest.fixture
def ado():
    return FakeAdo()


def files(settings):
    return sorted(str(p.relative_to(settings.home)) for p in settings.home.rglob("*") if p.is_file()) \
        if settings.home.exists() else []


def tasks_of(ado, name):
    return [t["name"] for t in ado.find_release_definition(name)["environments"][0]
            ["deployPhases"][0]["workflowTasks"]]


def apply_all(settings, ado, batch):
    return bapply.apply_batch(settings, batch.id, f"{batch.id} {batch.count}", ado_factory=lambda: ado,
                              workers=1)


# ------------------------------------------------------------------ fake world for chunking
class ListAdo:
    """Only what sync-all reads before planning: the release definitions and the template."""

    def __init__(self, names):
        self.names = list(names)

    def list_release_definitions(self, search=None):
        return [{"id": i, "name": n} for i, n in enumerate(self.names, 1)]

    def find_release_definition(self, name):
        return {"id": 1, "name": "PHR-ABC", "revision": 1} if name.upper() == "PHR-ABC" else None


@pytest.fixture
def world(monkeypatch):
    """``collect_client_change`` returns one step per client unless quiet; ``fail`` refuses."""
    w = {"quiet": set(), "fail": {}, "calls": []}

    def change(ado, settings, inputs, *, sync, allow_stage_removal, allow_sync_loss):
        w["calls"].append((inputs["client"], sync, allow_stage_removal, allow_sync_loss))
        name = inputs["client"]
        if name in w["fail"]:
            raise ValueError(w["fail"][name])
        if name in w["quiet"]:
            return [StepSet([], unchanged=[name])]
        return [StepSet([Step("1", "ensure_release_synced", name, f"sync {name}", "perm", {"target": name})])]

    monkeypatch.setattr(bt, "collect_client_change", change)
    return w


PAT = "fake-pat-value-0123456789abcdef"
SEVEN = [f"PHR-C{i}" for i in range(7, 0, -1)]   # listed out of order on purpose


# ------------------------------------------------------------------ release_plan_sync -> batch
def test_plan_sync_makes_one_change_plan_per_client(ado, settings):
    created(ado, settings)
    created(ado, settings, "zzb")
    ado.add_template_task()
    batch, shown = plans.plan_sync(ado, settings, ["zztest", "PHR-ZZB", "zzb"])
    assert [e.client for e in batch.entries] == ["PHR-ZZTEST", "PHR-ZZB"]     # canonical, deduplicated
    assert batch.count == 2 and shown["count"] == 2 and shown["syncs"] == 2
    for e in batch.entries:
        assert e.action == "change"
        assert e.inputs == {"client": e.client, "action": "change", "sync": True,
                            "allow_stage_removal": False, "allow_sync_loss": False}
        plan = bt.load_entry_plan(settings, e)
        assert [(s.kind, s.target) for s in plan.steps] == [("ensure_release_synced", e.client)]
    assert not ado.puts


def test_plan_sync_refuses_the_whole_batch_and_saves_nothing(ado, settings):
    created(ado, settings)
    created(ado, settings, "zzb")
    _with_stage_secret(ado)
    ado.defs["PHR-ZZB"]["variableGroups"] = [9]
    before = files(settings)
    with pytest.raises(ValueError) as ei:
        plans.plan_sync(ado, settings, ["zzb", "zztest", "abc", "zzmissing"])
    msg = str(ei.value)
    assert "no batch was saved" in msg
    assert "PHR-ZZTEST" in msg and "stage_pw" in msg and "allow_sync_loss" in msg
    assert "PHR-ZZB" in msg and "release variable group 9" in msg
    assert "PHR-ABC" in msg and "PHR-ZZMISSING" in msg
    assert SECRET_VALUE not in msg
    assert files(settings) == before

    batch, _ = plans.plan_sync(ado, settings, ["zzb", "zztest"], allow_sync_loss=True)
    assert batch.count == 2 and all(e.inputs["allow_sync_loss"] for e in batch.entries)
    assert any("stage_pw" in w for w in batch.entries[1].warnings)
    assert SECRET_VALUE not in (settings.batches_dir / f"{batch.id}.json").read_text(encoding="utf-8")


def test_plan_sync_list_checks(ado, settings):
    with pytest.raises(ValueError, match="list"):
        plans.plan_sync(ado, settings, [])
    with pytest.raises(ValueError, match="Invalid client"):
        plans.plan_sync(ado, settings, ["bad name!"])
    small = Settings(org="test-org", project="Test Project", release_template="PHR-ABC",
                     repo_template="PHR-ABC", home=settings.home, batch_max=2)
    with pytest.raises(ValueError, match="at most 2"):
        plans.plan_sync(ado, small, ["a", "b", "c"])


def test_all_clients_param_removed(ado, settings):
    with pytest.raises(TypeError):
        plans.plan_sync(ado, settings, None, all_clients=True)
    tools = {t.name: t for t in anyio.run(server.build_server().list_tools)}
    props = tools["release_plan_sync"].input_schema["properties"]
    assert "all_clients" not in props and "clients" in tools["release_plan_sync"].input_schema["required"]


def test_sync_batch_replace_replans_the_client(ado, settings):
    created(ado, settings)
    batch, _ = plans.plan_sync(ado, settings, ["zztest"])
    assert batch.count == 0                                      # already in sync: a no-op entry
    ado.add_template_task()
    new, shown = bt.plan_batch_replace(ado, settings, batch.id, "zztest")
    assert new.supersedes == batch.id and new.count == 1 and shown["syncs"] == 1


# ------------------------------------------------------------------ sync-all
def test_sync_all_chunks_with_canary(world, tmp_path):
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-REPO",
                 home=tmp_path / "h", batch_max=3)
    names = SEVEN + ["PHR-ABC", "phr-abc", "PHR-REPO", "Other-Pipeline"]
    out = bt.plan_batch_sync_all(ListAdo(names), s, first_batch_size=1)
    assert out["refused"] == {}
    sizes = [len(bt.BatchStore(s.batches_dir).load(b["batch_id"]).entries) for b in out["batches"]]
    assert sizes == [1, 3, 3]
    assert [b["clients_first_last"] for b in out["batches"]] == [
        ["PHR-C1", "PHR-C1"], ["PHR-C2", "PHR-C4"], ["PHR-C5", "PHR-C7"]]
    assert [b["count"] for b in out["batches"]] == [1, 3, 3]
    assert sorted(c[0] for c in world["calls"]) == sorted(SEVEN)   # templates and non-PHR left out
    assert all(c[1] is True for c in world["calls"])

    out = bt.plan_batch_sync_all(ListAdo(SEVEN), s)
    assert [b["clients_first_last"] for b in out["batches"]] == [["PHR-C1", "PHR-C3"], ["PHR-C4", "PHR-C6"],
                                                               ["PHR-C7", "PHR-C7"]]
    out = bt.plan_batch_sync_all(ListAdo(SEVEN[-2:]), s, first_batch_size=3)   # capped to the total
    assert [b["clients_first_last"] for b in out["batches"]] == [["PHR-C1", "PHR-C2"]]


def test_sync_all_noop_client_is_kept_but_not_counted(world, tmp_path):
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "h")
    world["quiet"] = {"PHR-C2"}
    out = bt.plan_batch_sync_all(ListAdo(SEVEN[-3:]), s)
    [b] = out["batches"]
    batch = bt.BatchStore(s.batches_dir).load(b["batch_id"])
    assert [e.steps for e in batch.entries] == [1, 0, 1] and b["count"] == batch.count == 2


def test_sync_all_refused_client_blocks_only_its_chunk(world, tmp_path, monkeypatch):
    monkeypatch.setenv("ADO_PAT", PAT)
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                 home=tmp_path / "h", batch_max=3)
    world["fail"] = {"PHR-C3": f"PHR-C3: the sync would drop a secret; token {PAT}"}
    out = bt.plan_batch_sync_all(ListAdo(SEVEN), s, first_batch_size=1, allow_sync_loss=False)
    assert [b["clients_first_last"] for b in out["batches"]] == [["PHR-C1", "PHR-C1"], ["PHR-C5", "PHR-C7"]]
    assert set(out["refused"]) == {"PHR-C2", "PHR-C3", "PHR-C4"}
    assert "would drop a secret" in out["refused"]["PHR-C3"][0]
    assert "PHR-C3" in out["refused"]["PHR-C2"][0] and "not saved" in out["refused"]["PHR-C2"][0]
    assert PAT not in json.dumps(out)
    saved = {e.client for p in s.batches_dir.glob("B*.json") for e in bt.BatchStore(s.batches_dir).load(p.stem).entries}
    assert saved == {"PHR-C1", "PHR-C5", "PHR-C6", "PHR-C7"}
    entries = [bt.BatchStore(s.batches_dir).load(b["batch_id"]).entries for b in out["batches"]]
    plan_ids = {e.plan_id for es in entries for e in es}
    assert {p.stem for p in s.plans_dir.glob("*.json")} == plan_ids    # no plan of a refused chunk saved


def test_sync_all_argument_checks(world, tmp_path):
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                 home=tmp_path / "h", batch_max=3)
    for bad in (-1, True, "2"):
        with pytest.raises(ValueError, match="first_batch_size"):
            bt.plan_batch_sync_all(ListAdo(SEVEN), s, first_batch_size=bad)
    with pytest.raises(ValueError, match="first_batch_size"):
        bt.plan_batch_sync_all(ListAdo(SEVEN), s, first_batch_size=4)
    with pytest.raises(ValueError, match="no client release definitions"):
        bt.plan_batch_sync_all(ListAdo(["PHR-ABC"]), s)

    class NoTemplate(ListAdo):
        def find_release_definition(self, name):
            return None
    with pytest.raises(ValueError, match="release template"):
        bt.plan_batch_sync_all(NoTemplate(SEVEN), s)
    assert not s.home.exists()


def test_sync_all_non_canonical_definition_is_refused(ado, settings):
    created(ado, settings)
    ado.defs["PHR-ZzTest"] = ado.defs.pop("PHR-ZZTEST")
    ado.defs["PHR-ZzTest"]["name"] = "PHR-ZzTest"
    out = bt.plan_batch_sync_all(ado, settings)
    assert out["batches"] == [] and "rename" in out["refused"]["PHR-ZZTEST"][0]


# ------------------------------------------------------------------ rollback
def _sync_batch_applied(ado, settings, clients=("zztest", "zzb")):
    for c in clients:
        created(ado, settings, c)
    ado.add_template_task()
    batch, _ = plans.plan_sync(ado, settings, list(clients))
    out = apply_all(settings, ado, batch)
    assert out["ok"], out
    return batch, out


def test_batch_rollback_restores_changed_definitions(ado, settings):
    for c in ("zztest", "zzb"):
        created(ado, settings, c)
    before = {n: tasks_of(ado, n) for n in ("PHR-ZZTEST", "PHR-ZZB")}
    ado.add_template_task()
    batch, _ = plans.plan_sync(ado, settings, ["zztest", "zzb"])
    applied = apply_all(settings, ado, batch)
    assert applied["ok"] and all(len(c["backups"]) == 1 for c in applied["clients"])
    assert all("New template step" in tasks_of(ado, n) for n in before)

    rb, shown = bt.plan_batch_rollback(ado, settings, batch.id)
    assert rb.count == 2 and [e.action for e in rb.entries] == ["rollback", "rollback"]
    assert rb.source_name == f"rollback of {batch.id}" and rb.supersedes is None
    for e in rb.entries:
        [step] = bt.load_entry_plan(settings, e).steps
        assert step.kind == "ensure_release_restored" and step.target == e.client
        assert e.inputs["backup_file"] == step.params["backup_file"]
    out = apply_all(settings, ado, rb)
    assert out["ok"] and out["totals"]["done"] == 2, out
    assert {n: tasks_of(ado, n) for n in before} == before          # the pre-batch content is back
    again = apply_all(settings, ado, rb)
    assert again["totals"]["unchanged"] == 2                         # idempotent


def _result_file(settings, batch_id, stamp, clients):
    settings.batches_dir.mkdir(parents=True, exist_ok=True)
    path = settings.batches_dir / f"{batch_id}-result-{stamp}.json"
    path.write_text(json.dumps({"batch_id": batch_id, "clients": clients}), encoding="utf-8")
    return path


def _backup(settings, ado, name, stamp, rev):
    d = ado.find_release_definition(name)
    folder = settings.backup_dir / name
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stamp}_rev{rev}.json"
    path.write_text(json.dumps(d), encoding="utf-8")
    return path


def test_rollback_uses_the_oldest_backup_across_result_files(ado, settings):
    batch, _ = _sync_batch_applied(ado, settings, ("zztest",))
    [real] = backup.list_backups(settings.backup_dir, "PHR-ZZTEST")
    older = _backup(settings, ado, "PHR-ZZTEST", "20200101-000000", 1)
    newer = _backup(settings, ado, "PHR-ZZTEST", "20200101-000000", 10)    # same second, higher revision
    # the OLDER result file lists the newer backup, so the choice comes from the backup names
    _result_file(settings, batch.id, "19990101-000000", [{"client": "PHR-ZZTEST", "status": "done",
                                                          "backups": [str(newer)]}])
    _result_file(settings, batch.id, "29990101-000000", [{"client": "PHR-ZZTEST", "status": "done",
                                                          "backups": [str(older)]}])
    rb, _ = bt.plan_batch_rollback(ado, settings, batch.id)
    [e] = rb.entries
    assert e.inputs["backup_file"] == str(older.resolve())
    assert str(real) != e.inputs["backup_file"]


def test_rollback_orders_backups_by_revision_not_local_time(ado, settings):
    """Local time can step back (DST, clock fix): the revision decides, compared as a number."""
    batch, _ = _sync_batch_applied(ado, settings, ("zztest",))
    for f in settings.batches_dir.glob(f"{batch.id}-result-*.json"):
        f.unlink()                                   # only the two backups below are in play
    rev9 = _backup(settings, ado, "PHR-ZZTEST", "20200101-000002", 9)    # the later clock time
    rev10 = _backup(settings, ado, "PHR-ZZTEST", "20200101-000001", 10)
    _result_file(settings, batch.id, "29990101-000000", [{"client": "PHR-ZZTEST", "status": "done",
                                                          "backups": [str(rev10), str(rev9)]}])
    rb, _ = bt.plan_batch_rollback(ado, settings, batch.id)
    assert rb.entries[0].inputs["backup_file"] == str(rev9.resolve())


def test_interrupted_apply_still_records_backups_for_rollback(ado, settings, monkeypatch):
    """Ctrl-C after the running clients wrote their backup and PUT, before the main thread
    recorded them: the result file still lists their backups, so a resume (unchanged, no
    backups) does not hide them from the rollback."""
    for c in ("zztest", "zzb"):
        created(ado, settings, c)
    before = {n: tasks_of(ado, n) for n in ("PHR-ZZTEST", "PHR-ZZB")}
    ado.add_template_task()
    batch, _ = plans.plan_sync(ado, settings, ["zztest", "zzb"])
    real = bapply.as_completed

    def interrupted(fs):
        wait(list(fs))                               # every client did its backup and PUT
        raise KeyboardInterrupt
        yield
    monkeypatch.setattr(bapply, "as_completed", interrupted)
    with pytest.raises(KeyboardInterrupt):
        apply_all(settings, ado, batch)
    monkeypatch.setattr(bapply, "as_completed", real)
    first = {n: backup.list_backups(settings.backup_dir, n) for n in before}
    assert all(len(b) == 1 for b in first.values())

    resumed = apply_all(settings, ado, batch)
    assert resumed["totals"]["unchanged"] == 2 and all(c["backups"] == [] for c in resumed["clients"])
    rb, _ = bt.plan_batch_rollback(ado, settings, batch.id)
    assert {e.client: e.inputs["backup_file"] for e in rb.entries} == {
        n: str(b[0].resolve()) for n, b in first.items()}
    assert apply_all(settings, ado, rb)["ok"]
    assert {n: tasks_of(ado, n) for n in before} == before


def test_rollback_follows_superseded_batches(ado, settings):
    batch, _ = _sync_batch_applied(ado, settings, ("zztest",))
    newer, _ = bt.plan_batch_replace(ado, settings, batch.id, "zztest")
    rb, _ = bt.plan_batch_rollback(ado, settings, newer.id)        # newer was never applied itself
    assert [e.client for e in rb.entries] == ["PHR-ZZTEST"] and rb.count == 1


@pytest.mark.parametrize("where", ["outside", "other_client", "missing", "relative"])
def test_rollback_refuses_a_backup_path_outside_the_client_folder(ado, settings, tmp_path, where):
    batch, _ = _sync_batch_applied(ado, settings, ("zztest",))
    [real] = backup.list_backups(settings.backup_dir, "PHR-ZZTEST")
    if where == "outside":
        bad = tmp_path / "elsewhere" / real.name
        bad.parent.mkdir()
        bad.write_bytes(real.read_bytes())
    elif where == "other_client":
        bad = settings.backup_dir / "PHR-ZZB" / real.name
        bad.parent.mkdir()
        bad.write_bytes(real.read_bytes())
    elif where == "missing":
        bad = real.with_name("20200101-000000_rev1.json")
    else:
        bad = real.name
    _result_file(settings, batch.id, "29990101-000000", [{"client": "PHR-ZZTEST", "status": "done",
                                                          "backups": [str(bad)]}])
    before = files(settings)
    with pytest.raises(ValueError) as ei:
        bt.plan_batch_rollback(ado, settings, batch.id)
    assert "PHR-ZZTEST" in str(ei.value) and "no batch was saved" in str(ei.value)
    assert files(settings) == before


def test_rollback_refuses_a_client_not_in_the_batch(ado, settings):
    batch, _ = _sync_batch_applied(ado, settings, ("zztest",))
    created(ado, settings, "zzb")
    b = _backup(settings, ado, "PHR-ZZB", "20200101-000000", 1)
    _result_file(settings, batch.id, "29990101-000000", [{"client": "PHR-ZZB", "status": "done",
                                                          "backups": [str(b)]}])
    with pytest.raises(ValueError, match="PHR-ZZB"):
        bt.plan_batch_rollback(ado, settings, batch.id)


def test_rollback_with_no_backups_is_nothing_to_roll_back(ado, settings):
    created(ado, settings)
    batch, _ = plans.plan_sync(ado, settings, ["zztest"])               # no-op: nothing is written
    apply_all(settings, ado, batch)
    with pytest.raises(ValueError, match="nothing to roll back"):
        bt.plan_batch_rollback(ado, settings, batch.id)
    other, _ = plans.plan_sync(ado, settings, ["zztest"])               # never applied
    with pytest.raises(ValueError, match="nothing to roll back"):
        bt.plan_batch_rollback(ado, settings, other.id)


def test_rollback_notes_no_delete_and_no_secrets(ado, settings, monkeypatch):
    batch, applied = _sync_batch_applied(ado, settings, ("zztest",))
    # a batch that also onboarded a client: add an onboard entry and its "done" result line
    record = json.loads((settings.batches_dir / f"{batch.id}.json").read_text(encoding="utf-8"))
    onboard = dict(record["entries"][0], client="PHR-NEWCO", action="onboard")
    record["entries"].append(onboard)
    (settings.batches_dir / f"{batch.id}.json").write_text(json.dumps(record), encoding="utf-8")
    _result_file(settings, batch.id, "29990101-000000", [{"client": "PHR-NEWCO", "status": "done",
                                                          "backups": []}])
    rb, shown = bt.plan_batch_rollback(ado, settings, batch.id)
    notes = " ".join(rb.notes)
    assert "secret values are not restored" in notes.lower() and "set again in Azure DevOps" in notes
    assert "PHR-NEWCO" in notes and "not deleted" in notes
    for word in ("repo", "groups", "CI", "policies", "release"):
        assert word in notes
    assert [e.client for e in rb.entries] == ["PHR-ZZTEST"]
    assert shown["notes"] == rb.notes


@pytest.mark.parametrize("entry", [{"action": "members"}, {"action": "onboard", "inputs": {"members": ["a@x.com"]}}])
def test_rollback_notes_group_members_stay(ado, settings, entry):
    batch, _ = _sync_batch_applied(ado, settings, ("zztest",))
    record = json.loads((settings.batches_dir / f"{batch.id}.json").read_text(encoding="utf-8"))
    record["entries"].append(dict(record["entries"][0], client="PHR-NEWCO", **entry))
    (settings.batches_dir / f"{batch.id}.json").write_text(json.dumps(record), encoding="utf-8")
    rb, shown = bt.plan_batch_rollback(ado, settings, batch.id)
    note = "Rollback restores release definitions only: group members added by the batch stay."
    assert note in rb.notes and note in shown["notes"]
    plain, _ = _sync_batch_applied(ado, settings, ("zzb",))
    assert note not in bt.plan_batch_rollback(ado, settings, plain.id)[0].notes


def test_rollback_replace_replans_from_the_same_backup(ado, settings):
    batch, _ = _sync_batch_applied(ado, settings, ("zztest",))
    rb, _ = bt.plan_batch_rollback(ado, settings, batch.id)
    new, _ = bt.plan_batch_replace(ado, settings, rb.id, "zztest")
    assert new.entries[0].inputs == rb.entries[0].inputs and new.count == 1


# ------------------------------------------------------------------ MCP tools
def _call(srv, tool, args):
    async def go():
        return await srv.call_tool(tool, args)
    return anyio.run(go)


def _data(res):
    data = res.structured_content
    if data is None:
        data = json.loads(res.content[0].text)
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    return data


@pytest.fixture
def mcp(monkeypatch, ado, settings):
    monkeypatch.setenv("ADO_PAT", "dummy-pat-not-a-token-0123456789")
    monkeypatch.setenv("PHR_FLEET_HOME", str(settings.home))
    monkeypatch.setenv("ADO_ORG", settings.org)
    monkeypatch.setenv("ADO_PROJECT", settings.project)
    for mod in (batch_tools, release_tools):
        monkeypatch.setattr(mod, "get_ado", lambda s=None: ado)
    return server.build_server()


def test_batch_tools_registered_read_only():
    tools = {t.name: t for t in anyio.run(server.build_server().list_tools)}
    for name in BATCH_TOOLS:
        t = tools[name]
        assert t.annotations.read_only_hint is True and t.annotations.destructive_hint is not True, name
        assert "changes nothing" in (t.description or ""), name
    for name in BATCH_TOOLS[1:] + ["release_plan_sync"]:
        assert '"<batch id> <count>"' in tools[name].description, name
        assert "never fill" in tools[name].description.lower(), name
    assert "local" in tools["batch_sheet_template"].description
    assert "phr_fleet.toolsets.batch.tools" in server.TOOLSET_MODULES
    for name in BATCH_TOOLS:
        assert name in server.INSTRUCTIONS, name


def test_release_plan_sync_list_returns_batch(mcp, ado, settings):
    created(ado, settings)
    ado.add_template_task()
    out = _data(_call(mcp, "release_plan_sync", {"clients": ["zztest"]}))
    assert bt.BATCH_ID_RE.fullmatch(out["batch_id"]) and out["count"] == 1
    assert out["confirm_format"] == "<batch id> <count>" and "apply" in out["next"]
    assert f"{out['batch_id']} {out['count']}" not in json.dumps(out)    # never pre-filled
    with pytest.raises(ToolError):
        _call(mcp, "release_plan_sync", {"all_clients": True})


def test_mcp_batch_tools_end_to_end(mcp, ado, settings, tmp_path):
    for c in ("zztest", "zzb"):
        created(ado, settings, c)
    ado.add_template_task()
    out = _data(_call(mcp, "batch_plan_sync_all", {"first_batch_size": 1}))
    assert [b["clients_first_last"] for b in out["batches"]] == [["PHR-ZZB", "PHR-ZZB"],
                                                               ["PHR-ZZTEST", "PHR-ZZTEST"]]
    assert out["refused"] == {} and "next" in out
    first = out["batches"][0]["batch_id"]
    shown = _data(_call(mcp, "batch_show", {"batch_id": first}))
    assert shown["batch_id"] == first and shown["count"] == 1
    assert f"{first} 1" not in json.dumps(shown)
    replaced = _data(_call(mcp, "batch_plan_replace", {"batch_id": first, "client": "zzb"}))
    assert replaced["supersedes"] == first

    batch = bt.BatchStore(settings.batches_dir).load(first)
    apply_all(settings, ado, batch)
    rb = _data(_call(mcp, "batch_plan_rollback", {"batch_id": first}))
    assert rb["count"] == 1 and any("not restored" in n for n in rb["notes"])
    assert f"{rb['batch_id']} 1" not in json.dumps(rb)
    with pytest.raises(ToolError, match="Invalid batch id"):
        _call(mcp, "batch_show", {"batch_id": "nope"})


def test_mcp_sheet_tools(mcp, settings, tmp_path, monkeypatch):
    monkeypatch.delenv("ADO_PAT")                      # writing a template needs no Azure DevOps
    target = tmp_path / "out" / "clients.xlsx"
    out = _data(_call(mcp, "batch_sheet_template", {"path": str(target)}))
    assert target.is_file() and out["path"] == str(target.resolve())
    with pytest.raises(ToolError, match="already exists"):
        _call(mcp, "batch_sheet_template", {"path": str(target)})
    with pytest.raises(ToolError, match=".xlsx"):
        _call(mcp, "batch_sheet_template", {"path": str(tmp_path / "x.csv")})
    with pytest.raises(ToolError, match="full path"):
        _call(mcp, "batch_sheet_template", {"path": "relative.xlsx"})
    with pytest.raises(ToolError, match="not found"):
        _call(mcp, "batch_plan_from_sheet", {"path": str(tmp_path / "missing.xlsx")})


def test_mcp_sheet_plan_uses_the_sheet(mcp, settings, tmp_path, monkeypatch):
    seen = {}

    def fake(ado, s, path):
        seen["path"] = path
        return None, {"batch_id": "B20261207-093000-d4e5f6", "count": 2, "confirm_format": "<batch id> <count>"}
    monkeypatch.setattr(batch_tools.batches, "plan_batch_from_sheet", fake)
    sheet = tmp_path / "s.xlsx"
    sheet.write_bytes(b"x")
    out = _data(_call(mcp, "batch_plan_from_sheet", {"path": str(sheet)}))
    assert seen["path"] == sheet.resolve() and out["count"] == 2 and "B20261207-093000-d4e5f6" in out["next"]


# ------------------------------------------------------------------ CLI
@pytest.fixture
def cli_env(monkeypatch, settings, ado):
    monkeypatch.setenv("PHR_FLEET_HOME", str(settings.home))
    monkeypatch.setenv("ADO_ORG", settings.org)
    monkeypatch.setenv("ADO_PROJECT", settings.project)
    monkeypatch.setenv("ADO_PAT", "dummy-pat-not-a-token-0123456789")
    monkeypatch.setattr(cli, "_client", lambda s: ado)
    return ado


def test_cli_parser_has_the_batch_commands():
    parser = cli.build_parser()
    for argv in (["batch-plan", "s.xlsx"], ["batch-show", "B1"], ["batch-replace", "B1", "RIL"],
                 ["sync-all", "--first", "2", "--allow-stage-removal", "--allow-sync-loss"],
                 ["batch-rollback", "B1"], ["sheet-template", "t.xlsx"]):
        parser.parse_args(argv)
    with pytest.raises(SystemExit):
        parser.parse_args(["sync", "PHR-X"])


def test_cli_sync_all_show_rollback(cli_env, settings, capsys):
    ado = cli_env
    for c in ("zztest", "zzb"):
        created(ado, settings, c)
    ado.add_template_task()
    assert cli.main(["sync-all", "--first", "1"]) == 0
    text = capsys.readouterr().out
    ids = [b.stem for b in settings.batches_dir.glob("B*.json")]
    assert len(ids) == 2 and all(i in text for i in ids) and "phr-fleet apply" in text
    first = next(i for i in ids if bt.BatchStore(settings.batches_dir).load(i).entries[0].client == "PHR-ZZB")
    assert cli.main(["batch-show", first]) == 0
    shown = capsys.readouterr().out
    assert "PHR-ZZB" in shown and f"{first} 1" not in shown
    assert cli.main(["batch-replace", first, "zzb"]) == 0
    assert "Supersedes" in capsys.readouterr().out
    assert cli.main(["batch-rollback", first]) == 1                  # never applied
    assert "nothing to roll back" in capsys.readouterr().err
    apply_all(settings, ado, bt.BatchStore(settings.batches_dir).load(first))
    assert cli.main(["batch-rollback", first]) == 0
    assert "rollback of" in capsys.readouterr().out


def test_cli_sheet_template_and_batch_plan(cli_env, settings, tmp_path, capsys, monkeypatch):
    target = tmp_path / "t.xlsx"
    assert cli.main(["sheet-template", str(target)]) == 0 and target.is_file()
    assert cli.main(["sheet-template", str(target)]) == 1
    assert "already exists" in capsys.readouterr().err
    monkeypatch.setattr(cli.batches, "plan_batch_from_sheet",
                        lambda ado, s, p: (_ for _ in ()).throw(ValueError("The sheet has errors; no batch was saved")))
    assert cli.main(["batch-plan", str(target)]) == 1
    assert "no batch was saved" in capsys.readouterr().err


def test_cli_batch_plan_missing_sheet_is_an_error_not_a_traceback(cli_env, tmp_path, capsys):
    assert cli.main(["batch-plan", str(tmp_path / "missing.xlsx")]) == 1
    assert "not found" in capsys.readouterr().err
    blocker = tmp_path / "a-file"
    blocker.write_text("x", encoding="utf-8")
    assert cli.main(["sheet-template", str(blocker / "t.xlsx")]) == 1     # its folder is a file: OSError
    assert "error:" in capsys.readouterr().err


# ------------------------------------------------------------------ final review M-1
BAD_ID = "B20261207-093000-d4e5f6"


def _malformed(settings):
    settings.batches_dir.mkdir(parents=True, exist_ok=True)
    (settings.batches_dir / f"{BAD_ID}.json").write_text('{"id": "%s"}' % BAD_ID, encoding="utf-8")


def test_mcp_malformed_batch_record_is_named(mcp, settings):
    _malformed(settings)
    with pytest.raises(ToolError) as ei:
        _call(mcp, "batch_show", {"batch_id": BAD_ID})
    assert f"batch record {BAD_ID} is malformed" in str(ei.value)
    assert "Unexpected response shape" not in str(ei.value)


def test_cli_malformed_batch_record_is_an_error_not_a_traceback(cli_env, settings, capsys):
    _malformed(settings)
    for argv in (["batch-show", BAD_ID], ["batch-replace", BAD_ID, "zzb"], ["batch-rollback", BAD_ID],
                 ["apply", BAD_ID]):
        assert cli.main(argv) == 1, argv
        assert "malformed" in capsys.readouterr().err, argv


def _locked(*a, **k):
    raise PermissionError(13, "Permission denied", "clients.xlsx")


@pytest.mark.parametrize("argv,target", [
    (["batch-plan", "{sheet}"], "plan_batch_from_sheet"),
    (["batch-show", BAD_ID], "batch_show"),
    (["batch-replace", BAD_ID, "zzb"], "plan_batch_replace"),
    (["sync-all"], "plan_batch_sync_all"),
    (["batch-rollback", BAD_ID], "plan_batch_rollback"),
])
def test_cli_batch_commands_turn_oserror_into_an_error(cli_env, tmp_path, capsys, monkeypatch, argv, target):
    sheet = tmp_path / "clients.xlsx"
    sheet.write_bytes(b"x")
    monkeypatch.setattr(cli.batches, target, _locked)
    assert cli.main([a.replace("{sheet}", str(sheet)) for a in argv]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error:") and "Permission denied" in err


def test_cli_sheet_template_oserror_is_an_error(cli_env, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "write_template", _locked)
    assert cli.main(["sheet-template", str(tmp_path / "t.xlsx")]) == 1
    assert "Permission denied" in capsys.readouterr().err


def test_cli_batch_apply_oserror_is_an_error(cli_env, settings, capsys, monkeypatch):
    for c in ("zztest",):
        created(cli_env, settings, c)
    cli_env.add_template_task()
    batch, _ = bt.plan_batch_sync(cli_env, settings, ["zztest"])
    monkeypatch.setattr(cli, "apply_batch", lambda *a, **k: (_ for _ in ()).throw(OSError(28, "No space left")))
    assert cli.main(["apply", batch.id, "--confirm", f"{batch.id} 1"]) == 1
    assert "No space left" in capsys.readouterr().err


# ------------------------------------------------------------------ final review I-1: caps over MCP
def test_mcp_batch_review_lists_are_capped(mcp, monkeypatch):
    big = {"batch_id": BAD_ID, "count": 300, "changing": [f"PHR-C{i}" for i in range(300)],
           "warnings": {"PHR-C1": [f"w{i}" for i in range(300)]}, "confirm_format": "<batch id> <count>"}
    monkeypatch.setattr(batch_tools.batches, "batch_show", lambda s, b: dict(big))
    monkeypatch.setattr(batch_tools.batches, "plan_batch_replace", lambda *a: (None, dict(big)))
    monkeypatch.setattr(batch_tools.batches, "plan_batch_rollback", lambda *a: (None, dict(big)))
    monkeypatch.setattr(plans, "plan_sync", lambda *a, **k: (None, dict(big)))
    for tool, args in (("batch_show", {"batch_id": BAD_ID}),
                       ("batch_plan_replace", {"batch_id": BAD_ID, "client": "zzb"}),
                       ("batch_plan_rollback", {"batch_id": BAD_ID}),
                       ("release_plan_sync", {"clients": ["zzb"]})):
        out = _data(_call(mcp, tool, args))
        assert len(out["changing"]) == 200 and len(out["warnings"]["PHR-C1"]) == 200, tool
        assert out["truncated"] == {"changing": 300, "warnings.PHR-C1": 300}, tool


# ------------------------------------------------------------------ final review M-5, M-6, M-7
def test_mcp_sync_all_refused_is_capped(mcp, monkeypatch):
    refused = {f"PHR-C{i:03d}": [f"reason {i}"] for i in range(70)}
    monkeypatch.setattr(batch_tools.batches, "plan_batch_sync_all", lambda *a, **k: {
        "batches": [], "refused": dict(refused), "clients": 70, "confirm_format": "<batch id> <count>"})
    out = _data(_call(mcp, "batch_plan_sync_all", {}))
    assert list(out["refused"]) == [f"PHR-C{i:03d}" for i in range(50)]
    assert out["refused_more"] == 20


def test_rollback_of_an_onboard_only_batch_names_the_onboarded_clients(ado, settings):
    batch, _ = _sync_batch_applied(ado, settings, ("zztest",))
    record = json.loads((settings.batches_dir / f"{batch.id}.json").read_text(encoding="utf-8"))
    record["entries"] = [dict(record["entries"][0], client=c, action="onboard") for c in ("PHR-NEWA", "PHR-NEWB")]
    (settings.batches_dir / f"{batch.id}.json").write_text(json.dumps(record), encoding="utf-8")
    for p in settings.batches_dir.glob(f"{batch.id}-result-*.json"):
        p.unlink()
    _result_file(settings, batch.id, "29990101-000000", [{"client": "PHR-NEWA", "status": "done", "backups": []},
                                                         {"client": "PHR-NEWB", "status": "failed", "backups": []}])
    with pytest.raises(ValueError) as ei:
        bt.plan_batch_rollback(ado, settings, batch.id)
    msg = str(ei.value)
    assert "nothing to roll back" in msg and "PHR-NEWA" in msg and "PHR-NEWB" in msg and "not deleted" in msg
    for word in ("repo", "groups", "CI", "policies", "release"):
        assert word in msg, word


def test_sync_all_lists_a_lowercase_definition_as_non_canonical(world, tmp_path):
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                 home=tmp_path / "h", batch_max=3)
    out = bt.plan_batch_sync_all(ListAdo(["PHR-C1", "phr-low", "PHR-C2"]), s)
    assert "PHR-LOW" in out["refused"] and "rename" in out["refused"]["PHR-LOW"][0].lower()
    assert "phr-low" in out["refused"]["PHR-LOW"][0]
    assert out["batches"] == [] and out["clients"] == 3


# ------------------------------------------------------------------ final review: rollback holds no secret value
def test_rollback_batch_and_its_plans_hold_no_secret_value(ado, settings):
    created(ado, settings)
    _with_stage_secret(ado)                         # the live definition (and so its backup) has a value
    ado.add_template_task()
    batch, _ = plans.plan_sync(ado, settings, ["zztest"], allow_sync_loss=True)
    assert apply_all(settings, ado, batch)["ok"]
    [backup_file] = backup.list_backups(settings.backup_dir, "PHR-ZZTEST")
    assert SECRET_VALUE in backup_file.read_text(encoding="utf-8")   # the fake returns it: a real test
    rb, shown = bt.plan_batch_rollback(ado, settings, batch.id)
    record = (settings.batches_dir / f"{rb.id}.json").read_text(encoding="utf-8")
    assert SECRET_VALUE not in record and SECRET_VALUE not in json.dumps(shown)
    for e in rb.entries:
        assert SECRET_VALUE not in (settings.plans_dir / f"{e.plan_id}.json").read_text(encoding="utf-8")
    assert SECRET_VALUE not in (settings.batches_dir / f"{rb.id}-review.txt").read_text(encoding="utf-8")


# ------------------------------------------------------------------ final review I-5 over MCP
def test_mcp_batch_refusal_lists_every_client(mcp, monkeypatch, tmp_path):
    refused = {f"PHR-C{i:02d}": [f"PHR-C{i:02d}: has no release definition: use action onboard"] for i in range(12)}
    err = bt._refuse_clients(refused, {c: n for n, c in enumerate(refused, 2)})
    sheet = tmp_path / "s.xlsx"
    sheet.write_bytes(b"x")
    monkeypatch.setattr(batch_tools.batches, "plan_batch_from_sheet", lambda *a: (_ for _ in ()).throw(err))
    monkeypatch.setattr(batch_tools.batches, "plan_batch_rollback", lambda *a: (_ for _ in ()).throw(err))
    monkeypatch.setattr(plans, "plan_sync", lambda *a, **k: (_ for _ in ()).throw(err))
    for tool, args in (("batch_plan_from_sheet", {"path": str(sheet)}),
                       ("batch_plan_rollback", {"batch_id": BAD_ID}),
                       ("release_plan_sync", {"clients": ["zzb"]})):
        with pytest.raises(ToolError) as ei:
            _call(mcp, tool, args)
        assert "Clients row 13: PHR-C11" in str(ei.value), tool
