"""access_plan_apply: fixed read-only standard for client groups (ADR-0019)."""
import copy
import json

import pytest

from phr_devops.core.ado import AdoError
from phr_devops.core.plans import execute, new_plan
from phr_devops.core.settings import Settings
from phr_devops.toolsets import registry as combined
from phr_devops.toolsets.security import access

from test_security_plans import NS as GIT_NS, O, PID, C
from test_security_plans import FakeAdo as SecurityFakeAdo

PNS, BNS, RNS = access.PROJECT_NAMESPACE, access.BUILD_NAMESPACE, access.RELEASE_NAMESPACE
PROJECT_TOKEN = f"$PROJECT:vstfs:///Classification/TeamProject/{PID}"
CI_TOKEN = f"{PID}/PHR-ZZTEST/20"
REL_TOKEN = f"{PID}/5"
ACTIONS = {
    PNS: [{"bit": 1, "name": "GENERIC_READ"}, {"bit": 2, "name": "GENERIC_WRITE"}],
    BNS: [{"bit": 1, "name": "ViewBuilds"}, {"bit": 2, "name": "EditBuildQuality"},
          {"bit": 128, "name": "ViewBuildDefinition"}],
    RNS: [{"bit": 1, "name": "ViewReleaseDefinition"}, {"bit": 2, "name": "EditReleaseDefinition"},
          {"bit": 16, "name": "ViewReleases"}],
}


class FakeAdo(SecurityFakeAdo):
    """Security fake plus security namespaces, build and release definitions, and ACLs
    in the Project, Build and ReleaseManagement namespaces (ACE Set merge false replaces)."""

    def __init__(self, client=True):
        super().__init__()
        self.actions = copy.deepcopy(ACTIONS)
        self.build_defs = [{"id": 10, "name": "PHR-ABC", "path": "\\PHR-ABC"}]
        self.release_defs = {"PHR-ABC": {"id": 1, "name": "PHR-ABC", "path": "\\"}}
        self.ns_acls = {PNS: {}, BNS: {f"{PID}/PHR-ABC/10": {self.ace("PHR-ABC Developers"): {"allow": 129, "deny": 0}}},
                        RNS: {f"{PID}/1": {self.ace("PHR-ABC Developers"): {"allow": 17, "deny": 0}}}}
        if client:
            self.add_client()

    def add_client(self, ci=True, release=True):
        self.add_group("PHR-ZZTEST Approvers")
        self.add_group("PHR-ZZTEST Developers")
        if ci:
            self.build_defs.append({"id": 20, "name": "PHR-ZZTEST", "path": "\\PHR-ZZTEST"})
        if release:
            self.release_defs["PHR-ZZTEST"] = {"id": 5, "name": "PHR-ZZTEST", "path": "\\"}

    def entry(self, ns, token, group):
        return self.ns_acls[ns].get(token, {}).get(self.ace(group))

    def get_json(self, url, params=None):
        for ns in (PNS, BNS, RNS):
            if url == f"{O}/securitynamespaces/{ns}":
                self.reads.append((url, params))
                return {"count": 1, "value": [{"namespaceId": ns, "actions": self.actions[ns]}]}
            if url == f"{O}/accesscontrollists/{ns}":
                self.reads.append((url, params))
                tok = params["token"]
                if params["recurse"] == "true":
                    hits = [t for t in self.ns_acls[ns] if t.lower().startswith(tok.lower())]
                else:
                    hits = [t for t in self.ns_acls[ns] if t.lower() == tok.lower()]
                return {"count": len(hits), "value": [
                    {"token": t, "inheritPermissions": True,
                     "acesDictionary": {d: {"descriptor": d, **v} for d, v in self.ns_acls[ns][t].items()}}
                    for t in hits]}
        return super().get_json(url, params)

    def get_paged(self, url, params=None, key="value"):
        if url == f"{C}/build/definitions":
            self.reads.append((url, params))
            return [dict(d) for d in self.build_defs if d["name"].lower() == params["name"].lower()]
        return super().get_paged(url, params, key)

    def find_release_definition(self, name):
        d = self.release_defs.get(name)
        return dict(d) if d else None

    def post_json(self, url, body, params=None):
        for ns in (PNS, BNS, RNS):
            if url == f"{O}/accesscontrolentries/{ns}":
                self.writes.append((url, json.loads(json.dumps(body)), params))
                assert body["merge"] is False
                acl = self.ns_acls[ns].setdefault(body["token"], {})
                for e in body["accessControlEntries"]:
                    acl[e["descriptor"]] = {"allow": e["allow"], "deny": e["deny"]}
                return {"count": len(body["accessControlEntries"]), "value": body["accessControlEntries"]}
        return super().post_json(url, body, params)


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


GROUPS = ("PHR-ZZTEST Approvers", "PHR-ZZTEST Developers")


# --------------------------------------------------------------------- plan
def test_kinds_registered(settings):
    reg = combined.build_registry(settings)
    assert set(access.KINDS) <= set(reg)


def test_plan_writes_nothing_and_lists_three_steps(ado, settings):
    plan, res = access.plan_access_apply(ado, settings, "zztest")
    assert ado.writes == []
    assert [s.kind for s in plan.steps] == list(access.KINDS)
    assert all(s.target == "PHR-ZZTEST" and s.params["target"] == "PHR-ZZTEST" for s in plan.steps)
    assert plan.steps[0].params["bits"] == {"GENERIC_READ": 1}
    assert plan.steps[1].params["bits"] == {"ViewBuilds": 1, "ViewBuildDefinition": 128}
    assert plan.steps[2].params["bits"] == {"ViewReleaseDefinition": 1, "ViewReleases": 16}
    assert plan.steps[0].params["group_names"] == list(GROUPS)
    for st in res["steps"]:
        assert st["state"].startswith("would add read access for PHR-ZZTEST Approvers, PHR-ZZTEST Developers")
    assert res["warnings"] == {}


def test_apply_adds_only_allow_bits_and_keeps_others(ado, settings):
    dev = ado.ace("PHR-ZZTEST Developers")
    ado.ns_acls[BNS][CI_TOKEN] = {dev: {"allow": 2, "deny": 64}}     # other bits: kept
    plan, _ = access.plan_access_apply(ado, settings, "zztest")
    results = run(plan, settings, ado, apply=True)
    assert statuses(results) == ["changed"] * 3, [r.detail for r in results]
    for g in GROUPS:
        assert ado.entry(PNS, PROJECT_TOKEN, g) == {"allow": 1, "deny": 0}
        assert ado.entry(RNS, REL_TOKEN, g) == {"allow": 17, "deny": 0}
    assert ado.entry(BNS, CI_TOKEN, "PHR-ZZTEST Approvers") == {"allow": 129, "deny": 0}
    assert ado.entry(BNS, CI_TOKEN, "PHR-ZZTEST Developers") == {"allow": 2 | 129, "deny": 64}
    tokens = [w[1]["token"] for w in ado.writes]
    assert tokens == [PROJECT_TOKEN, CI_TOKEN, REL_TOKEN]
    # nothing written for a template group or on the template's tokens
    assert f"{PID}/PHR-ABC/10" not in tokens and f"{PID}/1" not in tokens


def test_replan_unchanged_and_reapply_writes_nothing(ado, settings):
    plan, _ = access.plan_access_apply(ado, settings, "zztest")
    run(plan, settings, ado, apply=True)
    n = len(ado.writes)
    again, res = access.plan_access_apply(ado, settings, "zztest")
    assert [s["state"] for s in res["steps"]] == ["unchanged"] * 3
    assert statuses(run(plan, settings, ado, apply=True)) == ["unchanged"] * 3
    assert statuses(run(again, settings, ado, apply=True)) == ["unchanged"] * 3
    assert len(ado.writes) == n


def test_explicit_deny_is_never_overridden(ado, settings):
    ado.ns_acls[RNS][REL_TOKEN] = {ado.ace("PHR-ZZTEST Developers"): {"allow": 0, "deny": 16}}
    plan, res = access.plan_access_apply(ado, settings, "zztest")
    assert res["steps"][2]["state"] == "blocked: PHR-ZZTEST Developers: ViewReleases explicitly denied"
    results = run(plan, settings, ado, apply=True)
    assert statuses(results) == ["changed", "changed", "failed"]
    assert "never overrides a Deny" in results[2].detail
    assert ado.entry(RNS, REL_TOKEN, "PHR-ZZTEST Developers") == {"allow": 0, "deny": 16}


def test_pending_until_ci_and_release_exist(settings, monkeypatch):
    monkeypatch.setattr("phr_devops.core.ado.time.sleep", lambda s: None)   # apply re-checks pending
    ado = FakeAdo(client=False)
    ado.add_client(ci=False, release=False)
    plan, res = access.plan_access_apply(ado, settings, "zztest")
    assert res["steps"][1]["state"].startswith("pending: needs CI definition PHR-ZZTEST")
    assert "[pending: needs release definition PHR-ZZTEST" in plan.steps[2].summary
    assert statuses(run(plan, settings, ado)) == ["would_change", "pending", "pending"]
    results = run(plan, settings, ado, apply=True)
    assert statuses(results) == ["changed", "failed", "skipped"]
    assert "dependency missing" in results[1].detail
    # the CI and release appear: the same plan now applies, without the pending note
    ado.build_defs.append({"id": 20, "name": "PHR-ZZTEST", "path": "\\PHR-ZZTEST"})
    ado.release_defs["PHR-ZZTEST"] = {"id": 5, "name": "PHR-ZZTEST", "path": "\\"}
    results = run(plan, settings, ado, apply=True)
    assert statuses(results) == ["unchanged", "changed", "changed"]
    assert "pending" not in results[2].detail


def test_pending_when_groups_missing(settings):
    ado = FakeAdo(client=False)
    plan, res = access.plan_access_apply(ado, settings, "zztest")
    assert all(s["state"].startswith("pending: needs group PHR-ZZTEST Approvers") for s in res["steps"])
    assert statuses(run(plan, settings, ado)) == ["pending"] * 3


def test_release_in_a_folder_uses_folder_token(ado, settings):
    ado.release_defs["PHR-ZZTEST"]["path"] = "\\Clients"
    plan, _ = access.plan_access_apply(ado, settings, "zztest")
    run(plan, settings, ado, apply=True)
    assert ado.entry(RNS, f"{PID}/Clients/5", "PHR-ZZTEST Developers") == {"allow": 17, "deny": 0}


# ------------------------------------------------------------- fail closed
def test_missing_namespace_action_refuses_the_plan(ado, settings):
    ado.actions[BNS] = [a for a in ado.actions[BNS] if a["name"] != "ViewBuildDefinition"]
    with pytest.raises(ValueError, match="has no action 'ViewBuildDefinition'"):
        access.plan_access_apply(ado, settings, "zztest")
    assert ado.writes == []


def test_changed_bits_or_groups_make_the_plan_stale(ado, settings):
    plan, _ = access.plan_access_apply(ado, settings, "zztest")
    ado.actions[PNS][0]["bit"] = 4
    results = run(plan, settings, ado, apply=True)
    assert statuses(results)[0] == "failed" and "template changed" in results[0].detail
    ado.actions[PNS][0]["bit"] = 1
    ado.add_group("PHR-ABC Readers")       # a new template group: the group list differs
    results = run(plan, settings, ado, apply=True)
    assert statuses(results)[0] == "failed" and "template changed" in results[0].detail
    assert ado.writes == []


def test_unexpected_template_token_form_refuses(ado, settings):
    ado.ns_acls[BNS] = {f"{PID}/10": {ado.ace("PHR-ABC Developers"): {"allow": 1, "deny": 0}}}
    with pytest.raises(ValueError, match="token form is unknown"):
        access.plan_access_apply(ado, settings, "zztest")


def test_template_without_explicit_entries_warns_live_check(ado, settings):
    ado.ns_acls[BNS] = {}
    _plan, res = access.plan_access_apply(ado, settings, "zztest")
    assert any("LIVE CHECK" in w and "CI pipeline" in w for w in res["warnings"]["PHR-ZZTEST"])


def test_write_guard_refuses_non_target_and_template(ado, settings):
    plan, _ = access.plan_access_apply(ado, settings, "zztest")
    narrow = Settings(org="o", project="Proj", release_template="PHR-ABC", repo_template="PHR-ABC",
                      home=settings.home, write_targets=("PHR-OTHER",))
    assert "write guard" in run(plan, narrow, ado, apply=True)[0].detail
    for s in plan.steps:
        s.target = s.params["target"] = s.params["client"] = "PHR-ABC"
    assert "never a write target" in run(plan, settings, ado, apply=True)[0].detail
    assert ado.writes == []
    with pytest.raises(ValueError):
        access.plan_access_apply(ado, settings, "PHR-ABC")


def test_release_resolving_to_the_template_is_refused(ado, settings):
    plan, _ = access.plan_access_apply(ado, settings, "zztest")
    ado.release_defs["PHR-ZZTEST"]["id"] = 1         # same definition as the template
    results = run(plan, settings, ado, apply=True)
    assert results[2].status == "failed" and "release template" in results[2].detail
    assert all(w[1]["token"] != f"{PID}/1" for w in ado.writes)


def test_plan_for_other_release_template_refused(ado, settings):
    plan, _ = access.plan_access_apply(ado, settings, "zztest")
    other = Settings(org="o", project="Proj", release_template="PHR-XYZ", repo_template="PHR-ABC",
                     home=settings.home, write_targets=("PHR-ZZTEST",))
    results = execute(plan, combined.build_registry(other), ado, apply=True, audit_dir=other.audit_dir,
                      continue_on_error=True)
    assert results[2].status == "failed" and "different target" in results[2].detail


def test_read_back_waits_then_reports_accepted(ado, settings, monkeypatch):
    slept = []
    monkeypatch.setattr("phr_devops.core.ado.time.sleep", slept.append)
    real_get = ado.get_json
    state = {"stale": 0, "snapshot": None}
    real_post = ado.post_json

    def post(url, body, params=None):
        state["snapshot"] = real_get(url.replace("accesscontrolentries", "accesscontrollists"),
                                     {"token": body["token"], "recurse": "false", "includeExtendedInfo": "false"})
        state["stale"] = 99
        return real_post(url, body, params)

    def get(url, params=None):
        if "/accesscontrollists/" in url and params.get("recurse") == "false" and state["stale"] > 0:
            state["stale"] -= 1
            return copy.deepcopy(state["snapshot"])
        return real_get(url, params)
    monkeypatch.setattr(ado, "post_json", post)
    monkeypatch.setattr(ado, "get_json", get)
    plan, _ = access.plan_access_apply(ado, settings, "zztest")
    results = run(plan, settings, ado, apply=True)
    assert results[0].status == "failed"
    assert "was accepted, but after 5 reads" in results[0].detail and "new access plan" in results[0].detail
    assert slept == [3] * 4


def test_plan_file_holds_no_bodies_or_descriptors(ado, settings):
    plan, _ = access.plan_access_apply(ado, settings, "zztest")
    text = (settings.plans_dir / f"{plan.id}.json").read_text(encoding="utf-8")
    assert "Microsoft.TeamFoundation.Identity" not in text and "accessControlEntries" not in text
    assert GIT_NS not in text


def test_unrelated_404_is_reported(ado, settings, monkeypatch):
    monkeypatch.setattr(ado, "find_release_definition",
                        lambda name: (_ for _ in ()).throw(AdoError(400, "More than one", "u")))
    with pytest.raises(ValueError, match="More than one"):
        access.plan_access_apply(ado, settings, "zztest")


def test_stage_token_ending_in_the_template_id_is_not_a_definition_token(ado, settings):
    ado.ns_acls[RNS] = {f"{PID}/7/Environment/1": {ado.ace("PHR-ABC Developers"): {"allow": 1, "deny": 0}}}
    _plan, res = access.plan_access_apply(ado, settings, "zztest")
    assert any("LIVE CHECK" in w and "release pipeline" in w for w in res["warnings"]["PHR-ZZTEST"])


def test_backslash_template_token_refuses(ado, settings):
    ado.ns_acls[BNS] = {f"{PID}\\PHR-ABC\\10": {ado.ace("PHR-ABC Developers"): {"allow": 1, "deny": 0}}}
    with pytest.raises(ValueError, match="token form is unknown"):
        access.plan_access_apply(ado, settings, "zztest")


def test_collect_access_apply_states_and_unchanged(ado, settings):
    s = access.collect_access_apply(ado, settings, "zztest", first_id=5)
    assert [st.id for st in s.steps] == ["5", "6", "7"]
    assert set(s.states) == {"5", "6", "7"}
    assert all(v == "would_change" for v in s.states.values())
    run(new_plan("t", s.steps), settings, ado, apply=True)
    again = access.collect_access_apply(ado, settings, "zztest")
    assert again.steps == [] and again.unchanged and again.states == {}


def test_collect_access_apply_keeps_blocked_and_pending(ado, settings):
    ado.ns_acls[RNS][REL_TOKEN] = {ado.ace("PHR-ZZTEST Developers"): {"allow": 0, "deny": 16}}
    s = access.collect_access_apply(ado, settings, "zztest")
    assert s.states["3"] == "blocked: PHR-ZZTEST Developers: ViewReleases explicitly denied"
    assert s.states["1"] == "would_change"
    pend = FakeAdo(client=False)
    s = access.collect_access_apply(pend, settings, "zztest", first_id=2)
    assert set(s.states) == {"2", "3", "4"}
    assert all(v.startswith("pending: needs group PHR-ZZTEST Approvers") for v in s.states.values())
