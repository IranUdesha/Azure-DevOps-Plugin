"""CI pipeline plans (toolsets.pipelines.plans): ci_plan_create, ensurers, guard, staleness."""
import copy
import json
from urllib.parse import unquote

import pytest

from phr_devops.core.ado import AdoError, RevisionConflict
from phr_devops.core.plans import PlanStore, execute, new_plan
from phr_devops.core.settings import Settings
from phr_devops.toolsets import registry as combined
from phr_devops.toolsets.pipelines import plans

CORE = "https://dev.azure.com/o/p/_apis"
DEFS = f"{CORE}/build/definitions"
FOLDERS = f"{CORE}/build/folders"
REPOS = f"{CORE}/git/repositories"
PERMS = f"{CORE}/pipelines/pipelinePermissions/repository/"
FIXTURE_SECRET = "fixture-secret-value"
WRITES = ("POST", "PUT", "PATCH")


class FakeAdo:
    """Models the REST calls used: ids assigned on create, lookups by name, 409 on a
    duplicate, folders listed by path, pipeline permissions per resource."""

    core = CORE

    def __init__(self, with_client_repo=True):
        self.calls = []
        self.next_id = 100
        self.defs = {1: _template_def()}
        self.folders = {"\\PHR-ABC"}
        self.repos = {"PHR-ABC": _repo("tpl-repo", "PHR-ABC"), "PHR-Pipelines": _repo("pipe-repo", "PHR-Pipelines")}
        if with_client_repo:
            self.add_client_repo()
        self.perms = {}
        self.post_mode = "normal"     # "empty": 204-like {} (created); "lost": {} and nothing created
        self.patch_empty = False

    def add_repo(self, name, rid):
        self.repos[name] = _repo(rid, name)

    def add_client_repo(self):
        self.repos["PHR-ZZTEST"] = _repo("client-repo", "PHR-ZZTEST")

    def writes(self):
        return [c for c in self.calls if c[0] in WRITES]

    # reads
    def get_json(self, url, params=None):
        self.calls.append(("GET", url, params))
        if url.startswith(DEFS + "/"):
            d = self.defs.get(int(url.rsplit("/", 1)[1]))
            if d is None:
                raise AdoError(404, "no def", url)
            return copy.deepcopy(d)
        if url.startswith(REPOS + "/"):
            name = unquote(url.rsplit("/", 1)[1])
            for k, v in self.repos.items():
                if k.lower() == name.lower():
                    return copy.deepcopy(v)
            raise AdoError(404, "no repo", url)
        if url.startswith(PERMS):
            res = unquote(url[len(PERMS):])
            return copy.deepcopy(self.perms.get(res, {"pipelines": []}))
        raise AdoError(404, "unknown", url)

    def get_paged(self, url, params=None, key="value"):
        self.calls.append(("GET", url, params))
        if url == DEFS:
            name = (params or {}).get("name", "")
            return [{"id": d["id"], "name": d["name"], "path": d["path"]} for d in self.defs.values()
                    if d["name"].lower() == name.lower()]
        if url.startswith(FOLDERS + "/"):
            assert (params or {}).get("api-version") == plans.FOLDERS_API_VERSION
            prefix = unquote(url[len(FOLDERS) + 1:]).lower()
            return [{"path": f} for f in sorted(self.folders) if f.lower().startswith(prefix)]
        raise AdoError(404, "unknown", url)

    # writes
    def put_json(self, url, body, params=None):
        self.calls.append(("PUT", url, body))
        assert url == FOLDERS and params["path"] == body["path"]
        assert params["api-version"] == plans.FOLDERS_API_VERSION
        if body["path"] in self.folders:
            raise RevisionConflict(409, "exists", url)
        self.folders.add(body["path"])
        return {"path": body["path"]}

    def post_json(self, url, body, params=None):
        self.calls.append(("POST", url, copy.deepcopy(body)))
        assert url == DEFS
        for k in plans.READ_ONLY_FIELDS:
            assert k not in body, k
        if any(d["name"].lower() == body["name"].lower() and d["path"] == body["path"] for d in self.defs.values()):
            raise RevisionConflict(409, "duplicate", url)
        if self.post_mode == "lost":
            return {}
        self.next_id += 1
        d = copy.deepcopy(body)
        d.update(id=self.next_id, revision=1, project={"id": "proj1"})
        self.defs[self.next_id] = d
        return {} if self.post_mode == "empty" else copy.deepcopy(d)

    def patch_json(self, url, body, params=None):
        self.calls.append(("PATCH", url, copy.deepcopy(body)))
        assert url.startswith(PERMS)
        res = unquote(url[len(PERMS):])
        cur = self.perms.setdefault(res, {"pipelines": []})
        cur["pipelines"] += body["pipelines"]
        return {} if self.patch_empty else copy.deepcopy(cur)


def _repo(rid, name):
    return {"id": rid, "name": name, "url": f"{REPOS}/{rid}",
            "remoteUrl": f"https://org@dev.azure.com/o/p/_git/{name}",
            "webUrl": f"https://dev.azure.com/o/p/_git/{name}"}


def _template_def():
    return {
        "id": 1, "revision": 7, "name": "PHR-ABC", "path": "\\PHR-ABC", "project": {"id": "proj1"},
        "_links": {"self": {}}, "url": "u", "uri": "vstfs:///Build/Definition/1",
        "authoredBy": {"id": "a"}, "createdDate": "2026-01-01", "queueStatus": "enabled",
        "repository": {"id": "tpl-repo", "name": "PHR-ABC", "type": "TfsGit",
                       "url": "https://org@dev.azure.com/o/p/_git/PHR-ABC",
                       "defaultBranch": "refs/heads/main", "clean": "false",
                       "properties": {"cloneUrl": "https://org@dev.azure.com/o/p/_git/PHR-ABC"}},
        "process": {"type": 2, "yamlFilename": "pipelines/ABC-build.yml"},
        "queue": {"id": 5, "name": "Azure Pipelines", "pool": {"name": "Azure Pipelines"}},
        "triggers": [{"triggerType": "continuousIntegration", "branchFilters": ["+main"]}],
        "tags": ["customizations"],
        "options": [], "retentionRules": [], "jobAuthorizationScope": "project",
        "variables": {"DbName": {"value": "ABC_DB"}, "Plain": {"value": "x", "allowOverride": True},
                      "Other": {"value": "PHR-ABC-UK"},
                      "Pwd": {"value": FIXTURE_SECRET, "isSecret": True, "allowOverride": False}},
    }


@pytest.fixture
def settings(tmp_path):
    return Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=tmp_path / "home", write_targets=("PHR-ZZTEST",))


def _apply(plan, settings, ado):
    return execute(plan, combined.build_registry(settings, modules=(plans,)), ado, apply=True,
                   audit_dir=settings.audit_dir)


def _dry(plan, settings, ado):
    return execute(plan, combined.build_registry(settings, modules=(plans,)), ado)


# ------------------------------------------------------------------- planning
def test_plan_makes_no_writes_and_lists_three_steps(settings):
    ado = FakeAdo()
    plan, res = plans.plan_ci_create(ado, settings, "zztest")
    assert ado.writes() == []
    assert [s.kind for s in plan.steps] == list(plans.KINDS)
    for s in plan.steps:
        assert s.target == "PHR-ZZTEST" and s.params["target"] == "PHR-ZZTEST"
        assert s.params["repo_template"] == "PHR-ABC"
    assert plan.steps[0].params["folder_path"] == "\\PHR-ZZTEST"
    d = plan.steps[1].params
    assert d["template_definition_id"] == 1 and d["template_revision"] == 7
    assert d["repo_name"] == "PHR-ZZTEST" and d["repo_url_field"] == "remoteUrl"
    assert "pending" in plan.steps[2].summary
    assert PlanStore(settings.plans_dir).load(plan.id).to_dict() == plan.to_dict()
    w = res["warnings"]["PHR-ZZTEST"]
    assert any("Pwd" in x and "EMPTY" in x for x in w)
    assert any("DbName" in x and "mentions the template code" in x for x in w)
    assert any("not treated as the template's" in x and "Other" in x for x in w)
    assert any("process mentions" in x for x in w)
    assert set(res) >= {"plan_id", "title", "steps", "warnings", "unchanged", "step_errors", "route"}


def test_rendering_swaps_only_name_and_path():
    s = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC")
    ado = FakeAdo()
    r = plans._render(ado.defs[1], ado.repos["PHR-ABC"], s, "PHR-ZZTEST")
    b = r.body
    assert b["name"] == "PHR-ZZTEST" and b["path"] == "\\PHR-ZZTEST"
    assert b["process"]["yamlFilename"] == "pipelines/ABC-build.yml"
    assert b["variables"]["DbName"] == {"value": "ABC_DB"}
    assert b["variables"]["Pwd"] == {"isSecret": True, "value": None, "allowOverride": False}
    assert b["repository"] == {"name": "PHR-ZZTEST", "type": "TfsGit", "defaultBranch": "refs/heads/main",
                               "clean": "false"}
    for k in plans.READ_ONLY_FIELDS:
        assert k not in b
    assert b["queue"]["id"] == 5 and b["tags"] == ["customizations"] and b["jobAuthorizationScope"] == "project"
    assert FIXTURE_SECRET not in json.dumps(b)


def test_dependency_pending_at_plan_time_dry_run_does_not_crash(settings):
    ado = FakeAdo(with_client_repo=False)
    plan, res = plans.plan_ci_create(ado, settings, "PHR-ZZTEST")
    assert "pending: needs repo PHR-ZZTEST (created by an earlier step)" in plan.steps[1].summary
    assert "pending: needs CI definition PHR-ZZTEST" in plan.steps[2].summary
    results = _dry(plan, settings, ado)
    assert [r.status for r in results] == ["would_change", "pending", "pending"]
    assert "needs repo PHR-ZZTEST" in results[1].detail
    assert "needs CI definition PHR-ZZTEST" in results[2].detail
    # repo now exists, definition not yet: only the permission step is pending
    ado.add_client_repo()
    results = _dry(plan, settings, ado)
    assert [r.status for r in results] == ["would_change", "would_change", "pending"]
    assert ado.writes() == []


def test_applied_steps_planned_while_pending_do_not_say_pending(settings):
    ado = FakeAdo(with_client_repo=False)
    plan, _ = plans.plan_ci_create(ado, settings, "PHR-ZZTEST")
    ado.add_client_repo()
    results = _apply(plan, settings, ado)
    assert [r.status for r in results] == ["changed", "changed", "changed"]
    assert all("pending" not in r.detail for r in results), [r.detail for r in results]


def test_apply_with_repo_missing_fails_before_writing_the_definition(settings, monkeypatch):
    monkeypatch.setattr("phr_devops.core.ado.time.sleep", lambda s: None)   # apply re-checks pending
    ado = FakeAdo(with_client_repo=False)
    plan, _ = plans.plan_ci_create(ado, settings, "PHR-ZZTEST")
    results = _apply(plan, settings, ado)
    assert [r.status for r in results] == ["changed", "failed", "skipped"]
    assert "dependency missing" in results[1].detail and "needs repo PHR-ZZTEST" in results[1].detail
    assert [c[0] for c in ado.writes()] == ["PUT"]   # only the folder


# --------------------------------------------------------------------- apply
def test_apply_creates_then_replan_and_reapply_are_unchanged(settings):
    ado = FakeAdo()
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    results = _apply(plan, settings, ado)
    assert [r.status for r in results] == ["changed"] * 3, [r.detail for r in results]
    assert "\\PHR-ZZTEST" in ado.folders
    new = [d for d in ado.defs.values() if d["name"] == "PHR-ZZTEST"]
    assert len(new) == 1
    d = new[0]
    assert d["path"] == "\\PHR-ZZTEST"
    assert d["repository"]["id"] == "client-repo"
    assert d["repository"]["url"] == "https://org@dev.azure.com/o/p/_git/PHR-ZZTEST"
    assert "properties" not in d["repository"]
    assert d["variables"]["Pwd"]["value"] is None
    post = next(c for c in ado.calls if c[0] == "POST")
    assert FIXTURE_SECRET not in json.dumps(post[2]) and "tpl-repo" not in json.dumps(post[2])
    assert results[1].result["variables_created_empty"] == ["Pwd"]
    patch = next(c for c in ado.calls if c[0] == "PATCH")
    assert patch[1] == PERMS + "proj1.pipe-repo"
    assert patch[2] == {"pipelines": [{"id": d["id"], "authorized": True}]}

    n = len(ado.writes())
    again = _apply(plan, settings, ado)
    assert [r.status for r in again] == ["unchanged"] * 3
    assert len(ado.writes()) == n

    plan2, res2 = plans.plan_ci_create(ado, settings, "ZZTEST")
    assert plan2.steps == [] and res2["unchanged"] == ["PHR-ZZTEST"]
    assert len(res2["unchanged_steps"]) == 3
    assert len(ado.writes()) == n


def test_all_pipelines_authorized_is_unchanged(settings):
    ado = FakeAdo()
    ado.perms["proj1.pipe-repo"] = {"allPipelines": {"authorized": True}}
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    results = _apply(plan, settings, ado)
    assert [r.status for r in results] == ["changed", "changed", "unchanged"]
    assert not any(c[0] == "PATCH" for c in ado.calls)


def test_existing_definition_is_not_overwritten_and_drift_is_reported(settings):
    ado = FakeAdo()
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    _apply(plan, settings, ado)
    d = next(d for d in ado.defs.values() if d["name"] == "PHR-ZZTEST")
    d["tags"] = ["dab"]
    n = len(ado.writes())
    plan2, res2 = plans.plan_ci_create(ado, settings, "ZZTEST")
    assert plan2.steps == []
    assert any("differs from the template rendering" in w and "tags" in w
               for w in res2["warnings"]["PHR-ZZTEST"])
    assert len(ado.writes()) == n


def test_existing_definition_in_another_folder_is_refused(settings):
    ado = FakeAdo()
    ado.defs[50] = {**copy.deepcopy(ado.defs[1]), "id": 50, "name": "PHR-ZZTEST", "path": "\\Elsewhere"}
    with pytest.raises(ValueError, match="already exists outside"):
        plans.plan_ci_create(ado, settings, "ZZTEST")
    assert ado.writes() == []


def test_stale_template_is_refused(settings):
    ado = FakeAdo()
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    ado.defs[1]["revision"] = 8
    ado.defs[1]["tags"] = ["customizations", "dab"]
    results = _apply(plan, settings, ado)
    assert results[0].status == "failed" and plans.TEMPLATE_CHANGED in results[0].detail
    assert ado.writes() == []


# ------------------------------------------------------------ template lookup
def test_template_missing_or_ambiguous_is_refused(settings):
    ado = FakeAdo()
    del ado.defs[1]
    with pytest.raises(ValueError, match="not found"):
        plans.plan_ci_create(ado, settings, "ZZTEST")
    ado = FakeAdo()
    ado.defs[2] = {**copy.deepcopy(ado.defs[1]), "id": 2, "path": "\\Other"}
    with pytest.raises(ValueError, match="2 CI build definitions are named PHR-ABC"):
        plans.plan_ci_create(ado, settings, "ZZTEST")


def test_template_repo_mismatch_and_no_yaml_fail_closed(settings):
    ado = FakeAdo()
    ado.defs[1]["repository"]["name"] = "PHR-OTHER"
    with pytest.raises(ValueError, match="not the template repo"):
        plans.plan_ci_create(ado, settings, "ZZTEST")
    ado = FakeAdo()
    ado.defs[1]["process"] = {"type": 1}
    with pytest.raises(ValueError, match="yamlFilename"):
        plans.plan_ci_create(ado, settings, "ZZTEST")
    ado = FakeAdo()
    ado.defs[1]["path"] = "\\Clients"
    with pytest.raises(ValueError, match="folder"):
        plans.plan_ci_create(ado, settings, "ZZTEST")


# ------------------------------------------------------------------ guard
def test_plan_refuses_non_allowed_target_and_template(settings):
    ado = FakeAdo()
    with pytest.raises(ValueError, match="write guard"):
        plans.plan_ci_create(ado, settings, "RIL")
    with pytest.raises(ValueError, match="write guard"):
        plans.plan_ci_create(ado, settings, "ABC")


def test_registry_guard_refuses_non_allowed_target_and_template(settings, tmp_path):
    ado = FakeAdo()
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    narrow = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                      home=settings.home, write_targets=("PHR-OTHER",))
    results = _apply(plan, narrow, ado)
    assert results[0].status == "failed" and "write guard" in results[0].detail
    assert ado.writes() == []
    # A hand-edited plan that targets the template itself.
    steps = []
    for s in plan.steps:
        p = {**s.params, "target": "PHR-ABC", "client": "PHR-ABC"}
        steps.append(type(s)(s.id, s.kind, "PHR-ABC", s.summary, s.permission, p))
    wide = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=settings.home, write_targets=("PHR-ZZTEST", "PHR-ABC"))
    results = _apply(new_plan("t", steps), wide, ado)
    assert results[0].status == "failed" and "write guard" in results[0].detail
    assert ado.writes() == []


def test_kinds_registered(settings):
    reg = combined.build_registry(settings, modules=(plans,))
    assert set(reg) == set(plans.KINDS)
    assert set(plans.REQUIRED_PARAMS) == set(plans.KINDS)


def test_steps_ci_create_returns_every_step(settings):
    ado = FakeAdo()
    steps = plans.steps_ci_create(ado, settings, "zztest")
    assert [s.id for s in steps] == ["1", "2", "3"] and ado.writes() == []


def test_changed_settings_fail_closed(settings):
    ado = FakeAdo()
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    other = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-XYZ",
                     home=settings.home, write_targets=("PHR-ZZTEST",))
    results = _apply(plan, other, ado)
    assert results[0].status == "failed" and "different target" in results[0].detail


# ---------------------------------------------------------------- no secrets
def test_no_secret_values_in_plan_files_or_output(settings):
    ado = FakeAdo()
    plan, res = plans.plan_ci_create(ado, settings, "ZZTEST")
    text = "".join(p.read_text(encoding="utf-8") for p in settings.plans_dir.glob("*.json"))
    assert FIXTURE_SECRET not in text and FIXTURE_SECRET not in json.dumps(res)
    results = _apply(plan, settings, ado)
    assert FIXTURE_SECRET not in json.dumps([r.to_dict() for r in results])
    audit = "".join(p.read_text(encoding="utf-8") for p in settings.audit_dir.glob("*.jsonl"))
    assert FIXTURE_SECRET not in audit


# ---------------------------------------------------------------- fix round 1
def _client_settings(settings, *targets):
    return Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=settings.home, write_targets=targets)


@pytest.mark.parametrize("code", ["ABC-UK", "ABCD"])
def test_client_code_starting_with_the_template_code_plans_and_applies(settings, code):
    name = f"PHR-{code}"
    s = _client_settings(settings, name)
    ado = FakeAdo(with_client_repo=False)
    ado.add_repo(name, f"repo-{code}")
    plan, _ = plans.plan_ci_create(ado, s, code)
    assert plan.steps[0].params["folder_path"] == f"\\{name}"
    results = _apply(plan, s, ado)
    assert [r.status for r in results] == ["changed"] * 3, [r.detail for r in results]
    d = next(d for d in ado.defs.values() if d["name"] == name)
    assert d["repository"]["url"].endswith(f"/_git/{name}") and d["repository"]["id"] == f"repo-{code}"
    assert [r.status for r in _apply(plan, s, ado)] == ["unchanged"] * 3


def test_template_repo_url_in_a_variable_is_refused(settings):
    ado = FakeAdo()
    ado.defs[1]["variables"]["Clone"] = {"value": "https://dev.azure.com/o/p/_git/PHR-ABC"}
    with pytest.raises(ValueError, match="references the template repo"):
        plans.plan_ci_create(ado, settings, "ZZTEST")
    ado = FakeAdo()   # a longer name is not the template's url
    ado.defs[1]["variables"]["Clone"] = {"value": "https://dev.azure.com/o/p/_git/PHR-ABC-UK"}
    plans.plan_ci_create(ado, settings, "ZZTEST")


@pytest.mark.parametrize("field, url", [
    ("webUrl", "https://dev.azure.com/o/p/_git/PHR-ABC"),
    ("url", f"{REPOS}/tpl-repo"),
    # legacy host: no exact match, the normalised match picks the first field (remoteUrl)
    ("remoteUrl", "https://o.visualstudio.com/p/_git/PHR-ABC"),
])
def test_repository_url_field_branches(settings, field, url):
    ado = FakeAdo()
    ado.defs[1]["repository"]["url"] = url
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    assert plan.steps[1].params["repo_url_field"] == field
    results = _apply(plan, settings, ado)
    assert [r.status for r in results] == ["changed"] * 3, [r.detail for r in results]
    d = next(d for d in ado.defs.values() if d["name"] == "PHR-ZZTEST")
    assert d["repository"]["url"] == ado.repos["PHR-ZZTEST"][field]


def test_folder_list_404_means_missing(settings):
    ado = FakeAdo()
    real = ado.get_paged

    def paged(url, params=None, key="value"):
        if url.startswith(FOLDERS + "/") and "zztest" in url.lower() and "\\PHR-ZZTEST" not in ado.folders:
            raise AdoError(404, "no folder", url)
        return real(url, params, key)
    ado.get_paged = paged
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    assert plan.steps[0].kind == plans.FOLDER
    assert _apply(plan, settings, ado)[0].status == "changed"


def test_folder_write_refused_when_any_segment_is_a_template(settings):
    ado = FakeAdo()
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    ens = plans.CiEnsurer(settings)
    step = plan.steps[0]
    for bad in ("\\PHR-ABC\\PHR-ZZTEST", "\\ABC\\x"):
        with pytest.raises(PermissionError, match="template"):
            ens._apply_folder(type(step)(step.id, step.kind, step.target, step.summary, step.permission,
                                         {**step.params, "folder_path": bad}), _NoStale(ado))
    assert ado.writes() == []


class _NoStale:
    """Wraps FakeAdo; used with a CiEnsurer whose _fresh is bypassed."""
    def __init__(self, ado):
        self.__dict__["_ado"] = ado

    def __getattr__(self, k):
        return getattr(self._ado, k)


@pytest.fixture(autouse=True)
def _bypass_fresh_for_nostale(monkeypatch):
    orig = plans.CiEnsurer._fresh

    def fresh(self, step, ado):
        if isinstance(ado, _NoStale):
            return None, None
        return orig(self, step, ado)
    monkeypatch.setattr(plans.CiEnsurer, "_fresh", fresh)


@pytest.mark.parametrize("status, msg", [(404, "unknown"), (400, "unknown"), (403, "missing a scope")])
def test_permission_unknown_state_is_refused(settings, status, msg):
    ado = FakeAdo()
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    real = ado.get_json

    def get_json(url, params=None):
        if url.startswith(PERMS):
            raise AdoError(status, "x", url)
        return real(url, params)
    ado.get_json = get_json
    results = _apply(plan, settings, ado)
    assert results[2].status == "failed" and msg in results[2].detail, results[2].detail
    assert not any(c[0] == "PATCH" for c in ado.calls)


def test_empty_post_and_patch_responses(settings):
    ado = FakeAdo()
    ado.post_mode, ado.patch_empty = "empty", True
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    results = _apply(plan, settings, ado)
    assert [r.status for r in results] == ["changed"] * 3, [r.detail for r in results]
    assert results[1].result["id"] == 101 and results[2].result["authorized"] is True


def test_post_without_id_and_not_found_fails_with_verify(settings):
    ado = FakeAdo()
    ado.post_mode = "lost"
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    results = _apply(plan, settings, ado)
    assert results[1].status == "failed" and "verify in Azure DevOps" in results[1].detail


@pytest.mark.parametrize("key, value, msg", [
    ("folder_path", "\\Other", "template changed"),
    ("ci_definition_name", "PHR-OTHER", "not the client"),
])
def test_hand_edited_params_fail_closed(settings, key, value, msg):
    ado = FakeAdo()
    plan, _ = plans.plan_ci_create(ado, settings, "ZZTEST")
    s = plan.steps[1]
    edited = type(s)(s.id, s.kind, s.target, s.summary, s.permission, {**s.params, key: value})
    results = _apply(new_plan("t", [edited]), settings, ado)
    assert results[0].status == "failed" and msg in results[0].detail
    assert ado.writes() == []


def test_existing_definition_on_wrong_repo_is_refused(settings):
    ado = FakeAdo()
    ado.folders.add("\\PHR-ZZTEST")
    ado.defs[60] = {**copy.deepcopy(ado.defs[1]), "id": 60, "name": "PHR-ZZTEST", "path": "\\PHR-ZZTEST"}
    with pytest.raises(ValueError, match="builds repository 'PHR-ABC'"):
        plans.plan_ci_create(ado, settings, "ZZTEST")
    assert ado.writes() == []


def test_collect_ci_create_states_and_unchanged(settings):
    ado = FakeAdo()
    s = plans.collect_ci_create(ado, settings, "zztest", first_id=5)
    assert [st.id for st in s.steps] == ["5", "6", "7"] and ado.writes() == []
    assert s.states["5"] == "would_change" and s.states["6"] == "would_change"
    assert s.states["7"].startswith("pending: needs CI definition PHR-ZZTEST")
    assert any("Pwd" in w and "EMPTY" in w for w in s.warnings)
    _apply(new_plan("t", s.steps), settings, ado)
    again = plans.collect_ci_create(ado, settings, "zztest")
    assert again.steps == [] and again.unchanged and again.states == {}
