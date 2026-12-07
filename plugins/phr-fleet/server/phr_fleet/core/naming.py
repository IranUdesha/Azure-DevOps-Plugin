"""Client naming (users may say ``RIL``, ``ril``, ``PHR-RIL`` or ``phr-ril``) and
the shared template-code substitution (``swap_template``, ``mentions_template``).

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


# ------------------------------------------------- template code substitution
# Shared by every toolset that copies something from the template (ADR-0018).
# The template code (``ABC`` of ``PHR-ABC``) is replaced only as a whole token.
# Client codes may contain ``-`` (``PHR-ABC-UK`` is another client), so ``-`` joins
# a token when a letter or digit is on its other side:
#   * after the code: no letter/digit, and no ``-`` + letter/digit (``ABC1``,
#     ``ABCD``, ``ABC-UK``, ``ABC-2`` stay);
#   * before the code: either exactly ``PHR-`` (``PHR-ABC`` -> ``PHR-<CODE>``), or no
#     letter/digit and no letter/digit + ``-`` (``FABC``, ``XY-ABC`` stay).
# ``_``, ``/``, ``.``, spaces and the start or end of the text are boundaries, so
# ``ABC_DB``, ``src/ABC/x`` and ``abc.ABC`` are changed. Only the exact upper-case
# code is replaced: ``abc`` and ``Abc`` are left alone. A name the strict rule skips
# (``PHR-ABC-Developers``) is NOT treated as the template's: toolsets report such
# near-misses with ``mentions_template`` instead of renaming them.
_SWAP_BEFORE = r"(?:(?<=PHR-)|(?<![A-Za-z0-9])(?<![A-Za-z0-9]-))"
_SWAP_AFTER = r"(?![A-Za-z0-9])(?!-[A-Za-z0-9])"
# mentions_template is for REVIEW LISTS ONLY (never to select what to create or
# remap): it is deliberately loose, case-insensitive, and ``-`` is a boundary.
_EDGE_BEFORE = r"(?<![A-Za-z0-9])"
_EDGE_AFTER = r"(?![A-Za-z0-9])"


def _code_pattern(code: str, flags: int = 0) -> "re.Pattern[str]":
    return re.compile(_EDGE_BEFORE + re.escape(code) + _EDGE_AFTER, flags)


def _swap_pattern(code: str) -> "re.Pattern[str]":
    return re.compile(_SWAP_BEFORE + re.escape(code) + _SWAP_AFTER)


def is_template_token(text: str, template_code: str) -> bool:
    """True when ``swap_template`` would change ``text`` (strict, upper-case, hyphen-aware).
    Use this, not ``mentions_template``, to decide what is template-specific."""
    if not isinstance(text, str):
        return False
    return _swap_pattern(client_code(template_code)).search(text) is not None


def swap_template(text: str, template_code: str, client: str) -> str:
    """``text`` with the template code replaced by the client code, whole tokens only.

    ``template_code`` and ``client`` may each be a code (``ABC``) or a name (``PHR-ABC``);
    the template is the release template or the repo template, whichever is being copied;
    both are normalised with ``client_code`` (ValueError when invalid). Case-sensitive:
    only the upper-case template code is replaced. ``swap_template("PHR-ABC ABC_DB ABCD",
    "PHR-ABC", "ril") == "PHR-RIL RIL_DB ABCD"``.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    old, new = client_code(template_code), client_code(client)
    if old == new:
        return text
    return _swap_pattern(old).sub(lambda _m: new, text)


def mentions_template(text: str, template_code: str) -> bool:
    """True when ``text`` holds the template code as a whole token, in ANY case.

    REVIEW LISTS ONLY: never use it to select what to create, rename or remap
    (use ``is_template_token``). Used to list the files (paths or contents) that mention the template. It is
    deliberately wider than ``swap_template`` (which is upper case only): for a
    review list, over-reporting is the safe direction, so ``abc`` counts too.
    """
    if not isinstance(text, str):
        return False
    return _code_pattern(client_code(template_code), re.IGNORECASE).search(text) is not None
