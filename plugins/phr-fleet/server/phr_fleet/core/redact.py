"""Shared secret redaction: name/value patterns, message scrubbing, definition masking.

Pure library code (no MCP, no toolsets). Two name patterns on purpose:

* ``SECRET_NAME_STRICT``: input validation, where a false positive rejects input
  (plan params, client config). Matches names ENDING in a credential word.
* ``SECRET_NAME_WIDE``: display masking, where a false positive only hides a value.
  Matches a credential word ANYWHERE in the name. ``pat`` is matched only as a
  separate word (``ado_pat``, ``ADO-PAT``) or a camelCase part (``adoPat``,
  ``myPatValue``) so path-like names (``scriptPath``, ``SCRIPT_PATH``) and words
  such as ``pattern`` or ``compat`` stay visible.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict

from .diff import masked
from .settings import PAT_ENV

__all__ = ["MASK", "SECRET_NAME_STRICT", "SECRET_NAME_WIDE", "SECRET_VALUE_RE",
           "is_secret_name", "looks_secret_value", "scrub", "mask_definition"]

MASK = "<masked>"

SECRET_NAME_STRICT = re.compile(r"(_pw|pwd|password|passwd|secret|token|api_?key)$", re.I)

SECRET_NAME_WIDE = re.compile(
    r"pass|pwd|secret|token|credential|api[_-]?key"
    r"|connection[_-]?string|private[_-]?key|ssh[_-]?key"
    r"|(^|[^a-z0-9])(pw|key|pat)([^a-z0-9]|$)"   # separate word: db_pw, ado_pat, ADO-PAT
    r"|(?-i:Pat(?![a-z]))"                       # camelCase part: adoPat, myPatValue
    r"|(?-i:(?<=[a-z0-9])PAT(?![A-Za-z]))",      # adoPAT
    re.I)

SECRET_VALUE_RE = re.compile(
    r"(-|/)?(password|pwd|secret|token|apikey|api_key)\s*[:= ]\s*\S+"   # -password x, token=x
    r"|(^|;)\s*(password|pwd)\s*=\s*[^;]*"                              # Password=y; (connection string)
    r"|(^|\s)(-p|--pass)\s+\S+",                                        # -p x, --pass x
    re.I)

_MASKED_KEYS = ("inputs", "overrideInputs")


def is_secret_name(name: Any) -> bool:
    """True when ``name`` looks like a credential (WIDE; for display masking)."""
    return isinstance(name, str) and SECRET_NAME_WIDE.search(name) is not None


def looks_secret_value(value: Any) -> bool:
    """True when a string value looks like it carries a credential."""
    return isinstance(value, str) and SECRET_VALUE_RE.search(value) is not None


def scrub(message: str, *, cap: int = 500) -> str:
    """Mask the current ADO_PAT value (when 4+ characters) and cap the length.

    The result is at most ``cap`` characters, including the trailing "...".
    """
    message = str(message)
    pat = os.environ.get(PAT_ENV) or ""
    if len(pat) >= 4 and pat in message:
        message = message.replace(pat, "***")
    if len(message) > cap:
        message = message[:max(cap - 3, 0)] + "..."
    return message


def _mask_variables(variables: Any) -> None:
    if not isinstance(variables, dict):
        return
    for name, entry in variables.items():
        if not isinstance(entry, dict) or "value" not in entry or entry.get("isSecret"):
            continue  # isSecret values were already replaced by core.diff.normalize
        if is_secret_name(name) or looks_secret_value(entry.get("value")):
            entry["value"] = MASK


def _mask_inputs(inputs: Any) -> None:
    if not isinstance(inputs, dict):
        return
    for key, value in list(inputs.items()):
        if is_secret_name(key) or looks_secret_value(value):
            inputs[key] = MASK


def _walk(obj: Any) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "variables":
                _mask_variables(v)
            elif k in _MASKED_KEYS:
                _mask_inputs(v)
            _walk(v)
    elif isinstance(obj, list):
        for v in obj:
            _walk(v)


def mask_definition(d: Dict[str, Any]) -> Dict[str, Any]:
    """Deep copy of a release or build definition that is safe to show.

    Runs ``core.diff.masked`` (isSecret values, volatile keys), then masks with
    ``"<masked>"``: the value of every variable (any ``variables`` mapping at any
    level: definition, environment, phase, build) and every task input
    (``inputs``/``overrideInputs``) whose NAME matches ``SECRET_NAME_WIDE`` or
    whose string VALUE matches ``SECRET_VALUE_RE``.
    """
    out = masked(d)
    _walk(out)
    return out
