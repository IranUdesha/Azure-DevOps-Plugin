"""Readable diffs of release definitions with secrets masked."""
from __future__ import annotations

import copy
import difflib
import json
from typing import Any, Dict, Optional

VOLATILE = {"revision", "url", "_links", "createdBy", "createdOn", "modifiedBy", "modifiedOn",
            "lastRelease", "currentRelease", "badgeUrl"}


def normalize(obj: Any) -> Any:
    if isinstance(obj, dict):
        out = {k: normalize(v) for k, v in obj.items() if k not in VOLATILE}
        if out.get("isSecret") and "value" in out:
            out["value"] = "<secret: set>" if obj.get("value") else "<secret: unchanged>"
        return out
    if isinstance(obj, list):
        return [normalize(x) for x in obj]
    return obj


def masked(d: Dict[str, Any]) -> Dict[str, Any]:
    return normalize(copy.deepcopy(d))


def unified(before: Optional[Dict[str, Any]], after: Dict[str, Any], name: str, context: int = 3) -> str:
    a = json.dumps(normalize(before), indent=2, sort_keys=True).splitlines() if before else []
    b = json.dumps(normalize(after), indent=2, sort_keys=True).splitlines()
    return "\n".join(difflib.unified_diff(a, b, f"{name} (current)", f"{name} (proposed)",
                                         n=context, lineterm=""))
