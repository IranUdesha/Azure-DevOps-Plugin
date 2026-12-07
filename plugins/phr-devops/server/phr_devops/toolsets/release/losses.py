"""What a template sync would drop from a client's live release definition (spec 6.1).

A sync takes each stage's ``variables``, gates, conditions and schedules and the
release-level ``variableGroups`` from the release template, so anything only the client
has there is lost. ``sync_losses`` lists it by name, never by value:

* refused (unless the caller sets ``allow_sync_loss``): a stage secret variable (its value
  is lost for good; backups hold no secrets) and a release-level variable group;
* warned: a non-secret stage variable removed or changed, and a stage whose gates,
  conditions or schedules differ (server-assigned ``id`` keys ignored).

A stage missing from the synced body is refused or allowed by ``allow_stage_removal``
already; when allowed, its secret variables are named in a warning (their values are lost).
"""
from __future__ import annotations

from typing import Any, Dict, List, Mapping, Tuple

__all__ = ["STAGE_SETTINGS", "sync_losses"]

STAGE_SETTINGS = ("preDeploymentGates", "postDeploymentGates", "conditions", "schedules")


def _without_ids(obj: Any) -> Any:
    """``obj`` with every ``id`` key removed, at any depth (``taskId`` and the like stay)."""
    if isinstance(obj, Mapping):
        return {k: _without_ids(v) for k, v in obj.items() if k != "id"}
    if isinstance(obj, list):
        return [_without_ids(v) for v in obj]
    return obj


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _stages(d: Mapping[str, Any]) -> Dict[str, Mapping[str, Any]]:
    return {str(e.get("name")): e for e in d.get("environments") or [] if isinstance(e, Mapping)}


def _is_secret(var: Any) -> bool:
    return isinstance(var, Mapping) and bool(var.get("isSecret"))


def sync_losses(current: Mapping[str, Any], body: Mapping[str, Any]) -> Tuple[List[str], List[str]]:
    """``(refused, warned)``: what syncing ``current`` (the live definition) to ``body``
    (the rendered sync) drops. Names only, never values."""
    refused: List[str] = []
    warned: List[str] = []
    after = _stages(body)
    for name, env in _stages(current).items():
        new = after.get(name)
        if new is None:
            # The removal itself is refused or allowed by allow_stage_removal; its secrets are named.
            secrets = sorted(var for var, value in _mapping(env.get("variables")).items() if _is_secret(value))
            if secrets:
                warned.append(f"stage '{name}' is removed: its secret variable(s) "
                              f"{', '.join(repr(v) for v in secrets)} are lost (their values cannot be restored)")
            continue
        old_vars, new_vars = _mapping(env.get("variables")), _mapping(new.get("variables"))
        for var, value in old_vars.items():
            kept = new_vars.get(var)
            if _is_secret(value):
                if not _is_secret(kept):
                    refused.append(f"stage '{name}': secret variable '{var}' would be dropped "
                                   "(its value cannot be restored)")
            elif var not in new_vars:
                warned.append(f"stage '{name}': variable '{var}' would be removed")
            elif _mapping(kept).get("value") != _mapping(value).get("value"):
                warned.append(f"stage '{name}': variable '{var}' would be changed")
        for key in STAGE_SETTINGS:
            if _without_ids(env.get(key)) != _without_ids(new.get(key)):
                warned.append(f"stage '{name}': {key} would be replaced by the release template's")
    kept_groups = set(body.get("variableGroups") or [])
    for group in current.get("variableGroups") or []:
        if group not in kept_groups:
            refused.append(f"release variable group {group} would be dropped")
    return refused, warned
