"""Batches (Phase 6): one saved client plan per sheet row, recorded as one immutable batch.

``plan_batch_from_sheet`` checks the sheet, plans EVERY client without saving, and only when
all succeed saves each plan and then the batch record, so an error saves nothing.
``batch_show`` is the review view; ``plan_batch_replace`` re-plans one client into a NEW batch
that supersedes the old one (the old record is never touched). ``plan_batch_sync`` makes a
batch of release syncs for a list of clients, ``plan_batch_sync_all`` one batch per chunk of
every client (an optional small first chunk), and ``plan_batch_rollback`` a batch restoring
the release definitions a batch changed, from the backups its applies wrote. Each plans every
client first and saves nothing unless all of them plan. Nothing here writes to Azure DevOps;
``apply`` does that, after the user types ``"<batch id> <count>"``. Records hold secret NAMES
only, never values (the sheet has none).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Tuple

from ...core.ado import AdoError
from ...core.naming import client_name
from ...core.plans import PLAN_ID_RE, NotInOrgError, Plan, PlanStore, StepSet, new_plan_id
from ...core.redact import scrub
from ...core.settings import Settings
from ..clients.plans import (EMPTY_GROUP_NOTE, SECRETS_NOTE, build_client_plan, collect_client_change,
                             collect_client_onboard, needs_secret_values)
from ..release.plans import CLIENT_RE, _load_release_template, _non_canonical, collect_release_rollback
from ..security.members import ADD as MEMBER_STEP, collect_members_add
from .sheet import ClientRow, SheetError, check_sheet_live, read_sheet

__all__ = ["BATCH_ID_RE", "CONFIRM_FORMAT", "BatchEntry", "Batch", "BatchStore", "SheetError",
           "load_entry_plan", "plan_batch_from_sheet", "batch_show", "plan_batch_replace",
           "plan_batch_sync", "plan_batch_sync_all", "plan_batch_rollback"]

BATCH_ID_RE = re.compile(r"B\d{8}-\d{6}-[0-9a-f]{6}")   # always used with fullmatch
CONFIRM_FORMAT = "<batch id> <count>"   # a format hint, never filled in: the user types the real text
MAX_ERRORS = 200
MAX_GROUPS = 50
MAX_CLIENT_LINES = 100
MAX_NAMED = 20
MAX_CLIENT_WARNINGS = 50   # warnings per client in the batch_show result (the review file has all)
_FLAGS = ("action", "sync", "allow_stage_removal", "allow_sync_loss")
# ``core.backup.save`` names a backup ``<local time>_rev<revision>.json``.
_BACKUP_NAME = re.compile(r"(\d{8}-\d{6})_rev(\d+)\.json")
MEMBERS_STAY = "Rollback restores release definitions only: group members added by the batch stay."
SECRETS_NOT_RESTORED = ("Secret values are not restored: backups hold none. Secret values lost by a sync "
                        "must be set again in Azure DevOps.")


@dataclass
class BatchEntry:
    client: str
    action: str
    plan_id: str
    plan_sha256: str
    steps: int
    summary: str
    inputs: Dict[str, Any] = field(default_factory=dict)   # the row's inputs + flags; names only, no secrets
    warnings: List[str] = field(default_factory=list)


@dataclass
class Batch:
    id: str
    created: str
    source_name: str
    source_sha256: str
    org: str
    project: str
    release_template: str
    repo_template: str
    entries: List[BatchEntry] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)
    supersedes: Optional[str] = None

    @property
    def count(self) -> int:
        """Clients the batch changes: entries with at least one step."""
        return sum(1 for e in self.entries if e.steps > 0)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Mapping[str, Any]) -> "Batch":
        data = dict(d)
        data["entries"] = [BatchEntry(**e) for e in data.get("entries") or []]
        return cls(**data)


def _check_id(batch_id: Any) -> str:
    if not isinstance(batch_id, str) or BATCH_ID_RE.fullmatch(batch_id) is None:
        raise ValueError(f"Invalid batch id {batch_id!r}")
    return batch_id


class BatchStore:
    """Batches as ``<batches_dir>/<id>.json``. The directory is created on first save."""

    def __init__(self, batches_dir: Path):
        self.batches_dir = Path(batches_dir)

    def _path(self, batch_id: str) -> Path:
        return self.batches_dir / f"{_check_id(batch_id)}.json"

    def save(self, batch: Batch) -> Path:
        """Write atomically. Batches are immutable: an existing id raises FileExistsError."""
        path = self._path(batch.id)
        if path.exists():
            raise FileExistsError(f"Batch {batch.id} already exists")
        self.batches_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(batch.to_dict(), indent=2), encoding="utf-8")
        os.replace(tmp, path)
        return path

    def load(self, batch_id: str) -> Batch:
        path = self._path(batch_id)
        if not path.is_file():
            raise ValueError(f"Batch {batch_id} not found")
        try:
            batch = Batch.from_dict(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, TypeError, KeyError, AttributeError):   # JSON or record shape
            raise ValueError(f"batch record {batch_id} is malformed") from None
        if batch.id != batch_id:
            raise ValueError(f"Batch file {path.name} holds batch id {batch.id!r}, not {batch_id!r}")
        return batch


def load_entry_plan(settings: Settings, entry: BatchEntry) -> Plan:
    """The entry's saved plan, parsed from the very bytes whose SHA-256 matched the record
    (no second read that could differ). ValueError when the file is missing, changed since
    the batch was planned, or holds another plan id."""
    if not isinstance(entry.plan_id, str) or PLAN_ID_RE.fullmatch(entry.plan_id) is None:
        raise ValueError(f"{entry.client}: invalid plan id {entry.plan_id!r} in the batch record")
    path = settings.plans_dir / f"{entry.plan_id}.json"
    raw = path.read_bytes() if path.is_file() else b""
    if hashlib.sha256(raw).hexdigest() != entry.plan_sha256:
        raise ValueError(f"Plan {entry.plan_id} of {entry.client} is missing or changed since the batch was planned")
    plan = Plan.from_dict(json.loads(raw.decode("utf-8")))
    if plan.id != entry.plan_id:
        raise ValueError(f"Plan file {path.name} holds plan id {plan.id!r}, not {entry.plan_id!r}")
    return plan


# ------------------------------------------------------------------ planning
def _row_inputs(row: ClientRow) -> Dict[str, Any]:
    """The release inputs of a sheet row, plus its action and flags (for ``replace``)."""
    raw = {"client": row.client, "deployment_group": row.deployment_group, "trigger_branch": row.trigger_branch,
           "secrets": row.secrets, "variables": row.variables, "approvals": row.approvals,
           "variable_groups": row.variable_groups, "members": row.members}
    inputs: Dict[str, Any] = {k: v for k, v in raw.items() if v is not None and v != "" and v != [] and v != {}}
    inputs.update(action=row.action, sync=row.sync, allow_stage_removal=row.allow_stage_removal,
                  allow_sync_loss=row.allow_sync_loss)
    return inputs


def _collect(ado: Any, settings: Settings, stored: Mapping[str, Any]) -> Tuple[Plan, List[StepSet]]:
    """Plan one client from stored inputs, saving nothing. ValueError names the client.
    ``action`` is ``onboard`` (``members`` optional), ``change`` (``sync`` and the allow flags),
    ``members`` (``members``: add those users to the client group) or ``rollback``
    (``backup_file``, the exact backup to restore)."""
    inputs = {k: v for k, v in stored.items() if k not in _FLAGS}
    name = client_name(inputs["client"])
    action = stored.get("action")
    try:
        if action == "onboard":
            parts = collect_client_onboard(ado, settings, inputs)
            title = f"Onboard client: {name}"
        elif action == "change":
            parts = collect_client_change(ado, settings, inputs, sync=stored["sync"],
                                          allow_stage_removal=stored["allow_stage_removal"],
                                          allow_sync_loss=stored["allow_sync_loss"])
            title = f"Change client: {name}"
        elif action == "members":
            if not inputs.get("members"):
                raise ValueError("a members entry needs its e-mail addresses")
            parts = [collect_members_add(ado, settings, name, inputs["members"])]
            title = f"Add members: {name}"
        elif action == "rollback":
            if not inputs.get("backup_file"):   # never "the newest": the batch names its backup
                raise ValueError("a rollback entry needs its backup file")
            parts = [collect_release_rollback(ado, settings, name, inputs["backup_file"])]
            title = f"Roll back client: {name}"
        else:
            raise ValueError(f"unknown action {action!r}")
    except NotInOrgError as e:   # names every e-mail: only the PAT is masked, never truncated
        named = NotInOrgError(e.emails, "")
        named.args = (_uncapped(f"{name}: {e}"),)
        raise named from None
    except ValueError as e:
        raise ValueError(f"{name}: {scrub(str(e))}") from None
    except AdoError as e:
        raise _named_ado_error(name, e) from None
    plan, _ = build_client_plan(title, name, parts)
    return plan, parts


def _uncapped(text: str) -> str:
    """``scrub`` (masks the PAT) without its length cap."""
    return scrub(text, cap=len(text) + 3)


def _named_ado_error(name: str, e: AdoError) -> AdoError:
    """The same Azure DevOps error (status kept), its message prefixed with the client."""
    named = AdoError(e.status, "")
    named.args = (f"{name}: {scrub(str(e))}",)
    return named


def _collect_each(ado: Any, settings: Settings,
                  stored_list: List[Mapping[str, Any]]) -> Tuple[List[Tuple[Plan, Mapping[str, Any]]],
                                                                 Dict[str, List[str]]]:
    """Plan every client, saving nothing: ``(planned, refused)``, refused = {client: [reason]}
    (scrubbed). An Azure DevOps error refuses only that client."""
    planned: List[Tuple[Plan, Mapping[str, Any]]] = []
    refused: Dict[str, List[str]] = {}
    for stored in stored_list:
        try:
            planned.append((_collect(ado, settings, stored)[0], stored))
        except (ValueError, AdoError) as e:
            refused[client_name(stored["client"])] = [_uncapped(str(e)) if isinstance(e, NotInOrgError)
                                                      else scrub(str(e))]
    return planned, refused


def _save_entry(settings: Settings, plan: Plan, stored: Mapping[str, Any]) -> BatchEntry:
    path = PlanStore(settings.plans_dir).save(plan)
    client = client_name(stored["client"])
    n = len(plan.steps)
    return BatchEntry(client=client, action=stored["action"], plan_id=plan.id,
                      plan_sha256=hashlib.sha256(path.read_bytes()).hexdigest(), steps=n,
                      summary=f"{n} step(s)" if n else "unchanged", inputs=dict(stored),
                      warnings=[scrub(w) for ws in plan.warnings.values() for w in ws])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _new_batch(settings: Settings, source_name: str, source_sha256: str, entries: List[BatchEntry],
               notes: List[str], supersedes: Optional[str] = None) -> Batch:
    now = _now()
    return Batch(id="B" + new_plan_id(now), created=now.isoformat(timespec="seconds").replace("+00:00", "Z"),
                 source_name=source_name, source_sha256=source_sha256, org=settings.org,
                 project=settings.project, release_template=settings.release_template,
                 repo_template=settings.repo_template, entries=entries, notes=notes, supersedes=supersedes)


def _refuse(errors: List[SheetError]) -> ValueError:
    lines = [f"{e.tab} row {e.row}: {e.message}" for e in errors[:MAX_ERRORS]]
    if len(errors) > MAX_ERRORS:
        lines.append(f"... and {len(errors) - MAX_ERRORS} more")
    return ValueError("The sheet has errors; no batch was saved:\n" + "\n".join(lines))


def _refuse_clients(refused: Mapping[str, List[str]], rows: Optional[Mapping[str, int]] = None) -> ValueError:
    """Every refused client in one error; ``rows`` (client -> sheet row) adds the row."""
    items = list(refused.items())
    rows = rows or {}
    lines = [(f"Clients row {rows[c]}: " if c in rows else "") + (r if r.startswith(f"{c}:") else f"{c}: {r}")
             for c, rs in items[:MAX_ERRORS] for r in rs]
    if len(items) > MAX_ERRORS:
        lines.append(f"... and {len(items) - MAX_ERRORS} more")
    return ValueError(f"{len(items)} client(s) cannot be planned; no batch was saved:\n" + "\n".join(lines))


def _save_batch(settings: Settings, planned: List[Tuple[Plan, Mapping[str, Any]]], source_name: str,
                source_sha256: str, notes: List[str]) -> Batch:
    """Save every plan, then the batch record (only called once every client has planned)."""
    entries = [_save_entry(settings, plan, stored) for plan, stored in planned]
    batch = _new_batch(settings, source_name, source_sha256, entries, notes)
    BatchStore(settings.batches_dir).save(batch)
    return batch


def _sha256_of(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()


def _named(names: List[str]) -> str:
    text = ", ".join(names[:MAX_NAMED])
    return text + (f" and {len(names) - MAX_NAMED} more" if len(names) > MAX_NAMED else "")


def _plan_notes(planned: List[Tuple[Plan, Mapping[str, Any]]]) -> List[str]:
    """Batch notes, per entry as for one client (``clients.plans._notes``): the empty-group
    note names the entries whose plan creates a group and adds no member to it; the secrets
    note applies when some plan creates a secret that must be set by hand (``needs_secret_values``)."""
    kinds = {plan.id: {s.kind for s in plan.steps} for plan, _ in planned}
    empty = sorted({client_name(stored["client"]) for plan, stored in planned
                    if "ensure_group" in kinds[plan.id] and MEMBER_STEP not in kinds[plan.id]})
    notes: List[str] = []
    if empty:
        notes.append(f"{_named(empty)}: {EMPTY_GROUP_NOTE.strip()}")
    if any(needs_secret_values(plan) for plan, _ in planned):
        notes.append(SECRETS_NOTE)
    return notes


def plan_batch_from_sheet(ado: Any, settings: Settings, path: Any) -> Tuple[Batch, Dict[str, Any]]:
    """Check the sheet, plan every client, then save the plans and the batch record. Any
    error (sheet, live check, or one client's plan) refuses the whole batch and saves nothing."""
    path = Path(path)
    sheet = read_sheet(path, max_rows=settings.batch_max)
    errors = list(sheet.errors)
    if not errors:
        errors = list(check_sheet_live(ado, settings, sheet))
    if errors:
        raise _refuse(errors)
    if not sheet.rows:
        raise ValueError("The sheet has no client rows; no batch was saved")
    # Every client is planned (nothing saved) so that ALL refusals are reported at once.
    planned, refused = _collect_each(ado, settings, [_row_inputs(r) for r in sheet.rows])
    if refused:
        raise _refuse_clients(refused, {r.client: r.row for r in sheet.rows})
    notes = _plan_notes(planned)
    batch = _save_batch(settings, planned, path.name, sheet.sha256, notes)
    return batch, batch_show(settings, batch.id)


def plan_batch_replace(ado: Any, settings: Settings, batch_id: str, client: str) -> Tuple[Batch, Dict[str, Any]]:
    """Re-plan one client from its stored inputs and save a NEW batch that supersedes
    ``batch_id`` (every other entry copied unchanged). The old record is not touched. A
    rollback entry is re-planned from the same backup file (re-checked to be in the
    client's backup folder)."""
    store = BatchStore(settings.batches_dir)
    old = store.load(batch_id)
    name = client_name(client)
    index = next((i for i, e in enumerate(old.entries) if e.client == name), None)
    if index is None:
        raise ValueError(f"{name} is not in batch {batch_id}")
    stored = old.entries[index].inputs
    plan, _ = _collect(ado, settings, stored)
    entries = list(old.entries)
    entries[index] = _save_entry(settings, plan, stored)
    notes = list(old.notes) + [f"Replaces {name} from batch {batch_id}."]
    batch = _new_batch(settings, old.source_name, old.source_sha256, entries, notes, supersedes=batch_id)
    store.save(batch)
    return batch, batch_show(settings, batch.id)


# ------------------------------------------------------------------ release sync
def _sync_stored(name: str, allow_stage_removal: bool, allow_sync_loss: bool) -> Dict[str, Any]:
    """A sync entry's inputs: a change of the client's release, sync only, no values."""
    return {"client": name, "action": "change", "sync": True,
            "allow_stage_removal": bool(allow_stage_removal), "allow_sync_loss": bool(allow_sync_loss)}


def plan_batch_sync(ado: Any, settings: Settings, clients: List[str], *, allow_stage_removal: bool = False,
                    allow_sync_loss: bool = False) -> Tuple[Batch, Dict[str, Any]]:
    """One release-sync change plan per client (canonical names, duplicates dropped), saved
    as one batch. Every refused client is reported and refuses the batch: nothing is saved."""
    if isinstance(clients, str) or not isinstance(clients, (list, tuple)) or not clients:
        raise ValueError("give a list of clients (codes like RIL or names like PHR-RIL)")
    names = list(dict.fromkeys(client_name(c) for c in clients))
    if len(names) > settings.batch_max:
        raise ValueError(f"{len(names)} clients given; a batch holds at most {settings.batch_max} "
                         "(PHR_BATCH_MAX). Use batch_plan_sync_all for every client")
    _load_release_template(ado, settings)   # fail fast: nothing can sync without it
    stored = [_sync_stored(n, allow_stage_removal, allow_sync_loss) for n in names]
    planned, refused = _collect_each(ado, settings, stored)
    if refused:
        raise _refuse_clients(refused)
    batch = _save_batch(settings, planned, f"release sync: {len(names)} client(s)", _sha256_of(stored), [])
    return batch, batch_show(settings, batch.id)


def plan_batch_sync_all(ado: Any, settings: Settings, *, first_batch_size: int = 0,
                        allow_stage_removal: bool = False, allow_sync_loss: bool = False) -> Dict[str, Any]:
    """Sync the release template onto EVERY client: each ``PHR-*`` release definition (any case) except
    the templates, in name order, split into batches of ``first_batch_size`` (if over 0, a
    small first look) and then of ``settings.batch_max``. Each batch is planned and saved on
    its own, all or nothing: a batch holding a refused client is not saved, and all its
    clients are listed under ``refused`` (the refused ones with their reasons). Returns
    ``{batches: [{batch_id, count, clients_first_last}], refused: {client: [reasons]}, ...}``."""
    if not isinstance(first_batch_size, int) or isinstance(first_batch_size, bool) or first_batch_size < 0:
        raise ValueError(f"first_batch_size must be a whole number, 0 or more, not {first_batch_size!r}")
    if first_batch_size > settings.batch_max:
        raise ValueError(f"first_batch_size {first_batch_size} is over PHR_BATCH_MAX ({settings.batch_max}), "
                         "the most clients one batch may hold")
    _load_release_template(ado, settings)
    # Case-insensitive: a lowercase ``phr-x`` definition is listed (and refused as non-canonical
    # below), never skipped silently.
    names = sorted({d["name"] for d in ado.list_release_definitions()
                    if CLIENT_RE.match((d.get("name") or "").upper()) and not settings.is_template(d["name"])})
    if not names:
        raise ValueError("no client release definitions (PHR-*) found; nothing to sync")
    first = min(first_batch_size, len(names))
    chunks = ([names[:first]] if first else []) + [names[i:i + settings.batch_max]
                                                    for i in range(first, len(names), settings.batch_max)]
    saved: List[Dict[str, Any]] = []
    refused: Dict[str, List[str]] = {}
    for n, chunk in enumerate(chunks, 1):
        stored: List[Dict[str, Any]] = []
        bad: Dict[str, List[str]] = {}
        for raw in chunk:
            try:
                name = client_name(raw)
            except ValueError as e:
                bad[raw] = [scrub(str(e))]
                continue
            if raw != name:   # e.g. phr-x or PHR-ZzTest: a sync would rename it
                bad[name] = [scrub(f"{name}: {_non_canonical(raw, name)}")]
                continue
            stored.append(_sync_stored(name, allow_stage_removal, allow_sync_loss))
        planned, more = _collect_each(ado, settings, stored)
        bad.update(more)
        if bad:
            why = f"not saved: its batch also holds {_named(sorted(bad))}, which cannot be planned"
            for s in stored:
                refused[s["client"]] = bad.get(s["client"]) or [why]
            refused.update(bad)
            continue
        batch = _save_batch(settings, planned, f"release sync-all: batch {n} of {len(chunks)}",
                            _sha256_of(stored), [])
        saved.append({"batch_id": batch.id, "count": batch.count,
                      "clients_first_last": [batch.entries[0].client, batch.entries[-1].client]})
    return {"batches": saved, "refused": refused, "clients": len(names), "confirm_format": CONFIRM_FORMAT}


# ------------------------------------------------------------------ rollback
def _chain(store: BatchStore, batch_id: str) -> List[Batch]:
    """The batch and every batch it superseded, newest first (a looping record stops)."""
    chain: List[Batch] = []
    seen = set()
    current: Optional[str] = batch_id
    while current and current not in seen:
        seen.add(current)
        batch = store.load(current)
        chain.append(batch)
        current = batch.supersedes
    return chain


def _checked_backup(settings: Settings, client: str, raw: Any) -> Tuple[Path, Tuple[int, str]]:
    """A backup path from a result file, accepted only as a file directly in
    ``backup_dir/<client>/`` with a ``core.backup`` name; its sort key (revision, time). The
    revision comes first, as a number: it only rises with each write of the definition, while
    the local time in the name can step back (daylight saving, a clock fix)."""
    folder = (Path(settings.backup_dir) / client).resolve()
    p = Path(str(raw))
    if not p.is_absolute():
        raise ValueError(f"a backup path that is not absolute ({scrub(p.name, cap=80)})")
    p = p.resolve()
    if p.parent != folder:
        raise ValueError(f"a backup path outside {folder} ({scrub(p.name, cap=80)})")
    m = _BACKUP_NAME.fullmatch(p.name)
    if m is None:
        raise ValueError(f"{scrub(p.name, cap=80)} is not a backup file name")
    if not p.is_file():
        raise ValueError(f"backup file {p.name} not found")
    return p, (int(m.group(2)), m.group(1))


def _read_results(settings: Settings, chain: List[Batch]):
    """Every client's backups from the result files of the chain's batches, plus each
    client's statuses. Clients a result file names must be entries of its batch."""
    found: Dict[str, List[Tuple[Tuple[int, str], int, Path]]] = {}
    statuses: Dict[str, set] = {}
    refused: Dict[str, List[str]] = {}
    order = 0
    for batch in chain:
        members = {e.client for e in batch.entries}
        for path in sorted(settings.batches_dir.glob(f"{batch.id}-result-*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                rows = data["clients"]
                if not isinstance(rows, list):
                    raise TypeError
            except (OSError, ValueError, KeyError, TypeError):
                raise ValueError(f"result file {path.name} cannot be read; no batch was saved") from None
            for row in rows:
                client = row.get("client") if isinstance(row, dict) else None
                if not isinstance(client, str) or client not in members:
                    who = scrub(str(client), cap=80)
                    refused.setdefault(who, []).append(f"{path.name} names {who}, which is not in batch {batch.id}")
                    continue
                statuses.setdefault(client, set()).add(str(row.get("status")))
                for raw in row.get("backups") or []:
                    try:
                        p, key = _checked_backup(settings, client, raw)
                    except ValueError as e:
                        refused.setdefault(client, []).append(f"{path.name}: {e}")
                        continue
                    order += 1
                    found.setdefault(client, []).append((key, order, p))
    return found, statuses, refused


def plan_batch_rollback(ado: Any, settings: Settings, batch_id: str) -> Tuple[Batch, Dict[str, Any]]:
    """A batch restoring every release definition that ``batch_id``, or a batch it superseded,
    changed: per client, from the OLDEST backup (lowest revision) those batches' applies wrote
    (read from their result files), i.e. the definition before the batch first touched it. A backup path
    outside ``backup_dir/<client>/`` or a missing backup refuses the whole rollback. It
    restores release definitions only; the notes list clients onboarded by the batch (their
    created resources are not deleted), say secret values are not restored and, when the chain
    added group members, that they stay."""
    store = BatchStore(settings.batches_dir)
    chain = _chain(store, batch_id)
    found, statuses, refused = _read_results(settings, chain)
    if refused:
        raise _refuse_clients(refused)
    onboarded = sorted({e.client for b in chain for e in b.entries if e.action == "onboard"
                        and statuses.get(e.client, set()) & {"done", "failed"}})
    adds_members = any(e.action == "members" or (e.action == "onboard" and e.inputs.get("members"))
                       for b in chain for e in b.entries)
    if not found:
        why = (f"batch {batch_id}: nothing to roll back: no apply of it (or of a batch it superseded) "
               "wrote a release definition backup")
        if onboarded:
            why += (f". {_named(onboarded)} were onboarded by this batch: the repo, groups, CI pipeline, branch "
                    "policies and release pipeline created for them are not deleted (no-delete rule). Decide in "
                    "Azure DevOps whether to remove them")
        if adds_members:
            why += ". " + MEMBERS_STAY
        raise ValueError(why)
    stored = [{"client": c, "action": "rollback", "backup_file": str(min(found[c])[2])} for c in sorted(found)]
    planned, refused = _collect_each(ado, settings, stored)
    if refused:
        raise _refuse_clients(refused)
    notes = [SECRETS_NOT_RESTORED]
    if onboarded:
        notes.append(f"Only release definitions are restored. {_named(onboarded)} were onboarded by this batch: "
                     "the repo, groups, CI pipeline, branch policies and release pipeline created for them are "
                     "not deleted (no-delete rule). Decide in Azure DevOps whether to remove them.")
    if adds_members:
        notes.append(MEMBERS_STAY)
    raw = (settings.batches_dir / f"{batch_id}.json").read_bytes()
    batch = _save_batch(settings, planned, f"rollback of {batch_id}", hashlib.sha256(raw).hexdigest(), notes)
    return batch, batch_show(settings, batch.id)


# ------------------------------------------------------------------ review
def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _client_line(e: BatchEntry, plan: Plan) -> Tuple[str, str, bool]:
    """One review line: steps, warnings, the plan id, the allow flags set, and the plan-time
    ``blocked: ...`` / ``pending: ...`` step states, blocked ones first; ``(full, short, blocked)``.
    ``full`` (the review file) has every state; ``short`` (the MCP result) has every blocked state
    and the first pending one in full, then the other pending step ids (an onboarding plan has many;
    plan_show has them all). Blocked lines start with ``BLOCKED``."""
    warn = f", {_plural(len(e.warnings), 'warning')}" if e.warnings else ""
    steps = _plural(e.steps, "step") if e.steps else "unchanged"
    line = f"{e.client}: {e.action}, {steps}{warn}; plan {e.plan_id}"
    flags = [f for f in ("allow_stage_removal", "allow_sync_loss") if e.inputs.get(f)]
    if flags:
        line += "; " + ", ".join(flags)
    states = [(sid, scrub(str(st))) for sid, st in plan.states.items()]
    blocked = [f"step {sid} {st}" for sid, st in states if st.startswith("blocked:")]
    pending = [(sid, f"step {sid} {st}") for sid, st in states if st.startswith("pending:")]
    full = line + "".join(f"; {x}" for x in blocked + [t for _, t in pending])
    short = line + "".join(f"; {x}" for x in blocked)
    if pending:
        short += f"; {pending[0][1]}"
    if len(pending) > 1:
        short += f"; {len(pending) - 1} more pending step(s): {', '.join(sid for sid, _ in pending[1:])}"
    mark = "BLOCKED " if blocked else ""
    return mark + full, mark + short, bool(blocked)


def batch_show(settings: Settings, batch_id: str) -> Dict[str, Any]:
    """The review view of a saved batch; the full text goes to ``<id>-review.txt``. Each client
    line names its plan id, its allow flags and its plan-time blocked/pending steps; clients with
    a blocked step are counted (``blocked``) and come first. The result's lists are capped (the
    review file is complete)."""
    batch = BatchStore(settings.batches_dir).load(batch_id)
    groups: Dict[str, Dict[str, Any]] = {}
    blocked_lines: List[Tuple[str, str]] = []
    other_lines: List[Tuple[str, str]] = []
    blocked_clients: List[str] = []
    for e in batch.entries:
        plan = load_entry_plan(settings, e)
        for s in plan.steps:
            text = scrub(s.summary)
            key = re.sub(re.escape(e.client), "<client>", text, flags=re.IGNORECASE)
            g = groups.setdefault(key, {"clients": set(), "text": text})
            g["clients"].add(e.client)
        full, short, blocked = _client_line(e, plan)
        (blocked_lines if blocked else other_lines).append((full, short))
        if blocked:
            blocked_clients.append(e.client)
    pairs = blocked_lines + other_lines   # a client with a blocked step stands out: first
    lines = [full for full, _ in pairs]
    short_lines = [short for _, short in pairs]
    group_lines = [f"{_plural(len(g['clients']), 'client')}: " +
                   (g["text"] if len(g["clients"]) == 1 else key) for key, g in
                   sorted(groups.items(), key=lambda kv: (-len(kv[1]["clients"]), kv[0]))]
    changing = [e for e in batch.entries if e.steps]
    header = {"new": sum(e.action == "onboard" for e in batch.entries),
              "existing": sum(e.action == "change" for e in batch.entries),
              "syncs": sum(e.action == "change" and bool(e.inputs.get("sync")) for e in batch.entries),
              "updates": sum(e.action == "change" and not e.inputs.get("sync") for e in batch.entries),
              "members": sum(e.action == "members" for e in batch.entries),
              "clients": len(batch.entries), "count": batch.count, "blocked": len(blocked_clients)}
    text = [f"Batch {batch.id}: {batch.source_name}", f"Created: {batch.created}",
            f"Target: {batch.org}/{batch.project}; templates {batch.release_template}, {batch.repo_template}"]
    if batch.supersedes:
        text.append(f"Supersedes: {batch.supersedes}")
    text += ["", "Counts: " + ", ".join(f"{k} {v}" for k, v in header.items()), "", "Changes:"]
    text += [f"  {g}" for g in group_lines] or ["  none"]
    text += ["", "Clients:"] + [f"  {ln}" for ln in lines]
    first = set(blocked_clients)
    warned = sorted((e for e in batch.entries if e.warnings), key=lambda e: e.client not in first)
    if warned:
        text += ["", "Warnings:"] + [f"  {e.client}: {w}" for e in warned for w in e.warnings]
    if batch.notes:
        text += ["", "Notes:"] + [f"  {n}" for n in batch.notes]
    review = settings.batches_dir / f"{batch.id}-review.txt"
    review.parent.mkdir(parents=True, exist_ok=True)
    tmp = review.with_name(review.name + ".tmp")
    tmp.write_text("\n".join(text) + "\n", encoding="utf-8")
    os.replace(tmp, review)
    return {"batch_id": batch.id, **header, "supersedes": batch.supersedes,
            "groups": group_lines[:MAX_GROUPS], "client_lines": short_lines[:MAX_CLIENT_LINES],
            "more": {"groups": max(0, len(group_lines) - MAX_GROUPS),
                     "clients": max(0, len(lines) - MAX_CLIENT_LINES),
                     "warnings": max(0, len(warned) - MAX_CLIENT_LINES)},
            "warnings": {e.client: e.warnings[:MAX_CLIENT_WARNINGS] for e in warned[:MAX_CLIENT_LINES]},
            "notes": list(batch.notes), "confirm_format": CONFIRM_FORMAT, "review_file": str(review),
            "changing": [e.client for e in changing]}
