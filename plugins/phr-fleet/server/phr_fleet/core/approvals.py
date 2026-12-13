"""Approval records: an onboarding plan approved once is applied in two calls (ADR-0029).

An onboarding plan that ends with the Onboarding release and the first CI build cannot finish
in one ``apply``: the build may start only once the release passed, minutes later. The user
types ``"<plan id> 1"`` once. When that typed confirmation is accepted for a plan that holds a
``run_first_ci`` step, ``record`` writes ``<home>/approvals/<plan id>.json``. A later ``apply``
of the SAME plan without ``confirm`` is accepted only while that record exists and is younger
than ``MAX_AGE``; every other plan still needs the typed confirmation on every apply.

A record holds the plan id and the time only. No MCP code.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .plans import PLAN_ID_RE, Plan

__all__ = ["CONTINUES_KIND", "MAX_AGE", "continues", "record", "is_approved"]

CONTINUES_KIND = "run_first_ci"
MAX_AGE = timedelta(hours=24)


def continues(plan: Plan) -> bool:
    """True when the plan has a step that runs in a later apply of the same approval."""
    return any(s.kind == CONTINUES_KIND for s in plan.steps)


def _path(home: Path, plan_id: str) -> Path:
    if not isinstance(plan_id, str) or PLAN_ID_RE.fullmatch(plan_id) is None:
        raise ValueError(f"Invalid plan id {plan_id!r}")
    return Path(home) / "approvals" / f"{plan_id}.json"


def record(home: Path, plan: Plan, now: Any = None) -> Path:
    """Write the approval record of ``plan`` (after its typed confirmation was accepted)."""
    now = now or datetime.now(timezone.utc)
    path = _path(home, plan.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"plan_id": plan.id, "approved": now.isoformat(timespec="seconds")}),
                   encoding="utf-8")
    os.replace(tmp, path)
    return path


def is_approved(home: Path, plan: Plan, now: Any = None) -> bool:
    """True when ``plan`` continues (``continues``) and its approval record is valid."""
    if not continues(plan):
        return False
    try:
        data = json.loads(_path(home, plan.id).read_text(encoding="utf-8"))
        approved = datetime.fromisoformat(data["approved"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if data.get("plan_id") != plan.id or approved.tzinfo is None:
        return False
    now = now or datetime.now(timezone.utc)
    return timedelta(0) <= now - approved <= MAX_AGE
