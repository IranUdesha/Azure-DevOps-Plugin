"""Per-client release inputs, built from tool or CLI arguments (no client YAML)."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Union

from ...core.naming import client_name
from ...core.redact import SECRET_NAME_STRICT


# Approval order, as in the Azure DevOps UI: all = "Any order", any = "Any one user",
# sequence = "In sequence".
APPROVAL_MODES = ("all", "any", "sequence")


@dataclass
class StageApprovals:
    pre: Optional[List[str]] = None   # None = not managed by config; [] = automated
    post: Optional[List[str]] = None
    mode: str = "all"                 # all (any order) | any (any one user) | sequence (in order)


@dataclass
class ClientConfig:
    name: str
    source: Optional[Path] = None
    ci_definition: str = ""
    path: Optional[str] = None
    deployment_group: Optional[Union[int, str]] = None
    trigger_branch: Optional[str] = None
    variables: Dict[str, str] = field(default_factory=dict)
    secrets: List[str] = field(default_factory=list)
    approvals: Dict[str, StageApprovals] = field(default_factory=dict)
    variable_groups: Dict[str, List[int]] = field(default_factory=dict)


def _email_list(value: Any, where: str) -> List[str]:
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ValueError(f"{where} must be a list of email addresses")
    out: List[str] = []
    for x in value:
        if not isinstance(x, str) or not x.strip():
            raise ValueError(f"{where} must contain non-empty email strings, got {x!r}")
        out.append(x.strip())
    return out


def _build_approvals(approvals: Optional[Mapping[str, Any]]) -> Dict[str, StageApprovals]:
    if approvals is None:
        return {}
    if not isinstance(approvals, Mapping):
        raise ValueError("approvals must be a mapping of stage name to {pre, post, mode}")
    out: Dict[str, StageApprovals] = {}
    for stage, a in approvals.items():
        a = {} if a is None else a
        if not isinstance(a, Mapping):
            raise ValueError(f"approvals.{stage} must be a mapping with pre, post and mode")
        unknown = set(a) - {"pre", "post", "mode"}
        if unknown:
            raise ValueError(f"approvals.{stage}: unknown keys {sorted(unknown)} (allowed: pre, post, mode)")
        mode = str(a.get("mode", "all")).lower()
        if mode not in APPROVAL_MODES:
            raise ValueError(f"approvals.{stage}.mode must be one of {list(APPROVAL_MODES)} "
                             f"(all: every approver, any order; any: any one approver; "
                             f"sequence: every approver, in the listed order), got {a.get('mode')!r}")
        out[str(stage)] = StageApprovals(
            pre=None if a.get("pre") is None else _email_list(a["pre"], f"approvals.{stage}.pre"),
            post=None if a.get("post") is None else _email_list(a["post"], f"approvals.{stage}.post"),
            mode=mode,
        )
    return out


def _build_variable_groups(variable_groups: Optional[Mapping[str, Any]]) -> Dict[str, List[int]]:
    if variable_groups is None:
        return {}
    if not isinstance(variable_groups, Mapping):
        raise ValueError("variable_groups must be a mapping of stage name to a list of group ids")
    out: Dict[str, List[int]] = {}
    for stage, ids in variable_groups.items():
        if isinstance(ids, (str, bytes)) or not isinstance(ids, Sequence):
            raise ValueError(f"variable_groups.{stage} must be a list of integer ids")
        parsed: List[int] = []
        for x in ids:
            if isinstance(x, bool) or not isinstance(x, (int, str)):
                raise ValueError(f"variable_groups.{stage} must contain integer ids, got {x!r}")
            try:
                parsed.append(int(x))
            except ValueError:
                raise ValueError(f"variable_groups.{stage} must contain integer ids, got {x!r}") from None
        out[str(stage)] = parsed
    return out


def make_client_config(client: str, *, ci_definition: Optional[str] = None, path: Optional[str] = None,
                       deployment_group: Optional[Union[int, str]] = None,
                       trigger_branch: Optional[str] = None,
                       variables: Optional[Mapping[str, Any]] = None,
                       secrets: Optional[Sequence[str]] = None,
                       approvals: Optional[Mapping[str, Any]] = None,
                       variable_groups: Optional[Mapping[str, Any]] = None) -> ClientConfig:
    """Validate arguments and build a ClientConfig. Raises ValueError for any invalid input.

    ``secrets`` are names only: values are never accepted here and are set in Azure DevOps.
    """
    name = client_name(client)

    if variables is not None and not isinstance(variables, Mapping):
        raise ValueError("variables must be a mapping of name to value")
    if secrets is not None and (isinstance(secrets, (str, bytes)) or not isinstance(secrets, Sequence)):
        raise ValueError("secrets must be a list of variable names (no values)")

    vars_out: Dict[str, str] = {str(k): "" if v is None else str(v) for k, v in (variables or {}).items()}
    secret_names: List[str] = []
    for s in secrets or []:
        if not isinstance(s, str) or not s.strip():
            raise ValueError(f"secrets must contain non-empty variable names, got {s!r}")
        if s.strip() not in secret_names:
            secret_names.append(s.strip())

    both = sorted(set(vars_out) & set(secret_names))
    if both:
        raise ValueError(f"{both} listed in both variables and secrets: list a name once, "
                         "as a secret if it holds a credential")
    looks_secret = sorted(k for k in vars_out if SECRET_NAME_STRICT.search(k))
    if looks_secret:
        raise ValueError(f"{looks_secret} looks like a credential: list it in secrets (name only); "
                         "values are set in Azure DevOps")

    dg = deployment_group
    if isinstance(dg, bool) or (dg is not None and not isinstance(dg, (int, str))):
        raise ValueError(f"deployment_group must be a name or an integer id, got {dg!r}")
    if isinstance(dg, str):
        dg = dg.strip() or None
    if isinstance(dg, int) or (isinstance(dg, str) and dg.lstrip("-").isdigit()):
        if int(dg) <= 0:
            raise ValueError(f"deployment_group must be a positive id or a name, got {deployment_group!r}")
    for label, val in (("ci_definition", ci_definition), ("path", path), ("trigger_branch", trigger_branch)):
        if val is not None and not isinstance(val, str):
            raise ValueError(f"{label} must be a string, got {val!r}")

    return ClientConfig(
        name=name,
        ci_definition=(ci_definition or "").strip() or name,
        path=path or None,
        deployment_group=dg if dg not in ("", None) else None,
        trigger_branch=trigger_branch or None,
        variables=vars_out,
        secrets=secret_names,
        approvals=_build_approvals(approvals),
        variable_groups=_build_variable_groups(variable_groups),
    )
