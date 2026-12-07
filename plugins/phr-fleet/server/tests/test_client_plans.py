"""Client plans (Phase 6 Task 5): client_plan_onboard and client_plan_change.

Composition tests patch the ``collect_*`` builders (each is covered by its own toolset's
tests). The end-to-end test uses a REDUCED integration fake: one in-memory "world" with
fake collectors and ensurers for the seven areas, run through the real ``compose``,
``PlanStore`` and ``core.plans.execute``. Combining every toolset's full fake was
impractical (each models its own Azure DevOps REST surface).
"""
import json
from typing import Any, Dict, List

import anyio
import pytest

from phr_fleet import server
from phr_fleet.core import plans as core_plans
from phr_fleet.core.plans import PlanStore, Step, StepSet, execute
from phr_fleet.core.settings import Settings
from phr_fleet.mcp_support import READ_ONLY, with_next
from phr_fleet.toolsets.clients import plans as cp
from phr_fleet.toolsets.clients import tools as client_tools

CLIENT = "PHR-ZZTEST"
SECRET = "S3cret-value-never-shown-0123"
KINDS = [("repo", "ensure_repo"), ("ci", "ensure_build_folder"), ("release", "ensure_release_created"),
         ("groups", "ensure_group"), ("permissions", "ensure_repo_permissions"),
         ("policies", "ensure_branch_policy"), ("access", "ensure_project_access")]
ORDER = "repo -> CI -> release -> groups -> permissions -> policies -> access"


@pytest.fixture
def settings(tmp_path):
    return Settings(org="o", project="Proj", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=tmp_path / "home")


class FakeAdo:
    def __init__(self, release=None):
        self.release = release

    def find_release_definition(self, name):
        return self.release


def _step(kind, target=CLIENT, sid="1"):
    return Step(sid, kind, target, f"{kind} {target}", "perm", {"target": target})


def _patch_parts(monkeypatch, present=()):
    """Every collector returns one step of its kind (none when its area is in ``present``)."""
    calls: List[str] = []

    def make(area, kind):
        def collect(ado, settings, client, *a, **kw):
            calls.append(area)
            if area in present:
                return StepSet([], unchanged=[f"{area} ok"])
            return StepSet([_step(kind)], ["w-" + area], {"1": "would_change"})
        return collect
    for area, kind in KINDS:
        if area == "release":
            monkeypatch.setattr(cp, "collect_release_create",
                                lambda ado, s, inputs, *, first_id=1, _m=make("release", kind):
                                _m(ado, s, inputs["client"]))
        else:
            monkeypatch.setattr(cp, f"collect_{ {'repo': 'repo_create', 'groups': 'group_create', 'permissions': 'permissions_apply', 'ci': 'ci_create', 'policies': 'policy_apply', 'access': 'access_apply'}[area] }",
                                make(area, kind))
    return calls


def test_onboard_composes_all_stages_in_order(settings, monkeypatch):
    calls = _patch_parts(monkeypatch)
    plan, result = cp.plan_client_onboard(FakeAdo(), settings, {"client": "zztest", "deployment_group": "dg"})
    assert sorted(calls) == sorted(cp.ONBOARD_ORDER)
    assert [s.kind for s in plan.steps] == [k for _, k in KINDS]
    assert [s["id"] for s in result["steps"]] == [str(n) for n in range(1, 8)]
    assert all(s["state"] == "would_change" for s in result["steps"])
    assert result["clients"] == [CLIENT]
    assert result["confirm_format"] == "<plan id> 1"
    assert len(result["warnings"][CLIENT]) == 7
    assert PlanStore(settings.plans_dir).load(result["plan_id"]).states == plan.states


def test_onboard_order_puts_groups_after_release():
    assert cp.ONBOARD_ORDER == ("repo", "ci", "release", "groups", "permissions", "policies", "access")


def test_onboard_refusal_after_release_names_the_way_out(settings, monkeypatch):
    # New order (ADR-0022): the release exists before groups, so a failure in groups,
    # permissions, policies or access leaves a client that onboarding refuses.
    calls = _patch_parts(monkeypatch)
    with pytest.raises(ValueError) as e:
        cp.plan_client_onboard(FakeAdo({"name": CLIENT}), settings, {"client": "ZZTEST", "deployment_group": "dg"})
    msg = " ".join(str(e.value).split())
    assert "apply the same onboarding plan id again" in msg
    assert "group_plan_create, permissions_plan_apply, policy_plan_apply and access_plan_apply, in that order" in msg
    assert calls == []


def test_onboard_refused_when_release_exists(settings, monkeypatch):
    calls = _patch_parts(monkeypatch)
    with pytest.raises(ValueError, match="PHR-ZZTEST already has a release definition: use client_plan_change"):
        cp.plan_client_onboard(FakeAdo({"name": CLIENT}), settings, {"client": "ZZTEST", "deployment_group": "dg"})
    assert calls == [] and not settings.plans_dir.exists()


def test_half_onboarded_client_plans_only_what_is_missing(settings, monkeypatch):
    _patch_parts(monkeypatch, present=("repo", "groups"))
    plan, result = cp.plan_client_onboard(FakeAdo(), settings, {"client": "ZZTEST", "deployment_group": "dg"})
    assert [s.kind for s in plan.steps] == [k for a, k in KINDS if a not in ("repo", "groups")]
    assert result["unchanged"] == [f"{CLIENT}: repo ok", f"{CLIENT}: groups ok"]


def test_nothing_to_do_returns_plan_id_with_unchanged(settings, monkeypatch):
    _patch_parts(monkeypatch, present=tuple(a for a, _ in KINDS))
    plan, result = cp.plan_client_onboard(FakeAdo(), settings, {"client": "ZZTEST", "deployment_group": "dg"})
    assert plan.steps == [] and result["clients"] == [] and result["plan_id"] == plan.id
    assert result["unchanged"] == [CLIENT]
    assert "Nothing to change" in with_next(result)["next"]


def test_onboard_refuses_template_client(settings, monkeypatch):
    calls = _patch_parts(monkeypatch)
    with pytest.raises(ValueError, match="template"):
        cp.plan_client_onboard(FakeAdo(), settings, {"client": "ABC", "deployment_group": "dg"})
    assert calls == []


def test_change_refused_without_release(settings):
    with pytest.raises(ValueError, match="no release definition|does not exist"):
        cp.plan_client_change(FakeAdo(None), settings, {"client": "ZZTEST"}, sync=True)


def test_change_passes_inputs_and_flags_to_the_release_collector(settings, monkeypatch):
    seen = {}

    def fake(ado, s, inputs, *, sync, allow_stage_removal=False, allow_sync_loss=False, first_id=1):
        seen.update(inputs=dict(inputs), sync=sync, asr=allow_stage_removal, asl=allow_sync_loss)
        return StepSet([_step("ensure_release_sync")], ["w"], {"1": "would_change"})
    monkeypatch.setattr(cp, "collect_release_change", fake)
    plan, result = cp.plan_client_change(FakeAdo({"name": CLIENT}), settings, {"client": "ZZTEST", "secrets": ["A"]},
                                         sync=False, allow_stage_removal=True, allow_sync_loss=True)
    assert seen == {"inputs": {"client": "ZZTEST", "secrets": ["A"]}, "sync": False, "asr": True, "asl": True}
    assert result["clients"] == [CLIENT] and result["steps"][0]["state"] == "would_change"
    assert result["confirm_format"] == "<plan id> 1"


def test_change_with_no_release_step_is_unchanged(settings, monkeypatch):
    monkeypatch.setattr(cp, "collect_release_change", lambda *a, **k: StepSet([], unchanged=[CLIENT]))
    plan, result = cp.plan_client_change(FakeAdo({"name": CLIENT}), settings, {"client": "ZZTEST"}, sync=True)
    assert plan.steps == [] and result["unchanged"] == [CLIENT] and result["clients"] == []


def test_credential_looking_value_refused_and_nothing_saved(settings, monkeypatch):
    bad = {"client": "ZZTEST", "deployment_group": "dg", "variables": {"token": "ghp_" + "a" * 36}}
    with pytest.raises(ValueError, match="looks like a credential"):
        cp.plan_client_onboard(FakeAdo(), settings, bad)
    assert not settings.plans_dir.exists()


def test_plan_file_has_secret_names_only(settings, monkeypatch):
    from phr_fleet.toolsets.release.plans import collect_release_create
    _patch_parts(monkeypatch)
    # Final review: a REAL credential-looking value, through the real release input check
    # (the other areas stay faked): refused, its value never echoed, and no plan file saved.
    monkeypatch.setattr(cp, "collect_release_create", collect_release_create)
    with pytest.raises(ValueError) as ei:
        cp.plan_client_onboard(FakeAdo(), settings, {"client": "ZZTEST", "deployment_group": "dg",
                                                     "secrets": ["DB_PASSWORD"],
                                                     "variables": {"ConnStr": "Password=" + SECRET}})
    assert "credential" in str(ei.value) and SECRET not in str(ei.value)
    assert not settings.plans_dir.exists()

    def release(ado, s, inputs, *, first_id=1):
        st = _step("ensure_release_created")
        st.params["inputs"] = dict(inputs)
        return StepSet([st], [], {"1": "would_change"})
    monkeypatch.setattr(cp, "collect_release_create", release)
    _, result = cp.plan_client_onboard(FakeAdo(), settings, {"client": "ZZTEST", "deployment_group": "dg",
                                                            "secrets": ["DB_PASSWORD"]})
    text = (settings.plans_dir / f"{result['plan_id']}.json").read_text(encoding="utf-8")
    assert "DB_PASSWORD" in text and SECRET not in text


# ---------------------------------------------------------- reduced end-to-end
class World:
    """In-memory Azure DevOps: which of the seven areas exist for the client."""

    def __init__(self):
        self.done = set()
        self.writes: List[str] = []

    def release_exists(self):
        return "release" in self.done


class WorldEnsurer:
    def __init__(self, world, area):
        self.world, self.area = world, area

    def check(self, step, ado):
        return f"{self.area} exists" if self.area in self.world.done else False

    def apply(self, step, ado):
        self.world.done.add(self.area)
        self.world.writes.append(self.area)
        return {}


def test_onboard_end_to_end_apply_then_replan_empty(settings, monkeypatch):
    world = World()
    ado = type("A", (), {"find_release_definition": lambda self, n: {"name": n} if world.release_exists() else None})()

    def make(area, kind):
        def collect(ado_, s, client, *a, **kw):
            if area in world.done:
                return StepSet([], unchanged=[f"{area} ok"])
            return StepSet([_step(kind)], [], {"1": "would_change"})
        return collect
    names = {"repo": "repo_create", "groups": "group_create", "permissions": "permissions_apply",
             "ci": "ci_create", "policies": "policy_apply", "access": "access_apply"}
    for area, kind in KINDS:
        if area == "release":
            m = make("release", kind)
            monkeypatch.setattr(cp, "collect_release_create", lambda a, s, i, *, first_id=1, _m=m: _m(a, s, i["client"]))
        else:
            monkeypatch.setattr(cp, f"collect_{names[area]}", make(area, kind))
    registry = {kind: WorldEnsurer(world, area) for area, kind in KINDS}

    plan, _ = cp.plan_client_onboard(ado, settings, {"client": "ZZTEST", "deployment_group": "dg"})
    results = execute(plan, registry, ado, apply=True, audit_dir=settings.audit_dir)
    assert [r.status for r in results] == ["changed"] * 7
    assert world.writes == [a for a, _ in KINDS]

    # the client now has a release: onboarding is refused, a change plan has nothing to do
    with pytest.raises(ValueError, match="use client_plan_change"):
        cp.plan_client_onboard(ado, settings, {"client": "ZZTEST", "deployment_group": "dg"})
    monkeypatch.setattr(cp, "collect_release_change", lambda *a, **k: StepSet([], unchanged=[CLIENT]))
    plan2, result2 = cp.plan_client_change(ado, settings, {"client": "ZZTEST"}, sync=True)
    assert plan2.steps == [] and result2["unchanged"] == [CLIENT]
    again = execute(plan, registry, ado, apply=True, audit_dir=settings.audit_dir)
    assert [r.status for r in again] == ["unchanged"] * 7
    assert world.writes == [a for a, _ in KINDS]   # re-running wrote nothing


# --------------------------------------------------------------- tool wiring
def _tools():
    return {t.name: t for t in anyio.run(server.build_server().list_tools)}


def test_tools_registered_read_only():
    tools = _tools()
    for name in ("client_plan_onboard", "client_plan_change"):
        assert tools[name].annotations == READ_ONLY
        doc = " ".join((tools[name].description or "").split())
        assert "changes nothing" in doc and "PRODUCTION" in doc and ORDER in doc
        assert "apply(plan_id, confirm)" in doc and "<plan id> <n>" in doc
    assert set(tools["client_plan_onboard"].input_schema["properties"]) == {
        "client", "deployment_group", "trigger_branch", "variables", "secrets", "approvals",
        "variable_groups", "path"}
    assert set(tools["client_plan_change"].input_schema["properties"]) == {
        "client", "sync", "variables", "secrets", "approvals", "deployment_group", "trigger_branch",
        "variable_groups", "allow_stage_removal", "allow_sync_loss"}


def test_tool_forwards_inputs_and_adds_next(settings, monkeypatch):
    seen = {}

    def fake(ado, s, inputs):
        seen["inputs"] = inputs
        return None, {"plan_id": "20261207-101500-a1b2c3", "title": "t", "clients": [CLIENT],
                      "steps": [{"id": "1", "kind": "k", "target": CLIENT, "summary": "s", "state": "would_change"}],
                      "warnings": {}, "unchanged": [], "notes": [], "route": "local",
                      "confirm_format": "<plan id> 1"}
    monkeypatch.setattr(client_tools.plans, "plan_client_onboard", fake)
    monkeypatch.setattr(client_tools, "get_ado", lambda s=None: object())
    monkeypatch.setenv("ADO_PAT", "dummy-pat-not-a-token-0123456789")
    res = anyio.run(lambda: server.build_server().call_tool(
        "client_plan_onboard", {"client": "ZZTEST", "deployment_group": "dg", "secrets": ["A"]}))
    data = res.structured_content or json.loads(res.content[0].text)
    data = data.get("result", data) if set(data) == {"result"} else data
    assert seen["inputs"] == {"client": "ZZTEST", "deployment_group": "dg", "secrets": ["A"]}
    assert "20261207-101500-a1b2c3" in data["next"] and data["confirm_format"] == "<plan id> 1"


def test_instructions_name_both_tools():
    assert "client_plan_onboard" in server.INSTRUCTIONS and "client_plan_change" in server.INSTRUCTIONS
