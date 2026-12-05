"""Branch policy plans (policy_plan_apply) and the ensure_branch_policy ensurer,
against a stateful fake Azure DevOps (no network)."""
import copy
import json

import pytest

from phr_devops.core.ado import AdoError
from phr_devops.core.plans import PlanStore, Step, execute, new_plan
from phr_devops.core.settings import Settings
from phr_devops.toolsets import registry as combined
from phr_devops.toolsets.policies import plans

MIN = "fa4e907d-c16b-4a4c-9dfa-4906e5d171dd"
REV = plans.REQUIRED_REVIEWERS_TYPE
BUILD = plans.BUILD_TYPE
COMMENTS = "c6a1889d-b943-4856-b76f-9e46bb6b0df2"
MAIN = "refs/heads/main"
TPL_REPO = "tpl-repo-id"
SERVER_FIELDS = ("createdBy", "createdDate", "url", "_links", "revision", "isDeleted")


def scope(repo=TPL_REPO, ref=MAIN, kind="Exact"):
    return [{"repositoryId": repo, "refName": ref, "matchKind": kind}]


def template_policies():
    return [
        {"id": 1, "isEnabled": True, "isBlocking": True, "type": {"id": MIN},
         "settings": {"minimumApproverCount": 2, "creatorVoteCounts": False, "scope": scope()}},
        {"id": 2, "isEnabled": True, "isBlocking": True, "type": {"id": BUILD},
         "settings": {"buildDefinitionId": 10, "displayName": "PHR-ABC CI", "validDuration": 720,
                      "queueOnSourceUpdateOnly": True, "manualQueueOnly": False, "scope": scope()}},
        {"id": 3, "isEnabled": True, "isBlocking": False, "type": {"id": BUILD},
         "settings": {"buildDefinitionId": 20, "displayName": "lint", "validDuration": 0,
                      "scope": scope()}},
        {"id": 4, "isEnabled": True, "isBlocking": True, "type": {"id": REV},
         "settings": {"requiredReviewerIds": ["G-ABC-DEV", "g-shared"], "filenamePatterns": ["/src/*"],
                      "message": "devs", "scope": scope()}},
        {"id": 5, "isEnabled": True, "isBlocking": True, "type": {"id": REV},
         "settings": {"requiredReviewerIds": ["u-1"], "filenamePatterns": ["/db/*"],
                      "message": "dba", "scope": scope()}},
        # skipped: project-wide, cross-repo, deleted, enterprise-managed
        {"id": 6, "isEnabled": True, "isBlocking": True, "type": {"id": COMMENTS},
         "settings": {"scope": [{"repositoryId": None, "refName": MAIN, "matchKind": "Exact"}]}},
        {"id": 7, "isEnabled": True, "isBlocking": True, "type": {"id": MIN},
         "settings": {"minimumApproverCount": 1,
                      "scope": scope() + scope(repo="other-repo")}},
        {"id": 8, "isEnabled": True, "isBlocking": True, "type": {"id": MIN}, "isDeleted": True,
         "settings": {"minimumApproverCount": 3, "scope": scope()}},
        {"id": 9, "isEnabled": True, "isBlocking": True, "type": {"id": MIN}, "isEnterpriseManaged": True,
         "settings": {"minimumApproverCount": 4, "scope": scope()}},
    ]


class FakeAdo:
    """Behaves like Azure DevOps: ids assigned on create, lookups by name (case-insensitive),
    paging of list calls, server-added read-only fields, 404 / 409."""
    core = "https://dev/o/p/_apis"
    vssps = "https://vssps/o/_apis"
    org_api = "https://dev/o/_apis"
    project = "p"
    PAGE = 2

    def __init__(self):
        self.repos = {"PHR-ABC": {"id": TPL_REPO, "name": "PHR-ABC"}}
        self.policies = {}
        for p in template_policies():
            self._store(p)
        self.next_policy = 100
        self.builds = {10: {"id": 10, "name": "PHR-ABC", "repository": {"id": TPL_REPO}},
                       20: {"id": 20, "name": "Shared-Lint", "repository": {"id": "pipelines-repo"}}}
        self.next_build = 500
        self.groups = [{"displayName": "PHR-ABC Developers", "descriptor": "vssgp.abc",
                        "principalName": "[p]\\PHR-ABC Developers"},
                       {"displayName": "Release Approvers", "descriptor": "vssgp.shared",
                        "principalName": "[p]\\Release Approvers"}]
        self.identities = {
            "g-abc-dev": {"id": "G-ABC-DEV", "isContainer": True,
                          "providerDisplayName": "[p]\\PHR-ABC Developers", "descriptor": "vssgp.abc"},
            "g-shared": {"id": "g-shared", "isContainer": True,
                         "providerDisplayName": "[p]\\Release Approvers", "descriptor": "vssgp.shared"},
            "u-1": {"id": "u-1", "isContainer": False, "providerDisplayName": "Jane Doe"},
        }
        self.writes = []
        self.paged_calls = []

    # ----------------------------------------------------- earlier-step resources
    def add_repo(self, name="PHR-ZZTEST", rid="client-repo-id"):
        self.repos[name] = {"id": rid, "name": name}

    def add_ci(self, name="PHR-ZZTEST"):
        self.next_build += 1
        self.builds[self.next_build] = {"id": self.next_build, "name": name, "repository": {"id": "x"}}
        return self.next_build

    def add_group(self, name="PHR-ZZTEST Developers", ident="g-zz-dev"):
        self.groups.append({"displayName": name, "descriptor": f"vssgp.{ident}",
                            "principalName": f"[p]\\{name}"})
        self.identities[ident] = {"id": ident, "isContainer": True,
                                  "providerDisplayName": f"[p]\\{name}", "descriptor": f"vssgp.{ident}"}

    def add_all(self):
        self.add_repo()
        ci = self.add_ci()
        self.add_group()
        return ci

    def _store(self, p):
        p = copy.deepcopy(p)
        p.setdefault("revision", 1)
        p.setdefault("isDeleted", False)
        p["url"] = f"{self.core}/policy/configurations/{p['id']}"
        p["createdBy"] = {"displayName": "someone"}
        p["type"] = {**p["type"], "displayName": plans._TYPE_NAMES.get(p["type"]["id"], "Comment requirements"),
                     "url": "u"}
        self.policies[p["id"]] = p
        return p

    def _err(self, status, url):
        raise AdoError(status, "nf", url)

    # ------------------------------------------------------------------ reads
    def get_json(self, url, params=None):
        params = params or {}
        if url.startswith(f"{self.core}/git/repositories/"):
            name = url.rsplit("/", 1)[1]
            hit = next((r for k, r in self.repos.items() if k.lower() == name.lower()), None)
            return dict(hit) if hit else self._err(404, url)
        if url.startswith(f"{self.core}/build/definitions/"):
            d = self.builds.get(int(url.rsplit("/", 1)[1]))
            return copy.deepcopy(d) if d else self._err(404, url)
        if url == f"{self.org_api}/projects/p":
            return {"id": "proj-id"}
        if url == f"{self.vssps}/graph/descriptors/proj-id":
            return {"value": "scp.proj"}
        if url == f"{self.vssps}/identities":
            if "identityIds" in params:
                ids = params["identityIds"].split(",")
                return {"value": [self.identities[i.lower()] for i in ids if i.lower() in self.identities]}
            if "subjectDescriptors" in params:
                d = params["subjectDescriptors"]
                return {"value": [v for v in self.identities.values() if v.get("descriptor") == d]}
        return self._err(404, url)

    def _all(self, url, params):
        if url == f"{self.core}/git/policy/configurations":
            rid = params["repositoryId"]
            out = []
            for p in self.policies.values():
                sc = p["settings"].get("scope") or []
                if any(s.get("repositoryId") in (rid, None) and s.get("refName") == params["refName"] for s in sc):
                    out.append(copy.deepcopy(p))
            return out
        if url == f"{self.core}/build/definitions":
            return [copy.deepcopy(d) for d in self.builds.values() if d["name"].lower() == params["name"].lower()]
        if url == f"{self.vssps}/graph/groups":
            assert params["scopeDescriptor"] == "scp.proj"
            return copy.deepcopy(self.groups)
        return self._err(404, url)

    def get_paged(self, url, params=None, key="value"):
        """Pages of PAGE items followed through a continuation token, like AdoClient.get_paged."""
        items = self._all(url, params or {})
        out, page = [], 0
        while True:
            self.paged_calls.append((url, page))
            out.extend(items[page * self.PAGE:(page + 1) * self.PAGE])
            page += 1
            if page * self.PAGE >= len(items):
                return out

    # ----------------------------------------------------------------- writes
    def post_json(self, url, body, params=None):
        assert url == f"{self.core}/policy/configurations", url
        self.writes.append(("POST", url, copy.deepcopy(body)))
        self.next_policy += 1
        return copy.deepcopy(self._store({**body, "id": self.next_policy}))

    def put_json(self, url, body, params=None):
        assert url.startswith(f"{self.core}/policy/configurations/"), url
        self.writes.append(("PUT", url, copy.deepcopy(body)))
        pid = int(url.rsplit("/", 1)[1])
        if pid not in self.policies:
            self._err(404, url)
        rev = self.policies[pid]["revision"]
        new = {k: v for k, v in body.items() if k not in SERVER_FIELDS}
        return copy.deepcopy(self._store({**new, "id": pid, "revision": rev + 1}))

    def patch_json(self, url, body, params=None):
        raise AssertionError("policies never PATCH")

    # ---------------------------------------------------------------- helpers
    def client_policies(self, rid="client-repo-id"):
        return [p for p in self.policies.values()
                if any(s.get("repositoryId") == rid for s in p["settings"].get("scope") or [])]


@pytest.fixture
def settings(tmp_path):
    return Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=tmp_path / "home", write_targets=("PHR-ZZTEST",))


def apply(ado, settings, plan_id):
    return combined.apply_plan_id(ado, settings, plan_id)


def reg(settings):
    return combined.build_registry(settings, modules=(plans,))


# ---------------------------------------------------------------- plan time
def test_plan_with_dependencies_pending_writes_nothing(settings):
    ado = FakeAdo()
    plan, res = plans.plan_policy_apply(ado, settings, "zztest")
    assert ado.writes == []
    assert len(plan.steps) == 5
    for s in plan.steps:
        assert s.kind == plans.KIND and s.target == "PHR-ZZTEST" and s.params["target"] == "PHR-ZZTEST"
        assert "pending: needs repo PHR-ZZTEST" in s.summary and "earlier step" in s.summary
        assert s.params["repo_template"] == "PHR-ABC"
    # the CI and group dependencies are named too
    summaries = " ".join(s.summary for s in plan.steps)
    assert "CI definition PHR-ZZTEST" in summaries and "group PHR-ZZTEST Developers" in summaries
    # dry run of the saved plan with no client repo, CI or groups: pending, never failed
    results = execute(PlanStore(settings.plans_dir).load(plan.id), reg(settings), ado)
    assert [r.status for r in results] == ["pending"] * 5
    assert all("needs repo PHR-ZZTEST" in r.detail for r in results)
    details = " ".join(r.detail for r in results)
    assert "CI definition PHR-ZZTEST" in details and "group PHR-ZZTEST Developers" in details
    assert ado.writes == []


def test_plan_skips_and_warns(settings):
    ado = FakeAdo()
    ado.add_all()
    plan, res = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    assert ado.writes == []
    assert [s.params["planned_action"] for s in plan.steps] == ["create"] * 5
    reasons = {s["id"]: s["reason"] for s in res["skipped"]}
    assert set(reasons) == {6, 7, 8, 9}
    assert "inherited, not copied" in reasons[6] and "inherited, not copied" in reasons[7]
    assert reasons[8] == "deleted" and "enterprise-managed" in reasons[9]
    w = " | ".join(res["warnings"]["PHR-ZZTEST"])
    assert "shared build definition 'Shared-Lint' (20)" in w
    assert "Release Approvers" in w and "Jane Doe" in w
    assert "displayName mention the template code" in w
    assert res["unchanged"] == [] and res["step_errors"] == {}
    # the template's policy listing was paged
    assert sum(1 for u, _ in ado.paged_calls if u.endswith("/git/policy/configurations")) > 1


def test_plan_file_holds_no_bodies(settings):
    ado = FakeAdo()
    ado.add_all()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    text = (settings.plans_dir / f"{plan.id}.json").read_text(encoding="utf-8")
    for leaked in ("minimumApproverCount", "requiredReviewerIds", "/src/*", "client-repo-id",
                   "g-zz-dev", "buildDefinitionId"):
        assert leaked not in text


# --------------------------------------------------------------------- apply
def test_apply_creates_then_replan_and_reapply_are_unchanged(settings):
    ado = FakeAdo()
    ci = ado.add_all()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    results = apply(ado, settings, plan.id)
    assert [r["status"] for r in results] == ["changed"] * 5
    assert [w[0] for w in ado.writes] == ["POST"] * 5
    bodies = [w[2] for w in ado.writes]
    for b in bodies:
        assert b["settings"]["scope"] == scope(repo="client-repo-id")
        assert "id" not in b and "revision" not in b
    builds = sorted(b["settings"]["buildDefinitionId"] for b in bodies if b["type"]["id"] == BUILD)
    assert builds == sorted([ci, 20])
    ci_body = next(b for b in bodies if b["settings"].get("buildDefinitionId") == ci)
    assert ci_body["settings"]["displayName"] == "PHR-ABC CI"  # kept as-is (warned)
    revs = [b["settings"]["requiredReviewerIds"] for b in bodies if b["type"]["id"] == REV]
    assert ["g-zz-dev", "g-shared"] in revs and ["u-1"] in revs
    # template policies untouched
    assert all(p["revision"] == 1 for pid, p in ado.policies.items() if pid < 100)

    ado.writes.clear()
    plan2, res2 = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    assert plan2.steps == [] and len(res2["unchanged"]) == 5
    again = apply(ado, settings, plan.id)
    assert [r["status"] for r in again] == ["unchanged"] * 5
    assert ado.writes == []


def test_update_puts_full_object_and_reports_fields(settings):
    ado = FakeAdo()
    ado.add_all()
    apply(ado, settings, plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")[0].id)
    target = next(p for p in ado.client_policies() if p["type"]["id"] == MIN)
    target["settings"]["minimumApproverCount"] = 1
    target["isBlocking"] = False
    ado.writes.clear()
    plan, res = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    assert len(plan.steps) == 1 and plan.steps[0].params["planned_action"] == "update"
    assert res["steps"][0]["changes"] == ["isBlocking", "settings.minimumApproverCount"]
    assert ado.writes == []
    out = apply(ado, settings, plan.id)
    assert out[0]["status"] == "changed"
    (method, url, body), = ado.writes
    assert method == "PUT" and url.endswith(f"/policy/configurations/{target['id']}")
    assert body["id"] == target["id"] and body["isBlocking"] is True
    assert body["settings"]["minimumApproverCount"] == 2 and body["type"] == {"id": MIN}
    assert plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")[0].steps == []


def test_two_reviewer_policies_do_not_overwrite_each_other(settings):
    ado = FakeAdo()
    ado.add_all()
    apply(ado, settings, plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")[0].id)
    by_pattern = {p["settings"]["filenamePatterns"][0]: p["id"]
                  for p in ado.client_policies() if p["type"]["id"] == REV}
    # the template changes the message on BOTH required-reviewer policies
    ado.policies[4]["settings"]["message"] = "devs v2"
    ado.policies[5]["settings"]["message"] = "dba v2"
    ado.writes.clear()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    assert len(plan.steps) == 2
    apply(ado, settings, plan.id)
    puts = {int(w[1].rsplit("/", 1)[1]): w[2]["settings"] for w in ado.writes}
    assert puts[by_pattern["/src/*"]]["message"] == "devs v2"
    assert puts[by_pattern["/db/*"]]["message"] == "dba v2"
    assert plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")[0].steps == []


def test_one_changed_reviewer_policy_updates_only_its_counterpart(settings):
    ado = FakeAdo()
    ado.add_all()
    apply(ado, settings, plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")[0].id)
    db = next(p["id"] for p in ado.client_policies()
              if p["type"]["id"] == REV and p["settings"]["filenamePatterns"] == ["/db/*"])
    ado.policies[5]["settings"]["requiredReviewerIds"] = ["u-1", "g-shared"]
    ado.writes.clear()
    plan, res = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    assert len(plan.steps) == 1 and res["steps"][0]["changes"] == ["settings.requiredReviewerIds"]
    apply(ado, settings, plan.id)
    assert [(w[0], int(w[1].rsplit("/", 1)[1])) for w in ado.writes] == [("PUT", db)]


def test_unpairable_policies_fail_closed(settings):
    ado = FakeAdo()
    ado.add_all()
    apply(ado, settings, plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")[0].id)
    ado.policies[4]["settings"]["filenamePatterns"] = ["/src2/*"]
    ado.policies[5]["settings"]["filenamePatterns"] = ["/db2/*"]
    with pytest.raises(ValueError, match="cannot be paired"):
        plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")


def test_extra_client_policy_is_reported_and_left_alone(settings):
    ado = FakeAdo()
    ado.add_all()
    apply(ado, settings, plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")[0].id)
    ado._store({"id": 999, "isEnabled": True, "isBlocking": True, "type": {"id": COMMENTS},
                "settings": {"scope": scope(repo="client-repo-id")}})
    plan, res = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    assert plan.steps == []
    assert any("left alone" in w and "999" in w for w in res["warnings"]["PHR-ZZTEST"])


# ---------------------------------------------------------- stale / pending
def test_stale_template_is_refused(settings):
    ado = FakeAdo()
    ado.add_all()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    ado.policies[1]["settings"]["minimumApproverCount"] = 3
    results = apply(ado, settings, plan.id)
    assert results[0]["status"] == "failed" and "template changed: create a new plan" in results[0]["detail"]
    assert ado.writes == []


def test_new_template_policy_makes_plan_stale(settings):
    ado = FakeAdo()
    ado.add_all()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    ado._store({"id": 50, "isEnabled": True, "isBlocking": True, "type": {"id": COMMENTS},
                "settings": {"scope": scope()}})
    results = apply(ado, settings, plan.id)
    assert "template changed" in results[0]["detail"] and ado.writes == []


def test_apply_with_dependency_still_missing_fails_without_writing(settings):
    ado = FakeAdo()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    results = apply(ado, settings, plan.id)
    assert results[0]["status"] == "failed" and "dependency missing" in results[0]["detail"]
    assert "needs repo PHR-ZZTEST" in results[0]["detail"]
    assert ado.writes == []


def test_dependencies_created_after_planning_are_resolved_at_apply(settings):
    ado = FakeAdo()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    ci = ado.add_all()   # the earlier onboarding steps ran
    results = apply(ado, settings, plan.id)
    assert [r["status"] for r in results] == ["changed"] * 5
    assert ci in [w[2]["settings"].get("buildDefinitionId") for w in ado.writes]


def test_partial_dependencies_pending(settings):
    ado = FakeAdo()
    ado.add_repo()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    pend = {s.params["template_policy_id"]: s.params.get("pending") for s in plan.steps}
    assert pend[1] is None and pend[3] is None and pend[5] is None
    assert pend[2] == ["CI definition PHR-ZZTEST"] and pend[4] == ["group PHR-ZZTEST Developers"]


def test_template_repo_ci_without_code_fails_closed(settings):
    ado = FakeAdo()
    ado.builds[10]["name"] = "Main CI"
    with pytest.raises(ValueError, match="builds the template repo"):
        plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")


def test_missing_template_repo(settings):
    ado = FakeAdo()
    del ado.repos["PHR-ABC"]
    with pytest.raises(ValueError, match="repo template 'PHR-ABC' not found"):
        plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")


def test_changed_settings_fail_closed(settings):
    ado = FakeAdo()
    ado.add_all()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    other = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-XYZ",
                     home=settings.home, write_targets=("PHR-ZZTEST",))
    results = apply(ado, other, plan.id)
    assert results[0]["status"] == "failed" and "different target" in results[0]["detail"]
    assert ado.writes == []


# -------------------------------------------------------------------- guard
@pytest.mark.parametrize("client, why", [("RIL", "not in PHR_WRITE_TARGETS"), ("ABC", "template")])
def test_plan_refuses_guarded_targets(settings, client, why):
    ado = FakeAdo()
    with pytest.raises(ValueError, match=why):
        plans.plan_policy_apply(ado, settings, client)
    assert ado.writes == []


@pytest.mark.parametrize("target", ["PHR-RIL", "PHR-ABC"])
def test_registry_guard_refuses_at_apply(settings, tmp_path, target):
    ado = FakeAdo()
    ado.add_all()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    forged = []
    for s in plan.steps:
        p = {**s.params, "target": target, "client": target, "repo_name": target}
        forged.append(Step(s.id, s.kind, target, s.summary, s.permission, p))
    loose = Settings(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC",
                     home=settings.home, write_targets=("PHR-ZZTEST", "PHR-ABC"))
    results = execute(new_plan("forged", forged), reg(loose), ado, apply=True,
                      audit_dir=tmp_path / "audit")
    assert results[0].status == "failed" and "write guard" in results[0].detail
    assert ado.writes == []


def test_kinds_and_registry(settings):
    assert plans.KINDS == ("ensure_branch_policy",)
    assert set(plans.registry(settings)) == set(plans.KINDS)
    assert set(reg(settings)) == set(plans.KINDS)
    assert set(plans.KINDS) <= set(combined.build_registry(settings))


def test_steps_builder_matches_plan(settings):
    ado = FakeAdo()
    ado.add_all()
    steps = plans.steps_policy_apply(ado, settings, "zztest")
    assert [s.params["template_policy_id"] for s in steps] == \
        [s.params["template_policy_id"] for s in plans.plan_policy_apply(ado, settings, "zztest")[0].steps]
    assert not list(settings.plans_dir.glob("*.json"))[1:]   # steps_ saves nothing itself


def test_output_holds_no_secret_like_values(settings):
    ado = FakeAdo()
    ado.add_all()
    ado.policies[3]["settings"]["displayName"] = "lint password=Sup3r-S3cret-Value-42"
    plan, res = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    text = json.dumps(res) + (settings.plans_dir / f"{plan.id}.json").read_text(encoding="utf-8")
    assert "Sup3r-S3cret-Value-42" not in text


def test_near_miss_names_are_not_remapped(settings):
    ado = FakeAdo()
    ado.add_all()
    ado.builds[20]["name"] = "PHR-ABC-Lint"   # hyphen-joined: not the template's
    ado.identities["g-shared"]["providerDisplayName"] = "[p]\\PHR-ABC-UK Approvers"
    plan, res = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    w = " | ".join(res["warnings"]["PHR-ZZTEST"])
    assert "not treated as the template's: PHR-ABC-Lint" in w
    assert "not treated as the template's: PHR-ABC-UK Approvers" in w
    apply(ado, settings, plan.id)
    bodies = [b for _, _, b in ado.writes]
    assert 20 in [b["settings"].get("buildDefinitionId") for b in bodies]
    assert ["g-zz-dev", "g-shared"] in [b["settings"].get("requiredReviewerIds") for b in bodies]


def test_apply_refuses_template_repo_resource(settings, monkeypatch):
    ado = FakeAdo()
    ado.add_all()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    monkeypatch.setattr(settings, "is_template", lambda name: name == "PHR-ZZTEST")
    results = apply(ado, settings, plan.id)
    assert results[0]["status"] == "failed" and "write guard" in results[0]["detail"]
    assert ado.writes == []


def test_dry_run_partial_dependencies(settings):
    ado = FakeAdo()
    ado.add_repo()
    plan, _ = plans.plan_policy_apply(ado, settings, "PHR-ZZTEST")
    results = execute(plan, reg(settings), ado)
    by_tpl = {s.params["template_policy_id"]: r.status for s, r in zip(plan.steps, results)}
    assert by_tpl == {1: "would_change", 2: "pending", 3: "would_change", 4: "pending", 5: "would_change"}
    assert ado.writes == []
