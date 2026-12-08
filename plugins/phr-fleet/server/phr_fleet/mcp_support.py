"""Shared helpers for the MCP tool wrappers in ``toolsets/*/tools.py``.

This module, ``server.py`` and ``toolsets/*/tools.py`` are the only places that
import the ``mcp`` SDK (``core/`` stays MCP-free; see tests/test_layout.py).

mcp 2.x renamed FastMCP to ``MCPServer``. Tool modules should import what they
need from here, e.g. ``from phr_fleet.mcp_support import ToolError, get_ado, run_tool``,
so the ``register(mcp)`` parameter never shadows the ``mcp`` package.

Nothing here writes to stdout: stdout is the MCP stdio channel. Logs go to stderr.
"""
from __future__ import annotations

import logging
import sys
from typing import Any, Callable, Dict, List, Optional, TypeVar

import requests
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations

from .core.ado import AdoClient, AdoError
from .core.plans import NotInOrgError
from .core.redact import scrub
from .core.settings import PAT_ENV, ConfigError, Settings

__all__ = ["MCPServer", "ToolError", "ToolAnnotations", "READ_ONLY", "WRITE", "PAT_MISSING_MESSAGE", "configure_logging",
           "get_settings", "get_ado", "run_tool", "NEXT_STEP", "NO_STEPS", "PENDING_NOTE",
           "MAX_LIST_ITEMS", "cap_lists", "with_next", "BATCH_NEXT_STEP", "NO_BATCH_STEPS", "with_batch_next"]

PAT_MISSING_MESSAGE = "Azure DevOps PAT not configured. Run /phr-fleet:setup."
MAX_ERROR_CHARS = 500
MAX_NOT_IN_ORG_CHARS = 30000   # NotInOrgError names up to 100 addresses of up to 254 characters

# ------------------------------------------------------------ plan tool results
NEXT_STEP = ("Show this plan to the user. It changes nothing until the user approves it. It changes "
             "{count} client(s): {clients}. To approve, the user types the plan id and the number of "
             'clients, as "<plan id> <n>" (plan id {plan_id}); ask the user to type it, then call '
             "apply(plan_id, confirm) with exactly what the user typed. Never fill in confirm yourself.")
MAX_NAMED_CLIENTS = 20
NO_STEPS = "Nothing to change: this plan has no steps, so there is nothing to apply."
PENDING_NOTE = ("Step(s) {ids} are pending: they need a resource that an earlier step creates "
                "(an earlier step of this plan, or an earlier plan in the onboarding order "
                "repo -> CI -> release -> groups -> permissions -> policies -> access -> members). Apply that first; "
                "a step still pending at apply fails and writes nothing.")
MAX_LIST_ITEMS = 200


def cap_lists(result: Dict[str, Any], limit: int = MAX_LIST_ITEMS) -> Dict[str, Any]:
    """Copy of a plan result with every list longer than ``limit`` cut to ``limit``
    items, at any depth. The top-level ``steps`` list is never cut (the user approves
    every step), but lists inside a step are. ``truncated`` maps each cut list's path
    to its full length (absent when nothing was cut)."""
    cut: Dict[str, int] = {}

    def walk(v: Any, path: str, keep_all: bool = False) -> Any:
        if isinstance(v, dict):
            return {k: walk(x, f"{path}.{k}" if path else str(k)) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            items = list(v)
            if not keep_all and len(items) > limit:
                cut[path] = len(items)
                items = items[:limit]
            return [walk(x, f"{path}[{i}]") for i, x in enumerate(items)]
        return v

    out = {k: walk(v, k, keep_all=(k == "steps")) for k, v in result.items()}
    if cut:
        out["truncated"] = cut
    return out


def _is_pending(step: Any) -> bool:
    if not isinstance(step, dict):
        return False
    state = str(step.get("state") or "")
    return (state.startswith("pending") or bool(step.get("pending"))
            or "[pending:" in str(step.get("summary") or ""))


def with_next(result: Dict[str, Any]) -> Dict[str, Any]:
    """Add ``next`` for the model: the approval reminder (or that there is nothing to
    apply), plus a note when some steps wait on a resource an earlier step creates."""
    out = dict(result)
    steps = out.get("steps") or []
    if not steps:
        out["next"] = NO_STEPS
        return out
    clients = sorted({str(s.get("target")) for s in steps if isinstance(s, dict) and s.get("target")})
    named = ", ".join(clients[:MAX_NAMED_CLIENTS])
    if len(clients) > MAX_NAMED_CLIENTS:
        named += f" and {len(clients) - MAX_NAMED_CLIENTS} more"
    text = NEXT_STEP.format(plan_id=out.get("plan_id"), count=len(clients), clients=named or "none")
    pending: List[str] = [str(s.get("id")) for s in steps if _is_pending(s)]
    if pending:
        text += " " + PENDING_NOTE.format(ids=", ".join(pending))
    out["next"] = text
    return out

BATCH_NEXT_STEP = ("Show this batch to the user: the grouped changes, the client lines, the warnings and the "
                   "notes (review_file holds the whole review). It changes nothing until the user approves it. "
                   "It changes {count} client(s). To approve, the user types the batch id and the number of "
                   'clients, as "<batch id> <count>" (batch id {batch_id}); ask the user to type it, then call '
                   "apply(batch_id, confirm) with exactly what the user typed. Never fill in confirm yourself.")
NO_BATCH_STEPS = "Nothing to change: no client in this batch has steps, so there is nothing to apply."


def with_batch_next(result: Dict[str, Any]) -> Dict[str, Any]:
    """Add ``next`` to a batch review (``batch_show``): the approval reminder, or that there
    is nothing to apply. The confirmation is never filled in."""
    out = dict(result)
    count = out.get("count") or 0
    out["next"] = BATCH_NEXT_STEP.format(count=count, batch_id=out.get("batch_id")) if count else NO_BATCH_STEPS
    return out


# Every Phase 1 tool only reads (readOnlyHint) from Azure DevOps, an external system
# (openWorldHint). Pass as @mcp.tool(annotations=READ_ONLY).
READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)

# The one tool that changes PRODUCTION Azure DevOps (``apply``): it writes
# (not read-only), may overwrite definitions (destructive), re-running the same
# plan changes nothing (idempotent), and the target is external (open world).
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True,
                        open_world_hint=True)

log = logging.getLogger("phr_fleet")
T = TypeVar("T")


def configure_logging(level: int = logging.INFO) -> logging.Logger:
    """Send the ``phr_fleet`` logger to stderr (never stdout). Safe to call twice."""
    if not any(getattr(h, "_phr_fleet", False) for h in log.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(levelname)s %(name)s: %(message)s"))
        handler._phr_fleet = True  # type: ignore[attr-defined]
        log.addHandler(handler)
    log.setLevel(level)
    log.propagate = False
    return log


def get_settings() -> Settings:
    """Settings from the environment (org, project, release template, repo template, home). In Claude Code the
    plugin's userConfig fills that environment through ``.mcp.json`` (ADR-0017).

    Raises ToolError naming every missing ADO_ORG / ADO_PROJECT / PHR_RELEASE_TEMPLATE, so the
    server starts without them and each tool call says what to set.
    """
    try:
        return Settings.from_env()
    except (ConfigError, ValueError) as e:   # ValueError: an invalid batch setting
        raise ToolError(str(e)) from None


def get_ado(settings: Optional[Settings] = None) -> AdoClient:
    """An AdoClient for the configured org/project.

    Raises ToolError(PAT_MISSING_MESSAGE) when ADO_PAT is unset, empty or an
    unexpanded ``${...}`` placeholder.
    """
    settings = settings or get_settings()
    try:
        pat = settings.pat()
    except ConfigError:
        raise ToolError(PAT_MISSING_MESSAGE) from None
    return AdoClient(settings.org, settings.project, pat)


def run_tool(fn: Callable[..., T], *args: Any, **kw: Any) -> T:
    """Call ``fn(*args, **kw)``; turn expected failures into a short ToolError.

    AdoError, ConfigError, ValueError, PermissionError (the write guard, or a
    folder under ~/.phr-fleet that cannot be written) and requests network errors
    become a ToolError whose message has no stack trace and no PAT. KeyError and TypeError
    (a response missing a field or of the wrong type) become "Unexpected response
    shape from Azure DevOps: <exception type>". A ToolError passes
    through unchanged. Anything else propagates (the SDK reports it to the model
    only as "Error executing tool <name>" and logs the traceback to stderr).
    """
    try:
        return fn(*args, **kw)
    except ToolError:
        raise
    except PermissionError as e:   # before the others: an OSError, never a network error
        msg = scrub(str(e) or "Permission denied", cap=MAX_ERROR_CHARS)
    except AdoError as e:
        msg = scrub(str(e), cap=MAX_ERROR_CHARS)
    except ConfigError as e:
        msg = (PAT_MISSING_MESSAGE if PAT_ENV in str(e)
               else scrub(f"Configuration error: {e}", cap=MAX_ERROR_CHARS))
    except NotInOrgError as e:   # before ValueError: every address must reach the user
        msg = scrub(str(e), cap=MAX_NOT_IN_ORG_CHARS)
    except ValueError as e:
        msg = scrub(str(e), cap=MAX_ERROR_CHARS)
    except (KeyError, TypeError) as e:
        msg = f"Unexpected response shape from Azure DevOps: {type(e).__name__}"
    except requests.RequestException as e:
        msg = scrub(f"Could not reach Azure DevOps ({type(e).__name__}).",
                    cap=MAX_ERROR_CHARS)
    log.info("tool error: %s", msg)
    raise ToolError(msg) from None
