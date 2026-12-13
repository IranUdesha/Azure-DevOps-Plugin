"""Release plans and ensurers on the core plan engine, against a stateful fake ADO (no network)."""
import json
from pathlib import Path

import pytest

from phr_fleet.core import backup
from phr_fleet.core.ado import AdoError, RevisionConflict
from phr_fleet.core.plans import PlanStore
from phr_fleet.core.settings import Settings
from phr_fleet.toolsets.batch import apply as bapply
from phr_fleet.toolsets.batch.batches import load_entry_plan
from phr_fleet.toolsets.release import plans

FIXTURE = Path(__file__).parent / "fixtures" / "PHR-ABC.json"
SECRET_VALUE = "Sup3r-S3cret-Value-42"
PERMISSION = "Release Management: Edit release pipeline"
PROJECT_ID = "cca706a2-6c9d-4d09-ba3b-63aa85ce4972"


class FakeAdo:
    """Stateful fake that behaves like Azure DevOps on writes: case-insensitive names,
    PUT by body id, revisions, 409 on a stale PUT, server-assigned sub-object ids and
    expanded approver identities."""

    def __init__(self):
        self.defs = {"PHR-ABC": json.loads(FIXTURE.read_text(encoding="utf-8-sig"))}
        self.puts, self.posts = [], []
        self.next_id = 77
        self.next_sub = 5000
        self.backup_dir = None          # set by tests that check backup-before-PUT
        self.backups_at_put = []
        self.build_defs = None          # None: every CI name exists; a dict (name -> id) once a test opts in
        self.org_api = "https://dev.azure.com/test-org/_apis"
        self.project = "Test Project"

    def _key(self, name):
        return next((k for k in self.defs if k.lower() == name.lower()), None)

    def _sub(self):
        self.next_sub += 1
        return self.next_sub

    def _server_side(self, d):
        for e in d.get("environments") or []:
            if not e.get("id"):
                e["id"] = self._sub()
            if isinstance(e.get("deployStep"), dict) and not e["deployStep"].get("id"):
                e["deployStep"]["id"] = self._sub()
            for key in ("preDeploymentGates", "postDeploymentGates"):
                if isinstance(e.get(key), dict) and not e[key].get("id"):
                    e[key]["id"] = self._sub()
            for key in ("preDeployApprovals", "postDeployApprovals"):
                for a in (e.get(key) or {}).get("approvals") or []:
                    if not a.get("id"):
                        a["id"] = self._sub()
                    ap = a.get("approver")
                    if isinstance(ap, dict) and ap.get("id"):
                        a["approver"] = {"id": ap["id"], "displayName": "User " + ap["id"],
                                         "uniqueName": ap["id"].removeprefix("id-")}
        return d

    def find_release_definition(self, name):
        k = self._key(name)
        return json.loads(json.dumps(self.defs[k])) if k else None

    def list_release_definitions(self, search=None):
        return [{"id": d.get("id"), "name": d["name"], "path": d.get("path")} for d in self.defs.values()]

    def get_build_definition(self, name):
        if self.build_defs is None:
            return {"id": 600 + len(name), "name": name, "project": {"id": PROJECT_ID}}
        k = next((k for k in self.build_defs if k.lower() == name.lower()), None)
        if k is None:
            raise AdoError(404, f"Expected exactly one CI build definition named {name!r}, found 0")
        return {"id": self.build_defs[k], "name": k, "project": {"id": PROJECT_ID}}

    def get_json(self, url, params=None):
        if url.startswith(f"{self.org_api}/projects/"):
            return {"id": PROJECT_ID, "name": self.project}
        raise AdoError(404, f"unexpected GET {url}")

    def get_deployment_group(self, name):
        return {"id": 470}

    def resolve_identity(self, email):
        return "id-" + email

    def create_release_definition(self, body):
        self.posts.append(body)
        body = json.loads(json.dumps(body))
        body.update(id=self.next_id, revision=1)
        self.next_id += 1
        self.defs[body["name"]] = self._server_side(body)
        return json.loads(json.dumps(body))

    def update_release_definition(self, body):
        if body.get("id") is None:
            raise AdoError(400, "PUT without a definition id")
        k = next((k for k, d in self.defs.items() if d.get("id") == body["id"]), None)
        if k is None:
            raise AdoError(404, f"no definition with id {body['id']}")
        if self.defs[k]["revision"] != body["revision"]:
            raise RevisionConflict(409, "revision conflict")
        if self.backup_dir is not None:
            self.backups_at_put.append(list(backup.list_backups(self.backup_dir, body["name"])))
        self.puts.append(body)
        body = self._server_side(json.loads(json.dumps(body)))
        body["revision"] += 1
        del self.defs[k]
        self.defs[body["name"]] = body
        return json.loads(json.dumps(body))

    # test helpers -------------------------------------------------------
    def add_build_definition(self, name, id):
        """An earlier step (or someone) creates a CI build definition."""
        self.build_defs = dict(self.build_defs or {})
        self.build_defs[name] = id

    def bump(self, name, **changes):
        """Someone else edits the definition in Azure DevOps."""
        d = self.defs[self._key(name)]
        d["revision"] += 1
        d.update(changes)

    def add_template_task(self):
        tpl = self.defs["PHR-ABC"]
        phase = tpl["environments"][0]["deployPhases"][0]
        task = json.loads(json.dumps(phase["workflowTasks"][0]))
        task["name"] = "New template step"
        task["taskId"] = "00000000-0000-0000-0000-00000000beef"
        phase["workflowTasks"].append(task)
        tpl["revision"] += 1


VARS = {"client_name": "zztest", "site_name": "zztest.peopleshr.com", "port": 4010,
        "db_name": "PHR_ZZTEST_PROD", "db_server_name": "zz-db01", "db_server_ip": "10.0.0.5", "dab_server_name": "zz-dab01",
        "web_server_name": "zz-web01", "job_server_name": "zz-job01"}


def inputs(client="zztest", **kw):
    d = {"client": client, "secrets": ["db_user_pw", "dab_db_user_pw", "api_key"],
         "trigger_branch": "main", "variables": dict(VARS), "deployment_group": 480}
    d.update(kw)
    return d


@pytest.fixture
def settings(tmp_path):
    return Settings(org="test-org", project="Test Project", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "home")


@pytest.fixture
def ado():
    return FakeAdo()


def created(ado, settings, client="zztest", **kw):
    """Create a client through a plan + apply; return the stored definition."""
    _plan, res = plans.plan_create(ado, settings, inputs(client, **kw))
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert [r["status"] for r in out] == ["changed"], out
    return ado.find_release_definition(f"PHR-{client.upper()}")


def plan_file(settings, plan_id):
    return (settings.plans_dir / f"{plan_id}.json").read_text(encoding="utf-8")


def sync(ado, settings, client="zztest", **kw):
    """A one-client sync. ``plan_sync`` makes a batch (Phase 6); this returns the entry's
    saved change plan (applied like any plan) and the batch entry (warnings, steps)."""
    batch, _shown = plans.plan_sync(ado, settings, [client], **kw)
    [entry] = batch.entries
    return load_entry_plan(settings, entry), entry


# ------------------------------------------------------------------ body_hash
def test_body_hash_is_stable_and_ignores_secret_values():
    a = {"name": "PHR-X", "revision": 3, "variables": {"pw": {"value": "one", "isSecret": True},
                                                       "port": {"value": "1"}}}
    b = json.loads(json.dumps(a))
    b["variables"]["pw"]["value"] = "two"
    b["revision"] = 9
    assert plans.body_hash(a) == plans.body_hash(b)
    assert len(plans.body_hash(a)) == 64
    b["variables"]["port"]["value"] = "2"
    assert plans.body_hash(a) != plans.body_hash(b)


def test_kinds():
    assert plans.KINDS == ("ensure_release_created", "ensure_release_synced",
                           "ensure_release_updated", "ensure_release_restored")
    reg = plans.registry(Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC"))
    assert set(reg) == set(plans.KINDS)


# --------------------------------------------------------------------- create
def test_plan_create_saves_plan_and_changes_nothing(ado, settings):
    plan, res = plans.plan_create(ado, settings, inputs())
    assert not ado.posts and not ado.puts
    assert res["plan_id"] == plan.id and res["route"] == "local"
    assert res["title"] == plan.title == "Release create: 1 client(s)"
    assert plan.route == "local" and plan.route_reason == "pipeline route arrives in Phase 7"
    assert res["unchanged"] == [] and res["step_errors"] == {}
    assert any("EMPTY" in w for w in res["warnings"]["PHR-ZZTEST"])
    [step] = plan.steps
    assert (step.id, step.kind, step.target, step.permission) == (
        "1", "ensure_release_created", "PHR-ZZTEST", PERMISSION)
    assert set(step.params) == {"client", "target", "org", "project", "release_template", "inputs",
                                "release_template_revision", "body_hash", "ci_pending"}
    assert step.params["ci_pending"] is False
    assert (step.params["org"], step.params["project"], step.params["release_template"]) == (
        "test-org", "Test Project", "PHR-ABC")
    assert step.params["release_template_revision"] == 140
    assert len(step.summary) <= 300 and step.summary.startswith("create PHR-ZZTEST")
    assert res["steps"] == [{"id": "1", "kind": "ensure_release_created", "target": "PHR-ZZTEST",
                             "summary": step.summary}]
    assert PlanStore(settings.plans_dir).load(plan.id).to_dict() == plan.to_dict()


def test_create_apply_then_rerun_is_unchanged(ado, settings):
    _plan, res = plans.plan_create(ado, settings, inputs())
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "changed"
    assert out[0]["result"]["id"] == 77 and out[0]["result"]["revision"] == 1
    assert out[0]["result"]["backup"] is None
    assert len(ado.posts) == 1
    again = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert [r["status"] for r in again] == ["unchanged"] and len(ado.posts) == 1
    assert again[0]["detail"] == "exists; not created by this apply"
    audit = list(settings.audit_dir.glob("audit-*.jsonl"))
    assert audit and len(audit[0].read_text(encoding="utf-8").splitlines()) == 2


def test_plan_create_refuses_existing_definition(ado, settings):
    created(ado, settings)
    with pytest.raises(ValueError, match="already exists"):
        plans.plan_create(ado, settings, inputs())


def test_plan_create_for_a_template_is_a_plan_error_and_not_saved(ado, settings):
    with pytest.raises(ValueError, match="release template"):
        plans.plan_create(ado, settings, inputs("abc"))
    assert not settings.plans_dir.exists() or not list(settings.plans_dir.glob("*.json"))


def test_template_is_never_writable(ado, tmp_path):
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "h")
    with pytest.raises(ValueError, match="never a write target"):
        plans.plan_update(ado, s, {"client": "abc", "variables": {"port": 1}})


def test_plan_create_rejects_credential_like_variable_values(ado, settings):
    bad = dict(VARS, Alert_Path="-password hunter2")
    with pytest.raises(ValueError, match="secrets"):
        plans.plan_create(ado, settings, inputs(variables=bad))


def test_plan_create_rejects_unknown_input_keys(ado, settings):
    with pytest.raises(ValueError, match="unknown"):
        plans.plan_create(ado, settings, inputs(colour="blue"))


# ----------------------------------------------------------------------- sync
def test_sync_plan_apply_backup_before_put_and_rerun_unchanged(ado, settings):
    created(ado, settings)
    ado.add_template_task()
    plan, entry = sync(ado, settings)
    [step] = plan.steps
    assert step.kind == "ensure_release_synced" and step.target == "PHR-ZZTEST"
    assert set(step.params) == {"client", "target", "org", "project", "release_template", "inputs", "allow_stage_removal",
                                "release_template_revision", "target_revision", "body_hash", "changes"}
    assert step.params["changes"] == ["stage Deploy DB: task New template step added"]
    assert step.params["release_template_revision"] == 141 and step.params["target_revision"] == 1
    assert "task New template step added" in step.summary and "1 change" in step.summary
    assert plan.title == "Change client: PHR-ZZTEST" and entry.steps == 1
    assert not ado.puts

    ado.backup_dir = settings.backup_dir
    out = plans.apply_plan_id(ado, settings, plan.id)
    assert out[0]["status"] == "changed", out
    assert ado.backups_at_put == [[Path(out[0]["result"]["backup"])]]   # backup existed at PUT time
    assert out[0]["result"]["revision"] == 2

    again = plans.apply_plan_id(ado, settings, plan.id)
    assert [r["status"] for r in again] == ["unchanged"] and len(ado.puts) == 1
    plan2, entry2 = sync(ado, settings, "PHR-ZZTEST")
    assert plan2.steps == [] and entry2.steps == 0 and entry2.summary == "unchanged"


def test_sync_keeps_client_branch_and_ci_definition(ado, settings):
    created(ado, settings, trigger_branch="release/v2", ci_definition="ZZTEST-CI")
    ado.add_template_task()
    plan, _entry = sync(ado, settings)
    assert plan.steps[0].params["inputs"] == {
        "client": "PHR-ZZTEST", "ci_definition": "ZZTEST-CI", "trigger_branch": "release/v2",
        "secrets": ["api_key", "dab_db_user_pw", "db_user_pw"]}
    plans.apply_plan_id(ado, settings, plan.id)
    d = ado.find_release_definition("PHR-ZZTEST")
    prim = next(a for a in d["artifacts"] if a["isPrimary"])
    assert prim["definitionReference"]["definition"]["name"] == "ZZTEST-CI"
    assert {c["sourceBranch"] for t in d["triggers"] for c in t["triggerConditions"]} == {"release/v2"}
    # secrets the client converted at create stay secret after a sync
    assert all(d["variables"][k].get("isSecret") for k in ("api_key", "dab_db_user_pw", "db_user_pw"))


def test_sync_write_guard_refuses_the_batch(ado, settings, tmp_path):
    with pytest.raises(ValueError, match="release template") as ei:
        plans.plan_sync(ado, settings, ["abc"])
    assert "PHR-ABC" in str(ei.value) and "no batch was saved" in str(ei.value)
    assert not settings.batches_dir.exists() and not settings.plans_dir.exists()


def test_sync_missing_client_refuses_the_batch(ado, settings):
    with pytest.raises(ValueError, match="PHR-ZZTEST has no release definition"):
        plans.plan_sync(ado, settings, ["zztest"])


def test_sync_refuses_a_non_canonical_name(ado, settings):
    d = created(ado, settings)
    ado.defs["PHR-ZzTest"] = ado.defs.pop("PHR-ZZTEST")
    ado.defs["PHR-ZzTest"]["name"] = "PHR-ZzTest"
    with pytest.raises(ValueError, match="rename"):
        plans.plan_sync(ado, settings, ["zztest"])
    assert d["id"] == ado.defs["PHR-ZzTest"]["id"] and not ado.puts


def test_sync_needs_a_list_of_clients(ado, settings):
    with pytest.raises(ValueError):
        plans.plan_sync(ado, settings, None)
    with pytest.raises(ValueError):
        plans.plan_sync(ado, settings, [])
    with pytest.raises(TypeError):                           # all_clients is gone: batch_plan_sync_all
        plans.plan_sync(ado, settings, ["zztest"], all_clients=True)


def test_sync_all_excludes_the_template_and_non_phr(ado, tmp_path):
    from phr_fleet.toolsets.batch.batches import BatchStore, plan_batch_sync_all
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "h")
    created(ado, s)
    created(ado, s, "zzb")
    ado.defs["Other-Pipeline"] = {"id": 5, "name": "Other-Pipeline", "revision": 1}
    ado.add_template_task()
    out = plan_batch_sync_all(ado, s)
    assert out["refused"] == {} and out["clients"] == 2
    [b] = out["batches"]
    batch = BatchStore(s.batches_dir).load(b["batch_id"])
    assert [e.client for e in batch.entries] == ["PHR-ZZB", "PHR-ZZTEST"] and batch.count == 2
    assert b["clients_first_last"] == ["PHR-ZZB", "PHR-ZZTEST"]


def test_bulk_sync_one_client_failing_does_not_stop_the_other(ado, tmp_path):
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "h")
    created(ado, s, "zzb")
    created(ado, s)
    ado.add_template_task()
    batch, _shown = plans.plan_sync(ado, s, ["zzb", "zztest"])
    assert [e.client for e in batch.entries] == ["PHR-ZZB", "PHR-ZZTEST"] and batch.count == 2
    ado.bump("PHR-ZZB")                                     # first client goes stale

    out = bapply.apply_batch(s, batch.id, f"{batch.id} 2", ado_factory=lambda: ado, workers=1)
    assert {c["client"]: c["status"] for c in out["clients"]} == {"PHR-ZZB": "failed", "PHR-ZZTEST": "done"}
    assert [p["name"] for p in ado.puts] == ["PHR-ZZTEST"]


def test_bulk_sync_refuses_a_batch_with_a_client_that_would_lose_a_secret(ado, tmp_path):
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "h")
    created(ado, s, "zzb")
    created(ado, s)
    ado.add_template_task()
    _with_stage_secret(ado)                                  # PHR-ZZTEST has a stage secret the template lacks
    ado.defs["PHR-ZZB"]["variableGroups"] = [9]              # PHR-ZZB has a release variable group
    with pytest.raises(ValueError) as ei:
        plans.plan_sync(ado, s, ["zzb", "zztest"])
    msg = str(ei.value)
    assert "PHR-ZZTEST" in msg and "stage_pw" in msg and "allow_sync_loss" in msg
    assert "PHR-ZZB" in msg and "release variable group 9" in msg
    assert SECRET_VALUE not in msg and not s.batches_dir.exists()

    batch, shown = plans.plan_sync(ado, s, ["zzb", "zztest"], allow_sync_loss=True)
    assert [e.client for e in batch.entries] == ["PHR-ZZB", "PHR-ZZTEST"] and batch.count == 2
    assert any("secret variable 'stage_pw'" in w for w in shown["warnings"]["PHR-ZZTEST"])
    assert any("variable group 9" in w for w in shown["warnings"]["PHR-ZZB"])
    assert SECRET_VALUE not in json.dumps(shown)


def test_bulk_sync_only_warns_about_plain_losses(ado, tmp_path):
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "h")
    created(ado, s)
    ado.defs["PHR-ZZTEST"]["environments"][0]["variables"] = {"site_port": {"value": "8443"}}
    plan, entry = sync(ado, s)
    assert len(plan.steps) == 1
    assert any("'site_port'" in w for w in entry.warnings)


# ------------------------------------------------------------- stale guard
def test_stale_target_revision_fails_without_put(ado, settings):
    created(ado, settings)
    ado.add_template_task()
    plan, entry = sync(ado, settings)
    ado.bump("PHR-ZZTEST")
    out = plans.apply_plan_id(ado, settings, plan.id)
    assert out[0]["status"] == "failed"
    assert "PHR-ZZTEST changed since the plan was made; create a new plan" in out[0]["detail"]
    assert not ado.puts and not list(settings.backup_dir.glob("*/*.json"))


def test_stale_template_revision_fails_without_put(ado, settings):
    created(ado, settings)
    ado.add_template_task()
    plan, entry = sync(ado, settings)
    ado.bump("PHR-ABC")
    out = plans.apply_plan_id(ado, settings, plan.id)
    assert out[0]["status"] == "failed" and "template revision" in out[0]["detail"]
    assert not ado.puts


def test_stale_create_fails_when_template_changes(ado, settings):
    _plan, res = plans.plan_create(ado, settings, inputs())
    ado.add_template_task()
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed" and "changed since the plan was made" in out[0]["detail"]
    assert not ado.posts


def test_stale_body_hash_fails_without_put(ado, settings, monkeypatch):
    created(ado, settings)
    ado.add_template_task()
    plan, entry = sync(ado, settings)
    monkeypatch.setattr(ado, "get_deployment_group", lambda name: {"id": 999})
    store = PlanStore(settings.plans_dir)
    p = store.load(plan.id)
    p.steps[0].params["inputs"]["deployment_group"] = "other"   # resolves differently at apply
    (settings.plans_dir / f"{p.id}.json").write_text(json.dumps(p.to_dict()), encoding="utf-8")
    out = plans.apply_plan_id(ado, settings, plan.id)
    assert out[0]["status"] == "failed" and "rendered definition" in out[0]["detail"]
    assert not ado.puts


def test_revision_conflict_on_put_fails_the_step(ado, settings, monkeypatch):
    created(ado, settings)
    ado.add_template_task()
    plan, entry = sync(ado, settings)

    def conflict(body):
        raise RevisionConflict(409, "conflict")
    monkeypatch.setattr(ado, "update_release_definition", conflict)
    out = plans.apply_plan_id(ado, settings, plan.id)
    assert out[0]["status"] == "failed" and "RevisionConflict" in out[0]["detail"]


# --------------------------------------------------------- write guard at apply
def test_write_guard_rechecked_at_apply(ado, tmp_path):
    plain = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "h")
    _plan, res = plans.plan_create(ado, plain, inputs())
    as_template = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ZZTEST",
                           home=tmp_path / "h")   # the client became the repo template
    out = plans.apply_plan_id(ado, as_template, res["plan_id"])
    assert out[0]["status"] == "failed" and "never a write target" in out[0]["detail"]
    assert not ado.posts


def test_tampered_plan_target_is_refused(ado, settings):
    created(ado, settings)
    ado.add_template_task()
    plan, entry = sync(ado, settings)
    p = PlanStore(settings.plans_dir).load(plan.id)
    p.steps[0].params["inputs"]["client"] = "PHR-ABC"
    (settings.plans_dir / f"{p.id}.json").write_text(json.dumps(p.to_dict()), encoding="utf-8")
    out = plans.apply_plan_id(ado, settings, plan.id)
    assert out[0]["status"] == "failed" and not ado.puts


# --------------------------------------------------------------------- update
def test_update_plan_apply_and_rerun(ado, settings):
    created(ado, settings)
    plan, res = plans.plan_update(ado, settings, {"client": "zztest", "variables": {"port": 4020}})
    [step] = plan.steps
    assert step.kind == "ensure_release_updated"
    assert set(step.params) == {"client", "target", "org", "project", "release_template", "inputs",
                                "target_revision", "body_hash", "changes"}
    assert "variable port changed" in step.summary and "4020" not in step.summary
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "changed" and Path(out[0]["result"]["backup"]).is_file()
    assert ado.find_release_definition("PHR-ZZTEST")["variables"]["port"]["value"] == "4020"
    assert plans.apply_plan_id(ado, settings, res["plan_id"])[0]["status"] == "unchanged"


def test_update_without_changes_has_no_step(ado, settings):
    created(ado, settings)
    plan, res = plans.plan_update(ado, settings, {"client": "zztest", "variables": {"port": 4010}})
    assert plan.steps == [] and res["unchanged"] == ["PHR-ZZTEST"]


def test_update_missing_client_raises(ado, settings):
    with pytest.raises(ValueError, match="does not exist"):
        plans.plan_update(ado, settings, {"client": "zztest", "variables": {"port": 1}})


# ------------------------------------------------------------------- rollback
def _synced(ado, settings):
    created(ado, settings)
    ado.add_template_task()
    plan, entry = sync(ado, settings)
    plans.apply_plan_id(ado, settings, plan.id)


def test_rollback_newest_backup_apply_and_rerun(ado, settings):
    _synced(ado, settings)
    [bfile] = backup.list_backups(settings.backup_dir, "PHR-ZZTEST")
    plan, res = plans.plan_rollback(ado, settings, "zztest", None)
    [step] = plan.steps
    assert step.kind == "ensure_release_restored"
    assert set(step.params) == {"client", "target", "org", "project", "release_template", "backup_file",
                                "backup_sha256", "target_revision", "body_hash", "changes"}
    assert step.params["backup_file"] == str(bfile.resolve())
    assert "task New template step removed" in step.summary
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "changed"
    tasks = [t["name"] for t in ado.find_release_definition("PHR-ZZTEST")["environments"][0]
             ["deployPhases"][0]["workflowTasks"]]
    assert "New template step" not in tasks
    assert plans.apply_plan_id(ado, settings, res["plan_id"])[0]["status"] == "unchanged"


def test_rollback_backup_must_be_in_the_client_backup_folder(ado, settings, tmp_path):
    _synced(ado, settings)
    [bfile] = backup.list_backups(settings.backup_dir, "PHR-ZZTEST")
    outside = tmp_path / "elsewhere.json"
    outside.write_text(bfile.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(ValueError, match="backup"):
        plans.plan_rollback(ado, settings, "zztest", str(outside))
    plan, _res = plans.plan_rollback(ado, settings, "zztest", bfile.name)   # a bare file name works
    assert plan.steps[0].params["backup_file"] == str(bfile.resolve())


def test_rollback_without_backups_raises(ado, settings):
    created(ado, settings)
    with pytest.raises(ValueError, match="no backups"):
        plans.plan_rollback(ado, settings, "zztest", None)


def test_rollback_of_a_template_raises(ado, settings):
    with pytest.raises(ValueError, match="never a write target"):
        plans.plan_rollback(ado, settings, "abc", None)


# ------------------------------------------------------------- no secrets
def test_no_secret_value_in_plan_results_or_audit(ado, settings):
    created(ado, settings)
    d = ado.defs["PHR-ZZTEST"]
    d["variables"]["db_user_pw"]["value"] = SECRET_VALUE           # a fake server leaking a secret
    batch, shown = plans.plan_sync(ado, settings, ["zztest"])
    plan = load_entry_plan(settings, batch.entries[0])
    assert plan.steps
    plan_u, res_u = plans.plan_update(ado, settings, {"client": "zztest", "variables": {"port": 4011}})
    for pid, r in ((plan.id, shown), (res_u["plan_id"], res_u)):
        assert SECRET_VALUE not in plan_file(settings, pid)
        assert SECRET_VALUE not in json.dumps(r)
    assert SECRET_VALUE not in (settings.batches_dir / f"{batch.id}.json").read_text(encoding="utf-8")
    out = plans.apply_plan_id(ado, settings, plan.id)
    assert out[0]["status"] == "changed"
    assert SECRET_VALUE not in json.dumps(out)
    for f in settings.audit_dir.glob("*.jsonl"):
        assert SECRET_VALUE not in f.read_text(encoding="utf-8")


# ======================================================== fix round 1
def _rewrite(settings, plan_id, mutate):
    store = PlanStore(settings.plans_dir)
    p = store.load(plan_id)
    mutate(p.steps[0].params)
    (settings.plans_dir / f"{p.id}.json").write_text(json.dumps(p.to_dict()), encoding="utf-8")


def test_fake_put_needs_a_known_id(ado):
    with pytest.raises(AdoError):
        ado.update_release_definition({"name": "PHR-ABC", "revision": 140})
    with pytest.raises(AdoError):
        ado.update_release_definition({"id": 12345, "name": "PHR-ABC", "revision": 140})


def test_update_with_approvals_is_idempotent(ado, settings):
    created(ado, settings)
    appr = {"client": "zztest", "approvals": {"Deploy DB": {"pre": ["dba@example.com", "lead@example.com"]}}}
    _plan, res = plans.plan_update(ado, settings, appr)
    assert res["steps"]
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "changed", out
    stored = ado.find_release_definition("PHR-ZZTEST")["environments"][0]["preDeployApprovals"]["approvals"]
    assert all(a["id"] for a in stored) and stored[0]["approver"]["displayName"]   # server-side shape
    _plan2, res2 = plans.plan_update(ado, settings, appr)
    assert res2["steps"] == [] and res2["unchanged"] == ["PHR-ZZTEST"]
    again = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert [r["status"] for r in again] == ["unchanged"] and len(ado.puts) == 1
    # mode all (any order): a different approver order is NOT a change
    swapped = {"client": "zztest", "approvals": {"Deploy DB": {"pre": ["lead@example.com", "dba@example.com"]}}}
    assert plans.plan_update(ado, settings, swapped)[1]["steps"] == []
    # mode sequence: the order is part of the definition
    seq = {"client": "zztest", "approvals": {"Deploy DB": {"pre": ["lead@example.com", "dba@example.com"],
                                                           "mode": "sequence"}}}
    assert plans.plan_update(ado, settings, seq)[1]["steps"]


def test_sync_and_rollback_put_the_right_id(ado, tmp_path):
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC", home=tmp_path / "h")
    created(ado, s, "zzb")
    zz = created(ado, s)
    assert zz["id"] != ado.defs["PHR-ZZB"]["id"]
    ado.add_template_task()
    plan, entry = sync(ado, s)
    plans.apply_plan_id(ado, s, plan.id)
    assert ado.puts[-1]["id"] == zz["id"] and ado.defs["PHR-ZZTEST"]["id"] == zz["id"]
    _p, res = plans.plan_rollback(ado, s, "zztest", None)
    out = plans.apply_plan_id(ado, s, res["plan_id"])
    assert out[0]["status"] == "changed"
    assert ado.puts[-1]["id"] == zz["id"] and ado.puts[-1]["name"] == "PHR-ZZTEST"
    assert ado.defs["PHR-ZZB"]["revision"] == 1                     # the other client untouched


def _plan_of_kind(ado, settings, kind):
    if kind == "create":
        return plans.plan_create(ado, settings, inputs())[1]
    created(ado, settings)
    if kind == "update":
        return plans.plan_update(ado, settings, {"client": "zztest", "variables": {"port": 4099}})[1]
    ado.add_template_task()
    plan, _entry = sync(ado, settings)
    if kind == "sync":
        return {"plan_id": plan.id}
    plans.apply_plan_id(ado, settings, plan.id)
    return plans.plan_rollback(ado, settings, "zztest", None)[1]


@pytest.mark.parametrize("kind,key", [
    ("create", "release_template_revision"), ("create", "body_hash"), ("create", "org"),
    ("sync", "target_revision"), ("sync", "release_template_revision"), ("sync", "body_hash"),
    ("update", "target_revision"), ("update", "body_hash"), ("update", "release_template"),
    ("rollback", "target_revision"), ("rollback", "body_hash"), ("rollback", "backup_sha256"),
])
def test_missing_stale_check_key_fails_closed(ado, settings, kind, key):
    res = _plan_of_kind(ado, settings, kind)
    posts, puts = len(ado.posts), len(ado.puts)
    _rewrite(settings, res["plan_id"], lambda p: p.pop(key))
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed" and "missing" in out[0]["detail"] and key in out[0]["detail"]
    assert (len(ado.posts), len(ado.puts)) == (posts, puts)


def test_apply_with_different_settings_target_fails(ado, settings):
    _plan, res = plans.plan_create(ado, settings, inputs())
    other = Settings(org="other-org", project="Test Project", release_template="PHR-ABC", repo_template="PHR-ABC", home=settings.home)
    out = plans.apply_plan_id(ado, other, res["plan_id"])
    assert out[0]["status"] == "failed" and "different target" in out[0]["detail"]
    assert "other-org" in out[0]["detail"] and not ado.posts


def test_create_when_definition_appears_before_apply(ado, settings):
    _plan, res = plans.plan_create(ado, settings, inputs())
    ado.create_release_definition({"name": "PHR-ZZTEST", "environments": []})   # someone else
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "unchanged" and out[0]["detail"] == "exists; not created by this apply"
    assert len(ado.posts) == 1


def test_rollback_fails_when_backup_file_changes(ado, settings):
    _synced(ado, settings)
    _p, res = plans.plan_rollback(ado, settings, "zztest", None)
    f = Path(PlanStore(settings.plans_dir).load(res["plan_id"]).steps[0].params["backup_file"])
    f.write_text(json.dumps(json.loads(f.read_text(encoding="utf-8"))), encoding="utf-8")  # same JSON, new bytes
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed" and "backup file changed" in out[0]["detail"]
    assert len(ado.puts) == 1                                     # only the sync


def test_rollback_backup_id_mismatch_at_apply_fails(ado, settings):
    _synced(ado, settings)
    _p, res = plans.plan_rollback(ado, settings, "zztest", None)
    ado.defs["PHR-ZZTEST"]["id"] = 999                            # recreated under the same name
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed" and "backup is for definition id" in out[0]["detail"]
    assert len(ado.puts) == 1


def test_rollback_backs_up_before_put(ado, settings):
    _synced(ado, settings)
    _p, res = plans.plan_rollback(ado, settings, "zztest", None)
    ado.backup_dir = settings.backup_dir
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "changed"
    assert Path(out[0]["result"]["backup"]) in ado.backups_at_put[-1]


def test_stale_drift_from_a_live_lookup(ado, settings, monkeypatch):
    created(ado, settings)
    monkeypatch.setattr(ado, "get_deployment_group", lambda name: {"id": 471})
    _p, res = plans.plan_update(ado, settings, {"client": "zztest", "deployment_group": "dg-a"})
    assert res["steps"]
    monkeypatch.setattr(ado, "get_deployment_group", lambda name: {"id": 999})
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed" and "rendered definition differs" in out[0]["detail"]
    assert not ado.puts


def _rename_live(ado, live):
    ado.defs[live] = ado.defs.pop("PHR-ZZTEST")
    ado.defs[live]["name"] = live


def test_update_and_rollback_refuse_non_canonical_live_name(ado, settings):
    _synced(ado, settings)
    _rename_live(ado, "PHR-ZzTest")
    with pytest.raises(ValueError, match="rename"):
        plans.plan_update(ado, settings, {"client": "zztest", "variables": {"port": 1}})
    with pytest.raises(ValueError, match="rename"):
        plans.plan_rollback(ado, settings, "zztest", None)


def test_newest_backup_must_be_in_the_client_folder(ado, settings, tmp_path, monkeypatch):
    created(ado, settings)
    outside = tmp_path / "x.json"
    outside.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(plans.backup, "list_backups", lambda d, n: [outside])
    with pytest.raises(ValueError, match="must be in"):
        plans.plan_rollback(ado, settings, "zztest", None)


@pytest.mark.parametrize("bad", [{"client": None}, {}, {"client": "  "}])
def test_missing_client_input_is_a_value_error(ado, settings, bad):
    with pytest.raises(ValueError):
        plans.plan_create(ado, settings, bad)
    with pytest.raises(ValueError):
        plans.plan_update(ado, settings, bad)


def test_sync_without_ci_name_refuses_the_batch(ado, settings):
    created(ado, settings)
    prim = next(a for a in ado.defs["PHR-ZZTEST"]["artifacts"] if a["isPrimary"])
    prim["definitionReference"]["definition"]["name"] = None
    with pytest.raises(ValueError, match="PHR-ZZTEST: .*CI build definition"):
        plans.plan_sync(ado, settings, ["zztest"])


def test_sync_warns_without_own_trigger_and_not_about_existing_secrets(ado, settings):
    created(ado, settings)
    ado.defs["PHR-ZZTEST"]["triggers"] = []
    ado.add_template_task()
    _plan, entry = sync(ado, settings)
    w = entry.warnings
    assert any("no trigger branch of its own" in x for x in w)
    assert not any("will be converted to a SECRET" in x for x in w)


# ------------------------------------------------- final review fixes (I1, I3, I4, guard)
def test_plan_create_refuses_without_deployment_group(ado, settings):
    bad = inputs()
    del bad["deployment_group"]
    with pytest.raises(ValueError, match="explicit deployment_group") as ei:
        plans.plan_create(ado, settings, bad)
    assert "template's deployment group" in str(ei.value)
    assert not settings.plans_dir.exists() or not list(settings.plans_dir.glob("*.json"))
    for blank in ("", "   "):
        with pytest.raises(ValueError, match="explicit deployment_group"):
            plans.plan_create(ado, settings, inputs(deployment_group=blank))


@pytest.mark.parametrize("dg", [0, "0", -3, " -1 "])
def test_plan_create_refuses_non_positive_deployment_group(ado, settings, dg):
    """0 would be falsy in render and silently keep the template's deployment group."""
    with pytest.raises(ValueError, match="positive id"):
        plans.plan_create(ado, settings, inputs(deployment_group=dg))
    assert not settings.plans_dir.exists() or not list(settings.plans_dir.glob("*.json"))


def test_create_step_without_deployment_group_fails_at_apply(ado, settings):
    """A hand-edited plan that drops deployment_group is refused at apply (re-render)."""
    plan, res = plans.plan_create(ado, settings, inputs())
    p = PlanStore(settings.plans_dir).load(res["plan_id"])
    del p.steps[0].params["inputs"]["deployment_group"]
    (settings.plans_dir / f"{p.id}.json").write_text(json.dumps(p.to_dict()), encoding="utf-8")
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed" and "explicit deployment_group" in out[0]["detail"]
    assert not ado.posts


def test_plan_create_warns_about_template_server_names(ado, settings):
    ado.defs["PHR-ABC"]["variables"]["job_server_name"] = {"value": "abc-job01"}
    variables = {k: v for k, v in VARS.items() if k != "job_server_name"}
    with pytest.raises(ValueError, match="needs its own value for job_server_name"):   # ADR-0029
        plans.plan_create(ado, settings, inputs(variables=variables))
    _plan, res = plans.plan_create(ado, settings, inputs(variables={**variables, "job_server_name": "abc-job01"}))
    w = [x for x in res["warnings"]["PHR-ZZTEST"] if "machine-tag" in x]
    assert w and "job_server_name" in w[0] and "abc-job01" not in w[0]
    _plan, res = plans.plan_create(ado, settings, inputs())
    assert not any("machine-tag" in x for x in res["warnings"].get("PHR-ZZTEST", []))


@pytest.mark.parametrize("target", [123, None, ["PHR-ZZTEST"], " "])
def test_guard_refuses_non_string_target_cleanly(settings, target):
    with pytest.raises(PermissionError, match="not a client name"):
        plans._guard(settings, target)


def test_apply_with_non_string_target_fails_cleanly(ado, settings):
    plan, res = plans.plan_create(ado, settings, inputs())
    raw = json.loads(plan_file(settings, res["plan_id"]))
    raw["steps"][0]["target"] = 123
    (settings.plans_dir / f"{res['plan_id']}.json").write_text(json.dumps(raw), encoding="utf-8")
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed" and not ado.posts


def test_canon_ignores_server_order_of_same_rank_approvers_and_null_count():
    def body(order, count):
        appr = [{"rank": 1, "isAutomated": False, "isNotificationOn": False, "id": i,
                 "approver": {"id": a, "displayName": a.upper()}} for i, a in enumerate(order, 1)]
        return {"name": "PHR-X", "environments": [{"name": "S", "preDeployApprovals": {
            "approvals": appr, "approvalOptions": {"requiredApproverCount": count}}}]}
    sent = body(["id-a", "id-b"], 0)
    back = body(["id-b", "id-a"], None)
    assert plans.describe_changes(back, sent) == []
    assert plans.body_hash(back) == plans.body_hash(sent)
    # the sent body itself is not changed by hashing (canon runs on a copy)
    plans.body_hash(sent)
    assert sent["environments"][0]["preDeployApprovals"]["approvals"][0]["approver"]["displayName"] == "ID-A"
    assert sent["environments"][0]["preDeployApprovals"]["approvalOptions"]["requiredApproverCount"] == 0
    # a different required count is still a change
    assert plans.describe_changes(body(["id-a", "id-b"], 1), sent)


def test_update_any_mode_is_idempotent(ado, settings):
    created(ado, settings)
    appr = {"client": "zztest", "approvals": {"Deploy DB": {"pre": ["dba@example.com", "lead@example.com"],
                                                            "mode": "any"}}}
    _p, res = plans.plan_update(ado, settings, appr)
    assert plans.apply_plan_id(ado, settings, res["plan_id"])[0]["status"] == "changed"
    stored = ado.find_release_definition("PHR-ZZTEST")["environments"][0]["preDeployApprovals"]
    assert [a["rank"] for a in stored["approvals"]] == [1, 1]
    assert stored["approvalOptions"]["requiredApproverCount"] == 1
    # the server returns same-rank approvers in another order: still unchanged
    stored["approvals"].reverse()
    ado.defs["PHR-ZZTEST"]["environments"][0]["preDeployApprovals"] = stored
    assert plans.plan_update(ado, settings, appr)[1]["steps"] == []


def test_sync_summary_names_stage_settings_that_change(ado, settings):
    created(ado, settings)
    live = ado.defs["PHR-ZZTEST"]
    db = live["environments"][0]
    db["variables"] = {"site_port": {"value": "8443"},
                       "stage_pw": {"value": SECRET_VALUE, "isSecret": True}}
    db.setdefault("environmentOptions", {})["badgeEnabled"] = True
    live["variableGroups"] = [55]
    plan, entry = sync(ado, settings, allow_sync_loss=True)
    [step] = plan.steps
    changes = step.params["changes"]
    assert "stage Deploy DB: variable site_port removed" in changes
    assert "stage Deploy DB: variable stage_pw removed" in changes
    assert "stage Deploy DB: environmentOptions.badgeEnabled changed" in changes
    assert "variableGroups [55] -> []" in changes
    assert not any("settings changed" in c for c in changes)
    from phr_fleet.toolsets.core_tools.tools import _show_plan
    shown = _show_plan(settings, plan.id)
    assert shown["steps"][0]["params"]["changes"] == changes
    text = json.dumps(entry.__dict__) + plan_file(settings, plan.id) + json.dumps(shown)
    assert "8443" not in text and SECRET_VALUE not in text


# ------------------------------------------- shared write guard, params.target (ADR-0018)
def test_every_release_kind_requires_target():
    for kind, keys in plans.REQUIRED_PARAMS.items():
        assert "target" in keys and "client" in keys, kind


def test_plan_without_target_fails_closed_at_apply(ado, settings):
    """A plan saved before ADR-0018 (no params.target) is never applied."""
    _plan, res = plans.plan_create(ado, settings, inputs())
    _rewrite(settings, res["plan_id"], lambda p: p.pop("target"))
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed"
    assert "target" in out[0]["detail"] and "create a new plan" in out[0]["detail"]
    assert not ado.posts and not ado.puts


def test_param_target_must_match_step_target(ado, settings):
    _plan, res = plans.plan_create(ado, settings, inputs())
    _rewrite(settings, res["plan_id"], lambda p: p.update(target="PHR-OTHER"))
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed" and not ado.posts


def test_ensurer_apply_guards_repo_template(ado, settings, tmp_path):
    """ReleaseEnsurer.apply itself refuses the repo template, before any write."""
    _plan, res = plans.plan_create(ado, settings, inputs())
    step = PlanStore(settings.plans_dir).load(res["plan_id"]).steps[0]
    strict = Settings(org=settings.org, project=settings.project, release_template="PHR-ABC",
                      repo_template="PHR-ZZTEST", home=settings.home)
    with pytest.raises(PermissionError, match="repo template"):
        plans.ReleaseEnsurer(strict).apply(step, ado)
    assert not ado.posts


@pytest.mark.parametrize("kind", ["create", "sync", "update", "rollback"])
def test_plan_with_old_template_keys_fails_closed(ado, settings, kind):
    """A plan saved before the rename (``template``/``template_revision``) is never applied."""
    res = _plan_of_kind(ado, settings, kind)
    posts, puts = len(ado.posts), len(ado.puts)

    def to_old(p):
        p["template"] = p.pop("release_template")
        if "release_template_revision" in p:
            p["template_revision"] = p.pop("release_template_revision")
    _rewrite(settings, res["plan_id"], to_old)
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed"
    assert "release_template" in out[0]["detail"] and "create a new plan" in out[0]["detail"]
    assert (len(ado.posts), len(ado.puts)) == (posts, puts)


# ------------------------------------- Phase 6: create without the CI; release collectors
def _run(ado, settings, steps, apply=False):
    from phr_fleet.core.plans import execute, new_plan
    from phr_fleet.toolsets.registry import build_registry
    return execute(new_plan("t", steps), build_registry(settings), ado, apply=apply,
                   audit_dir=settings.audit_dir)


def _primary(body):
    return next(a for a in body["artifacts"] if a.get("isPrimary"))


def test_create_plans_without_ci_and_applies_once_ci_exists(ado, settings):
    ado.build_defs = {}                                      # no CI definition PHR-ZZTEST yet
    s = plans.collect_release_create(ado, settings, inputs(deployment_group=7))
    [step] = s.steps
    assert step.id == "1" and step.kind == "ensure_release_created" and step.target == "PHR-ZZTEST"
    assert s.states["1"].startswith("pending: needs CI definition PHR-ZZTEST")
    assert "[pending: needs CI definition PHR-ZZTEST" in step.summary
    assert step.params["ci_pending"] is True and not ado.posts
    assert [r.status for r in _run(ado, settings, s.steps)] == ["pending"]
    ado.add_build_definition("PHR-ZZTEST", id=42)
    res = _run(ado, settings, s.steps, apply=True)
    assert res[0].status == "changed", res[0].detail
    assert "[pending" not in res[0].detail
    art = _primary(ado.posts[-1])
    assert art["definitionReference"]["definition"] == {"id": "42", "name": "PHR-ZZTEST"}
    assert art["sourceId"] == f"{PROJECT_ID}:42"
    assert "definitionId=42" in art["definitionReference"]["artifactSourceDefinitionUrl"]["id"]


def test_create_with_existing_ci_would_change(ado, settings):
    s = plans.collect_release_create(ado, settings, inputs(), first_id=6)
    [step] = s.steps
    assert step.id == "6" and s.states == {"6": "would_change"}
    assert step.params["ci_pending"] is False and "[pending" not in step.summary
    assert any("EMPTY" in w for w in s.warnings) and s.unchanged == []
    res = _run(ado, settings, s.steps, apply=True)
    assert res[0].status == "changed" and len(ado.posts) == 1


def test_create_still_pending_at_apply_fails_without_post(ado, settings, monkeypatch):
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)
    ado.build_defs = {}
    s = plans.collect_release_create(ado, settings, inputs())
    res = _run(ado, settings, s.steps, apply=True)
    assert res[0].status == "failed" and "dependency missing" in res[0].detail
    assert "needs CI definition PHR-ZZTEST" in res[0].detail and not ado.posts


def test_create_pending_still_refuses_a_changed_render(ado, settings):
    ado.build_defs = {}
    s = plans.collect_release_create(ado, settings, inputs())
    ado.add_build_definition("PHR-ZZTEST", id=42)
    ado.defs["PHR-ABC"]["variables"]["port"]["value"] = "1234"   # template edited, same revision
    s.steps[0].params["inputs"]["variables"]["port"] = 4999          # or the inputs differ at apply
    res = _run(ado, settings, s.steps, apply=True)
    assert res[0].status == "failed" and "rendered definition differs" in res[0].detail
    assert not ado.posts


def test_collect_create_refusals(ado, settings):
    with pytest.raises(ValueError, match="deployment_group"):
        plans.collect_release_create(ado, settings, inputs(deployment_group=None))
    with pytest.raises(ValueError, match="never a write target"):
        plans.collect_release_create(ado, settings, inputs("abc"))
    created(ado, settings)
    with pytest.raises(ValueError, match="already exists"):
        plans.collect_release_create(ado, settings, inputs())


def test_plan_create_still_needs_the_ci(ado, settings):
    ado.build_defs = {}
    with pytest.raises(AdoError, match="PHR-ZZTEST"):
        plans.plan_create(ado, settings, inputs())


def test_create_hash_ignores_ci_reference_only():
    body = json.loads(FIXTURE.read_text(encoding="utf-8-sig"))
    other = json.loads(json.dumps(body))
    art = _primary(other)
    art["sourceId"] = f"{PROJECT_ID}:42"
    art["definitionReference"]["definition"] = {"id": "42", "name": "PHR-ZZTEST"}
    art["definitionReference"]["project"] = {"id": "p2", "name": "elsewhere"}
    url = art["definitionReference"]["artifactSourceDefinitionUrl"]
    url["id"] = url["id"].replace("definitionId=530", "definitionId=42")
    assert plans.create_hash(body) == plans.create_hash(other)
    assert plans.body_hash(body) != plans.body_hash(other)
    task = other["environments"][0]["deployPhases"][0]["workflowTasks"][0]
    task["inputs"] = {**(task.get("inputs") or {}), "extra": "changed"}
    assert plans.create_hash(body) != plans.create_hash(other)


def test_create_step_stores_create_hash(ado, settings):
    plan, _res = plans.plan_create(ado, settings, inputs())
    p = plan.steps[0].params
    from phr_fleet.toolsets.release import service
    from phr_fleet.toolsets.release.plans import _config
    body = service.plan_create(ado, settings, _config(p["inputs"])).body
    assert p["body_hash"] == plans.create_hash(body) != plans.body_hash(body)


def test_old_create_step_without_ci_pending_is_refused(ado, settings):
    _plan, res = plans.plan_create(ado, settings, inputs())
    _rewrite(settings, res["plan_id"], lambda p: p.pop("ci_pending"))
    out = plans.apply_plan_id(ado, settings, res["plan_id"])
    assert out[0]["status"] == "failed"
    assert "ci_pending" in out[0]["detail"] and "create a new plan" in out[0]["detail"]
    assert not ado.posts


def _with_stage_secret(ado):
    db = ado.defs["PHR-ZZTEST"]["environments"][0]
    db["variables"] = {"stage_pw": {"value": SECRET_VALUE, "isSecret": True},
                       "site_port": {"value": "8443"}}


def test_change_sync_refused_without_allow_sync_loss(ado, settings):
    created(ado, settings)
    _with_stage_secret(ado)
    with pytest.raises(ValueError, match="allow_sync_loss") as e:
        plans.collect_release_change(ado, settings, {"client": "zztest"}, sync=True)
    assert "stage_pw" in str(e.value) and SECRET_VALUE not in str(e.value)
    s = plans.collect_release_change(ado, settings, {"client": "zztest"}, sync=True, allow_sync_loss=True)
    [step] = s.steps
    assert step.kind == "ensure_release_synced" and s.states == {"1": "would_change"}
    joined = " | ".join(s.warnings)
    assert "secret variable 'stage_pw' would be dropped" in joined and "'site_port'" in joined
    assert SECRET_VALUE not in joined and "8443" not in joined


def test_change_sync_refuses_a_release_variable_group(ado, settings):
    created(ado, settings)
    ado.defs["PHR-ZZTEST"]["variableGroups"] = [9]
    with pytest.raises(ValueError, match="allow_sync_loss") as e:
        plans.collect_release_change(ado, settings, {"client": "zztest"}, sync=True)
    assert "9" in str(e.value)


def test_change_sync_only_warns_about_plain_losses(ado, settings):
    created(ado, settings)
    ado.defs["PHR-ZZTEST"]["environments"][0]["variables"] = {"site_port": {"value": "8443"}}
    s = plans.collect_release_change(ado, settings, {"client": "zztest"}, sync=True)
    assert len(s.steps) == 1 and any("'site_port'" in w for w in s.warnings)


def test_change_sync_with_values_is_one_put(ado, settings):
    created(ado, settings)
    ado.add_template_task()
    s = plans.collect_release_change(ado, settings, {"client": "zztest", "variables": {"port": "4099"},
                                                      "secrets": ["extra_pw"]}, sync=True, first_id=3)
    [step] = s.steps
    assert step.id == "3" and step.kind == "ensure_release_synced" and s.states == {"3": "would_change"}
    p = step.params
    assert p["inputs"]["ci_definition"] == "PHR-ZZTEST" and p["inputs"]["trigger_branch"] == "main"
    assert set(p["inputs"]["secrets"]) == {"db_user_pw", "dab_db_user_pw", "api_key", "extra_pw"}
    assert p["inputs"]["variables"] == {"port": "4099"}
    assert "stage Deploy DB: task New template step added" in p["changes"]
    assert not any("converted to a SECRET" in w and "db_user_pw" in w for w in s.warnings)
    ado.backup_dir = settings.backup_dir
    res = _run(ado, settings, s.steps, apply=True)
    assert res[0].status == "changed", res[0].detail
    assert len(ado.puts) == 1 and len(ado.backups_at_put[0]) == 1          # backed up before the one PUT
    live = ado.find_release_definition("PHR-ZZTEST")
    assert live["variables"]["port"]["value"] == "4099"
    assert live["variables"]["extra_pw"]["isSecret"] is True
    assert "New template step" in plans._tasks(live["environments"][0])
    again = plans.collect_release_change(ado, settings, {"client": "zztest", "variables": {"port": "4099"}},
                                         sync=True)
    assert again.steps == [] and again.unchanged == ["PHR-ZZTEST"]


def test_change_without_sync_is_update(ado, settings):
    created(ado, settings)
    ado.add_template_task()
    s = plans.collect_release_change(ado, settings, {"client": "zztest", "variables": {"port": "4099"}},
                                     sync=False)
    [step] = s.steps
    assert step.kind == "ensure_release_updated" and s.states == {"1": "would_change"}
    assert step.params["changes"] == ["variable port changed"]
    res = _run(ado, settings, s.steps, apply=True)
    assert res[0].status == "changed" and len(ado.puts) == 1
    live = ado.find_release_definition("PHR-ZZTEST")
    assert live["variables"]["port"]["value"] == "4099"
    assert "New template step" not in plans._tasks(live["environments"][0])


def test_change_with_nothing_to_change_is_unchanged(ado, settings):
    created(ado, settings)
    for sync in (True, False):
        s = plans.collect_release_change(ado, settings, {"client": "zztest"}, sync=sync)
        assert s.steps == [] and s.states == {} and s.unchanged == ["PHR-ZZTEST"]


def test_change_refusals(ado, settings):
    with pytest.raises(ValueError, match="does not exist"):
        plans.collect_release_change(ado, settings, {"client": "zztest"}, sync=True)
    with pytest.raises(ValueError, match="does not exist"):
        plans.collect_release_change(ado, settings, {"client": "zztest"}, sync=False)
    with pytest.raises(ValueError, match="never a write target"):
        plans.collect_release_change(ado, settings, {"client": "abc"}, sync=True)
    created(ado, settings)
    for key, value in (("ci_definition", "OTHER-CI"), ("path", "\\elsewhere")):
        with pytest.raises(ValueError, match=key):
            plans.collect_release_change(ado, settings, {"client": "zztest", key: value}, sync=True)
    with pytest.raises(ValueError, match="secrets"):
        plans.collect_release_change(ado, settings, {"client": "zztest",
                                                     "variables": {"Alert_Path": "-password hunter2"}},
                                     sync=True)
    ado.defs["PHR-ZZTEST"]["environments"].append({"name": "Client only", "variables": {}})
    with pytest.raises(ValueError, match="allow-stage-removal|REMOVED"):
        plans.collect_release_change(ado, settings, {"client": "zztest"}, sync=True)
    s = plans.collect_release_change(ado, settings, {"client": "zztest"}, sync=True, allow_stage_removal=True)
    assert len(s.steps) == 1 and s.steps[0].params["allow_stage_removal"] is True


def test_change_sync_still_warns_when_a_given_secret_converts_a_variable(ado, settings):
    created(ado, settings)
    s = plans.collect_release_change(ado, settings, {"client": "zztest", "secrets": ["site_name"]}, sync=True)
    assert "variable 'site_name' will be converted to a SECRET" in s.warnings
    assert not any("'db_user_pw' will be converted" in w for w in s.warnings)


def test_change_sync_adds_a_new_template_stage_in_one_put(ado, settings):
    created(ado, settings)
    tpl = ado.defs["PHR-ABC"]
    extra = json.loads(json.dumps(tpl["environments"][-1]))
    extra.update(name="Deploy Extra", id=0, rank=extra["rank"] + 1)
    tpl["environments"].append(extra)
    tpl["revision"] += 1
    s = plans.collect_release_change(ado, settings, {"client": "zztest", "variables": {"port": "4099"}},
                                     sync=True)
    [step] = s.steps
    assert "stage Deploy Extra: added" in step.params["changes"]
    assert "NEW stage 'Deploy Extra' will be added" in s.warnings
    res = _run(ado, settings, s.steps, apply=True)
    assert res[0].status == "changed", res[0].detail
    assert len(ado.puts) == 1
    live = ado.find_release_definition("PHR-ZZTEST")
    assert "Deploy Extra" in [e["name"] for e in live["environments"]]
    assert live["variables"]["port"]["value"] == "4099"
