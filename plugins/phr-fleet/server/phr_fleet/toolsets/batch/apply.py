"""Apply a batch (Phase 6, spec 6.5): the only batch code that writes to PRODUCTION Azure DevOps.

Order, and nothing is written before step 3:

1. ``check_confirm``: the user typed ``"<batch id> <count>"`` (count = clients with steps).
2. Preflight (``preflight_batch``): the record names the current org, project and templates;
   no client is a template or listed twice; every plan file's SHA-256 matches the record,
   every plan targets exactly its entry's client, and no step was made for another target.
   Any problem refuses the WHOLE batch (ValueError).
3. The lock ``batches_dir/<id>.lock`` (exclusive create, JSON ``pid``/``started``): one run of
   a batch at a time. A lock whose process still runs and is under 6 h old refuses; any
   other lock is stale and is replaced, with a note in the result.
4. Clients run in a thread pool (``workers``, default ``Settings.apply_workers``). Each client
   task gets its own Azure DevOps client from ``ado_factory`` and applies the plan objects
   preflight verified; its steps stop at its first failure; one client never stops another.
5. One audit line per client (``kind: "batch_client"``, written as each client finishes, after
   its step lines) and one for the batch (``kind: "batch"``), then the result file
   ``batches_dir/<id>-result-<UTC time>.json``. The result file is written on EVERY exit, an
   interrupt (Ctrl-C) or error included, once the workers have finished: clients that finished
   keep their backups (``plan_batch_rollback`` reads them there), the rest are ``not_run``.
   The lock is released in ``finally``, after that.

Resume is applying the same batch id again with the same confirmation: every ensurer re-checks
live state, so finished steps come back unchanged and only unfinished work runs.
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from ...core.guard import check_confirm, guard_plan
from ...core.plans import Plan, affected_clients, audit_event
from ...core.redact import scrub
from ...core.settings import MAX_APPLY_WORKERS, Settings
from .. import registry as combined
from .batches import Batch, BatchEntry, BatchStore, load_entry_plan

__all__ = ["LOCK_MAX_AGE", "CLIENT_STATUSES", "BatchLocked", "preflight_batch", "apply_batch", "pid_running"]

LOCK_MAX_AGE = timedelta(hours=6)
CLIENT_STATUSES = ("done", "unchanged", "failed", "not_run")
TARGET_KEYS = ("org", "project", "release_template", "repo_template")
AUDIT_NOTE = "audit write failed"   # what core.plans.execute adds to a step's detail


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _stamp(t: datetime) -> str:
    return t.isoformat(timespec="seconds").replace("+00:00", "Z")


# ------------------------------------------------------------------ preflight
def _verify(settings: Settings, batch: Batch) -> Dict[str, Plan]:
    """Every check of spec 6.5 that needs no Azure DevOps call; ``{client: verified plan}``.
    Raises ValueError (the whole batch is refused) at the first problem."""
    def refuse(why: str) -> ValueError:
        return ValueError(f"batch {batch.id}: {why}; nothing was applied")

    now = {k: getattr(settings, k) for k in TARGET_KEYS}
    diff = [f"{k} {getattr(batch, k)!r} (now {now[k]!r})" for k in TARGET_KEYS if getattr(batch, k) != now[k]]
    if diff:
        raise refuse("it was planned for a different target: " + ", ".join(diff)
                     + "; plan a new batch with the current settings")
    plans: Dict[str, Plan] = {}
    for e in batch.entries:
        if e.client in plans:
            raise refuse(f"{e.client} is listed twice")
        if settings.is_template(e.client):
            raise refuse(f"{e.client} is a template (PHR_RELEASE_TEMPLATE / PHR_REPO_TEMPLATE), never written")
        try:
            plan = load_entry_plan(settings, e)
        except ValueError as err:
            raise refuse(str(err)) from None
        try:
            guard_plan(plan, settings, allow_runs=False)
        except PermissionError as err:
            raise ValueError(f"batch {batch.id}: {e.client}: {err}") from None   # err ends "nothing was applied"
        targets = affected_clients(plan)
        expected = [e.client] if e.steps else []
        if targets != expected or len(plan.steps) != e.steps:
            raise refuse(f"plan {e.plan_id} targets {targets} with {len(plan.steps)} step(s), but the record "
                         f"says {e.client} with {e.steps}")
        for st in plan.steps:
            for k in TARGET_KEYS:
                if k in st.params and st.params[k] != now[k]:
                    raise refuse(f"plan {e.plan_id} of {e.client}, step {st.id}, was made for {k} "
                                 f"{st.params[k]!r} (now {now[k]!r})")
        plans[e.client] = plan
    return plans


def preflight_batch(settings: Settings, batch_id: str) -> Batch:
    """Load the batch and run every pre-apply check (no Azure DevOps call, nothing written).
    ValueError refuses the whole batch."""
    batch = BatchStore(settings.batches_dir).load(batch_id)
    _verify(settings, batch)
    return batch


# ------------------------------------------------------------------ lock
class BatchLocked(ValueError):
    """Another apply of the batch holds its lock (message: ``batch <id> is already being
    applied``); ``path`` is the lock file, for the CLI and MCP messages."""

    def __init__(self, batch_id: str, path: Path):
        super().__init__(f"batch {batch_id} is already being applied")
        self.path = path


def _pid_running_windows(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.GetExitCodeProcess.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL
    handle = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return ctypes.get_last_error() == 5        # ERROR_ACCESS_DENIED: it exists
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True                              # cannot tell: treat as running (fail safe)
        return code.value == 259                     # STILL_ACTIVE
    finally:
        k32.CloseHandle(handle)


def pid_running(pid: Any) -> bool:
    """True when process ``pid`` runs. Never signals it: on Windows ``os.kill(pid, 0)`` would
    terminate the process, so Windows asks ``OpenProcess``/``GetExitCodeProcess`` instead."""
    if not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid < 2 ** 32:
        return False
    if os.name == "nt":
        return _pid_running_windows(pid)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True                                  # runs as another user
    except OSError:
        return False
    return True


def _lock_is_live(path: Path, raw: str) -> bool:
    """A lock is live when its process runs and it is under LOCK_MAX_AGE old. A lock that
    cannot be read may be another apply between its create and its write: judged by age only."""
    try:
        info = json.loads(raw)
        pid, started = info["pid"], datetime.fromisoformat(str(info["started"]).replace("Z", "+00:00"))
        if started.tzinfo is None:
            raise ValueError("naive time")
    except (ValueError, TypeError, KeyError):
        try:
            mtime = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
        except FileNotFoundError:
            return False
        return _now() - mtime < LOCK_MAX_AGE
    return _now() - started < LOCK_MAX_AGE and pid_running(pid)


def _stale_note(raw: str) -> str:
    try:
        info = json.loads(raw)
        who = f"pid {int(info['pid'])}, started {scrub(str(info['started']), cap=40)}"
    except (ValueError, TypeError, KeyError):
        who = "unreadable"
    return f"a stale lock ({who}) was replaced"


def _take_lock(settings: Settings, batch_id: str) -> Tuple[Path, Dict[str, Any], List[str]]:
    """Create the lock exclusively. A stale lock is removed and the create retried once; if
    another apply won that race, it is already being applied."""
    path = settings.batches_dir / f"{batch_id}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    mine = {"pid": os.getpid(), "started": _stamp(_now())}
    notes: List[str] = []
    for attempt in (1, 2):
        try:
            fh = open(path, "x", encoding="utf-8")
        except FileExistsError:
            if attempt == 2:
                break
            try:
                raw = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                continue                             # released meanwhile: try again
            if _lock_is_live(path, raw):
                break
            try:
                if path.read_text(encoding="utf-8") == raw:   # still the stale one, not a new run's
                    path.unlink()
                    notes.append(_stale_note(raw))
            except FileNotFoundError:
                pass
            continue
        try:
            with fh:
                fh.write(json.dumps(mine))
        except BaseException:
            path.unlink(missing_ok=True)
            raise
        return path, mine, notes
    raise BatchLocked(batch_id, path)


def _release_lock(path: Path, mine: Mapping[str, Any]) -> None:
    """Remove the lock only while it is still ours (never another run's)."""
    try:
        if json.loads(path.read_text(encoding="utf-8")) == dict(mine):
            path.unlink()
    except (OSError, ValueError):
        pass


# ------------------------------------------------------------------ one client
def _detail(e: BaseException) -> str:
    return scrub(f"{type(e).__name__}: {e}", cap=500)


def _classify(out: Dict[str, Any], results: List[Dict[str, Any]]) -> Dict[str, Any]:
    """done: something changed and nothing failed; unchanged: every step unchanged; failed:
    the first failed step, the step whose audit line could not be written, or a skipped one."""
    out["backups"] = [str(r["result"]["backup"]) for r in results if (r.get("result") or {}).get("backup")]
    bad = next((r for r in results if r.get("status") not in ("changed", "unchanged")
                or AUDIT_NOTE in str(r.get("detail") or "")), None)
    if bad is not None:
        out.update(status="failed", failed_step=bad.get("step_id"),
                   detail=scrub(str(bad.get("detail") or bad.get("status")), cap=500))
    elif any(r.get("status") == "changed" for r in results):
        out["status"] = "done"
    else:
        out["status"] = "unchanged"
    return out


def _run_client(settings: Settings, entry: BatchEntry, plan: Plan,
                ado_factory: Callable[[], Any]) -> Dict[str, Any]:
    """One client task (a worker thread). Never raises: an error is that client's status."""
    out: Dict[str, Any] = {"client": entry.client, "plan_id": entry.plan_id, "status": "not_run", "backups": []}
    try:
        ado = ado_factory()
    except Exception as e:   # no Azure DevOps client: nothing of this client ran
        out["detail"] = _detail(e)
        return out
    try:
        results = combined.apply_plan(ado, settings, plan, continue_on_error=False)
    except Exception as e:
        out.update(status="failed", failed_step=None, detail=_detail(e))
        return out
    return _classify(out, results)


# ------------------------------------------------------------------ the batch
def _audit_line(settings: Settings, record: Dict[str, Any], notes: List[str]) -> None:
    try:
        audit_event(settings.audit_dir, record)
    except OSError as e:
        notes.append(f"audit write failed ({type(e).__name__}) for {record.get('client') or 'the batch'}")


def _client_record(batch_id: str, out: Mapping[str, Any]) -> Dict[str, Any]:
    rec = {"kind": "batch_client", "batch_id": batch_id, "client": out["client"],
           "plan_id": out["plan_id"], "status": out["status"]}
    if out["status"] == "failed":
        rec["failed_step"] = out.get("failed_step")
    return rec


def _run(settings: Settings, batch: Batch, plans: Mapping[str, Plan], ado_factory: Callable[[], Any],
         workers: int, on_progress: Optional[Callable[[str, str], None]], notes: List[str],
         outcomes: Dict[str, Dict[str, Any]]) -> None:
    """Run the clients, filling ``outcomes`` (client -> outcome) as each finishes. Even when
    interrupted, every client that finished is in ``outcomes`` once this returns or raises."""
    def finish(out: Dict[str, Any], progress: bool = True) -> None:   # main thread only
        outcomes[out["client"]] = out
        _audit_line(settings, _client_record(batch.id, out), notes)
        if progress and on_progress is not None:
            try:
                on_progress(out["client"], out["status"])
            except Exception:   # progress output is cosmetic; it never stops the batch
                pass

    for e in batch.entries:
        if not e.steps:
            finish({"client": e.client, "plan_id": e.plan_id, "status": "unchanged", "backups": [],
                    "detail": "no steps"})
    runnable = [e for e in batch.entries if e.steps]
    if not runnable:
        return
    pool = ThreadPoolExecutor(max_workers=min(workers, len(runnable)), thread_name_prefix="phr-batch")
    futures: Dict[Any, BatchEntry] = {}
    try:
        for e in runnable:
            futures[pool.submit(_run_client, settings, e, plans[e.client], ado_factory)] = e
        for fut in as_completed(futures):
            finish(fut.result())
    finally:
        # On an interrupt, clients not started yet never start; running ones finish (threads
        # cannot be stopped mid-step); applying the batch again resumes the rest.
        try:
            _wait_for_workers(pool)
        finally:
            # Clients that finished but were not recorded before the interrupt (their backup and
            # write are done) are recorded now, so the result file keeps their backups for a
            # rollback. No progress call here: it must not raise over the interrupt.
            for fut, e in futures.items():
                if (e.client not in outcomes and fut.done() and not fut.cancelled()
                        and fut.exception() is None):
                    finish(fut.result(), progress=False)


def _wait_for_workers(pool: ThreadPoolExecutor) -> None:
    """Return only once every worker thread has finished: the caller then releases the lock,
    which must never happen while a client is still writing. An interrupt (another Ctrl-C)
    while waiting does not stop the wait; the first one is raised after the workers are done.
    A process killed outright leaves its lock, which is stale once the process is gone."""
    interrupted: Optional[BaseException] = None
    while True:
        try:
            pool.shutdown(wait=True, cancel_futures=True)
            break
        except BaseException as e:   # KeyboardInterrupt during the join: keep waiting
            interrupted = interrupted or e
    if interrupted is not None:
        raise interrupted


def _result_path(settings: Settings, batch_id: str, t: datetime) -> Path:
    base = f"{batch_id}-result-{t:%Y%m%d-%H%M%S}"
    path, n = settings.batches_dir / f"{base}.json", 1
    while path.exists():   # a resume in the same second never overwrites a result
        path, n = settings.batches_dir / f"{base}-{n}.json", n + 1
    return path


def _write_json(path: Path, data: Mapping[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def apply_batch(settings: Settings, batch_id: str, confirm: str, *, ado_factory: Callable[[], Any],
                workers: Optional[int] = None,
                on_progress: Optional[Callable[[str, str], None]] = None) -> Dict[str, Any]:
    """APPLY a saved batch to PRODUCTION Azure DevOps (see the module docstring).

    ``on_progress(client, status)`` is called from the calling thread as each client
    finishes. Returns ``{batch_id, totals: {done, unchanged, failed, not_run}, clients:
    [{client, plan_id, status, failed_step?, detail?, backups}], result_file, notes, ok}``,
    clients in batch order. PermissionError (confirm) and ValueError (preflight, workers,
    lock) mean nothing was applied. An interrupt or error during the run is raised again after
    the workers have finished and the result file is written."""
    batch = BatchStore(settings.batches_dir).load(batch_id)
    check_confirm(batch_id, confirm, batch.count)
    plans = _verify(settings, batch)
    n = settings.apply_workers if workers is None else workers
    if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= MAX_APPLY_WORKERS:
        raise ValueError(f"workers must be 1-{MAX_APPLY_WORKERS}, not {n!r}; nothing was applied")
    lock, mine, notes = _take_lock(settings, batch_id)
    outcomes: Dict[str, Dict[str, Any]] = {}
    try:
        started = _now()
        try:
            _run(settings, batch, plans, ado_factory, n, on_progress, notes, outcomes)
        except BaseException as exc:
            # Interrupted (Ctrl-C) or failed, after the workers finished: still write the result
            # file from what ran (a rollback reads the backups from it), never masking the error.
            # The exception carries ``result_file`` (None if not written) for the CLI message.
            notes.append("the run was interrupted: clients without an outcome are not_run; apply the "
                         "same batch id again to resume")
            result_file = None
            try:
                result_file = _finish_run(settings, batch, n, started, outcomes, notes)["result_file"]
            except Exception:
                pass
            try:
                exc.result_file = result_file   # type: ignore[attr-defined]
            except Exception:
                pass
            raise
        return _finish_run(settings, batch, n, started, outcomes, notes)
    finally:
        _release_lock(lock, mine)


def _finish_run(settings: Settings, batch: Batch, workers: int, started: datetime,
                outcomes: Mapping[str, Dict[str, Any]], notes: List[str]) -> Dict[str, Any]:
    """The batch audit line and the result file (clients with no outcome are not_run)."""
    batch_id = batch.id
    clients = [outcomes.get(e.client) or {"client": e.client, "plan_id": e.plan_id, "status": "not_run",
                                          "backups": [], "detail": "did not run"} for e in batch.entries]
    totals = {s: sum(c["status"] == s for c in clients) for s in CLIENT_STATUSES}
    finished = _now()
    path = _result_path(settings, batch_id, finished)
    _audit_line(settings, {"kind": "batch", "batch_id": batch_id, "totals": totals,
                           "result_file": path.name}, notes)
    record = {"batch_id": batch_id, "started": _stamp(started), "finished": _stamp(finished),
              "workers": workers, "totals": totals, "clients": clients, "notes": notes,
              "ok": totals["failed"] == 0 and totals["not_run"] == 0}
    try:
        _write_json(path, record)
        result_file: Optional[str] = str(path)
    except OSError as e:
        notes.append(f"result file not written ({type(e).__name__}); the audit log has every step")
        result_file = None
    return {"batch_id": batch_id, "totals": totals, "clients": clients, "result_file": result_file,
            "notes": notes, "ok": record["ok"]}
