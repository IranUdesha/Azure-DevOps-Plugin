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
* Memberships - Add ``PUT {vssps}/graph/memberships/{memberDescriptor}/{containerDescriptor}``
  (apply; no body; UNVERIFIED: the exact response, and how long the new member takes to show
  in the List above, so apply reads back up to ``READBACK_ATTEMPTS`` times)
* Graph is 7.1-preview.1 on every call (``GRAPH_API_VERSION``).

* Memberships - Remove ``DELETE {vssps}/graph/memberships/{memberDescriptor}/{containerDescriptor}``
  (apply of a removal; no body; UNVERIFIED: the exact response, and how long the removed
  member takes to leave the List above, so apply reads back up to ``READBACK_ATTEMPTS`` times)
* Removal reads the group's CURRENT direct members and each user member's ``mailAddress`` /
  ``principalName`` (``GET {vssps}/graph/users/{descriptor}``, descriptors in their original
  case); it never uses Identities, so a user who left the organization is still removable
  (UNVERIFIED: that a member's Graph user record keeps ``mailAddress`` / ``principalName``
  after the user left the organization; a 404 record is skipped).

Apply (``MemberEnsurer``, add; ``MemberRemovedEnsurer``, remove): every run re-derives the client group from the repo
template and compares it with the plan (``template changed``), re-resolves the e-mail
(``no longer a user`` / ``user changed``) and checks again right before the write. The
template's group is never a membership target. A removal step exists only in a plan made
by ``plan_group_remove_members``; ``collect_members_add`` never emits one and
``collect_members_remove`` never emits an add.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

from ...core.ado import GRAPH_API_VERSION, READBACK_ATTEMPTS, AdoError, read_back, seg
from ...core.guard import guard_not_template, guard_step
from ...core.naming import client_name
from ...core.plans import NotInOrgError, Pending, Plan, Step, StepSet, pending_note
from ...core.redact import scrub
from ...core.settings import Settings
from ..policies.service import show_policies
from . import plans as sp

__all__ = ["NotInOrgError", "ADD", "REMOVE", "MAX_EMAILS", "PERMISSION_MEMBERS", "normalise_emails", "ClientGroup",
           "client_group", "OrgUser", "org_user", "not_in_org_message", "resolve_org_users",
           "group_members", "group_hash", "collect_members_add", "plan_group_add_members",
           "member_by_email", "collect_members_remove", "plan_group_remove_members",
           "KINDS", "MemberEnsurer", "MemberRemovedEnsurer", "registry", "TemplateGroupError",
           "main_is_protected", "require_main_protected"]

ADD = "ensure_group_member"
REMOVE = "ensure_group_member_removed"
MAX_EMAILS = 100
PERMISSION_MEMBERS = "Graph: manage group membership (PAT: Graph (Read & manage))"
GRAPH = {"api-version": GRAPH_API_VERSION}
KINDS: Tuple[str, ...] = (ADD, REMOVE)
STALE = "template changed: create a new plan"
_REQUIRED = (*sp._BASE_KEYS, "source_group", "group_name", "group_hash", "email", "user_descriptor")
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
class TemplateGroupError(ValueError):
    """The repo template has zero or several client-specific groups."""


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
        raise TemplateGroupError(f"the repo template {settings.repo_template} must have exactly one "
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


def _member_descriptors(ado: Any, group_descriptor: str) -> List[str]:
    """The group's direct members' descriptors, in their original case (a descriptor is
    case-sensitive in a URL)."""
    data = ado.get_json(f"{ado.vssps}/graph/memberships/{seg(group_descriptor)}",
                        {"direction": "down", **GRAPH})
    return [str(m["memberDescriptor"]) for m in data.get("value") or []
            if isinstance(m, dict) and m.get("memberDescriptor")]


def group_members(ado: Any, group_descriptor: str) -> Set[str]:
    """Casefolded descriptors of the group's direct members."""
    return {d.casefold() for d in _member_descriptors(ado, group_descriptor)}


# ------------------------------------------------- branch-policy precondition
NEEDS_POLICIES = "needs branch policies on main (created by an earlier step)"


def main_is_protected(ado: Any, client: str) -> bool:
    """True when the client repo's ``main`` has at least one ENABLED, BLOCKING branch policy
    (the reader behind ``policy_show``). A missing repo is not protected. Reads only."""
    try:
        shown = show_policies(ado, client, "main")
    except ValueError as e:
        if "not found" in str(e):
            return False
        raise
    return any(p.get("isEnabled") is True and p.get("isBlocking") is True for p in shown["policies"])


def _no_policies_message(client: str) -> str:
    return f"branch policies are not on main of {client} yet: apply policy_plan_apply first"


def require_main_protected(ado: Any, client: str) -> None:
    """Plan-time precondition of a standalone add (never of an onboarding plan, whose
    policies arrive at an earlier step): ValueError unless ``main`` has a blocking policy."""
    name = client_name(client)
    try:
        protected = main_is_protected(ado, name)
    except AdoError as e:
        raise ValueError(f"{name}: {scrub(str(e))}") from None
    if not protected:
        raise ValueError(_no_policies_message(name))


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


def _collect(ado: Any, settings: Settings, client: str, emails: Any, first_id: int,
             builder: Any = None) -> Tuple[StepSet, str, str]:
    """(StepSet, client name, client group name); ``builder`` is ``_add_steps`` (default)
    or ``_remove_steps``, never both."""
    builder = builder or _add_steps
    name = client_name(client)
    sp._guard_or_value_error(settings, name)
    wanted = normalise_emails(emails)
    steps, info = sp._build(lambda a, s, n, f: builder(a, s, n, f, wanted), ado, settings, name, first_id)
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
    Saves the plan; changes nothing in Azure DevOps. ValueError unless the client repo's
    ``main`` already has an enabled, blocking branch policy (members get repo rights, so
    they are added only to a protected ``main``)."""
    sp._guard_or_value_error(settings, client_name(client))
    require_main_protected(ado, client)
    ss, name, group = _collect(ado, settings, client, emails, 1)
    info = {"warnings": ss.warnings, "unchanged": ss.unchanged,
            "extra": {s.id: {"state": ss.states[s.id], "email": s.params["email"], "group": group}
                      for s in ss.steps}}
    notes = ["Members are added only from the e-mails given; nobody is ever added to the Azure DevOps "
             "organization, and nobody is removed."]
    return sp._finish(settings, f"Add members to {group} ({name}): {len(ss.steps)} user(s)",
                      ss.steps, name, info, notes)


# ---------------------------------------------------------------- remove plan
_GROUP_DESCRIPTORS = ("vssgp.", "aadgp.")


def _member_users(ado: Any, group_descriptor: str) -> List[Tuple[str, Dict[str, Any]]]:
    """(member descriptor, Graph user) for every direct USER member of the group. Group
    members are skipped; a member whose user record is 404 cannot be matched by e-mail and
    is skipped too."""
    out: List[Tuple[str, Dict[str, Any]]] = []
    for d in _member_descriptors(ado, group_descriptor):
        if d.casefold().startswith(_GROUP_DESCRIPTORS):
            continue
        try:
            user = ado.get_json(f"{ado.vssps}/graph/users/{seg(d)}", dict(GRAPH))
        except AdoError as e:
            if e.status == 404:
                continue
            raise
        out.append((d, user))
    return out


def _match_member(users: List[Tuple[str, Dict[str, Any]]], email: str, group_name: str) -> Optional[OrgUser]:
    """The one member whose ``mailAddress`` or ``principalName`` is ``email`` (casefolded)."""
    key = email.casefold()
    hits = [(d, u) for d, u in users
            if key in (str(u.get("mailAddress") or "").casefold(), str(u.get("principalName") or "").casefold())]
    if len(hits) > 1:
        raise ValueError(f"{email} matches {len(hits)} members of {group_name}; refusing to guess which to remove")
    if not hits:
        return None
    d, u = hits[0]
    return OrgUser(email=email, display=str(u.get("displayName") or ""), descriptor=d)


def member_by_email(ado: Any, group_descriptor: str, email: str) -> Optional[OrgUser]:
    """The direct member of the group whose ``mailAddress`` or ``principalName`` equals
    ``email`` (casefolded), or None. ValueError when more than one member matches."""
    return _match_member(_member_users(ado, group_descriptor), email, group_descriptor)


def _remove_steps(ado: Any, settings: Settings, name: str, first_id: int,
                  emails: List[str]) -> Tuple[List[Step], Dict[str, Any]]:
    cg = client_group(ado, settings, name)
    if cg.group is None:
        raise ValueError(f"group {cg.group_name} not found; nothing to remove")
    if not cg.group.get("descriptor"):
        raise ValueError(f"group {cg.group_name} has no descriptor in the Graph response; nothing was planned")
    users = _member_users(ado, cg.group["descriptor"])
    ghash = group_hash(cg)
    steps: List[Step] = []
    info: Dict[str, Any] = {"warnings": [], "unchanged": [], "extra": {}, "group": cg.group_name}
    first_typed: Dict[str, str] = {}   # member descriptor (casefolded) -> e-mail that got the step
    for email in emails:
        member = _match_member(users, email, cg.group_name)
        if member is None:
            info["unchanged"].append(f"{email} is not a member of {cg.group_name}")
            continue
        same = first_typed.get(member.descriptor.casefold())
        if same is not None:   # two addresses of one member: one step
            info["unchanged"].append(f"{email} is the same user as {same}")
            continue
        first_typed[member.descriptor.casefold()] = email
        sid = str(first_id + len(steps))
        params = {**sp._base_params(settings, name), "source_group": cg.source_group,
                  "group_name": cg.group_name, "group_hash": ghash, "email": email,
                  "user_descriptor": member.descriptor}
        steps.append(Step(id=sid, kind=REMOVE, target=name,
                          summary=sp._summary(f"REMOVE {member.display} <{email}> from group {cg.group_name}"),
                          permission=PERMISSION_MEMBERS, params=params))
        info["extra"][sid] = {"state": "would_change", "email": email, "group": cg.group_name}
    return steps, info


def collect_members_remove(ado: Any, settings: Settings, client: str, emails: Any, *,
                           first_id: int = 1) -> StepSet:
    """The ``ensure_group_member_removed`` steps for ``client`` (one per e-mail that is a
    current direct member, sorted by casefolded e-mail; non-members are left out, named in
    ``unchanged``). Only used by ``plan_group_remove_members``: no other plan composes it.
    Reads only; ValueError when the e-mails are invalid, the group does not exist, an
    e-mail matches several members, or the client is a template."""
    return _collect(ado, settings, client, emails, first_id, builder=_remove_steps)[0]


def plan_group_remove_members(ado: Any, settings: Settings, client: str,
                              emails: Any) -> Tuple[Plan, Dict[str, Any]]:
    """Removal-only plan: take the given users out of the client's group. Saves the plan;
    changes nothing in Azure DevOps. Never contains an add step."""
    ss, name, group = _collect(ado, settings, client, emails, 1, builder=_remove_steps)
    info = {"warnings": ss.warnings, "unchanged": ss.unchanged,
            "extra": {s.id: {"state": ss.states[s.id], "email": s.params["email"], "group": group}
                      for s in ss.steps}}
    notes = ["This plan only removes members. Apply it only if the user explicitly approved removing "
             "exactly these people."]
    if not ss.steps:
        notes.append(f"Nothing to change: none of these e-mails is a member of {group}.")
    return sp._finish(settings, f"REMOVE members from {group} ({name}): {len(ss.steps)} user(s)",
                      ss.steps, name, info, notes)


# ------------------------------------------------------------------ add apply
def _verify_member_step(step: Step, settings: Settings) -> None:
    """The shared fail-closed gate (``plans._verify``) with this kind's keys; the e-mail,
    user descriptor and group hash must also be non-empty."""
    sp._verify(step, settings, _REQUIRED, non_empty=("email", "user_descriptor", "group_hash"))


def _live(step: Step, ado: Any, settings: Settings) -> ClientGroup:
    """The client group as it is now; ``template changed`` when it differs from the plan."""
    try:
        cg = client_group(ado, settings, step.target)
    except TemplateGroupError as e:
        raise ValueError(f"{STALE} ({e})") from None   # the template's group was renamed or removed
    if cg.group_name != step.params["group_name"] or group_hash(cg) != step.params["group_hash"]:
        raise ValueError(STALE)
    return cg


def _live_user(step: Step, ado: Any) -> OrgUser:
    """The planned user, still an organization user and still the same identity."""
    email = str(step.params["email"])
    user = org_user(ado, email)
    if user is None:
        raise ValueError(f"{email} is no longer a user in the organization; nothing was written")
    if user.descriptor.casefold() != str(step.params["user_descriptor"]).casefold():
        raise ValueError("user changed: create a new plan")
    return user


def _group_descriptor(cg: ClientGroup) -> str:
    descriptor = str((cg.group or {}).get("descriptor") or "")
    if not descriptor:
        raise ValueError(f"group {cg.group_name} has no descriptor in the Graph response; nothing was written")
    return descriptor


def _write_group(cg: ClientGroup, settings: Settings) -> str:
    """The client group's descriptor, safe to write to: the group exists and is not the repo
    template's group (nor the template itself). PermissionError / ValueError otherwise, and
    nothing has been written."""
    if cg.group is None:
        raise ValueError(f"group {cg.group_name} not found; nothing was written")
    group = _group_descriptor(cg)
    tpl = cg.template_descriptor.casefold()
    if not tpl or group.casefold() == tpl:
        raise PermissionError(f"write guard: group {cg.group_name} is the repo template's group "
                              f"{cg.source_group!r} (or the template group cannot be identified); "
                              "refusing, nothing was written")
    guard_not_template(settings, cg.group.get("displayName") or cg.group_name)
    return group


class MemberEnsurer:
    """``ensure_group_member``: the planned user is a direct member of the client group.
    ``requires_prior_success``: ``core.plans.execute`` skips the step after any earlier step
    that failed or was skipped, even with ``continue_on_error``. It also needs an enabled,
    blocking branch policy on the client's ``main`` (pending in a check, refused at apply)."""

    requires_prior_success = True

    def __init__(self, settings: Settings):
        self.settings = settings

    def check(self, step: Step, ado: Any):
        _verify_member_step(step, self.settings)
        cg = _live(step, ado, self.settings)
        user = _live_user(step, ado)
        if cg.group is None:
            return Pending(f"needs group {cg.group_name} (created by an earlier step)")
        if not main_is_protected(ado, step.target):
            return Pending(NEEDS_POLICIES)
        if user.descriptor.casefold() in group_members(ado, _group_descriptor(cg)):
            return f"{step.params['email']} is already a member of {cg.group_name}"
        return False

    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        guard_step(step, self.settings)
        _verify_member_step(step, self.settings)
        cg = _live(step, ado, self.settings)
        user = _live_user(step, ado)
        group = _write_group(cg, self.settings)
        if not main_is_protected(ado, step.target):
            raise ValueError(f"{_no_policies_message(step.target)}; nothing was written")
        email = str(step.params["email"])
        if user.descriptor.casefold() in group_members(ado, group):
            return {"group": cg.group_name, "email": email, "added": False}
        _live_user(step, ado)    # again, immediately before the write
        ado.put_json(f"{ado.vssps}/graph/memberships/{seg(user.descriptor)}/{seg(group)}", None, dict(GRAPH))
        # Azure DevOps can show the new member a few seconds late: poll before judging.
        after = read_back(lambda: group_members(ado, group), lambda m: user.descriptor.casefold() in m)
        if user.descriptor.casefold() not in after:
            raise ValueError(f"adding {email} to {cg.group_name} was accepted, but after {READBACK_ATTEMPTS} "
                             "reads it is still not shown as a member. Azure DevOps may be slow to show it: "
                             "plan again to confirm (it shows unchanged if the write landed)")
        return {"group": cg.group_name, "email": email, "added": True}


class MemberRemovedEnsurer:
    """``ensure_group_member_removed``: the planned user is NOT a direct member of the client
    group. Needs no organization user: someone who left the organization is still removed.
    A missing group is an error (never pending): a removal never waits for an earlier step."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def check(self, step: Step, ado: Any):
        _verify_member_step(step, self.settings)
        cg = _live(step, ado, self.settings)
        if cg.group is None:
            raise ValueError(f"group {cg.group_name} not found; nothing to remove")
        if str(step.params["user_descriptor"]).casefold() not in group_members(ado, _group_descriptor(cg)):
            return f"{step.params['email']} is not a member of {cg.group_name}"
        return False

    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        guard_step(step, self.settings)
        _verify_member_step(step, self.settings)
        cg = _live(step, ado, self.settings)
        group = _write_group(cg, self.settings)
        email, user = str(step.params["email"]), str(step.params["user_descriptor"])
        if user.casefold() not in group_members(ado, group):
            return {"group": cg.group_name, "email": email, "removed": False}
        ado.delete_json(f"{ado.vssps}/graph/memberships/{seg(user)}/{seg(group)}", dict(GRAPH))
        # Azure DevOps can show the removed member for a few seconds: poll before judging.
        after = read_back(lambda: group_members(ado, group), lambda m: user.casefold() not in m)
        if user.casefold() in after:
            raise ValueError(f"removing {email} from {cg.group_name} was accepted, but after "
                             f"{READBACK_ATTEMPTS} reads it is still shown as a member. Azure DevOps may be "
                             "slow to show it: plan again to confirm (it shows unchanged if the write landed)")
        return {"group": cg.group_name, "email": email, "removed": True}


def registry(settings: Settings) -> Dict[str, Any]:
    return {ADD: MemberEnsurer(settings), REMOVE: MemberRemovedEnsurer(settings)}
