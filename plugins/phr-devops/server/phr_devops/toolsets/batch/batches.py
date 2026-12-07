"""Batches (Phase 6): one saved client plan per sheet row, recorded as one immutable batch.

``plan_batch_from_sheet`` checks the sheet, plans EVERY client without saving, and only when
all succeed saves each plan and then the batch record, so an error saves nothing.
``batch_show`` is the review view; ``plan_batch_replace`` re-plans one client into a NEW batch
that supersedes the old one (the old record is never touched). Nothing here writes to Azure
DevOps; ``apply`` does that, after the user types ``"<batch id> <count>"``. Records hold
secret NAMES only, never values (the sheet has none).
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

from ...core.naming import client_name
from ...core.plans import PLAN_ID_RE, Plan, PlanStore, StepSet, new_plan_id
from ...core.redact import scrub
from ...core.settings import Settings
from ..clients.plans import build_client_plan, collect_client_change, collect_client_onboard
from .sheet import ClientRow, SheetError, check_sheet_live, read_sheet

__all__ = ["BATCH_ID_RE", "CONFIRM_FORMAT", "BatchEntry", "Batch", "BatchStore", "SheetError",
           "load_entry_plan", "plan_batch_from_sheet", "batch_show", "plan_batch_replace"]

BATCH_ID_RE = re.compile(r"B\d{8}-\d{6}-[0-9a-f]{6}")   # always used with fullmatch
CONFIRM_FORMAT = "<batch id> <count>"   # a format hint, never filled in: the user types the real text
MAX_ERRORS = 200
MAX_GROUPS = 50
MAX_CLIENT_LINES = 100
_FLAGS = ("action", "sync", "allow_stage_removal", "allow_sync_loss")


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
        batch = Batch.from_dict(json.loads(path.read_text(encoding="utf-8")))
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
           "variable_groups": row.variable_groups}
    inputs: Dict[str, Any] = {k: v for k, v in raw.items() if v is not None and v != "" and v != [] and v != {}}
    inputs.update(action=row.action, sync=row.sync, allow_stage_removal=row.allow_stage_removal,
                  allow_sync_loss=row.allow_sync_loss)
    return inputs


def _collect(ado: Any, settings: Settings, stored: Mapping[str, Any]) -> Tuple[Plan, List[StepSet]]:
    """Plan one client from stored inputs, saving nothing. ValueError names the client."""
    inputs = {k: v for k, v in stored.items() if k not in _FLAGS}
    name = client_name(inputs["client"])
    try:
        if stored["action"] == "onboard":
            parts = collect_client_onboard(ado, settings, inputs)
            title = f"Onboard client: {name}"
        else:
            parts = collect_client_change(ado, settings, inputs, sync=stored["sync"],
                                          allow_stage_removal=stored["allow_stage_removal"],
                                          allow_sync_loss=stored["allow_sync_loss"])
            title = f"Change client: {name}"
    except ValueError as e:
        raise ValueError(f"{name}: {scrub(str(e))}") from None
    plan, _ = build_client_plan(title, name, parts)
    return plan, parts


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
    planned = [(_collect(ado, settings, stored), stored) for stored in (_row_inputs(r) for r in sheet.rows)]
    entries = [_save_entry(settings, plan, stored) for (plan, _), stored in planned]
    notes = ["Groups are created EMPTY and secret variables EMPTY: set members and secret values "
             "in Azure DevOps."] if any(e.steps for e in entries) else []
    batch = _new_batch(settings, path.name, sheet.sha256, entries, notes)
    BatchStore(settings.batches_dir).save(batch)
    return batch, batch_show(settings, batch.id)


def plan_batch_replace(ado: Any, settings: Settings, batch_id: str, client: str) -> Tuple[Batch, Dict[str, Any]]:
    """Re-plan one client from its stored inputs and save a NEW batch that supersedes
    ``batch_id`` (every other entry copied unchanged). The old record is not touched."""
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


# ------------------------------------------------------------------ review
def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def batch_show(settings: Settings, batch_id: str) -> Dict[str, Any]:
    """The review view of a saved batch; the full text goes to ``<id>-review.txt``."""
    batch = BatchStore(settings.batches_dir).load(batch_id)
    groups: Dict[str, Dict[str, Any]] = {}
    lines: List[str] = []
    for e in batch.entries:
        plan = load_entry_plan(settings, e)
        for s in plan.steps:
            text = scrub(s.summary)
            key = re.sub(re.escape(e.client), "<client>", text, flags=re.IGNORECASE)
            g = groups.setdefault(key, {"clients": set(), "text": text})
            g["clients"].add(e.client)
        warn = f", {_plural(len(e.warnings), 'warning')}" if e.warnings else ""
        lines.append(f"{e.client}: {e.action}, {_plural(e.steps, 'step')}{warn}" if e.steps
                     else f"{e.client}: {e.action}, unchanged{warn}")
    group_lines = [f"{_plural(len(g['clients']), 'client')}: " +
                   (g["text"] if len(g["clients"]) == 1 else key) for key, g in
                   sorted(groups.items(), key=lambda kv: (-len(kv[1]["clients"]), kv[0]))]
    changing = [e for e in batch.entries if e.steps]
    header = {"new": sum(e.action == "onboard" for e in batch.entries),
              "existing": sum(e.action == "change" for e in batch.entries),
              "syncs": sum(e.action == "change" and bool(e.inputs.get("sync")) for e in batch.entries),
              "updates": sum(e.action == "change" and not e.inputs.get("sync") for e in batch.entries),
              "clients": len(batch.entries), "count": batch.count}
    text = [f"Batch {batch.id}: {batch.source_name}", f"Created: {batch.created}",
            f"Target: {batch.org}/{batch.project}; templates {batch.release_template}, {batch.repo_template}"]
    if batch.supersedes:
        text.append(f"Supersedes: {batch.supersedes}")
    text += ["", "Counts: " + ", ".join(f"{k} {v}" for k, v in header.items()), "", "Changes:"]
    text += [f"  {g}" for g in group_lines] or ["  none"]
    text += ["", "Clients:"] + [f"  {ln}" for ln in lines]
    warned = [e for e in batch.entries if e.warnings]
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
            "groups": group_lines[:MAX_GROUPS], "client_lines": lines[:MAX_CLIENT_LINES],
            "more": {"groups": max(0, len(group_lines) - MAX_GROUPS),
                     "clients": max(0, len(lines) - MAX_CLIENT_LINES)},
            "warnings": {e.client: e.warnings for e in batch.entries if e.warnings},
            "notes": list(batch.notes), "confirm_format": CONFIRM_FORMAT, "review_file": str(review),
            "changing": [e.client for e in changing]}
