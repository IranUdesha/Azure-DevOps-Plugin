"""Run records: which run a run plan step started (spec 5.2, 5.8). No MCP code.

One JSON file per step, ``<runs_dir>/<plan id>-<step id>.json`` (``runs_dir`` is
``~/.phr-fleet/runs``), created exclusively and updated atomically. A record holds ids and a state only, never a
secret or a log line:

* ``unknown``: written right before the POST/PATCH (write-ahead, with an exclusive
  create, so two applies of the same plan cannot both start a run) and kept whenever the
  outcome is not known: a timeout, a dropped connection, a 5xx answer, a 2xx answer
  without a run id, or an apply interrupted (Ctrl-C, process killed) before the result
  was known. ``run_id`` is None. A re-apply refuses until the run is found by its marker
  or the user makes a new plan. A 4xx answer (nothing started) deletes the record.
* ``started``: the POST/PATCH returned and ``run_id`` is the run it started (for a
  redeploy, the release id). A re-apply of the step is ``unchanged``.

A record that cannot be read is an error, never "no record": treating it as absent
could start a second run.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

from ...core.plans import PLAN_ID_RE

__all__ = ["STATES", "POLL_FIRST", "RunRecord", "RunRecords"]

# What to do when a run may have started (an unknown or unreadable record); plans.OUTCOME_UNKNOWN
# starts with "outcome unknown: ..." and ends with this.
POLL_FIRST = ("look at run_list; if the run is there, poll it with run_status; make a new plan only if "
              "no run started")

STATES = ("started", "unknown")
_STEP_ID_RE = re.compile(r"[A-Za-z0-9_]{1,32}")


def _check_ids(plan_id: object, step_id: object) -> None:
    if not isinstance(plan_id, str) or PLAN_ID_RE.fullmatch(plan_id) is None:
        raise ValueError(f"invalid plan id {plan_id!r} for a run record")
    if not isinstance(step_id, str) or _STEP_ID_RE.fullmatch(step_id) is None:
        raise ValueError(f"invalid step id {step_id!r} for a run record")


@dataclass(frozen=True)
class RunRecord:
    plan_id: str
    step_id: str
    kind: str
    definition_id: int
    run_id: Optional[int]
    state: str
    created: str

    def __post_init__(self) -> None:
        _check_ids(self.plan_id, self.step_id)
        if self.state not in STATES:
            raise ValueError(f"run record state {self.state!r} is not one of {STATES}")


class RunRecords:
    """Run records under ``runs_dir`` (created on the first save)."""

    def __init__(self, runs_dir: Path):
        self.runs_dir = Path(runs_dir)

    def _path(self, plan_id: str, step_id: str) -> Path:
        _check_ids(plan_id, step_id)
        return self.runs_dir / f"{plan_id}-{step_id}.json"

    def load(self, plan_id: str, step_id: str) -> Optional[RunRecord]:
        """The record of a step, or None when there is none. ValueError when the file
        exists but cannot be read (fail closed)."""
        path = self._path(plan_id, step_id)
        if not path.exists():
            return None
        try:
            d = json.loads(path.read_text(encoding="utf-8"))
            rec = RunRecord(**{k: d[k] for k in RunRecord.__dataclass_fields__})
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise ValueError(f"run record {path.name} cannot be read ({type(e).__name__}); the earlier apply "
                             f"may have started this run: {POLL_FIRST}") from None
        if (rec.plan_id, rec.step_id) != (plan_id, step_id):
            raise ValueError(f"run record {path.name} is for {rec.plan_id}-{rec.step_id}")
        return rec

    def create(self, rec: RunRecord) -> None:
        """Write a NEW record; FileExistsError when the step already has one (exclusive
        create, so of two concurrent applies only one gets past this point). A crash
        mid-write leaves an unreadable file, which ``load`` refuses (fail closed)."""
        path = self._path(rec.plan_id, rec.step_id)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as fh:
            fh.write(json.dumps(asdict(rec), indent=2))
            fh.flush()
            os.fsync(fh.fileno())

    def delete(self, plan_id: str, step_id: str) -> None:
        """Remove a step's record (only when its run certainly did not start)."""
        self._path(plan_id, step_id).unlink(missing_ok=True)

    def save(self, rec: RunRecord) -> None:
        """Write the record atomically (temp file + replace), overwriting an earlier one."""
        path = self._path(rec.plan_id, rec.step_id)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(asdict(rec), indent=2), encoding="utf-8")
        os.replace(tmp, path)
