"""The run guard and test-phase scope (core.runguard, spec 5.2 and 5.5)."""
import pytest

from phr_fleet.core import runguard
from phr_fleet.core.guard import guard_plan, guard_step
from phr_fleet.core.plans import Step, new_plan
from phr_fleet.core.runguard import (RUN_KIND_PREFIX, RUN_SCOPE, TEST_PHASE_MESSAGE, check_run_target,
                                     guard_run, is_run_kind, template_code)
from phr_fleet.core.settings import Settings
from phr_fleet.toolsets import registry as combined


def make(**kw):
    base = dict(org="o", project="p", release_template="PHR-ABC", repo_template="PHR-ABC")
    base.update(kw)
    return Settings(**base)


def run_step(kind="run_ci", target="PHR-ABC", step_target=None, **over):
    params = {"target": target, "org": "o", "project": "p", "definition_name": target}
    if kind == "run_initiate":
        params.update(definition_name="Onboarding", client_code="abc")
    params.update(over)
    params = {k: v for k, v in params.items() if v is not None}
    return Step("1", kind, target if step_target is None else step_target, "s", "perm", params)


@pytest.fixture
def template_scope(monkeypatch):
    """The ADR-0026 test phase, kept in the code so the scope can be narrowed again."""
    monkeypatch.setattr(runguard, "RUN_SCOPE", "template")


def test_constants():
    assert RUN_SCOPE == "project"          # ADR-0028 lifted the ADR-0026 test phase
    assert RUN_KIND_PREFIX == "run_"
    assert TEST_PHASE_MESSAGE == "run tools are in their test phase: only the template's pipelines may run"


def test_is_run_kind():
    assert is_run_kind("run_ci")
    assert not is_run_kind("ensure_repo")
    assert not is_run_kind("runner")


def test_template_code():
    assert template_code(make()) == "abc"
    assert template_code(make(release_template="abc")) == "abc"


def test_check_run_target_template_allowed():
    check_run_target(make(), "PHR-ABC")
    check_run_target(make(), "PHR-abc")


def test_check_run_target_refuses_client_in_test_phase(template_scope):
    with pytest.raises(PermissionError) as ei:
        check_run_target(make(), "PHR-RIL")
    assert TEST_PHASE_MESSAGE in str(ei.value)


@pytest.mark.parametrize("bad", ["", "  ", None, 7, "PHR-", "bad name"])
def test_check_run_target_refuses_non_client_names(bad):
    with pytest.raises(PermissionError):
        check_run_target(make(), bad)


def test_check_run_target_project_scope_accepts_any_client():
    check_run_target(make(), "PHR-RIL")
    check_run_target(make(), "PHR-ABC")                     # templates may be run (ADR-0025)
    check_run_target(make(repo_template="PHR-XYZ"), "PHR-RIL")
    with pytest.raises(PermissionError):
        check_run_target(make(), "bad name")


def test_guard_run_ok_for_template_steps():
    for kind in ("run_ci", "run_release", "run_redeploy", "run_initiate"):
        guard_run(run_step(kind), make())


def test_guard_run_uses_initiate_release_setting():
    s = make(initiate_release="CI-2")
    guard_run(run_step("run_initiate", definition_name="CI-2"), s)
    with pytest.raises(PermissionError):
        guard_run(run_step("run_initiate"), s)


@pytest.mark.parametrize("st", [
    run_step(step_target="PHR-RIL"),                       # step.target != params["target"]
    run_step(target=None, step_target="PHR-ABC"),          # target param missing
    run_step(target="PHR-abc"),                            # not canonical
    run_step(org="other"),
    run_step(project="other"),
    run_step(org=None),
    run_step(project=None),
    run_step("run_ci", definition_name="PHR-RIL"),
    run_step("run_release", definition_name="PHR-RIL"),
    run_step("run_redeploy", definition_name="PHR-XYZ"),
    run_step("run_ci", definition_name=None),
    run_step("run_initiate", definition_name="PHR-ABC"),
    run_step("run_initiate", client_code="ABC"),
    run_step("run_initiate", client_code="ril"),
    run_step("run_initiate", client_code=None),
    run_step("run_unknown"),                               # a run kind the guard does not know
])
def test_guard_run_refuses_tampered_params(st):
    with pytest.raises(PermissionError):
        guard_run(st, make())


def test_guard_run_refuses_other_client_in_test_phase(template_scope):
    with pytest.raises(PermissionError) as ei:
        guard_run(run_step(target="PHR-RIL"), make())
    assert TEST_PHASE_MESSAGE in str(ei.value)


def test_guard_run_accepts_any_client_in_project_scope():
    for kind in ("run_ci", "run_release", "run_redeploy"):
        guard_run(run_step(kind, target="PHR-RIL"), make())
    guard_run(run_step("run_initiate", target="PHR-RIL", client_code="ril"), make())
    with pytest.raises(PermissionError):                    # the definition must still be its own
        guard_run(run_step("run_ci", target="PHR-RIL", definition_name="PHR-ABC"), make())


def test_unknown_scope_refuses_everything(monkeypatch):
    monkeypatch.setattr(runguard, "RUN_SCOPE", "anything")
    for target in ("PHR-ABC", "PHR-RIL"):
        with pytest.raises(PermissionError):
            check_run_target(make(), target)


def test_guard_step_dispatches_by_kind():
    s = make()
    guard_step(run_step("run_ci"), s)   # the write guard would refuse the template
    with pytest.raises(PermissionError, match="write guard"):
        guard_step(Step("1", "ensure_repo", "PHR-ABC", "s", "perm", {"target": "PHR-ABC"}), s)


def test_guard_plan_allow_runs_false_refuses_run_steps():
    plan = new_plan("t", [run_step("run_ci")])
    guard_plan(plan, make())   # allowed by default
    with pytest.raises(PermissionError) as ei:
        guard_plan(plan, make(), allow_runs=False)
    assert "run steps are not allowed here" in str(ei.value)
    assert "nothing was applied" in str(ei.value)


class _FakeModule:
    __name__ = "fake_module"
    KINDS = ("make_x",)

    def registry(self, settings):
        return {"make_x": object()}


def test_registry_refuses_unknown_kind_prefix():
    with pytest.raises(ValueError, match="make_x"):
        combined.build_registry(make(), modules=[_FakeModule()])


# ------------------------------------------------- final review: findings 1 and 12
@pytest.mark.parametrize("bad", ["PHR-RIL", "phr-ril", " PHR-ABC ", "PHR-ABC", "ABC", "abc", "PHR-XYZ"])
def test_settings_refuse_initiate_release_naming_a_client_or_template(bad):
    from phr_fleet.core.settings import ConfigError
    with pytest.raises(ConfigError, match="PHR_INITIATE_RELEASE"):
        make(initiate_release=bad, repo_template="PHR-XYZ")


def test_settings_from_env_refuse_initiate_release_naming_a_client():
    from phr_fleet.core.settings import ConfigError
    env = {"ADO_ORG": "o", "ADO_PROJECT": "p", "PHR_RELEASE_TEMPLATE": "PHR-ABC",
           "PHR_REPO_TEMPLATE": "PHR-ABC", "PHR_INITIATE_RELEASE": "PHR-RIL"}
    with pytest.raises(ConfigError, match="PHR_INITIATE_RELEASE"):
        Settings.from_env(env)


@pytest.mark.parametrize("ok", ["Onboarding", "CI-2", "Onboarding (QA)"])
def test_settings_accept_ordinary_initiate_release(ok):
    assert make(initiate_release=ok).initiate_release == ok


@pytest.mark.parametrize("bad", ["PHR-RIL", "PHR-ABC", "abc"])
def test_guard_run_refuses_initiate_release_naming_a_client(bad):
    """Probe: initiate_release='PHR-RIL' let a run_initiate step for PHR-ABC name PHR-RIL."""
    s = make()
    s.initiate_release = bad                 # changed after construction: guard_run re-checks
    with pytest.raises(PermissionError, match="PHR_INITIATE_RELEASE"):
        guard_run(run_step("run_initiate", definition_name=bad), s)


def test_check_run_target_requires_both_templates(template_scope):
    s = make(repo_template="PHR-XYZ")
    for target in ("PHR-ABC", "PHR-XYZ"):
        with pytest.raises(PermissionError) as ei:
            check_run_target(s, target)
        assert TEST_PHASE_MESSAGE in str(ei.value)
    with pytest.raises(PermissionError, match=TEST_PHASE_MESSAGE):
        guard_run(run_step("run_ci"), s)
    check_run_target(make(repo_template="abc"), "PHR-ABC")     # same client, any form
