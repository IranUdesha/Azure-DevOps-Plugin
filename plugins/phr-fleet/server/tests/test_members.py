"""Members module, plan time (group-members Task 1): e-mail resolution, client group, add plan."""
import json

import pytest

from phr_fleet.core.ado import AdoError
from phr_fleet.core.plans import NotInOrgError, PlanStore, execute
from phr_fleet.core.settings import Settings
from phr_fleet.toolsets import registry as combined
from phr_fleet.toolsets.security import members

V = "https://v"
O = "https://o"
PID = "pid-1"
SCOPE = "scp.proj"

ADD_PARAMS = {"client", "target", "org", "project", "repo_template", "source_group", "group_name",
              "group_hash", "email", "user_descriptor"}


class FakeAdo:
    """Models Graph groups, Identities search (General), Graph descriptors / users and
    direct memberships. Records every read and every write."""
    vssps = V
    org_api = O
    core = "https://c"
    project = "Proj"

    def __init__(self, client_group=True, extra_template_group=False):
        self.n = 0
        self.reads = []
        self.writes = []
        self.groups = []
        self.users = {}         # casefolded email -> [identity, ...]
        self.graph_users = {}   # descriptor -> user dict
        self.by_id = {}         # identity id -> descriptor (Graph descriptors fallback)
        self.memberships = {}   # group descriptor -> set of member descriptors
        self.hide_reads = 0     # membership reads after a PUT that still do not show it
        self._hidden = None     # (group descriptor, member descriptor) of the last PUT
        self.add_group("PHR-ABC")
        self.add_group("Contributors")
        if extra_template_group:
            self.add_group("PHR-ABC Developers")
        if client_group:
            self.add_group("PHR-ZZTEST")

    def add_group(self, name):
        self.n += 1
        g = {"displayName": name, "descriptor": f"vssgp.g{self.n}", "principalName": f"[Proj]\\{name}"}
        self.groups.append(g)
        self.memberships[g["descriptor"]] = set()
        return g

    def group(self, name):
        return next(g for g in self.groups if g["displayName"] == name)

    def add_user(self, email, display="Some User", *, descriptor=None, with_subject=True,
                 graph=True, container=False, active=True, deleted=False):
        """Registers an identity (and, with ``graph``, its Graph user)."""
        self.n += 1
        descriptor = descriptor or f"aad.user{self.n}"
        ident = {"id": f"id-{self.n}", "providerDisplayName": display, "isContainer": container,
                 "isActive": active}
        if with_subject:
            ident["subjectDescriptor"] = descriptor
        else:
            self.by_id[ident["id"]] = descriptor
        self.users.setdefault(email.casefold(), []).append(ident)
        if graph:
            u = {"descriptor": descriptor, "displayName": display, "mailAddress": email}
            if deleted:
                u["isDeletedInOrigin"] = True
            self.graph_users[descriptor] = u
        return descriptor

    # ---- REST
    def get_json(self, url, params=None):
        self.reads.append((url, params))
        if url == f"{O}/projects/Proj":
            return {"id": PID}
        if url == f"{V}/graph/descriptors/{PID}":
            return {"value": SCOPE}
        if url == f"{V}/identities":
            assert params == {"searchFilter": "General", "filterValue": params["filterValue"],
                              "queryMembership": "None"}
            return {"count": 0, "value": list(self.users.get(params["filterValue"].casefold(), []))}
        if url.startswith(f"{V}/graph/descriptors/"):
            assert params["api-version"] == "7.1-preview.1"
            return {"value": self.by_id[url.rsplit("/", 1)[1]]}
        if url.startswith(f"{V}/graph/users/"):
            assert params["api-version"] == "7.1-preview.1"
            u = self.graph_users.get(url.rsplit("/", 1)[1])
            if u is None:
                raise AdoError(404, "no such user", url)
            return dict(u)
        if url.startswith(f"{V}/graph/memberships/"):
            assert params["api-version"] == "7.1-preview.1" and params["direction"] == "down"
            gd = url.rsplit("/", 1)[1]
            shown = set(self.memberships.get(gd, ()))
            if self._hidden and self._hidden[0] == gd and self.hide_reads > 0:
                self.hide_reads -= 1
                shown.discard(self._hidden[1])
            return {"count": 0, "value": [{"memberDescriptor": m, "containerDescriptor": gd}
                                          for m in sorted(shown)]}
        raise AdoError(404, "nf", url)

    def get_paged(self, url, params=None, key="value"):
        self.reads.append((url, params))
        assert url == f"{V}/graph/groups" and params["scopeDescriptor"] == SCOPE
        return list(self.groups)

    def post_json(self, *a, **k):
        self.writes.append(("POST", a))
        raise AssertionError("plan time must not write")

    def put_json(self, url, body=None, params=None):
        """Graph Memberships - Add: PUT .../graph/memberships/{member}/{group}."""
        self.writes.append(("PUT", (url, body, params)))
        prefix = f"{V}/graph/memberships/"
        assert url.startswith(prefix), url
        member, group = url[len(prefix):].split("/")
        self.memberships[group].add(member)
        self._hidden = (group, member)
        return {}

    def delete(self, *a, **k):
        self.writes.append(("DELETE", a))
        raise AssertionError("plan time must not write")


@pytest.fixture
def settings(tmp_path):
    return Settings(org="PeoplesHR", project="Proj", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=tmp_path / "home")


@pytest.fixture
def ado():
    return FakeAdo()


# ------------------------------------------------------------------ e-mails
def test_emails_normalised_and_deduplicated():
    assert members.normalise_emails([" Jane.Doe@X.com ", "jane.doe@x.com", "a@x.com"]) == \
        ["a@x.com", "Jane.Doe@X.com"]


def test_emails_string_refused():
    with pytest.raises(ValueError, match="must be a list"):
        members.normalise_emails("a@x.com;b@x.com")


@pytest.mark.parametrize("bad", [[], ["not-an-email"], ["a@x.com;b@x.com"], ["a@x.com,b@x.com"],
                                 [f"u{i}@x.com" for i in range(101)], ["a@x.com", 5], None])
def test_emails_invalid_empty_and_too_many_refused(bad):
    with pytest.raises(ValueError):
        members.normalise_emails(bad)


def test_emails_exactly_max_accepted():
    assert len(members.normalise_emails([f"u{i}@x.com" for i in range(100)])) == 100


# ------------------------------------------------------------- client group
def test_client_group_requires_exactly_one_template_group(settings):
    two = FakeAdo(extra_template_group=True)
    with pytest.raises(ValueError, match="exactly one") as e:
        members.client_group(two, settings, "PHR-ZZTEST")
    assert "PHR-ABC" in str(e.value) and "found 2" in str(e.value)
    one = FakeAdo(client_group=False)
    cg = members.client_group(one, settings, "PHR-ZZTEST")
    assert cg.group_name == "PHR-ZZTEST" and cg.source_group == "PHR-ABC"
    assert cg.group is None and cg.scope == SCOPE
    assert cg.template_descriptor == one.group("PHR-ABC")["descriptor"]


def test_client_group_found_when_it_exists(settings, ado):
    cg = members.client_group(ado, settings, "PHR-ZZTEST")
    assert cg.group["descriptor"] == ado.group("PHR-ZZTEST")["descriptor"]


def test_group_hash_depends_on_names(settings, ado):
    cg = members.client_group(ado, settings, "PHR-ZZTEST")
    other = members.client_group(ado, settings, "PHR-OTHER")
    assert members.group_hash(cg) != members.group_hash(other)
    assert members.group_hash(cg) == members.group_hash(cg)


# ------------------------------------------------------------------ org user
def test_org_user_resolves(ado):
    d = ado.add_user("jane@x.com", "Jane Doe")
    u = members.org_user(ado, "Jane@X.com")
    assert u == members.OrgUser(email="Jane@X.com", display="Jane Doe", descriptor=d)


def test_org_user_descriptor_fallback_via_graph_descriptors(ado):
    d = ado.add_user("jane@x.com", "Jane Doe", with_subject=False)
    assert members.org_user(ado, "jane@x.com").descriptor == d


def test_inactive_identity_ignored(ado):
    ado.add_user("jane@x.com", "Old Jane", active=False)
    d = ado.add_user("jane@x.com", "Jane")
    u = members.org_user(ado, "jane@x.com")
    assert u is not None and u.descriptor == d and u.display == "Jane"


def test_org_user_none_when_identity_missing_or_graph_404(ado):
    assert members.org_user(ado, "nobody@x.com") is None
    ado.add_user("directory@x.com", graph=False)     # in the directory, never added to the org
    assert members.org_user(ado, "directory@x.com") is None
    ado.add_user("gone@x.com", deleted=True)
    assert members.org_user(ado, "gone@x.com") is None


def test_org_user_group_and_duplicates_refused(ado):
    ado.add_user("team@x.com", container=True)
    with pytest.raises(ValueError, match="is a group; only users can be added"):
        members.org_user(ado, "team@x.com")
    ado.add_user("dup@x.com")
    ado.add_user("dup@x.com")
    with pytest.raises(ValueError, match=r"dup@x.com matches 2 identities; give a unique address"):
        members.org_user(ado, "dup@x.com")


def test_org_user_auth_errors_not_swallowed(ado):
    ado.add_user("jane@x.com")
    real = ado.get_json

    def forbidden(url, params=None):
        if url.startswith(f"{V}/graph/users/"):
            raise AdoError(403, "forbidden", url)
        return real(url, params)
    ado.get_json = forbidden
    with pytest.raises(AdoError):
        members.org_user(ado, "jane@x.com")


def test_not_in_org_message():
    m = members.not_in_org_message("a@x.com", "PeoplesHR")
    assert m == ("a@x.com is not a user in the Azure DevOps organization PeoplesHR: invite them with "
                 "the appropriate access level first, then plan again")


def test_resolve_org_users_keyed_by_casefold(ado, settings):
    ado.add_user("jane@x.com", "Jane")
    out = members.resolve_org_users(ado, settings, ["Jane@X.com"])
    assert set(out) == {"jane@x.com"} and out["jane@x.com"].email == "Jane@X.com"


# ------------------------------------------------------------------ add plan
def test_add_plan_lists_all_eight_not_in_org_emails_untruncated(ado, settings):
    ado.add_user("known@x.com")
    ghosts = [f"a-rather-long-unknown-address-number-{i}@example-company.com" for i in range(8)]
    with pytest.raises(NotInOrgError) as e:
        members.plan_group_add_members(ado, settings, "zztest", ghosts + ["known@x.com"])
    assert len(str(e.value)) > 500                       # longer than the generic error cap
    assert all(g in str(e.value) for g in ghosts) and "known@x.com" not in str(e.value)
    assert sorted(e.value.emails) == sorted(ghosts)
    assert "Invite them with the appropriate access level" in str(e.value)
    assert PlanStore(settings.plans_dir).list() == [] and ado.writes == []


def test_two_addresses_of_one_user_make_one_step(settings, ado):
    d = ado.add_user("jane@x.com", "Jane")
    ado.users["j.doe@x.com"] = list(ado.users["jane@x.com"])     # a second address, same identity
    plan, result = members.plan_group_add_members(ado, settings, "zztest", ["jane@x.com", "j.doe@x.com"])
    assert [s.params["email"] for s in plan.steps] == ["j.doe@x.com"]    # sorted first, kept as typed
    assert plan.steps[0].params["user_descriptor"] == d
    assert result["unchanged"] == ["jane@x.com is the same user as j.doe@x.com"]


def test_group_without_descriptor_fails_closed(settings, ado):
    del ado.group("PHR-ZZTEST")["descriptor"]
    ado.add_user("jane@x.com")
    with pytest.raises(ValueError, match="no descriptor"):
        members.plan_group_add_members(ado, settings, "zztest", ["jane@x.com"])
    assert PlanStore(settings.plans_dir).list() == []


def test_client_group_equal_to_template_group_refused(settings, ado):
    ado.group("PHR-ZZTEST")["descriptor"] = ado.group("PHR-ABC")["descriptor"]
    with pytest.raises(ValueError, match="is the template's group"):
        members.client_group(ado, settings, "PHR-ZZTEST")


def test_add_plan_refuses_every_not_in_org_email(ado, settings):
    ado.add_user("known@x.com")
    with pytest.raises(ValueError) as e:
        members.plan_group_add_members(ado, settings, "zztest",
                                       ["ghost1@x.com", "known@x.com", "ghost2@x.com"])
    msg = str(e.value)
    assert "ghost1@x.com" in msg and "ghost2@x.com" in msg and "known@x.com" not in msg
    assert "Invite them with the appropriate access level" in msg and "2 e-mail(s)" in msg
    assert PlanStore(settings.plans_dir).list() == []
    assert ado.writes == []


def test_add_plan_states(settings, ado):
    member = ado.add_user("in@x.com", "Already In")
    ado.add_user("out@x.com", "Not Yet")
    ado.memberships[ado.group("PHR-ZZTEST")["descriptor"]].add(member.upper())  # descriptors compare casefolded
    plan, result = members.plan_group_add_members(ado, settings, "zztest", ["out@x.com", "in@x.com"])
    assert [s.kind for s in plan.steps] == ["ensure_group_member"]
    assert plan.steps[0].summary == "add Not Yet <out@x.com> to group PHR-ZZTEST"
    assert result["unchanged"] == ["in@x.com is already a member of PHR-ZZTEST"]
    assert result["steps"][0]["state"] == "would_change"
    assert plan.title == "Add members to PHR-ZZTEST (PHR-ZZTEST): 1 user(s)"
    assert result["notes"] == ["Members are added only from the e-mails given; nobody is ever added to the "
                               "Azure DevOps organization, and nobody is removed."]


def test_add_plan_group_missing_is_pending(settings):
    fake = FakeAdo(client_group=False)
    fake.add_user("b@x.com", "Bee")
    fake.add_user("a@x.com", "Ay")
    plan, result = members.plan_group_add_members(fake, settings, "zztest", ["b@x.com", "a@x.com"])
    assert [s.params["email"] for s in plan.steps] == ["a@x.com", "b@x.com"]
    assert all("[pending: needs group PHR-ZZTEST (created by an earlier step)]" in s.summary
               for s in plan.steps)
    assert all(r["state"].startswith("pending: needs group PHR-ZZTEST") for r in result["steps"])
    assert not any(url.startswith(f"{V}/graph/memberships/") for url, _ in fake.reads)


def test_collect_members_add_states_and_ids(settings, ado):
    ado.add_user("a@x.com", "Ay")
    d = ado.add_user("b@x.com", "Bee")
    ado.add_user("c@x.com", "Cee")
    ado.memberships[ado.group("PHR-ZZTEST")["descriptor"]].add(d)
    ss = members.collect_members_add(ado, settings, "zztest", ["c@x.com", "b@x.com", "a@x.com"], first_id=5)
    assert [s.id for s in ss.steps] == ["5", "6"]
    assert [s.params["email"] for s in ss.steps] == ["a@x.com", "c@x.com"]
    assert ss.states == {"5": "would_change", "6": "would_change"}
    assert ss.unchanged == ["b@x.com is already a member of PHR-ZZTEST"]


def test_add_plan_params_and_saved(settings, ado):
    d = ado.add_user("jane@x.com", "Jane Doe")
    plan, result = members.plan_group_add_members(ado, settings, "zztest", [" Jane@X.com "])
    step = plan.steps[0]
    assert step.kind == "ensure_group_member" and step.target == "PHR-ZZTEST"
    assert set(step.params) == ADD_PARAMS
    assert step.params["user_descriptor"] == d and step.params["email"] == "Jane@X.com"
    assert step.params["target"] == "PHR-ZZTEST" and step.params["client"] == "PHR-ZZTEST"
    assert step.params["source_group"] == "PHR-ABC" and step.params["group_name"] == "PHR-ZZTEST"
    assert step.params["org"] == "PeoplesHR" and step.params["repo_template"] == "PHR-ABC"
    assert step.permission == members.PERMISSION_MEMBERS
    cg = members.client_group(ado, settings, "PHR-ZZTEST")
    assert step.params["group_hash"] == members.group_hash(cg)
    saved = PlanStore(settings.plans_dir).load(plan.id)
    assert [s.params for s in saved.steps] == [step.params]
    assert result["plan_id"] == plan.id and ado.writes == []
    json.dumps(result)


def test_add_plan_refuses_template_client(settings, ado):
    ado.add_user("jane@x.com")
    with pytest.raises(ValueError, match="template"):
        members.plan_group_add_members(ado, settings, "PHR-ABC", ["jane@x.com"])
    assert PlanStore(settings.plans_dir).list() == [] and ado.writes == []


def test_add_plan_scrubs_ado_errors(settings, ado, monkeypatch):
    monkeypatch.setenv("ADO_PAT", "Sup3rS3cretPat")
    ado.add_user("jane@x.com")

    def boom(url, params=None):
        raise AdoError(500, "Sup3rS3cretPat leaked", url)
    ado.get_json = boom
    with pytest.raises(ValueError) as e:
        members.plan_group_add_members(ado, settings, "zztest", ["jane@x.com"])
    assert "Sup3rS3cretPat" not in str(e.value)


# ------------------------------------------------------------------ add apply
def run(plan, settings, ado, apply=False):
    return execute(plan, combined.build_registry(settings), ado, apply=apply, audit_dir=settings.audit_dir)


@pytest.fixture
def no_sleep(monkeypatch):
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)


@pytest.fixture
def planned(settings, ado):
    d = ado.add_user("jane@x.com", "Jane Doe")
    plan, _ = members.plan_group_add_members(ado, settings, "zztest", ["jane@x.com"])
    return plan, d


def put_url(ado, user, group="PHR-ZZTEST"):
    return f"{V}/graph/memberships/{user}/{ado.group(group)['descriptor']}"


def test_add_apply_puts_membership_then_reapply_unchanged(settings, ado, planned, no_sleep):
    plan, d = planned
    assert [r.status for r in run(plan, settings, ado)] == ["would_change"] and ado.writes == []
    res = run(plan, settings, ado, apply=True)
    assert [r.status for r in res] == ["changed"]
    assert res[0].result == {"group": "PHR-ZZTEST", "email": "jane@x.com", "added": True}
    assert ado.writes == [("PUT", (put_url(ado, d), None, {"api-version": "7.1-preview.1"}))]
    again = run(plan, settings, ado, apply=True)
    assert [r.status for r in again] == ["unchanged"]
    assert "already a member of PHR-ZZTEST" in again[0].detail
    assert len(ado.writes) == 1


def test_add_apply_user_left_org_writes_nothing(settings, ado, planned, no_sleep):
    plan, _ = planned
    del ado.users["jane@x.com"]
    res = run(plan, settings, ado, apply=True)
    assert res[0].status == "failed" and "jane@x.com is no longer a user in the organization" in res[0].detail
    assert "nothing was written" in res[0].detail and ado.writes == []


def test_add_apply_email_now_other_user_refused(settings, ado, planned, no_sleep):
    plan, _ = planned
    del ado.users["jane@x.com"]
    ado.add_user("jane@x.com", "Other Jane", descriptor="aad.someone-else")
    res = run(plan, settings, ado, apply=True)
    assert res[0].status == "failed" and "user changed: create a new plan" in res[0].detail
    assert ado.writes == []


@pytest.mark.parametrize("new_name", ["PHR-ABC Renamed", "Renamed template"])
def test_add_apply_template_group_renamed_refused(settings, ado, planned, new_name, no_sleep):
    plan, _ = planned
    ado.group("PHR-ABC")["displayName"] = new_name
    res = run(plan, settings, ado, apply=True)
    assert res[0].status == "failed" and "template changed: create a new plan" in res[0].detail
    assert ado.writes == []


def test_add_apply_group_gone_writes_nothing(settings, ado, planned, no_sleep):
    plan, _ = planned
    ado.groups.remove(ado.group("PHR-ZZTEST"))
    res = run(plan, settings, ado, apply=True)          # check says pending, so execute fails the step
    assert res[0].status == "failed" and ado.writes == []
    # the group vanishes between check and apply: the ensurer itself refuses, never a PUT
    ens = members.MemberEnsurer(settings)
    with pytest.raises(ValueError, match=r"group PHR-ZZTEST not found; nothing was written"):
        ens.apply(plan.steps[0], ado)
    assert ado.writes == []


def test_onboard_style_pending_then_applies_after_group_exists(settings, no_sleep):
    fake = FakeAdo(client_group=False)
    fake.add_user("jane@x.com", "Jane")
    plan, _ = members.plan_group_add_members(fake, settings, "zztest", ["jane@x.com"])
    assert [r.status for r in run(plan, settings, fake)] == ["pending"]
    assert [r.status for r in run(plan, settings, fake, apply=True)] == ["failed"] and fake.writes == []
    fake.add_group("PHR-ZZTEST")
    assert [r.status for r in run(plan, settings, fake, apply=True)] == ["changed"]
    assert len(fake.writes) == 1


def test_add_apply_readback_delay(settings, ado, planned, no_sleep):
    plan, _ = planned
    ado.hide_reads = 2                                 # shown on the 3rd read after the write
    assert [r.status for r in run(plan, settings, ado, apply=True)] == ["changed"]


def test_add_apply_readback_never_shows_says_slow(settings, ado, planned, no_sleep):
    plan, _ = planned
    ado.hide_reads = 99
    res = run(plan, settings, ado, apply=True)
    assert res[0].status == "failed"
    assert res[0].detail.endswith("Azure DevOps may be slow to show it: plan again to confirm "
                                  "(it shows unchanged if the write landed)")
    assert len(ado.writes) == 1


def test_apply_rechecks_org_user_right_before_the_write(settings, ado, planned, no_sleep):
    plan, _ = planned
    real, calls = ado.get_json, {"n": 0}

    def flaky(url, params=None):
        if url.startswith(f"{V}/graph/users/"):
            calls["n"] += 1
            if calls["n"] >= 3:                         # check, apply's first look, then the re-check
                raise AdoError(404, "gone", url)
        return real(url, params)
    ado.get_json = flaky
    res = run(plan, settings, ado, apply=True)
    assert res[0].status == "failed" and "no longer a user" in res[0].detail and ado.writes == []


def test_registry_has_member_kind_once(settings):
    reg = combined.build_registry(settings)
    assert "ensure_group_member" in reg and members.KINDS == ("ensure_group_member",)
    assert set(members.registry(settings)) == set(members.KINDS)
    assert "ensure_group_member_removed" not in reg


def test_never_writes_template_group(settings, ado, planned, no_sleep):
    plan, _ = planned
    plan.steps[0].params["group_name"] = "PHR-ABC"
    res = run(plan, settings, ado, apply=True)
    assert res[0].status == "failed" and ado.writes == []
    with pytest.raises(ValueError, match="template changed"):
        members.MemberEnsurer(settings).apply(plan.steps[0], ado)
    assert ado.writes == []


def test_apply_refuses_template_client_target(settings, ado, planned):
    plan, _ = planned
    s = plan.steps[0]
    s.target = s.params["target"] = s.params["client"] = "PHR-ABC"
    with pytest.raises(PermissionError, match="template"):
        members.MemberEnsurer(settings).apply(s, ado)
    assert ado.writes == []


def test_apply_refuses_when_client_group_is_the_template_group(settings, ado, planned, monkeypatch):
    plan, _ = planned
    cg = members.client_group(ado, settings, "PHR-ZZTEST")
    monkeypatch.setattr(members, "client_group", lambda a, s, n: members.ClientGroup(
        cg.scope, cg.source_group, cg.group_name, cg.group["descriptor"], cg.group))
    with pytest.raises(PermissionError, match="template"):
        members.MemberEnsurer(settings).apply(plan.steps[0], ado)
    assert ado.writes == []


@pytest.mark.parametrize("empty", ["email", "user_descriptor", "group_hash"])
def test_verify_empty_key_refused(settings, ado, planned, empty):
    plan, _ = planned
    plan.steps[0].params[empty] = ""
    with pytest.raises(ValueError, match="is missing"):
        members.MemberEnsurer(settings).check(plan.steps[0], ado)


@pytest.mark.parametrize("drop", ["email", "user_descriptor", "group_hash", "org"])
def test_verify_missing_key_refused(settings, ado, planned, drop):
    plan, _ = planned
    del plan.steps[0].params[drop]
    with pytest.raises(ValueError, match="is missing"):
        members.MemberEnsurer(settings).check(plan.steps[0], ado)


def test_verify_different_target_settings_refused(settings, ado, planned, tmp_path):
    plan, _ = planned
    other = Settings(org="Other", project="Proj", release_template="PHR-ABC", repo_template="PHR-ABC",
                     home=tmp_path / "h2")
    with pytest.raises(ValueError, match="plan was made for a different target"):
        members.MemberEnsurer(other).check(plan.steps[0], ado)
    plan.steps[0].params["client"] = "PHR-OTHER"
    with pytest.raises(ValueError, match="not PHR-ZZTEST"):
        members.MemberEnsurer(settings).check(plan.steps[0], ado)
