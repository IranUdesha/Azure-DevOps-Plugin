"""Read-only security group summaries (pure functions over an ADO-client-like object)."""
from __future__ import annotations

import re
from typing import Any, Dict, List

from ...core.ado import GRAPH_API_VERSION, AdoError, seg
from ...core.naming import client_code, client_name

MAX_MEMBERS = 50
MAX_LOOKUPS = 200
_GROUP_PREFIXES = ("vssgp.", "aadgp.")
GRAPH_PARAMS = {"api-version": GRAPH_API_VERSION}  # Graph REST is preview-only at 7.1


def _gp(extra: Dict[str, Any] | None = None) -> Dict[str, Any]:
    return {**(extra or {}), **GRAPH_PARAMS}


def _name_matches(code: str, text: str) -> bool:
    # Accept "PHR-RIL ..." with an optional "[Project]\" prefix; "PHR-AB" must not match "PHR-ABC".
    pat = rf"(?i)^(?:\[[^\]]*\]\\)?PHR-{re.escape(code)}(?![A-Za-z0-9])"
    return re.match(pat, text or "") is not None


def _resolve_member(ado, descriptor: str) -> Dict[str, Any]:
    is_group = descriptor.lower().startswith(_GROUP_PREFIXES)
    kind = "group" if is_group else "user"
    path = "groups" if is_group else "users"
    try:
        s = ado.get_json(f"{ado.vssps}/graph/{path}/{seg(descriptor)}", _gp())
    except AdoError as e:
        if e.status in (401, 403):
            raise
        return {"descriptor": descriptor, "kind": kind, "unresolved": True,
                "unresolvedReason": str(e.status)}
    return {"descriptor": descriptor, "kind": kind,
            "displayName": s.get("displayName"),
            "principalName": s.get("principalName") or s.get("mailAddress")}


def show_groups(ado, client: str) -> Dict[str, Any]:
    """Project security groups for the client (name starts PHR-<code>), with members."""
    name = client_name(client)
    code = client_code(client)
    try:
        proj = ado.get_json(f"{ado.org_api}/projects/{seg(ado.project)}")
    except AdoError as e:
        if e.status == 404:
            raise ValueError(f"Project {ado.project} not found") from None
        raise
    project_id = proj.get("id")
    if not project_id:
        raise ValueError(f"Project {ado.project} not found")
    desc = ado.get_json(f"{ado.vssps}/graph/descriptors/{seg(project_id)}", _gp()).get("value")
    if not desc:
        raise ValueError("Could not resolve the security scope of the project")
    groups = ado.get_paged(f"{ado.vssps}/graph/groups", _gp({"scopeDescriptor": desc}))
    out: List[Dict[str, Any]] = []
    lookups = 0
    truncated = False
    for g in groups:
        dn = g.get("displayName") or ""
        if not (_name_matches(code, dn) or _name_matches(code, g.get("principalName") or "")):
            continue
        d = g.get("descriptor")
        entry: Dict[str, Any] = {
            "displayName": dn, "principalName": g.get("principalName"),
            "description": g.get("description"), "descriptor": d}
        members: List[Dict[str, Any]] = []
        total = 0
        if d:
            try:
                mem = ado.get_json(f"{ado.vssps}/graph/memberships/{seg(d)}",
                                   _gp({"direction": "down"}))
                refs = mem.get("value") or []
            except AdoError as e:
                if e.status in (401, 403):
                    raise
                entry["membersError"] = str(e.status)
                refs = []
            total = len(refs)
            for m in refs[:MAX_MEMBERS]:
                md = m.get("memberDescriptor")
                if not md:
                    continue
                if lookups >= MAX_LOOKUPS:
                    truncated = True
                    kind = "group" if md.lower().startswith(_GROUP_PREFIXES) else "user"
                    members.append({"descriptor": md, "kind": kind, "unresolved": True,
                                    "unresolvedReason": "lookup budget"})
                    continue
                lookups += 1
                members.append(_resolve_member(ado, md))
        entry["memberCount"] = total
        entry["members"] = members
        if total > MAX_MEMBERS:
            entry["membersTruncated"] = f"showing {MAX_MEMBERS} of {total}"
        out.append(entry)
    result: Dict[str, Any] = {"client": name, "count": len(out), "groups": out}
    if truncated:
        result["truncated"] = True
    return result
