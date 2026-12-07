"""The shared write guard (core.guard, ADR-0018) and the combined registry (toolsets.registry)."""
import pytest

from phr_devops.core.guard import check_confirm, expected_confirm, guard_plan, guard_step, guard_target
from phr_devops.core.plans import Step, execute, new_plan
from phr_devops.core.settings import Settings
from phr_devops.toolsets import registry as combined
from phr_devops.toolsets.release import plans as release_plans


def make(**kw):
    base = dict(org="o", project="p", release_template="PHR-TPL", repo_template="PHR-RTPL")
    base.update(kw)
    return Settings(**base)


def step(target="PHR-ZZTEST", params=None, kind="ensure_x", step_target=None):
    p = {"target": target} if params is None else params
    return Step("1", kind, target if step_target is None else step_target, "s", "perm", p)


# ------------------------------------------------------------------ guard_target
def test_guard_target_allows_any_client_that_is_not_a_template():
    guard_target(make(), "PHR-ZZTEST")
    guard_target(make(), "PHR-RIL")   # no allowlist (ADR-0020)


@pytest.mark.parametrize("name, why", [
    ("PHR-TPL", "it is the release template"),
    ("phr-tpl", "not a canonical client name"),
    ("PHR-RTPL", "repo template (PHR_REPO_TEMPLATE)"),
    (" Phr-Rtpl ", "not a canonical client name"),
])
def test_guard_target_refuses(name, why):
    with pytest.raises(PermissionError) as ei:
        guard_target(make(), name)
    assert "write guard" in str(ei.value) and why in str(ei.value)


@pytest.mark.parametrize("name", [None, 123, "", "  ", ["PHR-ZZTEST"]])
def test_guard_target_refuses_non_names(name):
    with pytest.raises(PermissionError, match="not a client name"):
        guard_target(make(), name)


def test_release_private_guard_is_the_shared_guard():
    with pytest.raises(PermissionError, match="repo template"):
        release_plans._guard(make(), "PHR-RTPL")


# -------------------------------------------------------------------- guard_step
def test_guard_step_uses_params_target():
    guard_step(step(), make())


def test_guard_step_without_target_fails_closed():
    with pytest.raises(PermissionError) as ei:
        guard_step(step(params={"client": "PHR-ZZTEST"}), make())
    assert "no target param" in str(ei.value) and "create a new plan" in str(ei.value)


@pytest.mark.parametrize("target", [None, 123, "", " ", ["PHR-ZZTEST"]])
def test_guard_step_refuses_non_string_target(target):
    with pytest.raises(PermissionError, match="not a client name"):
        guard_step(step(params={"target": target}, step_target="PHR-ZZTEST"), make())


def test_guard_step_refuses_mismatch_between_step_and_param():
    with pytest.raises(PermissionError) as ei:
        guard_step(step(params={"target": "PHR-ZZTEST"}, step_target="PHR-RIL"), make())
    assert "PHR-RIL" in str(ei.value) and "create a new plan" in str(ei.value)


def test_guard_step_refuses_templates():
    for name in ("PHR-TPL", "PHR-RTPL"):
        with pytest.raises(PermissionError, match="never a write target"):
            guard_step(step(name), make())


def test_guard_plan_refuses_whole_plan():
    plan = new_plan("t", [step("PHR-ZZTEST"), Step("2", "k", "PHR-RTPL", "s", "p", {"target": "PHR-RTPL"})])
    with pytest.raises(PermissionError) as ei:
        guard_plan(plan, make())
    assert "PHR-RTPL" in str(ei.value) and "nothing was applied" in str(ei.value)
    guard_plan(new_plan("t", [step("PHR-ZZTEST"), step("PHR-RIL")]), make())


# ------------------------------------------------------------- combined registry
class Recorder:
    def __init__(self):
        self.applied = []

    def check(self, st, ado):
        return False

    def apply(self, st, ado):
        self.applied.append(st.id)
        return {"ok": True}


class Mod:
    def __init__(self, name, kinds, rec=None, extra=()):
        self.__name__ = name
        self.KINDS = tuple(kinds)
        self.rec = rec or Recorder()
        self.extra = tuple(extra)

    def registry(self, settings):
        return {k: self.rec for k in (*self.KINDS, *self.extra)}


def test_default_registry_holds_every_release_kind():
    reg = combined.build_registry(make())
    assert set(release_plans.KINDS) <= set(reg)
    assert all(isinstance(e, combined.GuardedEnsurer) for e in reg.values())


def test_every_provisioning_toolset_is_in_the_combined_registry():
    from phr_devops.toolsets.pipelines import plans as p
    from phr_devops.toolsets.policies import plans as po
    from phr_devops.toolsets.repos import plans as r
    from phr_devops.toolsets.security import plans as se
    for mod in (p, po, r, se):
        assert mod in combined.TOOLSET_PLANS
        assert set(mod.registry(make())) == set(mod.KINDS)


def test_duplicate_kind_fails_closed():
    with pytest.raises(ValueError, match="registered by both"):
        combined.build_registry(make(), [Mod("a", ["ensure_x"]), Mod("b", ["ensure_x"])])


def test_registry_must_match_kinds():
    with pytest.raises(ValueError, match="differ from KINDS"):
        combined.build_registry(make(), [Mod("a", ["ensure_x"], extra=["ensure_y"])])


def test_registry_guards_every_apply(tmp_path):
    rec = Recorder()
    reg = combined.build_registry(make(), [Mod("a", ["ensure_x"], rec)])
    ok = new_plan("t", [step("PHR-ZZTEST")])
    out = execute(ok, reg, None, apply=True, audit_dir=tmp_path)
    assert out[0].status == "changed" and rec.applied == ["1"]
    for bad in (step("PHR-TPL"), step("PHR-RTPL"), step(params={"client": "PHR-ZZTEST"})):
        out = execute(new_plan("t", [bad]), reg, None, apply=True, audit_dir=tmp_path)
        assert out[0].status == "failed" and "write guard" in out[0].detail
    assert rec.applied == ["1"]


def test_unknown_kind_fails_closed(tmp_path):
    reg = combined.build_registry(make(), [Mod("a", ["ensure_x"])])
    out = execute(new_plan("t", [step(kind="ensure_nobody")]), reg, None, apply=True, audit_dir=tmp_path)
    assert out[0].status == "failed" and "Unknown step kind" in out[0].detail


def test_apply_plan_id_runs_any_registered_kind(tmp_path, monkeypatch):
    from phr_devops.core.plans import PlanStore
    s = make(home=tmp_path / "h")
    rec = Recorder()
    monkeypatch.setattr(combined, "TOOLSET_PLANS", (release_plans, Mod("a", ["ensure_x"], rec)))
    plan = new_plan("t", [step("PHR-ZZTEST")])
    PlanStore(s.plans_dir).save(plan)
    out = release_plans.apply_plan_id(None, s, plan.id)
    assert out[0]["status"] == "changed" and rec.applied == ["1"]


# ------------------------------------------------- review fixes (canonical names)
from phr_devops.core.guard import guard_not_template, guard_target as _gt
from phr_devops.core.settings import Settings as _S


def _settings(**kw):
    base = dict(org="o", project="p", release_template="PHR-XYZ", repo_template="ABC")
    base.update(kw)
    return _S(**base)


def test_template_given_as_code_still_protects_the_client_name():
    s = _settings()
    assert not s.can_write("PHR-ABC")
    assert s.is_template("phr-abc") and s.is_template("ABC")
    with pytest.raises(PermissionError, match="repo template"):
        _gt(s, "PHR-ABC")


def test_release_template_given_as_code_is_protected():
    s = _settings(release_template="xyz")
    with pytest.raises(PermissionError, match="release template"):
        _gt(s, "PHR-XYZ")


def test_can_write_compares_canonically():
    s = _settings()
    assert s.can_write("PHR-ZZTEST") and s.can_write("zztest")
    assert not s.can_write("abc") and not s.can_write("xyz")


def test_expected_confirm_and_check_confirm():
    item = "20261207-093000-a1b2c3"
    assert expected_confirm(item, 2) == f"{item} 2"
    check_confirm(item, f"{item} 2", 2)
    check_confirm(item, f"  {item}   2 ", 2)
    for bad in (item, f"{item} 3", f"{item} 2 x", "other 2", "", "2", f"{item} 02"):
        with pytest.raises(PermissionError, match="confirm must be"):
            check_confirm(item, bad, 2)


@pytest.mark.parametrize("bad", [" PHR-ZZTEST", "PHR-ZZTEST\n", "phr-zztest", "ZZTEST"])
def test_guard_requires_canonical_target(bad):
    with pytest.raises(PermissionError, match="canonical"):
        _gt(_settings(), bad)


def test_guard_not_template_refuses_template_resources():
    s = _settings()
    for name in ("PHR-ABC", "abc", "PHR-XYZ"):
        with pytest.raises(PermissionError):
            guard_not_template(s, name)
    guard_not_template(s, "PHR-ZZTEST")
