"""Batch apply: preflight, parallel clients, lock, resume, audit, MCP and CLI (Phase 6 Task 8).

Fakes and tmp_path only: no network. The fake ensurer runs through the real ``execute``,
``GuardedEnsurer`` and audit (``combined.TOOLSET_PLANS`` is patched, as in test_guard.py).
"""
import hashlib
import json
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from phr_fleet import cli
from phr_fleet.core.plans import PlanStore, Step, new_plan, new_plan_id
from phr_fleet.core.settings import Settings
from phr_fleet.mcp_support import ToolError
from phr_fleet.toolsets import registry as combined
from phr_fleet.toolsets.batch import apply as bapply
from phr_fleet.toolsets.batch.batches import Batch, BatchEntry, BatchStore
from phr_fleet.toolsets.core_tools import tools as core_tools

KIND = "ensure_fake_setting"
FIVE = ["PHR-AAA", "PHR-BBB", "PHR-CCC", "PHR-DDD", "PHR-EEE"]
PAT = "fake-pat-value-0123456789abcdef"


# ------------------------------------------------------------------ fakes
class Live:
    """Shared fake Azure DevOps: one value and one revision per (client, setting)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.values = {}
        self.rev = {}
        self.fail_once = set()      # (client, step id): apply raises once
        self.raise_msg = "boom"
        self.applied = []           # (client, step id) actually written
        self.ados = {}              # client -> set of id(ado) it saw
        self.barrier = None
        self.gates = {}             # client -> Event its step 1 waits for (a worker still running)


class FakeEnsurer:
    """check: live value equals the wanted one (already applied -> unchanged).
    apply: stale when the client's live revision is not the plan-time ``rev``."""

    def __init__(self, live):
        self.live = live

    def check(self, step, ado):
        with self.live.lock:
            self.live.ados.setdefault(step.target, set()).add(id(ado))
            return self.live.values.get((step.target, step.params["setting"])) == step.params["want"]

    def apply(self, step, ado):
        if self.live.barrier is not None and step.id == "1":
            self.live.barrier.wait()   # proves two clients run at once (BrokenBarrierError otherwise)
        gate = self.live.gates.get(step.target)
        if gate is not None and step.id == "1" and not gate.wait(timeout=30):
            raise RuntimeError("gate never opened")
        with self.live.lock:
            if (step.target, step.id) in self.live.fail_once:
                self.live.fail_once.discard((step.target, step.id))
                raise RuntimeError(self.live.raise_msg)
            rev = self.live.rev.get(step.target, 0)
            if "rev" in step.params and step.params["rev"] != rev:
                raise ValueError(f"{step.target} changed since the plan was made; create a new plan")
            self.live.values[(step.target, step.params["setting"])] = step.params["want"]
            self.live.rev[step.target] = rev + 1
            self.live.applied.append((step.target, step.id))
        out = {"id": 7}
        if step.params.get("backed_up"):
            out["backup"] = f"/backups/{step.target}-{step.id}.json"
        return out


class Mod:
    __name__ = "fake_toolset"
    KINDS = (KIND,)

    def __init__(self, ensurer):
        self.ensurer = ensurer

    def registry(self, settings):
        return {KIND: self.ensurer}


class Factory:
    """``ado_factory``: a new object per call, counted (thread-safe)."""

    def __init__(self, fail=False):
        self.lock = threading.Lock()
        self.made = []
        self.fail = fail

    def __call__(self):
        if self.fail:
            raise RuntimeError("cannot connect")
        ado = object()
        with self.lock:
            self.made.append(ado)
        return ado


@pytest.fixture
def live(monkeypatch):
    lv = Live()
    monkeypatch.setattr(combined, "TOOLSET_PLANS", (Mod(FakeEnsurer(lv)),))
    return lv


@pytest.fixture
def settings(tmp_path):
    return Settings(org="o", project="Proj", release_template="PHR-ABC", repo_template="PHR-ABC",
                    home=tmp_path / "home")


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def make_batch(settings, specs, *, entry_client=None, kind=KIND):
    """``specs``: [(client, [step params, ...])]; saves each plan and the batch record."""
    store = PlanStore(settings.plans_dir)
    entries = []
    for client, step_params in specs:
        steps = [Step(str(i), kind, client, f"set {p['setting']} on {client}", "perm",
                      {"target": client, **p}) for i, p in enumerate(step_params, 1)]
        plan = new_plan(f"Change client: {client}", steps)
        path = store.save(plan)
        name = (entry_client or {}).get(client, client)
        entries.append(BatchEntry(client=name, action="change", plan_id=plan.id, plan_sha256=_sha(path),
                                  steps=len(steps), summary=f"{len(steps)} step(s)"))
    batch = Batch(id="B" + new_plan_id(), created="2026-12-07T09:30:00Z", source_name="s.xlsx",
                  source_sha256="0" * 64, org=settings.org, project=settings.project,
                  release_template=settings.release_template, repo_template=settings.repo_template,
                  entries=entries)
    BatchStore(settings.batches_dir).save(batch)
    return batch


def two_steps(client, rev=None, backed_up=False):
    first = {"setting": "region", "want": f"eu-{client}", "backed_up": backed_up}
    if rev is not None:
        first["rev"] = rev
    return (client, [first, {"setting": "port", "want": "4020"}])


def confirm(batch):
    return f"{batch.id} {batch.count}"


def totals_ok(out, batch):
    assert sum(out["totals"].values()) == len(batch.entries)
    assert set(out["totals"]) == {"done", "unchanged", "failed", "not_run"}


def files(settings):
    return sorted(str(p.relative_to(settings.home)) for p in settings.home.rglob("*") if p.is_file()) \
        if settings.home.exists() else []


def by_client(out):
    return {c["client"]: c for c in out["clients"]}


# ------------------------------------------------------------------ apply
def test_parallel_apply_one_client_fails_others_done(settings, live):
    batch = make_batch(settings, [two_steps(c, backed_up=True) for c in FIVE])
    live.fail_once = {("PHR-CCC", "1")}
    seen = []
    out = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=3,
                             on_progress=lambda client, status: seen.append((client, status)))
    totals_ok(out, batch)
    assert out["totals"] == {"done": 4, "unchanged": 0, "failed": 1, "not_run": 0}
    assert [c["client"] for c in out["clients"]] == FIVE          # batch order, not finish order
    ccc = by_client(out)["PHR-CCC"]
    assert ccc["status"] == "failed" and ccc["failed_step"] == "1" and "RuntimeError: boom" in ccc["detail"]
    assert ("PHR-CCC", "2") not in live.applied                    # stops at its first failure
    assert by_client(out)["PHR-AAA"]["backups"] == ["/backups/PHR-AAA-1.json"]
    assert ccc["backups"] == []
    assert sorted(seen) == sorted((c["client"], c["status"]) for c in out["clients"])
    saved = json.loads(open(out["result_file"], encoding="utf-8").read())
    assert saved["totals"] == out["totals"] and saved["clients"] == out["clients"]
    assert os.path.basename(out["result_file"]).startswith(f"{batch.id}-result-")
    assert not (settings.batches_dir / f"{batch.id}.lock").exists()


def test_resume_applies_only_unfinished(settings, live):
    batch = make_batch(settings, [two_steps(c) for c in FIVE])
    live.fail_once = {("PHR-CCC", "2")}
    first = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=2)
    assert first["totals"]["failed"] == 1 and by_client(first)["PHR-CCC"]["failed_step"] == "2"
    written = list(live.applied)
    again = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=2)
    totals_ok(again, batch)
    assert again["totals"] == {"done": 1, "unchanged": 4, "failed": 0, "not_run": 0}
    assert by_client(again)["PHR-CCC"]["status"] == "done"
    assert live.applied[len(written):] == [("PHR-CCC", "2")]      # only the unfinished step ran
    third = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=2)
    assert third["totals"] == {"done": 0, "unchanged": 5, "failed": 0, "not_run": 0}


def test_zero_step_entries_are_unchanged_and_not_run(settings, live):
    batch = make_batch(settings, [two_steps("PHR-AAA"), ("PHR-BBB", [])])
    assert batch.count == 1
    factory = Factory()
    out = bapply.apply_batch(settings, batch.id, f"{batch.id} 1", ado_factory=factory, workers=2)
    totals_ok(out, batch)
    assert out["totals"] == {"done": 1, "unchanged": 1, "failed": 0, "not_run": 0}
    assert len(factory.made) == 1 and "PHR-BBB" not in live.ados


def test_factory_error_is_not_run_and_apply_error_is_failed(settings, live, monkeypatch):
    batch = make_batch(settings, [two_steps("PHR-AAA"), two_steps("PHR-BBB")])
    out = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(fail=True), workers=2)
    totals_ok(out, batch)
    assert out["totals"]["not_run"] == 2 and live.applied == []
    assert "cannot connect" in by_client(out)["PHR-AAA"]["detail"]

    real = combined.apply_plan

    def flaky(ado, s, plan, *, continue_on_error=False):
        if plan.steps[0].target == "PHR-BBB":
            raise OSError("disk gone")
        return real(ado, s, plan, continue_on_error=continue_on_error)
    monkeypatch.setattr(combined, "apply_plan", flaky)
    out = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=2)
    totals_ok(out, batch)
    bbb = by_client(out)["PHR-BBB"]
    assert bbb["status"] == "failed" and bbb["failed_step"] is None and "OSError: disk gone" in bbb["detail"]
    assert by_client(out)["PHR-AAA"]["status"] == "done"


def test_audit_failure_mid_client_is_failed_not_done(settings, live, monkeypatch):
    from phr_fleet.core import plans as core_plans
    batch = make_batch(settings, [two_steps("PHR-AAA")])
    real = core_plans._audit

    def broken(audit_dir, plan, step, status):
        if step.id == "1":
            raise OSError("audit disk full")
        return real(audit_dir, plan, step, status)
    monkeypatch.setattr(core_plans, "_audit", broken)
    out = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=1)
    aaa = by_client(out)["PHR-AAA"]
    assert aaa["status"] == "failed" and aaa["failed_step"] == "1" and "audit write failed" in aaa["detail"]


def test_details_and_result_file_are_scrubbed(settings, live, monkeypatch):
    monkeypatch.setenv("ADO_PAT", PAT)
    batch = make_batch(settings, [two_steps("PHR-AAA")])
    live.fail_once = {("PHR-AAA", "1")}
    live.raise_msg = f"401 for token {PAT}"
    out = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=1)
    assert by_client(out)["PHR-AAA"]["status"] == "failed"
    assert PAT not in json.dumps(out)
    for f in settings.home.rglob("*"):
        if f.is_file():
            assert PAT not in f.read_text(encoding="utf-8"), f


# ------------------------------------------------------------------ preflight
def test_tampered_plan_file_refuses_whole_batch(settings, live):
    batch = make_batch(settings, [two_steps(c) for c in FIVE])
    path = settings.plans_dir / f"{batch.entries[3].plan_id}.json"
    path.write_bytes(path.read_bytes() + b" ")
    before = files(settings)
    factory = Factory()
    with pytest.raises(ValueError, match="missing or changed since the batch was planned"):
        bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=factory, workers=2)
    assert live.applied == [] and factory.made == [] and files(settings) == before
    path.unlink()
    with pytest.raises(ValueError, match="missing or changed"):
        bapply.preflight_batch(settings, batch.id)
    assert files(settings) == [f for f in before if f != str(path.relative_to(settings.home))]


@pytest.mark.parametrize("change, message", [
    (lambda s: setattr(s, "org", "other"), "different target"),
    (lambda s: setattr(s, "project", "Other"), "different target"),
    (lambda s: setattr(s, "release_template", "PHR-REL"), "different target"),
    (lambda s: setattr(s, "repo_template", "PHR-TPL"), "different target"),
])
def test_preflight_refuses_another_target(settings, live, change, message):
    batch = make_batch(settings, [two_steps("PHR-AAA")])
    change(settings)
    with pytest.raises(ValueError, match=message):
        bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory())
    assert live.applied == [] and not (settings.batches_dir / f"{batch.id}.lock").exists()


def test_preflight_refuses_run_steps(settings, live):
    batch = make_batch(settings, [("PHR-AAA", [{"setting": "a", "want": "b", "org": "o", "project": "Proj",
                                                "definition_name": "PHR-AAA"}])], kind="run_ci")
    with pytest.raises(ValueError, match="run steps are not allowed here"):
        bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory())
    assert live.applied == []


def test_preflight_refuses_step_params_for_another_target(settings, live):
    batch = make_batch(settings, [("PHR-AAA", [{"setting": "a", "want": "b", "org": "elsewhere"}])])
    with pytest.raises(ValueError, match="org 'elsewhere'"):
        bapply.preflight_batch(settings, batch.id)


def test_preflight_refuses_a_template_client(settings, live):
    batch = make_batch(settings, [two_steps("PHR-AAA"), two_steps("PHR-ABC")])
    with pytest.raises(ValueError, match="PHR-ABC.*template"):
        bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory())
    assert live.applied == []
    quiet = make_batch(settings, [two_steps("PHR-AAA"), ("PHR-ABC", [])])   # even with no steps
    with pytest.raises(ValueError, match="PHR-ABC.*template"):
        bapply.preflight_batch(settings, quiet.id)


def test_preflight_refuses_plan_for_another_client(settings, live):
    batch = make_batch(settings, [two_steps("PHR-AAA"), two_steps("PHR-BBB")],
                       entry_client={"PHR-BBB": "PHR-CCC"})
    with pytest.raises(ValueError, match="PHR-CCC"):
        bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory())
    assert live.applied == []


def test_preflight_refuses_duplicate_clients_and_step_count_mismatch(settings, live):
    batch = make_batch(settings, [two_steps("PHR-AAA"), two_steps("PHR-AAA")])
    with pytest.raises(ValueError, match="PHR-AAA is listed twice"):
        bapply.preflight_batch(settings, batch.id)
    other = make_batch(settings, [two_steps("PHR-BBB")])
    raw = json.loads((settings.batches_dir / f"{other.id}.json").read_text(encoding="utf-8"))
    raw["entries"][0]["steps"] = 1
    (settings.batches_dir / f"{other.id}.json").write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="record says"):
        bapply.preflight_batch(settings, other.id)


def test_preflight_returns_the_batch(settings, live):
    batch = make_batch(settings, [two_steps("PHR-AAA"), ("PHR-BBB", [])])
    before = files(settings)
    assert bapply.preflight_batch(settings, batch.id) == batch
    assert files(settings) == before and live.applied == [] and live.ados == {}


@pytest.mark.parametrize("typed", ["{id} 4", "{id} 6", "{id}", "", "yes", "B20260101-000000-abcdef 5"])
def test_wrong_count_refused(settings, live, typed):
    batch = make_batch(settings, [two_steps(c) for c in FIVE])
    before = files(settings)
    factory = Factory()
    with pytest.raises(PermissionError, match="number of clients"):
        bapply.apply_batch(settings, batch.id, typed.replace("{id}", batch.id), ado_factory=factory)
    assert live.applied == [] and factory.made == [] and files(settings) == before


def test_workers_out_of_range_refused(settings, live):
    batch = make_batch(settings, [two_steps("PHR-AAA")])
    for bad in (0, 9):
        with pytest.raises(ValueError, match="workers"):
            bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=bad)
    assert live.applied == []


# ------------------------------------------------------------------ lock
def _write_lock(settings, batch, pid, started):
    path = settings.batches_dir / f"{batch.id}.lock"
    path.write_text(json.dumps({"pid": pid, "started": started}), encoding="utf-8")
    return path


def _ago(hours):
    t = datetime.now(timezone.utc) - timedelta(hours=hours)
    return t.isoformat(timespec="seconds").replace("+00:00", "Z")


def test_live_lock_refuses_stale_lock_replaced(settings, live, monkeypatch):
    batch = make_batch(settings, [two_steps("PHR-AAA")])
    lock = _write_lock(settings, batch, 4242, _ago(1))
    monkeypatch.setattr(bapply, "pid_running", lambda pid: True)
    with pytest.raises(ValueError) as ei:
        bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory())
    assert str(ei.value) == f"batch {batch.id} is already being applied"
    assert live.applied == [] and json.loads(lock.read_text(encoding="utf-8"))["pid"] == 4242

    monkeypatch.setattr(bapply, "pid_running", lambda pid: False)   # the process is gone
    out = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory())
    assert out["totals"]["done"] == 1
    assert any("stale lock" in n and "4242" in n for n in out["notes"])
    assert not lock.exists()


def test_old_lock_is_stale_even_if_pid_runs(settings, live, monkeypatch):
    batch = make_batch(settings, [two_steps("PHR-AAA")])
    lock = _write_lock(settings, batch, 4242, _ago(7))
    monkeypatch.setattr(bapply, "pid_running", lambda pid: True)    # pid reused by another process
    out = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory())
    assert out["totals"]["done"] == 1 and any("stale lock" in n for n in out["notes"])
    assert not lock.exists()


def test_unreadable_fresh_lock_is_live(settings, live, monkeypatch):
    batch = make_batch(settings, [two_steps("PHR-AAA")])
    lock = settings.batches_dir / f"{batch.id}.lock"
    lock.write_text("", encoding="utf-8")                              # another apply mid-write
    monkeypatch.setattr(bapply, "pid_running", lambda pid: pytest.fail("no pid to probe"))
    with pytest.raises(ValueError, match="is already being applied"):
        bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory())
    assert lock.exists() and live.applied == []


def test_lock_released_after_interrupt(settings, live):
    batch = make_batch(settings, [two_steps(c) for c in FIVE[:3]])

    def stop(client, status):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=1,
                           on_progress=stop)
    assert not (settings.batches_dir / f"{batch.id}.lock").exists()


def test_lock_outlives_workers_when_interrupted_while_waiting(settings, live, monkeypatch):
    """Ctrl-C during the batch, then again while waiting for the workers: the lock stays
    until the still-running client has finished, so no second apply can start on it."""
    batch = make_batch(settings, [two_steps("PHR-AAA"), two_steps("PHR-BBB")])
    lock = settings.batches_dir / f"{batch.id}.lock"
    gate = live.gates["PHR-BBB"] = threading.Event()
    seen = []

    class Pool(ThreadPoolExecutor):
        calls = 0

        def shutdown(self, wait=True, *, cancel_futures=False):
            Pool.calls += 1
            if Pool.calls == 1:
                raise KeyboardInterrupt            # a second Ctrl-C while joining the workers
            seen.append((lock.exists(), ("PHR-BBB", "1") in live.applied))
            gate.set()                             # only now may the running worker finish
            super().shutdown(wait=wait, cancel_futures=cancel_futures)
    monkeypatch.setattr(bapply, "ThreadPoolExecutor", Pool)

    def stop(client, status):                      # the first Ctrl-C, as PHR-AAA finishes
        raise KeyboardInterrupt
    try:
        with pytest.raises(KeyboardInterrupt):
            bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=2,
                               on_progress=stop)
    finally:
        gate.set()                                 # never leave a thread blocked
    assert seen == [(True, False)]                 # lock held while PHR-BBB still ran
    assert ("PHR-BBB", "2") in live.applied        # the running client finished its steps
    assert not lock.exists()                       # released once every worker was done


def test_progress_callback_error_does_not_stop_the_batch(settings, live):
    batch = make_batch(settings, [two_steps(c) for c in FIVE[:3]])

    def broken(client, status):
        raise RuntimeError("terminal closed")
    out = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=2,
                             on_progress=broken)
    assert out["totals"]["done"] == 3


def test_lock_of_another_run_is_not_removed(settings, live, monkeypatch):
    batch = make_batch(settings, [two_steps("PHR-AAA")])
    lock = settings.batches_dir / f"{batch.id}.lock"

    def swap(client, status):   # someone replaced our lock while we ran: leave theirs alone
        lock.write_text(json.dumps({"pid": 1, "started": _ago(0)}), encoding="utf-8")
    bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), on_progress=swap)
    assert json.loads(lock.read_text(encoding="utf-8"))["pid"] == 1


def test_pid_probe_sees_this_process():
    assert bapply.pid_running(os.getpid()) is True
    assert bapply.pid_running(0) is False and bapply.pid_running(-5) is False


# ------------------------------------------------------------------ two batches
def test_client_in_two_batches_second_is_stale_for_that_client_only(settings, live):
    first = make_batch(settings, [two_steps("PHR-AAA", rev=0)])
    second = make_batch(settings, [("PHR-AAA", [{"setting": "region", "want": "us", "rev": 0}]),
                                   two_steps("PHR-BBB", rev=0), two_steps("PHR-CCC", rev=0)])
    assert bapply.apply_batch(settings, first.id, confirm(first), ado_factory=Factory())["totals"]["done"] == 1
    out = bapply.apply_batch(settings, second.id, confirm(second), ado_factory=Factory(), workers=3)
    totals_ok(out, second)
    assert out["totals"] == {"done": 2, "unchanged": 0, "failed": 1, "not_run": 0}
    aaa = by_client(out)["PHR-AAA"]
    assert aaa["status"] == "failed" and "changed since the plan was made" in aaa["detail"]
    assert live.values[("PHR-AAA", "region")] == "eu-PHR-AAA"


# ------------------------------------------------------------------ parallel workers
def test_each_worker_gets_own_client(settings, live):
    batch = make_batch(settings, [two_steps(c) for c in FIVE[:4]] + [("PHR-EEE", [])])
    live.barrier = threading.Barrier(2, timeout=10)
    factory = Factory()
    out = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=factory, workers=2)
    assert out["totals"] == {"done": 4, "unchanged": 1, "failed": 0, "not_run": 0}
    assert len(factory.made) == 4                                  # once per client task
    used = [live.ados[c] for c in FIVE[:4]]
    assert all(len(u) == 1 for u in used)                          # every step of a client: one client
    assert len(set().union(*used)) == 4                            # no two clients share one
    assert {id(a) for a in factory.made} == set().union(*used)


def test_audit_lines_not_interleaved(settings, live):
    specs = [(c, [{"setting": f"s{i}", "want": f"v{i}-SECRETISH"} for i in range(3)])
             for c in FIVE + ["PHR-FFF"]]
    batch = make_batch(settings, specs + [("PHR-GGG", [])])
    out = bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=4)
    assert out["totals"]["done"] == 6
    [audit] = list(settings.audit_dir.glob("audit-*.jsonl"))
    text = audit.read_text(encoding="utf-8")
    lines = [json.loads(ln) for ln in text.splitlines()]           # every line valid JSON
    assert "SECRETISH" not in text
    steps = [ln for ln in lines if ln["kind"] == KIND]
    per_client = [ln for ln in lines if ln["kind"] == "batch_client"]
    assert len(steps) == 18 and len(per_client) == 7 and len(lines) == 26
    assert lines[-1]["kind"] == "batch" and lines[-1]["batch_id"] == batch.id
    assert lines[-1]["totals"] == out["totals"]
    for c in FIVE + ["PHR-FFF"]:
        last_step = max(i for i, ln in enumerate(lines) if ln["kind"] == KIND and ln["target"] == c)
        mine = [i for i, ln in enumerate(lines) if ln["kind"] == "batch_client" and ln["client"] == c]
        assert len(mine) == 1 and mine[0] > last_step
    for ln in per_client:
        assert set(ln) <= {"time", "kind", "batch_id", "client", "plan_id", "status", "failed_step"}


# ------------------------------------------------------------------ MCP
def test_mcp_refuses_large_batch_with_cli_command(settings, live, monkeypatch):
    monkeypatch.setenv("ADO_PAT", PAT)
    settings.mcp_batch_max = 2
    batch = make_batch(settings, [two_steps(c) for c in FIVE[:3]])
    monkeypatch.setattr(core_tools, "get_ado", lambda s=None: pytest.fail("must not connect"))
    with pytest.raises(ToolError) as ei:
        core_tools._apply(settings, batch.id, f"{batch.id} 3", False)
    msg = str(ei.value)
    assert f"phr-fleet apply {batch.id}" in msg and '"<batch id> <count>"' in msg
    assert "--confirm" not in msg                                   # never a runnable, pre-confirmed write
    assert re.search(r"\b3\b", msg.replace(batch.id, "")) is None   # the real count is not given
    assert live.applied == [] and not list(settings.batches_dir.glob("*-result-*"))
    from phr_fleet import server
    assert "Never run phr-fleet apply yourself" in server.INSTRUCTIONS
    assert "their own terminal" in server.INSTRUCTIONS


def test_mcp_applies_a_batch(settings, live, monkeypatch):
    monkeypatch.setenv("ADO_PAT", PAT)
    batch = make_batch(settings, [two_steps(c) for c in FIVE[:2]])
    made = []
    monkeypatch.setattr(core_tools, "get_ado", lambda s=None: made.append(object()) or made[-1])
    out = core_tools._apply(settings, batch.id, f"{batch.id} 2", False)
    assert out["totals"]["done"] == 2 and len(made) == 2 and out["result_file"]
    with pytest.raises(PermissionError):
        core_tools._apply(settings, batch.id, f"{batch.id} 3", False)
    with pytest.raises(ValueError, match="continue_on_error"):
        core_tools._apply(settings, batch.id, f"{batch.id} 2", True)


def test_mcp_batch_without_pat_connects_nothing(settings, live, monkeypatch):
    monkeypatch.delenv("ADO_PAT", raising=False)
    batch = make_batch(settings, [two_steps("PHR-AAA")])
    with pytest.raises(ToolError, match="PAT"):
        core_tools._apply(settings, batch.id, f"{batch.id} 1", False)
    assert live.applied == []


# ------------------------------------------------------------------ CLI
@pytest.fixture
def env_settings(monkeypatch):
    monkeypatch.setenv("ADO_PAT", PAT)
    monkeypatch.setattr(cli, "_client", lambda s: object())
    return Settings.from_env()


def test_cli_apply_batch_prints_progress_and_totals(env_settings, live, capsys):
    batch = make_batch(env_settings, [two_steps(c) for c in FIVE[:3]] + [("PHR-DDD", [])])
    assert cli.main(["apply", batch.id, "--confirm", f"{batch.id} 3"]) == 0
    out = capsys.readouterr().out
    for c in FIVE[:3]:
        assert f"{c}: done" in out
    assert "PHR-DDD: unchanged" in out
    assert sorted(ln.split("]")[0] for ln in out.splitlines() if ln.startswith("[")) == \
        ["[1/4", "[2/4", "[3/4", "[4/4"]
    assert "done 3, unchanged 1, failed 0, not run 0" in out and "-result-" in out


def test_cli_apply_batch_failure_exits_1_with_detail(env_settings, live, capsys):
    batch = make_batch(env_settings, [two_steps(c) for c in FIVE[:2]])
    live.fail_once = {("PHR-BBB", "1")}
    assert cli.main(["apply", batch.id, "--confirm", f"{batch.id} 2"]) == 1
    out = capsys.readouterr().out
    assert "PHR-BBB: failed" in out and "RuntimeError: boom" in out and "PHR-AAA: done" in out


def test_cli_apply_batch_prompt(env_settings, live, monkeypatch, capsys):
    batch = make_batch(env_settings, [two_steps("PHR-AAA")])
    asked = []
    monkeypatch.setattr("builtins.input", lambda prompt="": asked.append(prompt) or f"{batch.id} 1")
    assert cli.main(["apply", batch.id]) == 0
    assert "1 client(s)" in asked[0] and "PHR-AAA" in asked[0]


def test_cli_apply_batch_non_interactive_without_confirm_applies_nothing(env_settings, live, monkeypatch, capsys):
    batch = make_batch(env_settings, [two_steps("PHR-AAA")])

    def no_tty(prompt=""):
        raise EOFError                              # stdin is not a terminal (e.g. run by a tool)
    monkeypatch.setattr("builtins.input", no_tty)
    assert cli.main(["apply", batch.id]) == 1
    assert "Aborted" in capsys.readouterr().out
    assert live.applied == [] and not list(env_settings.batches_dir.glob("*-result-*"))
    assert not (env_settings.batches_dir / f"{batch.id}.lock").exists()


@pytest.mark.parametrize("typed", ["{id} 2", "yes", ""])
def test_cli_apply_batch_wrong_confirm_applies_nothing(env_settings, live, capsys, typed):
    batch = make_batch(env_settings, [two_steps("PHR-AAA")])
    assert cli.main(["apply", batch.id, "--confirm", typed.replace("{id}", batch.id)]) == 1
    captured = capsys.readouterr()
    assert "nothing was applied" in captured.err and "Aborted" in captured.out and live.applied == []


def test_cli_apply_batch_refusals(env_settings, live, monkeypatch, capsys):
    batch = make_batch(env_settings, [two_steps("PHR-AAA")])
    assert cli.main(["apply", batch.id, "--confirm", f"{batch.id} 1", "--continue-on-error"]) == 1
    assert "continue-on-error" in capsys.readouterr().err
    assert cli.main(["apply", "B20260101-000000-abcdef", "--confirm", "B20260101-000000-abcdef 1"]) == 1
    assert "not found" in capsys.readouterr().err
    monkeypatch.delenv("ADO_PAT")
    assert cli.main(["apply", batch.id, "--confirm", f"{batch.id} 1"]) == 2
    assert "ADO_PAT" in capsys.readouterr().err
    assert live.applied == []


class Gate(threading.Event):
    """A client gate that also says when its client has reached it (started its step 1)."""

    def __init__(self):
        super().__init__()
        self.started = threading.Event()

    def wait(self, timeout=None):
        self.started.set()
        return super().wait(timeout)


def test_interrupt_writes_a_result_file_with_what_finished(settings, live, monkeypatch):
    """Ctrl-C while PHR-AAA runs and PHR-BBB still waits for the one worker: PHR-AAA finishes
    (backup + write) and is recorded with its backup; PHR-BBB never starts and is not_run."""
    batch = make_batch(settings, [two_steps("PHR-AAA", backed_up=True), two_steps("PHR-BBB")])
    gate = live.gates["PHR-AAA"] = Gate()

    def interrupted(fs):
        assert gate.started.wait(timeout=30)
        bbb = next(f for f in fs if fs[f].client == "PHR-BBB")
        bbb.add_done_callback(lambda f: gate.set())   # cancelling PHR-BBB lets PHR-AAA go on
        raise KeyboardInterrupt
        yield                                          # a generator, like as_completed
    monkeypatch.setattr(bapply, "as_completed", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=1)
    finally:
        gate.set()
    [path] = settings.batches_dir.glob(f"{batch.id}-result-*.json")
    saved = json.loads(path.read_text(encoding="utf-8"))
    clients = {c["client"]: c for c in saved["clients"]}
    assert clients["PHR-AAA"]["status"] == "done" and clients["PHR-AAA"]["backups"] == ["/backups/PHR-AAA-1.json"]
    assert clients["PHR-BBB"]["status"] == "not_run" and ("PHR-BBB", "1") not in live.applied
    assert saved["totals"] == {"done": 1, "unchanged": 0, "failed": 0, "not_run": 1} and saved["ok"] is False
    assert any("interrupted" in n for n in saved["notes"])
    assert not (settings.batches_dir / f"{batch.id}.lock").exists()


def test_interrupt_is_raised_even_when_the_result_file_cannot_be_written(settings, live, monkeypatch):
    batch = make_batch(settings, [two_steps("PHR-AAA")])

    def stop(client, status):
        raise KeyboardInterrupt

    def no_disk(path, data):
        raise OSError("disk full")
    monkeypatch.setattr(bapply, "_write_json", no_disk)
    with pytest.raises(KeyboardInterrupt):
        bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=1,
                           on_progress=stop)
    assert not (settings.batches_dir / f"{batch.id}.lock").exists()


# ------------------------------------------------------------------ final review M-2, M-3
def test_interrupt_carries_the_result_file(settings, live):
    batch = make_batch(settings, [two_steps("PHR-AAA")])

    def stop(client, status):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt) as ei:
        bapply.apply_batch(settings, batch.id, confirm(batch), ado_factory=Factory(), workers=1,
                           on_progress=stop)
    [path] = settings.batches_dir.glob(f"{batch.id}-result-*.json")
    assert ei.value.result_file == str(path)


def test_cli_ctrl_c_prints_result_file_and_resume_command(env_settings, live, monkeypatch, capsys):
    batch = make_batch(env_settings, [two_steps(c) for c in FIVE[:2]])
    real = cli.apply_batch

    def interrupting(*a, **k):
        def stop(client, status):
            raise KeyboardInterrupt
        k["on_progress"] = stop
        return real(*a, **k)
    monkeypatch.setattr(cli, "apply_batch", interrupting)
    assert cli.main(["apply", batch.id, "--confirm", f"{batch.id} 2"]) == 130
    captured = capsys.readouterr()
    text = captured.out + captured.err
    [path] = env_settings.batches_dir.glob(f"{batch.id}-result-*.json")
    assert str(path) in text and f"Resume with: phr-fleet apply {batch.id}" in text
    assert "--confirm" not in text


def test_live_lock_refusal_names_the_lock_file(env_settings, live, monkeypatch, capsys):
    batch = make_batch(env_settings, [two_steps("PHR-AAA")])
    lock = _write_lock(env_settings, batch, 4242, _ago(1))
    monkeypatch.setattr(bapply, "pid_running", lambda pid: True)
    with pytest.raises(bapply.BatchLocked) as ei:
        bapply.apply_batch(env_settings, batch.id, confirm(batch), ado_factory=Factory())
    assert str(ei.value) == f"batch {batch.id} is already being applied" and ei.value.path == lock
    assert cli.main(["apply", batch.id, "--confirm", f"{batch.id} 1"]) == 1
    err = capsys.readouterr().err
    assert f"batch {batch.id} is already being applied" in err and str(lock) in err
    assert "delete it only if no apply is running" in err
    monkeypatch.setattr(core_tools, "get_ado", lambda s=None: object())
    with pytest.raises(ToolError) as ei:
        core_tools._apply(env_settings, batch.id, f"{batch.id} 1", False)
    assert str(lock) in str(ei.value) and "only if no apply is running" in str(ei.value)
    assert live.applied == [] and lock.exists()


# ------------------------------------------------------------------ final review: template after planning
@pytest.mark.parametrize("field", ["release_template", "repo_template"])
def test_batch_refused_when_a_client_became_a_template_after_planning(settings, live, monkeypatch, field):
    batch = make_batch(settings, [two_steps(c) for c in FIVE[:2]])
    later = Settings(**{**{k: getattr(settings, k) for k in ("org", "project", "release_template",
                                                                "repo_template", "home")}, field: "PHR-BBB"})
    with pytest.raises(ValueError, match="nothing was applied"):
        bapply.apply_batch(later, batch.id, confirm(batch), ado_factory=Factory())
    monkeypatch.setenv("ADO_PAT", PAT)
    monkeypatch.setattr(core_tools, "get_ado", lambda s=None: pytest.fail("must not connect"))
    with pytest.raises(ValueError, match="nothing was applied"):
        core_tools._apply(later, batch.id, confirm(batch), False)
    assert live.applied == [] and not list(settings.batches_dir.glob("*-result-*"))
    assert not (settings.batches_dir / f"{batch.id}.lock").exists()


# ------------------------------------------------------------------ final review I-3
def test_mcp_refusal_says_where_and_how_to_run_the_cli(settings, live, monkeypatch):
    from pathlib import Path
    monkeypatch.setenv("ADO_PAT", PAT)
    settings.mcp_batch_max = 2
    batch = make_batch(settings, [two_steps(c) for c in FIVE[:3]])
    with pytest.raises(ToolError) as ei:
        core_tools._apply(settings, batch.id, f"{batch.id} 3", False)
    msg = str(ei.value)
    server_dir = Path(core_tools.__file__).resolve().parents[3]
    assert (server_dir / "pyproject.toml").is_file() and str(server_dir) in msg
    assert f"uv run --frozen phr-fleet apply {batch.id}" in msg
    assert "plugin options" in msg and 'README "Settings"' in msg
    assert "--confirm" not in msg and "their own terminal" in msg and "Never run" in msg
