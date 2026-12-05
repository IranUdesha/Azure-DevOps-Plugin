"""pipelines plans and ensurers (Phase 5 wave task; stub until then).

Contract with ``toolsets.registry`` (see its docstring): export ``KINDS`` (the step
kinds this module owns) and ``registry(settings) -> {kind: ensurer}`` covering
exactly those kinds. Every step must carry ``params["target"]`` (the client name,
equal to ``Step.target``); the combined registry runs the shared write guard before
each ``apply``.
"""
from __future__ import annotations

from typing import Any, Dict, Tuple

from ...core.settings import Settings

KINDS: Tuple[str, ...] = ()


def registry(settings: Settings) -> Dict[str, Any]:
    return {}
