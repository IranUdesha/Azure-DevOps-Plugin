"""Client group members (ADR-0023): plan time of ``group_plan_add_members``.

The client's security group (the single client-specific group copied from the repo template,
e.g. ``PHR-ABC`` -> ``PHR-ZZTEST``) gets members from e-mail addresses the user supplies.
This module resolves each e-mail to a user who is ALREADY in the Azure DevOps organization
(nobody is ever added to the organization) and builds one ``ensure_group_member`` step per
user. Plan time reads only; it never writes. Nothing here is removal: a removal step never
appears in an add plan.

The client group is derived, never stored as an id: the one template group from
``plans._template_groups`` renamed with ``plans._renamed``. Zero or several template groups
are refused, never guessed. The group may be created by an earlier step of an onboarding
plan, so a missing group makes the step pending.

REST (learn.microsoft.com, azure-devops-rest-7.1; see the design spec 5.3, 5.5 and section 7):

* Identities - Read Identities (search) ``GET {vssps}/identities?searchFilter=General
  &filterValue=<email>&queryMembership=None`` (UNVERIFIED: that the search returns
  ``subjectDescriptor`` and ``isContainer``, and whether it returns directory users who are
  NOT in the organization; inactive identities are ignored)
* Descriptors - Get ``GET {vssps}/graph/descriptors/{identity id}`` (fallback when the
  identity carries no ``subjectDescriptor``; UNVERIFIED that it accepts an identity id)
* Users - Get ``GET {vssps}/graph/users/{subjectDescriptor}`` (UNVERIFIED: 404 or a
  deleted flag for a directory user who was never added to the organization; this is the
  organization check)
* Memberships - List ``GET {vssps}/graph/memberships/{groupDescriptor}?direction=down``
  (direct members, field ``memberDescriptor``; UNVERIFIED: one page holds them all)
* Groups - List ``GET {vssps}/graph/groups?scopeDescriptor=`` (via ``plans``)
* Graph is 7.1-preview.1 on every call (``GRAPH_API_VERSION``).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

from ...core.ado import GRAPH_API_VERSION, AdoError, seg
from ...core.naming import client_name
from ...core.plans import NotInOrgError, Plan, Step, StepSet, pending_note
from ...core.settings import Settings
from . import plans as sp

__all__ = ["NotInOrgError", "ADD", "REMOVE", "MAX_EMAILS", "PERMISSION_MEMBERS", "normalise_emails", "ClientGroup",
           "client_group", "OrgUser", "org_user", "not_in_org_message", "resolve_org_users",
           "group_members", "group_hash", "collect_members_add", "plan_group_add_members"]

ADD = "ensure_group_member"
REMOVE = "ensure_group_member_removed"
MAX_EMAILS = 100
PERMISSION_MEMBERS = "Graph: manage group membership (PAT: Graph (Read & manage))"
GRAPH = {"api-version": GRAPH_API_VERSION}
_EMAIL = re.compile(r"[^@\s;,]+@[^@\s;,]+")


# -------------------------------------------------------------------- e-mails
def normalise_emails(emails: Any) -> List[str]:
    """Trimmed addresses, de-duplicated case-insensitively (the first spelling is kept),
    sorted by casefold. ValueError unless ``emails`` is a non-empty list of at most
    ``MAX_EMAILS`` single addresses; a string is never split."""
    if not isinstance(emails, list):
        raise ValueError("emails must be a list of e-mail addresses (one address per entry)")
    if not emails:
        raise ValueError("emails is empty: give at least one e-mail address")
    seen: Dict[str, str] = {}
    for raw in emails:
        text = raw.strip() if isinstance(raw, str) else ""
        if not _EMAIL.fullmatch(text):
            raise ValueError(f"{raw!r} is not one e-mail address; emails must be a list of e-mail "
                             "addresses, one address per entry")
        seen.setdefault(text.casefold(), text)
    if len(seen) > MAX_EMAILS:
        raise ValueError(f"{len(seen)} e-mail addresses given; at most {MAX_EMAILS} per plan")
    return [seen[k] for k in sorted(seen)]


# ----------------------------------------------------------------- client group
@dataclass
class ClientGroup:
    scope: str
    source_group: str
    group_name: str
    template_descriptor: str
    group: Optional[Dict[str, Any]]   # the client group, when it exists now


def client_group(ado: Any, settings: Settings, name: str) -> ClientGroup:
    """The client's group derived from the repo template's single client-specific group."""
    name = client_name(name)
    scope = sp._scope(ado, sp._project_id(ado))
    groups = sp._project_groups(ado, scope)
    found = sp._template_groups(groups, settings)
    if len(found) != 1:
        names = ", ".join(str(g.get("displayName")) for g in found) or "none"
        raise ValueError(f"the repo template {settings.repo_template} must have exactly one "
                         f"client-specific group; found {len(found)}: {names}")
    tpl = found[0]
    source = str(tpl.get("displayName") or "")
    group_name = sp._renamed(settings, source, name)
    existing = sp._find_group(groups, group_name)
    tpl_desc = str(tpl.get("descriptor") or "")
    if existing is not None and tpl_desc and str(existing.get("descriptor") or "").casefold() == tpl_desc.casefold():
        raise ValueError(f"group {group_name!r} is the template's group {source!r}; refusing")
    return ClientGroup(scope=scope, source_group=source, group_name=group_name,
                       template_descriptor=tpl_desc,
                       group=dict(existing) if existing is not None else None)


def group_hash(cg: ClientGroup) -> str:
    return sp._sha({"source_group": cg.source_group, "group_name": cg.group_name})


# -------------------------------------------------------------------- org users
@dataclass
class OrgUser:
    email: str        # as typed
    display: str
    descriptor: str   # Graph subject descriptor


def not_in_org_message(email: str, org: str) -> str:
    return (f"{email} is not a user in the Azure DevOps organization {org}: invite them with the "
            "appropriate access level first, then plan again")


def org_user(ado: Any, email: str) -> Optional[OrgUser]:
    """The organization user behind ``email``, or None when it is not a user of the
    organization. ValueError when several active identities match or it is a group."""
    data = ado.get_json(f"{ado.vssps}/identities",
                        {"searchFilter": "General", "filterValue": email, "queryMembership": "None"})
    idents = [i for i in data.get("value") or [] if isinstance(i, dict) and i.get("isActive") is not False]
    if not idents:
        return None
    if len(idents) > 1:
        raise ValueError(f"{email} matches {len(idents)} identities; give a unique address")
    ident = idents[0]
    if ident.get("isContainer"):
        raise ValueError(f"{email} is a group; only users can be added")
    descriptor = ident.get("subjectDescriptor")
    if not descriptor:
        if not ident.get("id"):
            raise ValueError(f"{email}: the identity has no descriptor or id; it cannot be resolved")
        descriptor = ado.get_json(f"{ado.vssps}/graph/descriptors/{seg(ident['id'])}", dict(GRAPH)).get("value")
        if not descriptor:
            raise ValueError(f"{email}: could not resolve the Graph descriptor of the identity")
    try:
        user = ado.get_json(f"{ado.vssps}/graph/users/{seg(descriptor)}", dict(GRAPH))
    except AdoError as e:
        if e.status == 404:
            return None
        raise
    if user.get("isDeletedInOrigin"):
        return None
    display = str(user.get("displayName") or ident.get("providerDisplayName") or "")
    return OrgUser(email=email, display=display, descriptor=str(user.get("descriptor") or descriptor))


def resolve_org_users(ado: Any, settings: Settings, emails: List[str]) -> Dict[str, OrgUser]:
    """Every e-mail resolved, keyed by casefolded e-mail. ``NotInOrgError`` (a ValueError)
    naming EVERY e-mail that is not a user of the organization."""
    found: Dict[str, OrgUser] = {}
    missing: List[str] = []
    for email in emails:
        user = org_user(ado, email)
        if user is None:
            missing.append(email)
        else:
            found[email.casefold()] = user
    if missing:
        raise NotInOrgError(missing, settings.org)
    return found


def group_members(ado: Any, group_descriptor: str) -> Set[str]:
    """Casefolded descriptors of the group's direct members."""
    data = ado.get_json(f"{ado.vssps}/graph/memberships/{seg(group_descriptor)}",
                        {"direction": "down", **GRAPH})
    return {str(m["memberDescriptor"]).casefold() for m in data.get("value") or []
            if isinstance(m, dict) and m.get("memberDescriptor")}


# --------------------------------------------------------------------- add plan
def _add_steps(ado: Any, settings: Settings, name: str, first_id: int,
               emails: List[str]) -> Tuple[List[Step], Dict[str, Any]]:
    cg = client_group(ado, settings, name)
    users = resolve_org_users(ado, settings, emails)
    if cg.group is not None and not cg.group.get("descriptor"):
        raise ValueError(f"group {cg.group_name} has no descriptor in the Graph response; nothing was planned")
    current = group_members(ado, cg.group["descriptor"]) if cg.group else set()
    ghash = group_hash(cg)
    steps: List[Step] = []
    info: Dict[str, Any] = {"warnings": [], "unchanged": [], "extra": {}, "group": cg.group_name}
    first_typed: Dict[str, str] = {}   # user descriptor (casefolded) -> e-mail that got the step
    for email in emails:
        user = users[email.casefold()]
        same = first_typed.get(user.descriptor.casefold())
        if same is not None:   # two addresses of one user: one step
            info["unchanged"].append(f"{email} is the same user as {same}")
            continue
        first_typed[user.descriptor.casefold()] = email
        sid = str(first_id + len(steps))
        summary = f"add {user.display} <{email}> to group {cg.group_name}"
        if cg.group is None:
            state = f"pending: needs group {cg.group_name} (created by an earlier step)"
            summary += pending_note(state)
        elif user.descriptor.casefold() in current:
            state = "unchanged"
            info["unchanged"].append(f"{email} is already a member of {cg.group_name}")
        else:
            state = "would_change"
        params = {**sp._base_params(settings, name), "source_group": cg.source_group,
                  "group_name": cg.group_name, "group_hash": ghash, "email": email,
                  "user_descriptor": user.descriptor}
        steps.append(Step(id=sid, kind=ADD, target=name, summary=sp._summary(summary),
                          permission=PERMISSION_MEMBERS, params=params))
        info["extra"][sid] = {"state": state, "email": email, "group": cg.group_name}
    return steps, info


def _collect(ado: Any, settings: Settings, client: str, emails: Any,
             first_id: int) -> Tuple[StepSet, str, str]:
    """(StepSet, client name, client group name)."""
    name = client_name(client)
    sp._guard_or_value_error(settings, name)
    wanted = normalise_emails(emails)
    steps, info = sp._build(lambda a, s, n, f: _add_steps(a, s, n, f, wanted), ado, settings, name, first_id)
    return sp.collect_from_info(steps, info, first_id), name, info["group"]


def collect_members_add(ado: Any, settings: Settings, client: str, emails: Any, *,
                        first_id: int = 1) -> StepSet:
    """The ``ensure_group_member`` steps still to do for ``client`` (one per e-mail, sorted
    by casefolded e-mail; users already members are left out, named in ``unchanged``).
    States: ``would_change`` or ``pending: needs group ...``. Reads only; ValueError when
    the e-mails are invalid, not all organization users, or the client is a template."""
    return _collect(ado, settings, client, emails, first_id)[0]


def plan_group_add_members(ado: Any, settings: Settings, client: str,
                           emails: Any) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to add the given users (already in the organization) to the client's group.
    Saves the plan; changes nothing in Azure DevOps."""
    ss, name, group = _collect(ado, settings, client, emails, 1)
    info = {"warnings": ss.warnings, "unchanged": ss.unchanged,
            "extra": {s.id: {"state": ss.states[s.id], "email": s.params["email"], "group": group}
                      for s in ss.steps}}
    notes = ["Members are added only from the e-mails given; nobody is ever added to the Azure DevOps "
             "organization, and nobody is removed."]
    return sp._finish(settings, f"Add members to {group} ({name}): {len(ss.steps)} user(s)",
                      ss.steps, name, info, notes)
