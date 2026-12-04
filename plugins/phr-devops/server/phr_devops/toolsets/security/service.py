"""Read-only security group summaries (pure functions over an ADO-client-like object)."""
from __future__ import annotations

from typing import Any, Dict

from ...core.ado import AdoError
from ...core.naming import client_code, client_name

MAX_MEMBERS = 50
_GROUP_PREFIXES = ("vssgp.", "aadgp.")


def _resolve_member(ado, descriptor: str) -> Dict[str, Any]:
    is_group = descriptor.lower().startswith(_GROUP_PREFIXES)
    kind = "group" if is_group else "user"
    path = "groups" if is_group else "users"
    try:
        s = ado.get_json(f"{ado.vssps}/graph/{path}/{descriptor}")
    except AdoError:
        return {"descriptor": descriptor, "kind": kind, "unresolved": True}
    return {"descriptor": descriptor, "kind": kind,
            "displayName": s.get("displayName"),
            "principalName": s.get("principalName") or s.get("mailAddress")}


def show_groups(ado, client: str) -> Dict[str, Any]:
    """Project security groups whose name contains the client code or name, with members."""
    name = client_name(client)
    code = client_code(client)
    try:
        proj = ado.get_json(f"{ado.org_api}/projects/{ado.project}")
    except AdoError as e:
        if e.status == 404:
            raise ValueError(f"Project {ado.project} not found") from None
        raise
    project_id = proj.get("id")
    if not project_id:
        raise ValueError(f"Project {ado.project} not found")
    desc = ado.get_json(f"{ado.vssps}/graph/descriptors/{project_id}").get("value")
    if not desc:
        raise ValueError("Could not resolve the security scope of the project")
    groups = ado.get_paged(f"{ado.vssps}/graph/groups", {"scopeDescriptor": desc})
    needles = (code.lower(), name.lower())
    out = []
    for g in groups:
        dn = g.get("displayName") or ""
        if not any(n in dn.lower() for n in needles):
            continue
        d = g.get("descriptor")
        entry: Dict[str, Any] = {
            "displayName": dn, "principalName": g.get("principalName"),
            "description": g.get("description"), "descriptor": d}
        members = []
        total = 0
        if d:
            mem = ado.get_json(f"{ado.vssps}/graph/memberships/{d}", {"direction": "down"})
            refs = mem.get("value") or []
            total = len(refs)
            members = [_resolve_member(ado, m["memberDescriptor"])
                       for m in refs[:MAX_MEMBERS] if m.get("memberDescriptor")]
        entry["memberCount"] = total
        entry["members"] = members
        if total > MAX_MEMBERS:
            entry["membersTruncated"] = f"showing {MAX_MEMBERS} of {total}"
        out.append(entry)
    return {"client": name, "count": len(out), "groups": out}
