"""Plan/apply engine (core/plans.py). Fake ensurers only; no Azure DevOps."""
import json
import re

import pytest

from phr_fleet.core.plans import (
    Plan,
    PlanStore,
    Step,
    StepResult,
    execute,
    new_plan,
)

PLAN_ID_RE = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")


def _step(i: int, kind: str = "ensure_thing", **params) -> Step:
    return Step(id=f"s{i}", kind=kind, target=f"PHR-ZZTEST/{i}",
                summary=f"Create thing {i}", permission="Git Repositories: Create repository",
                params=params or {"name": f"thing-{i}"})


class FlipEnsurer:
    """In desired state once apply() has run for that target."""

    def __init__(self):
        self.state = set()
        self.check_calls = 0
        self.apply_calls = 0

    def check(self, step, ado):
        self.check_calls += 1
        return step.target in self.state

    def apply(self, step, ado):
        self.apply_calls += 1
        self.state.add(step.target)
        return {"created": step.target}


class ExplodingApply(FlipEnsurer):
    def apply(self, step, ado):
        raise AssertionError("apply must not be called in a dry run")


class FailingCheck:
    def check(self, step, ado):
        raise RuntimeError("boom")

    def apply(self, step, ado):  # pragma: no cover - never reached
        raise AssertionError


# ------------------------------------------------------------------ model

def test_new_plan_id_and_created():
    p = new_plan("Onboard ZZTEST", [_step(1)])
    assert PLAN_ID_RE.match(p.id)
    assert p.created.endswith("Z") or p.created.endswith("+00:00")
    assert p.route is None and p.route_reason is None


def test_plan_round_trip():
    p = new_plan("Onboard ZZTEST", [_step(1), _step(2)], route="pipeline", route_reason="no rights")
    d = p.to_dict()
    json.dumps(d)
    q = Plan.from_dict(d)
    assert q == p
    assert isinstance(q.steps[0], Step)


def test_render_text_numbers_steps_with_permission():
    p = new_plan("Onboard ZZTEST", [_step(1), _step(2)])
    text = p.render_text()
    assert p.id in text and "Onboard ZZTEST" in text
    assert "1. Create thing 1" in text
    assert "2. Create thing 2" in text
    assert text.count("Git Repositories: Create repository") == 2


def test_render_text_empty_plan():
    assert "No changes" in new_plan("Nothing", []).render_text()


@pytest.mark.parametrize("key", ["password", "PAT_TOKEN", "client_secret", "db_pw", "pwd",
                                 "ApiKey", "api_key", "smtpPasswd", "token"])
def test_secret_named_param_rejected(key):
    with pytest.raises(ValueError):
        _step(1, **{key: "x"})


def test_secret_named_param_rejected_nested():
    with pytest.raises(ValueError):
        _step(1, outer={"list": [{"inner_secret": "x"}]})


def test_non_secret_names_allowed():
    s = _step(1, tokenizer="x", secrets_count=2, name="a")
    assert s.params["name"] == "a"


def test_from_dict_rejects_secret_param():
    d = new_plan("t", [_step(1)]).to_dict()
    d["steps"][0]["params"]["password"] = "x"
    with pytest.raises(ValueError):
        Plan.from_dict(d)


# ------------------------------------------------------------------ store

def test_store_save_load_list(tmp_path):
    store = PlanStore(tmp_path / "plans")
    p = new_plan("Onboard ZZTEST", [_step(1)])
    path = store.save(p)
    assert path == tmp_path / "plans" / f"{p.id}.json"
    assert store.load(p.id) == p
    assert store.list() == [(p.id, p.title, p.created)]


def test_store_list_empty_when_dir_missing(tmp_path):
    assert PlanStore(tmp_path / "nope").list() == []


@pytest.mark.parametrize("bad", ["../x", "20261204-153012-zzzzzz", "a/b", ""])
def test_store_load_rejects_bad_id(tmp_path, bad):
    with pytest.raises(ValueError):
        PlanStore(tmp_path).load(bad)


def test_store_load_missing_raises_value_error(tmp_path):
    with pytest.raises(ValueError):
        PlanStore(tmp_path).load("20261204-153012-abcdef")


def test_store_save_revalidates_params(tmp_path):
    p = new_plan("t", [_step(1)])
    p.steps[0].params["token"] = "x"
    with pytest.raises(ValueError):
        PlanStore(tmp_path).save(p)


# ---------------------------------------------------------------- execute

def test_dry_run_never_calls_apply():
    p = new_plan("t", [_step(1), _step(2)])
    ens = ExplodingApply()
    res = execute(p, {"ensure_thing": ens}, ado=None)
    assert [r.status for r in res] == ["would_change", "would_change"]
    assert all(isinstance(r, StepResult) for r in res)


def test_dry_run_reports_unchanged():
    ens = FlipEnsurer()
    ens.state.add("PHR-ZZTEST/1")
    res = execute(new_plan("t", [_step(1), _step(2)]), {"ensure_thing": ens}, ado=None)
    assert [r.status for r in res] == ["unchanged", "would_change"]
    assert ens.apply_calls == 0


class DetailCheck(FlipEnsurer):
    def check(self, step, ado):
        return "exists; not created by this apply"


def test_check_string_becomes_unchanged_detail(tmp_path):
    ens = DetailCheck()
    res = execute(new_plan("t", [_step(1)]), {"ensure_thing": ens}, ado=None, apply=True, audit_dir=tmp_path)
    assert (res[0].status, res[0].detail) == ("unchanged", "exists; not created by this apply")
    assert ens.apply_calls == 0
    assert FlipEnsurer().check(_step(1), None) is False   # plain bools still give no detail


def test_apply_then_rerun_is_idempotent(tmp_path):
    ens = FlipEnsurer()
    p = new_plan("t", [_step(1), _step(2)])
    first = execute(p, {"ensure_thing": ens}, ado=None, apply=True, audit_dir=tmp_path)
    assert [r.status for r in first] == ["changed", "changed"]
    second = execute(p, {"ensure_thing": ens}, ado=None, apply=True, audit_dir=tmp_path)
    assert [r.status for r in second] == ["unchanged", "unchanged"]
    assert ens.apply_calls == 2


def test_unknown_kind_fails_and_stops(tmp_path):
    p = new_plan("t", [_step(1, kind="ensure_mystery"), _step(2)])
    res = execute(p, {"ensure_thing": FlipEnsurer()}, ado=None, apply=True, audit_dir=tmp_path)
    assert [r.status for r in res] == ["failed", "skipped"]
    assert "ensure_mystery" in res[0].detail


def test_failure_stops_unless_continue_on_error():
    reg = {"ensure_bad": FailingCheck(), "ensure_thing": FlipEnsurer()}
    p = new_plan("t", [_step(1, kind="ensure_bad"), _step(2), _step(3)])
    res = execute(p, reg, ado=None)
    assert [r.status for r in res] == ["failed", "skipped", "skipped"]
    assert "boom" in res[0].detail
    res = execute(p, reg, ado=None, continue_on_error=True)
    assert [r.status for r in res] == ["failed", "would_change", "would_change"]


class NeedsPrior(FlipEnsurer):
    requires_prior_success = True


def test_requires_prior_success_skipped_after_failure_despite_continue_on_error(tmp_path):
    reg = {"ensure_bad": FailingCheck(), "ensure_thing": FlipEnsurer(), "ensure_late": NeedsPrior()}
    p = new_plan("t", [_step(1, kind="ensure_bad"), _step(2), _step(3, kind="ensure_late"), _step(4)])
    res = execute(p, reg, ado=None, apply=True, continue_on_error=True, audit_dir=tmp_path)
    assert [r.status for r in res] == ["failed", "changed", "skipped", "changed"]
    assert res[2].detail == ("an earlier step did not succeed; group members are added, and pipeline runs "
                             "started, only after every earlier step succeeds")
    assert reg["ensure_late"].apply_calls == 0 and reg["ensure_late"].check_calls == 0


def test_requires_prior_success_skipped_after_a_skipped_step(tmp_path):
    reg = {"ensure_bad": FailingCheck(), "ensure_thing": FlipEnsurer(), "ensure_late": NeedsPrior()}
    p = new_plan("t", [_step(1, kind="ensure_bad"), _step(2), _step(3, kind="ensure_late")])
    res = execute(p, reg, ado=None, apply=True, audit_dir=tmp_path)   # stop at first failure
    assert [r.status for r in res] == ["failed", "skipped", "skipped"]


def test_requires_prior_success_runs_when_all_earlier_steps_succeed(tmp_path):
    reg = {"ensure_thing": FlipEnsurer(), "ensure_late": NeedsPrior()}
    p = new_plan("t", [_step(1), _step(2, kind="ensure_late")])
    res = execute(p, reg, ado=None, apply=True, continue_on_error=True, audit_dir=tmp_path)
    assert [r.status for r in res] == ["changed", "changed"]


def test_requires_prior_success_failure_after_it_does_not_skip_it(tmp_path):
    reg = {"ensure_bad": FailingCheck(), "ensure_late": NeedsPrior()}
    p = new_plan("t", [_step(1, kind="ensure_late"), _step(2, kind="ensure_bad")])
    res = execute(p, reg, ado=None, continue_on_error=True)
    assert [r.status for r in res] == ["would_change", "failed"]


def test_guarded_ensurer_passes_requires_prior_success_through():
    from phr_fleet.toolsets.registry import GuardedEnsurer
    assert GuardedEnsurer(NeedsPrior(), None).requires_prior_success is True
    assert GuardedEnsurer(FlipEnsurer(), None).requires_prior_success is False


def test_audit_written_only_on_apply(tmp_path):
    audit = tmp_path / "audit"
    p = new_plan("t", [_step(1, name="very-distinct-param-value"), _step(2, kind="ensure_bad")
                       , _step(3)])
    reg = {"ensure_thing": FlipEnsurer(), "ensure_bad": FailingCheck()}
    execute(p, reg, ado=None, audit_dir=audit)
    assert not audit.exists() or not list(audit.iterdir())

    execute(p, reg, ado=None, apply=True, audit_dir=audit)
    files = list(audit.glob("audit-*.jsonl"))
    assert len(files) == 1 and re.match(r"audit-\d{8}\.jsonl$", files[0].name)
    text = files[0].read_text(encoding="utf-8")
    assert "very-distinct-param-value" not in text
    lines = [json.loads(line) for line in text.splitlines()]
    assert [ln["status"] for ln in lines] == ["changed", "failed", "skipped"]
    assert set(lines[0]) == {"time", "plan_id", "step_id", "kind", "target", "status"}
    assert lines[0]["plan_id"] == p.id and lines[0]["step_id"] == "s1"


def test_audit_appends(tmp_path):
    audit = tmp_path / "audit"
    p = new_plan("t", [_step(1)])
    ens = FlipEnsurer()
    execute(p, {"ensure_thing": ens}, ado=None, apply=True, audit_dir=audit)
    execute(p, {"ensure_thing": ens}, ado=None, apply=True, audit_dir=audit)
    (f,) = list(audit.glob("audit-*.jsonl"))
    assert len(f.read_text(encoding="utf-8").splitlines()) == 2


def test_step_result_to_dict_is_json(tmp_path):
    res = execute(new_plan("t", [_step(1)]), {"ensure_thing": FlipEnsurer()}, ado=None, apply=True,
                  audit_dir=tmp_path)
    json.dumps([r.to_dict() for r in res])


# ------------------------------------------------------------ fix round 1

def test_unwritable_audit_dir_raises_before_any_apply(tmp_path):
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    ens = FlipEnsurer()
    with pytest.raises(OSError):
        execute(new_plan("t", [_step(1), _step(2)]), {"ensure_thing": ens}, ado=None,
                apply=True, audit_dir=blocker / "audit")
    assert ens.apply_calls == 0
    assert ens.check_calls == 0


def test_audit_write_failure_mid_run_keeps_results(tmp_path, monkeypatch):
    from phr_fleet.core import plans

    def broken(*a, **k):
        raise PermissionError("disk says no")

    monkeypatch.setattr(plans, "_audit", broken)
    ens = FlipEnsurer()
    res = execute(new_plan("t", [_step(1), _step(2), _step(3)]), {"ensure_thing": ens},
                  ado=None, apply=True, audit_dir=tmp_path / "audit")
    assert [r.status for r in res] == ["changed", "skipped", "skipped"]
    assert "audit write failed: PermissionError" in res[0].detail
    assert [r.detail for r in res[1:]] == ["skipped: audit log unavailable"] * 2
    assert ens.apply_calls == 1


def test_save_is_atomic_and_refuses_overwrite(tmp_path):
    store = PlanStore(tmp_path / "plans")
    p = new_plan("t", [_step(1)])
    store.save(p)
    assert not list((tmp_path / "plans").glob("*.tmp"))
    with pytest.raises(FileExistsError):
        store.save(p)


def test_plan_id_must_fully_match(tmp_path):
    # "$" would accept a trailing newline; fullmatch must not.
    with pytest.raises(ValueError, match="Invalid plan id"):
        PlanStore(tmp_path).load("20261204-153012-abcdef\n")


def test_load_rejects_id_mismatch(tmp_path):
    store = PlanStore(tmp_path)
    p = new_plan("t", [_step(1)])
    path = store.save(p)
    other = "20000101-000000-000000"
    path.rename(tmp_path / f"{other}.json")
    with pytest.raises(ValueError):
        store.load(other)


class SecretReturningEnsurer(FlipEnsurer):
    def apply(self, step, ado):
        super().apply(step, ado)
        return {"id": 7, "nested": {"clientSecret": "s3", "items": [{"token": "t"}]}}


def test_apply_result_secret_keys_masked(tmp_path):
    res = execute(new_plan("t", [_step(1)]), {"ensure_thing": SecretReturningEnsurer()},
                  ado=None, apply=True, audit_dir=tmp_path)
    r = res[0].result
    assert r["id"] == 7
    assert r["nested"]["clientSecret"] == "<masked>"
    assert r["nested"]["items"][0]["token"] == "<masked>"


def test_failed_detail_masks_pat(monkeypatch):
    monkeypatch.setenv("ADO_PAT", "dummy-not-a-token")

    class Leaky:
        def check(self, step, ado):
            raise RuntimeError("auth header was dummy-not-a-token")

        def apply(self, step, ado):  # pragma: no cover
            raise AssertionError

    res = execute(new_plan("t", [_step(1)]), {"ensure_thing": Leaky()}, ado=None)
    assert res[0].status == "failed"
    assert "dummy-not-a-token" not in res[0].detail


def test_apply_without_audit_dir_raises_before_any_step():
    ens = FlipEnsurer()
    with pytest.raises(ValueError, match="apply requires an audit_dir"):
        execute(new_plan("t", [_step(1)]), {"ensure_thing": ens}, ado=None, apply=True)
    assert ens.check_calls == 0 and ens.apply_calls == 0


@pytest.mark.parametrize("value", [["a", "b"], "created", 42, ("t",)])
def test_non_mapping_apply_result_is_wrapped_not_failed(tmp_path, value):
    class Odd(FlipEnsurer):
        def apply(self, step, ado):
            super().apply(step, ado)
            return value

    (res,) = execute(new_plan("t", [_step(1)]), {"ensure_thing": Odd()}, ado=None,
                     apply=True, audit_dir=tmp_path)
    assert res.status == "changed"
    assert res.result == {"value": repr(value)}


# ---------------------------------------------------------------- pending status
def _pending_plan():
    from phr_fleet.core.plans import Step, new_plan
    return new_plan("p", [Step(id="s1", kind="k", target="PHR-ZZTEST", summary="do", permission="admin", params={})])


@pytest.mark.parametrize("value", ["pending: needs repo PHR-ZZTEST", "PENDING: x"])
def test_pending_check_is_pending_in_dry_run_and_failed_at_apply(tmp_path, value, monkeypatch):
    from phr_fleet.core.plans import Pending, execute
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)
    applied = []

    class E:
        def check(self, step, ado):
            return Pending("needs repo PHR-ZZTEST") if value.startswith("pending") else value

        def apply(self, step, ado):
            applied.append(step.id)
            return {}

    dry = execute(_pending_plan(), {"k": E()}, None)
    assert dry[0].status == "pending" and dry[0].detail
    res = execute(_pending_plan(), {"k": E()}, None, apply=True, audit_dir=tmp_path)
    assert res[0].status == "failed" and res[0].detail.startswith("dependency missing")
    assert applied == []


# ------------------------------------------------- plan-time pending note in summaries
def test_pending_note_one_format():
    from phr_fleet.core.plans import pending_note, without_pending_note
    assert pending_note("needs repo PHR-X (created by an earlier step)") ==         " [pending: needs repo PHR-X (created by an earlier step)]"
    assert pending_note("pending: needs repo PHR-X") == " [pending: needs repo PHR-X]"
    assert without_pending_note("create CI" + pending_note("needs repo PHR-X")) == "create CI"
    assert without_pending_note("create CI [pending: needs repo PHR-X (cut by the ca") == "create CI"
    assert without_pending_note("create CI") == "create CI"


def test_applied_step_detail_drops_the_plan_time_pending_note(tmp_path):
    from phr_fleet.core.plans import pending_note

    class E:
        def check(self, step, ado):
            return False

        def apply(self, step, ado):
            return {"ok": True}
    plan = new_plan("t", [Step("1", "k", "PHR-ZZTEST", "create CI PHR-ZZTEST" + pending_note("needs repo PHR-ZZTEST"),
                               "perm", {})])
    dry = execute(plan, {"k": E()}, None)
    assert dry[0].status == "would_change" and "[pending: needs repo PHR-ZZTEST]" in dry[0].detail
    res = execute(plan, {"k": E()}, None, apply=True, audit_dir=tmp_path)
    assert res[0].status == "changed" and res[0].detail == "create CI PHR-ZZTEST"


# ------------------------------------------- Phase 6: metadata, StepSet, compose, re-check
def test_plan_round_trips_warnings_and_states(tmp_path):
    p = new_plan("t", [Step("1", "k", "PHR-ZZTEST", "s", "perm", {})])
    p.warnings = {"PHR-ZZTEST": ["w1"]}
    p.states = {"1": "would_change"}
    PlanStore(tmp_path).save(p)
    q = PlanStore(tmp_path).load(p.id)
    assert q.warnings == {"PHR-ZZTEST": ["w1"]} and q.states == {"1": "would_change"}


def test_old_plan_file_without_metadata_loads():
    d = new_plan("t", [Step("1", "k", "PHR-ZZTEST", "s", "perm", {})]).to_dict()
    assert "warnings" not in d and "states" not in d
    q = Plan.from_dict(d)
    assert q.warnings == {} and q.states == {}


def test_compose_renumbers_and_remaps_states():
    from phr_fleet.core.plans import StepSet, compose
    a = StepSet([Step("1", "k", "PHR-X", "a", "p", {}), Step("2", "k", "PHR-X", "b", "p", {})],
                ["wa"], {"2": "pending: needs repo PHR-X"})
    b = StepSet([Step("1", "k", "PHR-X", "c", "p", {})], [], {"1": "would_change"})
    plan = compose("Onboard PHR-X", "PHR-X", [a, b])
    assert [s.id for s in plan.steps] == ["1", "2", "3"] and [s.summary for s in plan.steps] == ["a", "b", "c"]
    assert plan.states == {"2": "pending: needs repo PHR-X", "3": "would_change"}
    assert plan.warnings == {"PHR-X": ["wa"]}
    assert plan.route == "local" and plan.route_reason
    assert [s.id for s in a.steps] == ["1", "2"]   # parts are not mutated


def test_compose_without_warnings_has_none():
    from phr_fleet.core.plans import StepSet, compose
    plan = compose("t", "PHR-X", [StepSet([Step("1", "k", "PHR-X", "a", "p", {})])])
    assert plan.warnings == {} and plan.states == {}


def test_affected_clients_counts_distinct_targets():
    from phr_fleet.core.plans import affected_clients
    p = new_plan("t", [Step("1", "k", "PHR-B", "a", "p", {}), Step("2", "k", "PHR-A", "b", "p", {}),
                       Step("3", "k", "PHR-A", "c", "p", {})])
    assert affected_clients(p) == ["PHR-A", "PHR-B"]


def test_audit_lock_exported():
    import threading
    from phr_fleet.core.plans import AUDIT_LOCK
    assert isinstance(AUDIT_LOCK, type(threading.Lock()))


def test_apply_rechecks_pending_before_failing(tmp_path, monkeypatch):
    from phr_fleet.core.plans import Pending
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", lambda s: None)
    calls = iter([Pending("needs group X"), Pending("needs group X"), False])

    class E:
        def check(self, step, ado):
            return next(calls)

        def apply(self, step, ado):
            return {"ok": 1}

    res = execute(_pending_plan(), {"k": E()}, None, apply=True, audit_dir=tmp_path)
    assert res[0].status == "changed" and res[0].result == {"ok": 1}


def test_dry_run_pending_does_not_wait(monkeypatch):
    from phr_fleet.core.plans import Pending

    def boom(s):
        raise AssertionError("dry run must not sleep")
    monkeypatch.setattr("phr_fleet.core.ado.time.sleep", boom)

    class E:
        def check(self, step, ado):
            return Pending("needs group X")

        def apply(self, step, ado):
            raise AssertionError("no write")

    assert execute(_pending_plan(), {"k": E()}, None)[0].status == "pending"
