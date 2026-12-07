"""Security plans: group_plan_create / permissions_plan_apply and their ensurers (Phase 5 Task 4)."""
import json

import pytest

from phr_devops.core.ado import AdoError, RevisionConflict
from phr_devops.core.plans import PlanStore, execute, new_plan
from phr_devops.core.settings import Settings
from phr_devops.toolsets import registry as combined
from phr_devops.toolsets.security import plans

V = "https://v"
O = "https://o"
C = "https://c"
NS = plans.GIT_NAMESPACE
PID = "pid-1"
SCOPE = "scp.proj"
SECRET = "Sup3rS3cretValue!"


class FakeAdo:
    """Models Graph groups (paged, ids on create, 409 on duplicate), repos by name,
    ACLs per token (ACE Set merge false replaces an entry), Identities lookups."""
    vssps = V
    org_api = O
    core = C
    project = "Proj"

    def __init__(self, ace_set_returns_array=False):
        self.n = 0
        self.writes = []
        self.reads = []
        self.ace_set_returns_array = ace_set_returns_array
        self.groups = []      # graph groups
        self.idents = {}      # ACE descriptor -> identity
        self.repos = {}       # name -> {id, name}
        self.acls = {}        # token -> {"inherit": bool, "aces": {desc: {allow, deny}}}
        self.add_group("PHR-ABC Approvers", "Approvers for PHR-ABC releases")
        self.add_group("PHR-ABC Developers", "ABC devs")
        self.add_group("Contributors", "shared")
        self.add_group("Readers", "shared")
        self.add_repo("PHR-ABC")
        self.idents["Microsoft.TeamFoundation.Identity;S-user"] = {
            "descriptor": "Microsoft.TeamFoundation.Identity;S-user",
            "providerDisplayName": "Some User", "isContainer": False}
        tpl = f"repoV2/{PID}/{self.repos['PHR-ABC']['id']}"
        self.acls[tpl] = {"inherit": True, "aces": {
            self.ace("PHR-ABC Approvers"): {"allow": 2 | 4 | 8192, "deny": 0},
            self.ace("PHR-ABC Developers"): {"allow": 2 | 4 | 16, "deny": 8},
            self.ace("Readers"): {"allow": 2, "deny": 4},
            "Microsoft.TeamFoundation.Identity;S-user": {"allow": 2, "deny": 0},
        }}

    # ---- model helpers
    def _id(self):
        self.n += 1
        return self.n

    def add_group(self, name, description=""):
        n = self._id()
        g = {"displayName": name, "description": description, "descriptor": f"vssgp.g{n}",
             "principalName": f"[Proj]\\{name}", "originId": f"o{n}"}
        self.groups.append(g)
        ace = f"Microsoft.TeamFoundation.Identity;S-1-9-{n}"
        self.idents[ace] = {"descriptor": ace, "subjectDescriptor": g["descriptor"],
                            "providerDisplayName": f"[Proj]\\{name}", "isContainer": True}
        return g

    def ace(self, group_name):
        for d, i in self.idents.items():
            if i["providerDisplayName"].endswith("\\" + group_name):
                return d
        raise KeyError(group_name)

    def add_repo(self, name):
        n = self._id()
        self.repos[name] = {"id": f"repo-{n}", "name": name}
        self.acls[f"repoV2/{PID}/repo-{n}"] = {"inherit": True, "aces": {}}
        return self.repos[name]

    def client_acl(self, name="PHR-ZZTEST"):
        return self.acls[f"repoV2/{PID}/{self.repos[name]['id']}"]

    # ---- REST
    def get_json(self, url, params=None):
        self.reads.append((url, params))
        if url == f"{O}/projects/Proj":
            return {"id": PID}
        if url == f"{V}/graph/descriptors/{PID}":
            assert params["api-version"] == "7.1-preview.1"
            return {"value": SCOPE}
        if url.startswith(f"{C}/git/repositories/"):
            name = url.rsplit("/", 1)[1]
            for k, r in self.repos.items():
                if k.lower() == name.lower():
                    return dict(r)
            raise AdoError(404, "repo not found", url)
        if url == f"{O}/accesscontrollists/{NS}":
            assert params["recurse"] == "false" and params["includeExtendedInfo"] == "false"
            acl = self.acls.get(params["token"])
            if acl is None or not acl["aces"]:
                return {"count": 0, "value": []}
            return {"count": 1, "value": [{
                "token": params["token"], "inheritPermissions": acl["inherit"],
                "acesDictionary": {d: {"descriptor": d, **v} for d, v in acl["aces"].items()}}]}
        if url == f"{V}/identities":
            assert params["queryMembership"] == "None"
            if "descriptors" in params:
                return {"count": 1, "value": [self.idents.get(d) for d in params["descriptors"].split(",")]}
            subs = params["subjectDescriptors"].split(",")
            by_sub = {i.get("subjectDescriptor"): i for i in self.idents.values()}
            return {"value": [by_sub.get(s) for s in subs]}
        raise AdoError(404, "nf", url)

    def get_paged(self, url, params=None, key="value"):
        self.reads.append((url, params))
        assert url == f"{V}/graph/groups" and params["scopeDescriptor"] == SCOPE
        # two pages, unordered, as the real client would concatenate them
        half = len(self.groups) // 2
        return list(reversed(self.groups[half:])) + self.groups[:half]

    def post_json(self, url, body, params=None):
        self.writes.append((url, json.loads(json.dumps(body)), params))
        if url == f"{V}/graph/groups":
            assert params["scopeDescriptor"] == SCOPE
            if any(g["displayName"].lower() == body["displayName"].lower() for g in self.groups):
                raise RevisionConflict(409, "exists", url)
            g = self.add_group(body["displayName"], body["description"])
            return dict(g)
        if url == f"{O}/accesscontrolentries/{NS}":
            assert body["merge"] is False
            acl = self.acls[body["token"]]
            for e in body["accessControlEntries"]:
                acl["aces"][e["descriptor"]] = {"allow": e["allow"], "deny": e["deny"]}
            if self.ace_set_returns_array:   # AdoClient wraps a JSON list / 204
                return {"value": body["accessControlEntries"]} if self.n % 2 else {}
            return {"count": len(body["accessControlEntries"]), "value": body["accessControlEntries"]}
        raise AssertionError(f"unexpected write {url}")

    def put_json(self, *a, **k):
        raise AssertionError("no PUT expected")

    def patch_json(self, *a, **k):
        raise AssertionError("no PATCH expected")


@pytest.fixture
def settings(tmp_path):
    return Settings(org="o", project="Proj", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=tmp_path / "home", write_targets=("PHR-ZZTEST", "PHR-ABC"))


@pytest.fixture
def ado():
    return FakeAdo()


def run(plan, settings, ado, apply=False):
    return execute(plan, combined.build_registry(settings), ado, apply=apply, audit_dir=settings.audit_dir)


def statuses(results):
    return [r.status for r in results]


# ------------------------------------------------------------------- basics
def test_kinds_and_registry(settings):
    assert plans.KINDS == ("ensure_group", "ensure_repo_permissions")
    assert set(plans.registry(settings)) == set(plans.KINDS)
    reg = combined.build_registry(settings)
    assert set(plans.KINDS) <= set(reg)


def test_canonical_targets(ado, settings):
    plan, _ = plans.plan_group_create(ado, settings, "phr-zztest")
    assert all(s.target == s.params["target"] == "PHR-ZZTEST" for s in plan.steps)


def test_bit_names():
    assert plans.bit_names(2 | 4 | 8192) == ["Read", "Contribute", "ManagePermissions"]
    assert plans.bit_names(0) == []
    assert plans.bit_names(65536 | 2) == ["Read", "bit 65536"]


# ------------------------------------------------------------------- groups
def test_group_plan_writes_nothing_and_creates_empty(ado, settings):
    plan, res = plans.plan_group_create(ado, settings, "zztest")
    assert ado.writes == []
    assert [s.params["group_name"] for s in plan.steps] == ["PHR-ZZTEST Approvers", "PHR-ZZTEST Developers"]
    assert all(s.kind == "ensure_group" and s.target == "PHR-ZZTEST" == s.params["target"] for s in plan.steps)
    assert all(s.params["repo_template"] == "PHR-ABC" for s in plan.steps)
    assert all("EMPTY" in s.summary for s in plan.steps)
    assert any("EMPTY" in n for n in res["notes"])
    assert [s["state"] for s in res["steps"]] == ["create", "create"]
    assert PlanStore(settings.plans_dir).load(plan.id).steps[0].params == plan.steps[0].params
    assert statuses(run(plan, settings, ado)) == ["would_change", "would_change"]
    assert ado.writes == []


def test_group_apply_creates_then_replan_and_reapply_unchanged(ado, settings):
    plan, _ = plans.plan_group_create(ado, settings, "PHR-ZZTEST")
    results = run(plan, settings, ado, apply=True)
    assert statuses(results) == ["changed", "changed"]
    posts = [w for w in ado.writes if w[0] == f"{V}/graph/groups"]
    assert [p[1] for p in posts] == [
        {"displayName": "PHR-ZZTEST Approvers", "description": "Approvers for PHR-ZZTEST releases"},
        {"displayName": "PHR-ZZTEST Developers", "description": "ZZTEST devs"}]
    assert all("members" not in p[1] for p in posts)
    assert results[0].result["created"] is True and results[0].result["members"] == 0
    n = len(ado.writes)
    assert statuses(run(plan, settings, ado, apply=True)) == ["unchanged", "unchanged"]
    plan2, res2 = plans.plan_group_create(ado, settings, "zztest")
    assert [s["state"] for s in res2["steps"]] == ["unchanged", "unchanged"]
    assert res2["unchanged"] == ["PHR-ZZTEST Approvers", "PHR-ZZTEST Developers"]
    assert statuses(run(plan2, settings, ado, apply=True)) == ["unchanged", "unchanged"]
    assert len(ado.writes) == n


def test_existing_group_with_other_description_is_a_warning_only(ado, settings):
    ado.add_group("PHR-ZZTEST Approvers", "hand made")
    plan, res = plans.plan_group_create(ado, settings, "zztest")
    assert res["steps"][0]["state"] == "unchanged"
    assert any("description differs" in w for w in res["warnings"]["PHR-ZZTEST"])
    results = run(plan, settings, ado, apply=True)
    assert statuses(results) == ["unchanged", "changed"]
    assert "description differs" in results[0].detail
    assert [w[1]["displayName"] for w in ado.writes] == ["PHR-ZZTEST Developers"]


def test_group_409_found_on_reread_fails_not_changed(ado, settings):
    plan, _ = plans.plan_group_create(ado, settings, "zztest")
    ens = plans.GroupEnsurer(settings)
    step = plan.steps[0]
    real = plans._project_groups
    calls = {"n": 0}

    def hide_once(a, scope):   # the group appears between our read and our POST
        calls["n"] += 1
        gs = real(a, scope)
        return [g for g in gs if g["displayName"] != "PHR-ZZTEST Approvers"] if calls["n"] == 1 else gs
    ado.add_group("PHR-ZZTEST Approvers", "Approvers for PHR-ZZTEST releases")
    plans._project_groups = hide_once
    try:
        with pytest.raises(ValueError, match="already exists \(created concurrently"):
            ens.apply(step, ado)
    finally:
        plans._project_groups = real


def test_group_stale_template_refused(ado, settings):
    plan, _ = plans.plan_group_create(ado, settings, "zztest")
    ado.groups[0]["description"] = "changed"
    results = run(plan, settings, ado, apply=True)
    assert results[0].status == "failed" and "template changed: create a new plan" in results[0].detail
    assert ado.writes == []


def test_group_template_group_removed_refused(ado, settings):
    plan, _ = plans.plan_group_create(ado, settings, "zztest")
    ado.groups = [g for g in ado.groups if g["displayName"] != "PHR-ABC Approvers"]
    results = run(plan, settings, ado, apply=True)
    assert results[0].status == "failed" and "template changed" in results[0].detail


@pytest.mark.parametrize("name", ["phr-abc odd", "PHR-ABC-UK Developers", "PHR-ABC-Developers"])
def test_near_miss_groups_are_reported_not_copied(ado, settings, name):
    ado.add_group(name)
    plan, res = plans.plan_group_create(ado, settings, "zztest")
    assert [s.params["source_group"] for s in plan.steps] == ["PHR-ABC Approvers", "PHR-ABC Developers"]
    assert any(f"not treated as the template's: {name}" in w for w in res["warnings"]["PHR-ZZTEST"])


def test_near_miss_ace_fails_closed(ado, settings):
    g = ado.add_group("PHR-ABC-UK Developers")
    tpl = ado.acls[f"repoV2/{PID}/{ado.repos['PHR-ABC']['id']}"]["aces"]
    tpl[ado.ace("PHR-ABC-UK Developers")] = {"allow": 2, "deny": 0}
    with pytest.raises(ValueError, match="not treated as the template's"):
        plans.plan_permissions_apply(ado, settings, "zztest")


def test_no_template_groups_gives_empty_plan(ado, settings):
    ado.groups = [g for g in ado.groups if "ABC" not in g["displayName"]]
    plan, res = plans.plan_group_create(ado, settings, "zztest")
    assert plan.steps == [] and res["warnings"]


# --------------------------------------------------------------- write guard
@pytest.mark.parametrize("client, why", [("ril", "not in PHR_WRITE_TARGETS"), ("PHR-ABC", "template")])
def test_plan_builders_refuse_guarded_targets(ado, settings, client, why):
    for builder in (plans.plan_group_create, plans.plan_permissions_apply,
                    plans.steps_group_create, plans.steps_permissions_apply):
        with pytest.raises(ValueError, match=why):
            builder(ado, settings, client)
    assert not settings.plans_dir.exists() or not list(settings.plans_dir.iterdir())


def test_registry_guard_refuses_at_apply(ado, settings, tmp_path):
    plan, _ = plans.plan_group_create(ado, settings, "zztest")
    narrow = Settings(org="o", project="Proj", release_template="PHR-ABC", repo_template="PHR-ABC",
                      home=settings.home, write_targets=("PHR-OTHER",))
    results = run(plan, narrow, ado, apply=True)
    assert results[0].status == "failed" and "write guard" in results[0].detail
    assert ado.writes == []


def test_registry_guard_refuses_template_target(ado, settings):
    plan, _ = plans.plan_group_create(ado, settings, "zztest")
    for s in plan.steps:           # a hand-edited plan pointing at the template
        s.target = s.params["target"] = s.params["client"] = "PHR-ABC"
    results = run(plan, settings, ado, apply=True)
    assert results[0].status == "failed" and "never a write target" in results[0].detail
    assert ado.writes == []


def test_plan_for_other_settings_refused(ado, settings):
    plan, _ = plans.plan_group_create(ado, settings, "zztest")
    other = Settings(org="o", project="Proj", release_template="PHR-ABC", repo_template="PHR-XYZ",
                     home=settings.home, write_targets=("PHR-ZZTEST",))
    results = run(plan, other, ado, apply=True)
    assert results[0].status == "failed" and "different target" in results[0].detail


# --------------------------------------------------------------- permissions
def test_permissions_plan_pending_without_repo_and_groups(ado, settings, monkeypatch):
    monkeypatch.setattr("phr_devops.core.ado.time.sleep", lambda s: None)   # apply re-checks pending
    plan, res = plans.plan_permissions_apply(ado, settings, "zztest")
    assert ado.writes == []
    (step,) = plan.steps
    assert step.kind == "ensure_repo_permissions" and step.params["repo_name"] == "PHR-ZZTEST"
    st = res["steps"][0]["state"]
    assert st.startswith("pending: needs repo PHR-ZZTEST") and "group PHR-ZZTEST Approvers" in st
    assert "created by an earlier step" in st
    views = {a["group"]: a for a in res["steps"][0]["aces"]}
    assert views["PHR-ZZTEST Approvers"]["mapping"] == "client group"
    assert views["PHR-ZZTEST Approvers"]["allow"] == ["Read", "Contribute", "ManagePermissions"]
    assert views["PHR-ZZTEST Developers"]["deny"] == ["ForcePush"]
    assert views["[Proj]\\Readers"]["mapping"] == "as-is" and "descriptor" in views["[Proj]\\Readers"]
    assert views["Some User"]["mapping"] == "as-is"
    assert "descriptor" not in views["PHR-ZZTEST Approvers"]
    # dry run reports pending; apply fails closed (dependency missing), never calls apply
    dry = run(plan, settings, ado)
    assert statuses(dry) == ["pending"] and "needs repo PHR-ZZTEST" in dry[0].detail
    ado.add_repo("PHR-ZZTEST")      # repo exists, groups still missing
    dry = run(plan, settings, ado)
    assert statuses(dry) == ["pending"] and "group PHR-ZZTEST Approvers" in dry[0].detail
    results = run(plan, settings, ado, apply=True)
    assert results[0].status == "failed" and "dependency missing" in results[0].detail
    assert ado.writes == []


def _onboard(ado, settings):
    gplan, _ = plans.plan_group_create(ado, settings, "zztest")
    run(gplan, settings, ado, apply=True)
    ado.add_repo("PHR-ZZTEST")


def test_permissions_apply_sets_exactly_managed_aces(ado, settings):
    pplan, _ = plans.plan_permissions_apply(ado, settings, "zztest")   # planned while pending
    _onboard(ado, settings)
    acl = ado.client_acl()
    unmanaged = "Microsoft.TeamFoundation.Identity;S-unmanaged"
    acl["aces"][unmanaged] = {"allow": 2, "deny": 0}
    acl["aces"][ado.ace("Readers")] = {"allow": 2 | 4, "deny": 0}      # managed, wrong value
    n = len(ado.writes)
    assert "[pending: needs repo PHR-ZZTEST" in pplan.steps[0].summary
    results = run(pplan, settings, ado, apply=True)
    assert statuses(results) == ["changed"], results[0].detail
    assert "pending" not in results[0].detail
    sets = ado.writes[n:]
    assert len(sets) == 1 and sets[0][1]["merge"] is False
    sent = {e["descriptor"] for e in sets[0][1]["accessControlEntries"]}
    assert unmanaged not in sent
    tpl = ado.acls[f"repoV2/{PID}/{ado.repos['PHR-ABC']['id']}"]["aces"]
    assert acl["aces"][ado.ace("PHR-ZZTEST Approvers")] == tpl[ado.ace("PHR-ABC Approvers")]
    assert acl["aces"][ado.ace("PHR-ZZTEST Developers")] == tpl[ado.ace("PHR-ABC Developers")]
    assert acl["aces"][ado.ace("Readers")] == {"allow": 2, "deny": 4}
    assert acl["aces"]["Microsoft.TeamFoundation.Identity;S-user"] == {"allow": 2, "deny": 0}
    assert acl["aces"][unmanaged] == {"allow": 2, "deny": 0}
    assert ado.ace("PHR-ABC Approvers") not in acl["aces"]
    # re-apply and re-plan: unchanged, no writes
    n = len(ado.writes)
    assert statuses(run(pplan, settings, ado, apply=True)) == ["unchanged"]
    plan2, res2 = plans.plan_permissions_apply(ado, settings, "zztest")
    assert res2["steps"][0]["state"] == "unchanged" and res2["unchanged"]
    assert statuses(run(plan2, settings, ado, apply=True)) == ["unchanged"]
    assert len(ado.writes) == n


def test_permissions_ace_set_array_response_is_verified(settings):
    ado = FakeAdo(ace_set_returns_array=True)
    _onboard(ado, settings)
    plan, res = plans.plan_permissions_apply(ado, settings, "zztest")
    assert res["steps"][0]["state"].startswith("would change 4 entries")
    assert statuses(run(plan, settings, ado, apply=True)) == ["changed"]


def test_permissions_stale_template_refused(ado, settings):
    _onboard(ado, settings)
    plan, _ = plans.plan_permissions_apply(ado, settings, "zztest")
    tpl = ado.acls[f"repoV2/{PID}/{ado.repos['PHR-ABC']['id']}"]["aces"]
    tpl[ado.ace("Readers")] = {"allow": 2 | 4, "deny": 0}
    n = len(ado.writes)
    for apply in (False, True):
        results = run(plan, settings, ado, apply=apply)
        assert results[0].status == "failed" and "template changed: create a new plan" in results[0].detail
    assert len(ado.writes) == n


def test_permissions_hash_is_keyed_by_name_not_descriptor(ado, settings):
    _onboard(ado, settings)
    a, _ = plans.plan_permissions_apply(ado, settings, "zztest")
    # the same template group re-created with a new descriptor: same rendering, same hash
    old = ado.ace("PHR-ABC Approvers")
    tpl = ado.acls[f"repoV2/{PID}/{ado.repos['PHR-ABC']['id']}"]["aces"]
    ident = ado.idents.pop(old)
    new = old + "-new"
    ado.idents[new] = {**ident, "descriptor": new}
    tpl[new] = tpl.pop(old)
    b, _ = plans.plan_permissions_apply(ado, settings, "zztest")
    assert a.steps[0].params["acl_hash"] == b.steps[0].params["acl_hash"]


def test_inherit_difference_is_reported_not_changed(ado, settings):
    _onboard(ado, settings)
    ado.client_acl()["inherit"] = False
    ado.client_acl()["aces"]["Microsoft.TeamFoundation.Identity;S-x"] = {"allow": 2, "deny": 0}
    plan, res = plans.plan_permissions_apply(ado, settings, "zztest")
    assert any("inheritPermissions differs" in w for w in res["warnings"]["PHR-ZZTEST"])
    run(plan, settings, ado, apply=True)
    assert ado.client_acl()["inherit"] is False


def test_template_identity_not_a_project_group_fails_closed(ado, settings):
    tpl = ado.acls[f"repoV2/{PID}/{ado.repos['PHR-ABC']['id']}"]["aces"]
    d = "Microsoft.TeamFoundation.Identity;S-orgabc"
    ado.idents[d] = {"descriptor": d, "providerDisplayName": "[PeoplesHR]\\PHR-ABC Org", "isContainer": True}
    tpl[d] = {"allow": 2, "deny": 0}
    with pytest.raises(ValueError, match="not a project group"):
        plans.plan_permissions_apply(ado, settings, "zztest")


def tpl_aces(ado):
    return ado.acls[f"repoV2/{PID}/{ado.repos['PHR-ABC']['id']}"]["aces"]


def test_unresolved_identity_refuses_the_plan(ado, settings):
    tpl_aces(ado)["Microsoft.TeamFoundation.Identity;S-gone"] = {"allow": 2, "deny": 0}
    with pytest.raises(ValueError, match="could not be resolved.*never copied"):
        plans.plan_permissions_apply(ado, settings, "zztest")


def test_unresolved_template_group_identity_refuses(ado, settings):
    del ado.idents[ado.ace("PHR-ABC Approvers")]
    with pytest.raises(ValueError, match="could not be resolved"):
        plans.plan_permissions_apply(ado, settings, "zztest")


def test_identity_without_echoed_descriptor_refuses(ado, settings):
    del ado.idents["Microsoft.TeamFoundation.Identity;S-user"]["descriptor"]
    with pytest.raises(ValueError, match="without 'descriptor'"):
        plans.plan_permissions_apply(ado, settings, "zztest")


def test_client_group_identity_without_echoed_subject_descriptor_refuses(ado, settings):
    _onboard(ado, settings)
    del ado.idents[ado.ace("PHR-ZZTEST Approvers")]["subjectDescriptor"]
    with pytest.raises(ValueError, match="subjectDescriptor"):
        plans.plan_permissions_apply(ado, settings, "zztest")


def test_template_group_identity_mismatch_refuses(ado, settings):
    ident = ado.idents[ado.ace("PHR-ABC Approvers")]
    ident["subjectDescriptor"] = "vssgp.someone-else"
    with pytest.raises(ValueError, match="subjectDescriptor mismatch"):
        plans.plan_permissions_apply(ado, settings, "zztest")


def test_client_change_between_plan_and_apply_refused(ado, settings):
    _onboard(ado, settings)
    plan, res = plans.plan_permissions_apply(ado, settings, "zztest")
    view = {a["group"]: a for a in res["steps"][0]["aces"]}["PHR-ZZTEST Approvers"]
    assert view["before"] == "absent"
    assert view["after"] == {"allow": ["Read", "Contribute", "ManagePermissions"], "deny": []}
    ado.client_acl()["aces"][ado.ace("Readers")] = {"allow": 0, "deny": 2}   # a deny added by hand
    n = len(ado.writes)
    results = run(plan, settings, ado, apply=True)
    assert results[0].status == "failed" and "client permissions changed: create a new plan" in results[0].detail
    assert len(ado.writes) == n


def test_as_is_descriptor_swapped_same_name_refused(ado, settings):
    _onboard(ado, settings)
    plan, _ = plans.plan_permissions_apply(ado, settings, "zztest")
    old = "Microsoft.TeamFoundation.Identity;S-user"
    new = "Microsoft.TeamFoundation.Identity;S-impostor"
    ado.idents[new] = {**ado.idents[old], "descriptor": new}
    tpl_aces(ado)[new] = tpl_aces(ado).pop(old)
    n = len(ado.writes)
    results = run(plan, settings, ado, apply=True)
    assert results[0].status == "failed" and "different descriptor" in results[0].detail
    assert len(ado.writes) == n


def test_template_no_inherit_client_inherits_is_never_unchanged(ado, settings):
    _onboard(ado, settings)
    run(plans.plan_permissions_apply(ado, settings, "zztest")[0], settings, ado, apply=True)
    tpl = ado.acls[f"repoV2/{PID}/{ado.repos['PHR-ABC']['id']}"]
    tpl["inherit"] = False
    plan, res = plans.plan_permissions_apply(ado, settings, "zztest")
    assert res["steps"][0]["state"].startswith("blocked: inheritPermissions")
    for apply in (False, True):
        r = run(plan, settings, ado, apply=apply)[0]
        assert r.status == "failed" and "cannot turn inheritance off" in r.detail


def test_client_repo_resolving_to_template_repo_refused(ado, settings):
    _onboard(ado, settings)
    ado.repos["PHR-ZZTEST"] = dict(ado.repos["PHR-ABC"])
    with pytest.raises(ValueError, match="template repo"):
        plans.plan_permissions_apply(ado, settings, "zztest")


def test_other_client_as_is_names_warn_but_pipelines_pass(ado, settings):
    for gname in ("PHR-XYZ Readers", "PHR-Pipelines Readers"):
        ado.add_group(gname)
        tpl_aces(ado)[ado.ace(gname)] = {"allow": 2, "deny": 0}
    _plan, res = plans.plan_permissions_apply(ado, settings, "zztest")
    w = res["warnings"]["PHR-ZZTEST"]
    assert any("PHR-XYZ Readers" in x and "another client" in x for x in w)
    assert not any("PHR-Pipelines" in x for x in w)


def test_steps_functions_raise_scrubbed_value_errors(ado, settings, monkeypatch):
    monkeypatch.setenv("ADO_PAT", SECRET)
    real = ado.get_json

    def boom(url, params=None):
        if url.endswith("/projects/Proj"):
            raise AdoError(500, f"server echoed {SECRET}", url)
        return real(url, params)
    ado.get_json = boom
    for fn in (plans.steps_group_create, plans.steps_permissions_apply,
               plans.plan_group_create, plans.plan_permissions_apply):
        with pytest.raises(ValueError) as ei:
            fn(ado, settings, "zztest")
        assert SECRET not in str(ei.value)


def test_template_repo_missing(ado, settings):
    del ado.repos["PHR-ABC"]
    with pytest.raises(ValueError, match="repo template 'PHR-ABC' not found"):
        plans.plan_permissions_apply(ado, settings, "zztest")


def test_template_without_explicit_aces_gives_no_step(ado, settings):
    ado.acls[f"repoV2/{PID}/{ado.repos['PHR-ABC']['id']}"]["aces"] = {}
    plan, res = plans.plan_permissions_apply(ado, settings, "zztest")
    assert plan.steps == [] and res["warnings"]


def test_steps_functions_compose(ado, settings):
    g = plans.steps_group_create(ado, settings, "zztest", first_id=1)
    p = plans.steps_permissions_apply(ado, settings, "zztest", first_id=len(g) + 1)
    assert [s.id for s in g + p] == ["1", "2", "3"]
    assert ado.writes == []


def test_composed_plan_applies_in_order(ado, settings):
    from phr_devops.core.plans import new_plan
    ado.add_repo("PHR-ZZTEST")
    g = plans.steps_group_create(ado, settings, "zztest")
    p = plans.steps_permissions_apply(ado, settings, "zztest", first_id=len(g) + 1)
    plan = new_plan("onboard", g + p)
    assert statuses(run(plan, settings, ado, apply=True)) == ["changed", "changed", "changed"]
    assert statuses(run(plan, settings, ado, apply=True)) == ["unchanged"] * 3


# ------------------------------------------------------------------ secrets
def test_no_secret_values_in_plan_files_or_output(ado, settings, monkeypatch):
    monkeypatch.setenv("ADO_PAT", SECRET)
    ado.groups[0]["description"] = f"token {SECRET}"
    _onboard(ado, settings)
    gplan, gres = plans.plan_group_create(ado, settings, "zztest")
    pplan, pres = plans.plan_permissions_apply(ado, settings, "zztest")
    files = "".join(p.read_text(encoding="utf-8") for p in settings.plans_dir.glob("*.json"))
    assert SECRET not in files
    assert SECRET not in json.dumps(gres) and SECRET not in json.dumps(pres)


# ------------------------------------------- fix round 2: repo exists, groups missing
def test_existing_repo_missing_groups_baseline_catches_shared_deny(ado, settings):
    ado.add_repo("PHR-ZZTEST")
    g = plans.steps_group_create(ado, settings, "zztest")
    p = plans.steps_permissions_apply(ado, settings, "zztest", first_id=len(g) + 1)
    base = {b["group"]: b for b in p[0].params["client_baseline"]}
    assert base["PHR-ZZTEST Approvers"] == {"group": "PHR-ZZTEST Approvers", "absent": True}
    assert base["[Proj]\Readers"] == {"group": "[Proj]\Readers", "absent": True}
    ado.client_acl()["aces"][ado.ace("Readers")] = {"allow": 0, "deny": 2}   # hand-made deny
    from phr_devops.core.plans import new_plan
    results = run(new_plan("onboard", g + p), settings, ado, apply=True)
    assert statuses(results) == ["changed", "changed", "failed"]
    assert "client permissions changed: create a new plan" in results[2].detail
    assert ado.client_acl()["aces"][ado.ace("Readers")] == {"allow": 0, "deny": 2}


def test_existing_repo_missing_groups_normal_flow_passes(ado, settings):
    ado.add_repo("PHR-ZZTEST")
    ado.client_acl()["aces"]["Microsoft.TeamFoundation.Identity;S-user"] = {"allow": 2, "deny": 0}
    g = plans.steps_group_create(ado, settings, "zztest")
    p = plans.steps_permissions_apply(ado, settings, "zztest", first_id=len(g) + 1)
    assert {"group": "Some User", "allow": 2, "deny": 0} in p[0].params["client_baseline"]
    from phr_devops.core.plans import new_plan
    plan = new_plan("onboard", g + p)
    assert statuses(run(plan, settings, ado, apply=True)) == ["changed", "changed", "changed"]
    assert statuses(run(plan, settings, ado, apply=True)) == ["unchanged"] * 3


# ------------------------------------------- read-back after ACE Set (eventual consistency)
def _lagging_acl_reads(ado, monkeypatch, stale_reads):
    """After the ACE Set, the next ``stale_reads`` ACL reads still show the old entries."""
    import copy
    real_get, real_post = ado.get_json, ado.post_json
    state = {"snapshot": None, "left": 0}

    def post(url, body, params=None):
        if url == f"{O}/accesscontrolentries/{NS}":
            state["snapshot"] = real_get(f"{O}/accesscontrollists/{NS}",
                                         {"token": body["token"], "recurse": "false",
                                          "includeExtendedInfo": "false"})
            state["left"] = stale_reads
        return real_post(url, body, params)

    def get(url, params=None):
        if url == f"{O}/accesscontrollists/{NS}" and state["left"] > 0:
            state["left"] -= 1
            return copy.deepcopy(state["snapshot"])
        return real_get(url, params)
    monkeypatch.setattr(ado, "post_json", post)
    monkeypatch.setattr(ado, "get_json", get)
    slept = []
    monkeypatch.setattr("phr_devops.core.ado.time.sleep", slept.append)
    return slept


def test_permissions_read_back_waits_for_a_slow_ace_set(ado, settings, monkeypatch):
    _onboard(ado, settings)
    pplan, _ = plans.plan_permissions_apply(ado, settings, "zztest")
    slept = _lagging_acl_reads(ado, monkeypatch, stale_reads=2)
    results = run(pplan, settings, ado, apply=True)
    assert statuses(results) == ["changed"], results[0].detail
    assert slept == [3, 3]


def test_permissions_read_back_still_stale_says_write_was_accepted(ado, settings, monkeypatch):
    _onboard(ado, settings)
    pplan, _ = plans.plan_permissions_apply(ado, settings, "zztest")
    _lagging_acl_reads(ado, monkeypatch, stale_reads=99)
    results = run(pplan, settings, ado, apply=True)
    assert statuses(results) == ["failed"]
    assert "was accepted, but after 5 reads" in results[0].detail
    assert "create a new permissions plan to confirm" in results[0].detail


def test_collect_group_create_states_and_unchanged(ado, settings):
    s = plans.collect_group_create(ado, settings, "zztest", first_id=5)
    assert [st.id for st in s.steps] == [str(5 + i) for i in range(len(s.steps))] and s.steps
    assert set(s.states) == {st.id for st in s.steps}
    assert set(s.states.values()) == {"would_change"}
    run(new_plan("t", s.steps), settings, ado, apply=True)
    again = plans.collect_group_create(ado, settings, "zztest")
    assert again.steps == [] and again.unchanged and again.states == {}


def test_collect_permissions_apply_states_and_unchanged(ado, settings):
    ado.add_repo("PHR-ZZTEST")
    g = plans.collect_group_create(ado, settings, "zztest")
    s = plans.collect_permissions_apply(ado, settings, "zztest", first_id=7)
    assert [st.id for st in s.steps] == ["7"]
    assert s.states["7"].startswith("pending: needs")        # the groups do not exist yet
    run(new_plan("t", g.steps + s.steps), settings, ado, apply=True)
    now = plans.collect_permissions_apply(ado, settings, "zztest")
    assert now.steps == [] and now.unchanged and now.states == {}


def test_collect_from_info_refuses_a_missing_state(ado, settings):
    from phr_devops.core.plans import Step
    step = Step(id="1", kind="ensure_group", target="PHR-ZZTEST", summary="x", permission="p", params={})
    with pytest.raises(ValueError, match="no plan-time state"):
        plans.collect_from_info([step], {"extra": {}}, 1)


def test_collect_group_create_warnings_are_scrubbed_strings(ado, settings):
    s = plans.collect_group_create(ado, settings, "zztest")
    assert isinstance(s.warnings, list) and all(isinstance(w, str) for w in s.warnings)
