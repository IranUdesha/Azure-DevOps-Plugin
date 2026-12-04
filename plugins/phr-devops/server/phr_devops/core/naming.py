"""Client naming: users may say ``RIL``, ``ril``, ``PHR-RIL`` or ``phr-ril``.

The canonical client name is ``PHR-<UPPERCASE CODE>`` (the repo and release
definition name); the code is the part after ``PHR-``.
"""
from __future__ import annotations

import re

PREFIX = "PHR-"
CLIENT_NAME_RE = re.compile(r"^PHR-[A-Za-z0-9][A-Za-z0-9-]*$")


def client_name(code: str) -> str:
    """Canonical client name for a code or name: ``ril``/``PHR-ril`` -> ``PHR-RIL``.

    Raises ValueError for an empty or invalid value.
    """
    raw = (code or "").strip() if isinstance(code, str) else ""
    upper = raw.upper()
    if upper.startswith(PREFIX):
        upper = upper[len(PREFIX):]
    name = PREFIX + upper
    if not upper or not CLIENT_NAME_RE.fullmatch(name):
        raise ValueError(
            f"Invalid client {code!r}: expected a code like RIL or a name like PHR-RIL "
            "(letters, digits and '-', starting with a letter or digit)")
    return name


def client_code(name: str) -> str:
    """Client code for a name or code: ``PHR-RIL`` -> ``RIL``. Raises ValueError if invalid."""
    return client_name(name)[len(PREFIX):]
