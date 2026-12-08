"""Security plans and ensurers: client security groups and repo permissions (ADR-0018).

Two plans, both copied from the repo template (``settings.repo_template``, e.g.
``PHR-ABC``) with the template code swapped for the client code
(``core.naming.swap_template``):

* ``plan_group_create`` (``group_plan_create``): one ``ensure_group`` step per
  client-specific template group, i.e. every project-scoped Graph group whose
  display name holds the template code as a token ``swap_template`` renames
  (``core.naming.is_template_token``). Loose mentions (any case, or another client
  such as ``PHR-ABC-UK``) are reported as warnings and never copied. The client group gets the swapped
  display name and description and is created EMPTY: members are added only from e-mails the
  user gives (``group_plan_add_members``, onboarding step 8); never copied.
  A group that already exists is left alone (``check`` reports it unchanged; a
  different description is only a warning).
* ``plan_permissions_apply`` (``permissions_plan_apply``): one
  ``ensure_repo_permissions`` step that copies the explicit ACEs of the template
  repo (Git Repositories namespace) to the client repo. ACEs of client-specific
  template groups are remapped to the client group of the swapped name; every
  other identity (shared group or user) keeps its descriptor. Only the managed
  descriptors are written (ACE Set, ``merge: false``); unmanaged ACEs on the client
  repo are never touched or removed. ``inheritPermissions`` is only reported.

Plan time reads only the template and the client state that already exists. The
client repo and the client groups may be created by earlier steps, so they are
named in the step params and resolved at apply; a missing one makes the step
pending ("pending: needs <thing> (created by an earlier step)").

Stale guard: each step stores a hash of the id-free, client-renamed rendering of
the template (group: name and description; permissions: the mapped ACL keyed by
group name, never by descriptor). ``check`` and ``apply`` re-derive it from the
live template and refuse ("template changed: create a new plan") if it differs.

REST (learn.microsoft.com, azure-devops-rest-7.1; see
``.superpowers/sdd/phase-5/rest-reference.md``):

* Projects - Get ``GET {org}/_apis/projects/{project}``
* Descriptors - Get ``GET {vssps}/graph/descriptors/{projectId}`` -> ``scp.*``
* Groups - List ``GET {vssps}/graph/groups?scopeDescriptor=`` (paged, no name
  filter: filtered here); Groups - Create ``POST {vssps}/graph/groups?scopeDescriptor=``
  body ``{displayName, description}`` (Graph is 7.1-preview.1)
* Repositories - Get ``GET {core}/git/repositories/{name}``
* Access Control Lists - Query ``GET {org}/_apis/accesscontrollists/{ns}?token=
  repoV2/{projectId}/{repoId}&recurse=false&includeExtendedInfo=false``
  (UNVERIFIED: required PAT scope)
* Access Control Entries - Set Access Control Entries ``POST {org}/_apis/
  accesscontrolentries/{ns}`` body ``{token, merge, accessControlEntries}``
* Identities - Read Identities ``GET {vssps}/identities?descriptors=|subjectDescriptors=
  &queryMembership=None`` (UNVERIFIED: which field carries the display name; this
  code reads ``providerDisplayName``, then ``customDisplayName``)
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from ...core.ado import (GRAPH_API_VERSION, READBACK_ATTEMPTS, AdoError, RevisionConflict, read_back,
                         seg)
from ...core.guard import TARGET_PARAM, guard_not_template, guard_step, guard_target
from ...core.naming import (client_code, client_name, is_template_token, mentions_template,
                           swap_template)
from ...core.plans import (NotInOrgError, Pending, Plan, PlanStore, Step, StepSet, new_plan,
                           pending_note)
from ...core.redact import scrub
from ...core.settings import Settings

__all__ = ["KINDS", "GIT_NAMESPACE", "PERMISSION_BITS", "bit_names",
           "plan_group_create", "steps_group_create", "collect_group_create",
           "plan_permissions_apply", "steps_permissions_apply", "collect_permissions_apply",
           "collect_from_info",
           "GroupEnsurer", "RepoPermissionsEnsurer", "registry"]

KINDS: Tuple[str, ...] = ("ensure_group", "ensure_repo_permissions")
GROUP, PERMS = KINDS

GIT_NAMESPACE = "2e9eb7ed-3c0a-47d4-87c1-0ffdd275fd87"   # Git Repositories security namespace
GRAPH = {"api-version": GRAPH_API_VERSION}                # Graph REST is preview-only at 7.1
ROUTE = "local"
ROUTE_REASON = "pipeline route arrives in Phase 7"
MAX_SUMMARY = 300
IDENTITY_BATCH = 50
PERMISSION_GROUP = "Project: create project security groups (Project Administrators; PAT: Graph manage)"
PERMISSION_PERMS = "Git repositories: Manage permissions (PAT: Security manage)"
STALE = "template changed: create a new plan"
UNKNOWN_BASELINE = "unknown: repo or groups created by an earlier step"

# Git Repositories namespace bits (rest-reference.md, section 6).
PERMISSION_BITS: Tuple[Tuple[int, str], ...] = (
    (2, "Read"), (4, "Contribute"), (8, "ForcePush"), (16, "CreateBranch"), (32, "CreateTag"),
    (64, "ManageNote"), (128, "PolicyExempt"), (256, "CreateRepository"), (512, "DeleteRepository"),
    (1024, "RenameRepository"), (2048, "EditPolicies"), (4096, "RemoveOthersLocks"),
    (8192, "ManagePermissions"), (16384, "PullRequestContribute"), (32768, "PullRequestBypassPolicy"),
)
_KNOWN_BITS = 0
for _b, _ in PERMISSION_BITS:
    _KNOWN_BITS |= _b

_BASE_KEYS = ("client", TARGET_PARAM, "org", "project", "repo_template")
REQUIRED_PARAMS: Dict[str, Tuple[str, ...]] = {
    GROUP: (*_BASE_KEYS, "source_group", "group_name", "group_hash"),
    PERMS: (*_BASE_KEYS, "repo_name", "acl_hash", "aces", "client_baseline"),
}
_SCOPE_PREFIX = re.compile(r"^\[[^\]]*\]\\")


# ------------------------------------------------------------------- helpers
def bit_names(mask: Any) -> List[str]:
    """Permission names for a bit mask of the Git Repositories namespace."""
    try:
        m = int(mask or 0)
    except (TypeError, ValueError):
        return [f"invalid mask {mask!r}"]
    out = [n for b, n in PERMISSION_BITS if m & b]
    rest = m & ~_KNOWN_BITS
    bit = 1
    while rest:
        if rest & bit:
            out.append(f"bit {bit}")
            rest &= ~bit
        bit <<= 1
    return out


def _sha(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()


def _summary(text: str) -> str:
    return scrub(text, cap=MAX_SUMMARY)


def _swap(settings: Settings, text: str, name: str) -> str:
    return swap_template(text or "", settings.repo_template, name)


def _short(display: str) -> str:
    """``[Project]\\Name`` -> ``Name``."""
    return _SCOPE_PREFIX.sub("", display or "")


def _guard_or_value_error(settings: Settings, name: str) -> None:
    try:
        guard_target(settings, name)
    except PermissionError as e:
        raise ValueError(str(e)) from None


def _project_id(ado: Any) -> str:
    try:
        proj = ado.get_json(f"{ado.org_api}/projects/{seg(ado.project)}")
    except AdoError as e:
        if e.status == 404:
            raise ValueError(f"Project {ado.project} not found") from None
        raise
    pid = proj.get("id")
    if not pid:
        raise ValueError(f"Project {ado.project} not found")
    return pid


def _scope(ado: Any, project_id: str) -> str:
    desc = ado.get_json(f"{ado.vssps}/graph/descriptors/{seg(project_id)}", dict(GRAPH)).get("value")
    if not desc:
        raise ValueError("Could not resolve the security scope of the project")
    return desc


def _project_groups(ado: Any, scope: str) -> List[Dict[str, Any]]:
    """Every project-scoped Graph group (all pages; the API has no name filter)."""
    return [g for g in ado.get_paged(f"{ado.vssps}/graph/groups", {"scopeDescriptor": scope, **GRAPH})
            if isinstance(g, dict)]


def _find_group(groups: Iterable[Mapping[str, Any]], name: str) -> Optional[Mapping[str, Any]]:
    want = (name or "").casefold()
    hits = [g for g in groups if (g.get("displayName") or "").casefold() == want]
    if len(hits) > 1:
        raise ValueError(f"more than one project group is named {name!r}")
    return hits[0] if hits else None


def _template_groups(groups: Iterable[Mapping[str, Any]], settings: Settings) -> List[Mapping[str, Any]]:
    """Client-specific template groups: the display name holds the template code as a
    token ``swap_template`` renames (``core.naming.is_template_token``)."""
    hits = [g for g in groups if is_template_token(g.get("displayName") or "", settings.repo_template)]
    return sorted(hits, key=lambda g: (g.get("displayName") or "").casefold())


def _near_misses(groups: Iterable[Mapping[str, Any]], settings: Settings) -> List[str]:
    """Group names that mention the template code loosely (any case, ``PHR-ABC-UK``)
    but are not template-specific by the strict rule: reported, never created."""
    return sorted((g.get("displayName") or "") for g in groups
                  if mentions_template(g.get("displayName") or "", settings.repo_template)
                  and not is_template_token(g.get("displayName") or "", settings.repo_template))


def _renamed(settings: Settings, source: str, name: str) -> str:
    new = _swap(settings, source, name)
    if new.casefold() == source.casefold():
        raise ValueError(f"template group {source!r} mentions the template code "
                         f"{client_code(settings.repo_template)} but not in upper case, so it cannot be "
                         "renamed for the client; rename it in Azure DevOps first")
    return new


def _repo(ado: Any, name: str) -> Optional[Dict[str, Any]]:
    try:
        return ado.get_json(f"{ado.core}/git/repositories/{seg(name)}")
    except AdoError as e:
        if e.status == 404:
            return None
        raise


def _acl_token(project_id: str, repo_id: str) -> str:
    return f"repoV2/{project_id}/{repo_id}"


def _read_acl(ado: Any, project_id: str, repo_id: str) -> Tuple[Optional[bool], Dict[str, Dict[str, int]]]:
    """(inheritPermissions, {descriptor: {allow, deny}}) of a repo's explicit ACEs."""
    tok = _acl_token(project_id, repo_id)
    data = ado.get_json(f"{ado.org_api}/accesscontrollists/{GIT_NAMESPACE}",
                        {"token": tok, "recurse": "false", "includeExtendedInfo": "false"})
    acls = [a for a in data.get("value") or []
            if isinstance(a, dict) and str(a.get("token") or "").casefold() == tok.casefold()]
    if not acls:
        return None, {}
    if len(acls) > 1:
        raise ValueError(f"more than one ACL returned for {tok}")
    aces: Dict[str, Dict[str, int]] = {}
    for key, ace in (acls[0].get("acesDictionary") or {}).items():
        ace = ace if isinstance(ace, dict) else {}
        desc = ace.get("descriptor") or key
        aces[desc] = {"allow": int(ace.get("allow") or 0), "deny": int(ace.get("deny") or 0)}
    inherit = acls[0].get("inheritPermissions")
    return (bool(inherit) if inherit is not None else None), aces


def _identities(ado: Any, values: List[str], key: str) -> Dict[str, Dict[str, Any]]:
    """Identities - Read Identities by ``descriptors`` or ``subjectDescriptors``, keyed by
    the casefolded value that was asked for. Unknown values (null entries) are missing
    from the result. Matching is ONLY on the echoed field (``descriptor`` or
    ``subjectDescriptor``); an identity without it fails closed (UNVERIFIED shape)."""
    field = "descriptor" if key == "descriptors" else "subjectDescriptor"
    out: Dict[str, Dict[str, Any]] = {}
    for i in range(0, len(values), IDENTITY_BATCH):
        chunk = values[i:i + IDENTITY_BATCH]
        data = ado.get_json(f"{ado.vssps}/identities", {key: ",".join(chunk), "queryMembership": "None"})
        vals = data.get("value") or []
        by_field: Dict[str, Dict[str, Any]] = {}
        for v in vals:
            if v is None:
                continue
            if not isinstance(v, dict) or not v.get(field):
                raise ValueError(f"Identities ({key}) returned an identity without {field!r}; it cannot be "
                                 "matched safely, nothing was planned or written")
            by_field[str(v[field]).casefold()] = v
        for asked in chunk:
            hit = by_field.get(asked.casefold())
            if hit is not None:
                out[asked.casefold()] = hit
    return out


def _display(ident: Mapping[str, Any]) -> str:
    return str(ident.get("providerDisplayName") or ident.get("customDisplayName") or "")


def _base_params(settings: Settings, name: str) -> Dict[str, Any]:
    return {"client": name, TARGET_PARAM: name, "org": settings.org, "project": settings.project,
            "repo_template": settings.repo_template}


def _verify(step: Step, settings: Settings, required: Optional[Tuple[str, ...]] = None,
            non_empty: Tuple[str, ...] = ()) -> None:
    """Fail closed: every key present, same client, same org/project/repo template.

    ``required`` defaults to ``REQUIRED_PARAMS[step.kind]``; a key listed in ``non_empty``
    also counts as missing when it is an empty string."""
    p = step.params
    if required is None:
        required = REQUIRED_PARAMS.get(step.kind)
    if required is None:
        raise ValueError(f"unknown security step kind {step.kind!r}")
    missing = [k for k in required if p.get(k) is None or (k in non_empty and p.get(k) == "")]
    if missing:
        raise ValueError(f"plan step {step.id} is missing {missing}; create a new plan")
    if p["client"] != step.target or p[TARGET_PARAM] != step.target:
        raise ValueError(f"step params name {p['client']!r} / target {p[TARGET_PARAM]!r}, not {step.target}")
    if settings.is_template(step.target):
        raise PermissionError(f"write guard: {step.target} is a template, never a write target; "
                              "create a new plan")
    now = {"org": settings.org, "project": settings.project, "repo_template": settings.repo_template}
    diff = [f"{k} {p[k]!r} (now {now[k]!r})" for k in ("org", "project", "repo_template") if p[k] != now[k]]
    if diff:
        raise ValueError("plan was made for a different target: " + ", ".join(diff)
                         + "; create a new plan with the current settings")


def _finish(settings: Settings, title: str, steps: List[Step], name: str, info: Dict[str, Any],
            notes: List[str]) -> Tuple[Plan, Dict[str, Any]]:
    plan = new_plan(title, steps, route=ROUTE, route_reason=ROUTE_REASON)
    PlanStore(settings.plans_dir).save(plan)
    extra = info.get("extra") or {}
    warnings = [scrub(w) for w in info.get("warnings") or []]
    result = {
        "plan_id": plan.id,
        "title": plan.title,
        "steps": [{"id": s.id, "kind": s.kind, "target": s.target, "summary": s.summary,
                   **extra.get(s.id, {})} for s in steps],
        "warnings": {name: warnings} if warnings else {},
        "unchanged": list(info.get("unchanged") or []),
        "step_errors": {},
        "notes": notes,
        "route": ROUTE,
    }
    return plan, result


def collect_from_info(steps: List[Step], info: Dict[str, Any], first_id: int) -> StepSet:
    """A ``StepSet`` from a ``_*_steps`` builder's result: steps whose plan-time state is
    ``unchanged`` are left out (their detail in ``unchanged``), the rest are renumbered from
    ``first_id`` and keep ``pending: ...`` / ``blocked: ...`` as their state, any other
    state becoming ``would_change``. Used by this module and ``access``."""
    extra = info.get("extra") or {}
    out = StepSet([], [scrub(w) for w in info.get("warnings") or []],
                  unchanged=[scrub(u) for u in info.get("unchanged") or []])
    for s in steps:
        state = str((extra.get(s.id) or {}).get("state") or "")
        if not state:
            raise ValueError(f"{s.target}: step {s.kind} has no plan-time state; refusing to guess")
        if state == "unchanged":
            continue
        s.id = str(first_id + len(out.steps))
        out.states[s.id] = state if state.startswith(("pending:", "blocked:")) else "would_change"
        out.steps.append(s)
    return out


def _build(fn: Any, ado: Any, settings: Settings, name: str, first_id: int) -> Tuple[List[Step], Dict[str, Any]]:
    """Run a step builder; every failure becomes a ValueError with a scrubbed message
    (the same for ``plan_*`` and ``steps_*``)."""
    try:
        return fn(ado, settings, name, first_id)
    except AdoError as e:
        raise ValueError(f"{name}: {scrub(str(e))}") from None
    except NotInOrgError:
        raise   # names every e-mail: never re-scrubbed to the 500-character cap
    except ValueError as e:
        raise ValueError(scrub(str(e))) from None


# ----------------------------------------------------------- security groups
def _group_render(settings: Settings, tpl: Mapping[str, Any], name: str) -> Dict[str, str]:
    source = tpl.get("displayName") or ""
    return {"source_group": source, "group_name": _renamed(settings, source, name),
            "description": _swap(settings, tpl.get("description") or "", name)}


def _group_hash(r: Mapping[str, str]) -> str:
    return _sha({"source_group": r["source_group"], "group_name": r["group_name"],
                 "description": r["description"], "members": "none"})


def _group_steps(ado: Any, settings: Settings, name: str, first_id: int) -> Tuple[List[Step], Dict[str, Any]]:
    pid = _project_id(ado)
    groups = _project_groups(ado, _scope(ado, pid))
    steps: List[Step] = []
    info: Dict[str, Any] = {"warnings": [], "unchanged": [], "extra": {}}
    templates = _template_groups(groups, settings)
    for miss in _near_misses(groups, settings):
        info["warnings"].append(f"not treated as the template's: {miss} (it mentions the template code "
                                "but is another client's or not upper case); it is not copied")
    if not templates:
        info["warnings"].append(f"the repo template {settings.repo_template} has no project group whose "
                                "name mentions the template code; no groups to create")
    for tpl in templates:
        r = _group_render(settings, tpl, name)
        existing = _find_group(groups, r["group_name"])
        sid = str(first_id + len(steps))
        if existing is not None:
            summary = f"group {r['group_name']} exists; unchanged (template group {r['source_group']})"
            info["unchanged"].append(r["group_name"])
            state = "unchanged"
            if (existing.get("description") or "") != r["description"]:
                info["warnings"].append(f"group {r['group_name']} exists but its description differs from "
                                        f"the template's (renamed); it is not changed")
        else:
            summary = (f"create group {r['group_name']} in {settings.project} from {r['source_group']}, "
                       "EMPTY (members are added only from e-mails the user gives (group_plan_add_members, "
                       "onboarding step 8); never copied)")
            state = "create"
        params = {**_base_params(settings, name), "source_group": r["source_group"],
                  "group_name": r["group_name"], "group_hash": _group_hash(r)}
        steps.append(Step(id=sid, kind=GROUP, target=name, summary=_summary(summary),
                          permission=PERMISSION_GROUP, params=params))
        info["extra"][sid] = {"state": state, "group": r["group_name"], "source_group": r["source_group"],
                              "members": "none (created empty)"}
    return steps, info


def steps_group_create(ado: Any, settings: Settings, client: str, *, first_id: int = 1) -> List[Step]:
    """``ensure_group`` steps for ``client`` (one per client-specific template group).
    Reads only; raises ValueError for the write guard or an unusable template."""
    name = client_name(client)
    _guard_or_value_error(settings, name)
    return _build(_group_steps, ado, settings, name, first_id)[0]


def collect_group_create(ado: Any, settings: Settings, client: str, *, first_id: int = 1) -> StepSet:
    """The ``ensure_group`` steps still to do for ``client`` (groups that exist are left out,
    named in ``unchanged``), each ``would_change``, ids from ``first_id``. Reads only."""
    name = client_name(client)
    _guard_or_value_error(settings, name)
    steps, info = _build(_group_steps, ado, settings, name, first_id)
    return collect_from_info(steps, info, first_id)


def plan_group_create(ado: Any, settings: Settings, client: str) -> Tuple[Plan, Dict[str, Any]]:
    """Plan the client's security groups, copied (renamed, EMPTY) from the repo template's
    client-specific groups. Saves the plan; changes nothing in Azure DevOps."""
    name = client_name(client)
    _guard_or_value_error(settings, name)
    steps, info = _build(_group_steps, ado, settings, name, 1)
    notes = ["Groups are created EMPTY: members are added only from e-mails the user gives "
             "(group_plan_add_members, onboarding step 8); never copied."]
    return _finish(settings, f"Security groups for {name}: {len(steps)} group(s)", steps, name, info, notes)


class GroupEnsurer:
    """``ensure_group``: a project-scoped group with the swapped name exists."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def _live(self, step: Step, ado: Any) -> Tuple[str, List[Dict[str, Any]], Dict[str, str]]:
        p = step.params
        scope = _scope(ado, _project_id(ado))
        groups = _project_groups(ado, scope)
        tpl = _find_group(groups, p["source_group"])
        if tpl is None or not is_template_token(tpl.get("displayName") or "", self.settings.repo_template):
            raise ValueError(f"{STALE} (template group {p['source_group']!r} no longer exists)")
        r = _group_render(self.settings, tpl, step.target)
        if r["group_name"] != p["group_name"] or _group_hash(r) != p["group_hash"]:
            raise ValueError(f"{STALE} (template group {p['source_group']!r} differs from the plan)")
        return scope, groups, r

    def check(self, step: Step, ado: Any):
        _verify(step, self.settings)
        _scope_d, groups, r = self._live(step, ado)
        existing = _find_group(groups, r["group_name"])
        if existing is None:
            return False
        detail = f"group {existing.get('displayName')} exists"
        if (existing.get("description") or "") != r["description"]:
            detail += "; its description differs from the template's (not changed)"
        return detail

    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        guard_step(step, self.settings)
        _verify(step, self.settings)
        scope, groups, r = self._live(step, ado)
        existing = _find_group(groups, r["group_name"])
        if existing is not None:
            return {"group": existing.get("displayName"), "created": False}
        body = {"displayName": r["group_name"], "description": r["description"]}
        try:
            res = ado.post_json(f"{ado.vssps}/graph/groups", body, {"scopeDescriptor": scope, **GRAPH})
        except RevisionConflict:
            again = _find_group(_project_groups(ado, scope), r["group_name"])
            if again is None:
                raise
            raise ValueError(f"group {again.get('displayName')} already exists (created concurrently, "
                             "not by this apply); re-run the plan") from None
        return {"group": res.get("displayName"), "descriptor": res.get("descriptor"),
                "created": True, "members": 0}


# ---------------------------------------------------------- repo permissions
def _acl_render(ado: Any, settings: Settings, name: str, project_id: str,
                groups: List[Dict[str, Any]]) -> Dict[str, Any]:
    """The template repo's explicit ACEs mapped for client ``name``.

    Returns ``{inherit, entries, hash, warnings}``; each entry is ``{group, source,
    mapping, allow, deny}`` plus ``descriptor`` for identities kept as-is. Client
    groups are named, never identified (resolved at apply)."""
    tpl_repo = _repo(ado, settings.repo_template)
    if tpl_repo is None or not tpl_repo.get("id"):
        raise ValueError(f"repo template {settings.repo_template!r} not found in {ado.project}")
    inherit, aces = _read_acl(ado, project_id, tpl_repo["id"])
    idents = _identities(ado, sorted(aces), "descriptors") if aces else {}
    unresolved = sorted(d for d in aces if d.casefold() not in idents)
    if unresolved:
        raise ValueError(f"{len(unresolved)} template permission identit{'y' if len(unresolved) == 1 else 'ies'} "
                         f"could not be resolved ({', '.join(unresolved)}); an unresolved descriptor is never "
                         "copied. Remove stale entries from the template repo's permissions first")
    tpl_groups = {(g.get("displayName") or "").casefold(): g for g in _template_groups(groups, settings)}
    entries: List[Dict[str, Any]] = []
    warnings: List[str] = []
    for desc in sorted(aces):
        ace = aces[desc]
        ident = idents[desc.casefold()]
        display = _display(ident) or desc
        short = _short(display)
        if is_template_token(short, settings.repo_template):
            g = tpl_groups.get(short.casefold())
            if g is None:
                raise ValueError(f"template repo permission for {display!r} mentions the template code but "
                                 f"is not a project group of {ado.project}; it cannot be mapped to a client "
                                 "group. Fix the template repo's permissions first")
            subj = str(ident.get("subjectDescriptor") or "")
            if not subj or subj.casefold() != str(g.get("descriptor") or "").casefold():
                raise ValueError(f"template repo permission for {display!r} is not the identity of project "
                                 f"group {g.get('displayName')!r} (subjectDescriptor mismatch); it cannot be "
                                 "mapped to a client group, nothing was planned")
            entries.append({"group": _renamed(settings, short, name), "source": display,
                            "mapping": "client group", **ace})
        elif mentions_template(short, settings.repo_template):
            raise ValueError(f"template repo permission for {display!r}: not treated as the template's "
                             "(another client, or not upper case), and copying it would "
                             "grant it access to the client repo. Fix the template repo's permissions first")
        else:
            other = _other_client(short, name, settings)
            if other:
                warnings.append(f"permission entry {display!r} looks like another client's ({other}); it is "
                                "copied as-is, check that it belongs on the client repo")
            entries.append({"group": display, "source": display, "mapping": "as-is",
                            "descriptor": desc, **ace})
    seen: Dict[str, str] = {}
    for e in entries:
        k = e["group"].casefold()
        if k in seen:
            raise ValueError(f"two template permission entries map to {e['group']!r}; fix the template first")
        seen[k] = e["group"]
    entries.sort(key=lambda e: e["group"].casefold())
    digest = _sha({"inherit": inherit,
                   "aces": [{"group": e["group"], "mapping": e["mapping"], "allow": e["allow"],
                             "deny": e["deny"]} for e in entries]})
    return {"inherit": inherit, "entries": entries, "hash": digest, "warnings": warnings,
            "template_repo_id": tpl_repo["id"]}


SHARED_PHR_NAMES = frozenset({"PHR-PIPELINES"})   # shared, not a client


def _other_client(short: str, name: str, settings: Settings) -> Optional[str]:
    """The client name an as-is identity name starts with, when it is another client's
    (``PHR-XYZ Readers``); None for shared names such as ``PHR-Pipelines ...``."""
    m = re.match(r"(PHR-[A-Za-z0-9][A-Za-z0-9-]*)(?![A-Za-z0-9-])", short or "", re.IGNORECASE)
    if not m:
        return None
    other = m.group(1).upper()
    if other in SHARED_PHR_NAMES or other == name.upper() or settings.is_template(other):
        return None
    return m.group(1)


def _client_desired(ado: Any, name: str, groups: List[Dict[str, Any]], entries: List[Dict[str, Any]]
                    ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Dict[str, Any]]], List[str]]:
    """(client repo or None, {ACE descriptor: entry} for every entry that resolves now,
    missing dependencies). When something is missing the mapping is partial: client
    groups that do not exist yet are left out (callers treat them as pending)."""
    repo = _repo(ado, name)
    missing: List[str] = [] if repo is not None else [f"repo {name}"]
    subjects: Dict[str, str] = {}
    for e in entries:
        if e["mapping"] != "client group":
            continue
        g = _find_group(groups, e["group"])
        if g is None or not g.get("descriptor"):
            missing.append(f"group {e['group']}")
        else:
            subjects[e["group"]] = g["descriptor"]
    idents = _identities(ado, sorted(set(subjects.values())), "subjectDescriptors") if subjects else {}
    desired: Dict[str, Dict[str, Any]] = {}
    for e in entries:
        if e["mapping"] == "client group":
            if e["group"] not in subjects:
                continue   # missing: created by an earlier step
            ident = idents.get(subjects[e["group"]].casefold())
            desc = (ident or {}).get("descriptor")
            if not desc:
                raise ValueError(f"could not resolve the ACE descriptor of group {e['group']} "
                                 "(Identities subjectDescriptors); nothing was written")
        else:
            desc = e["descriptor"]
        desired[desc] = e
    return repo, desired, missing


def _differences(desired: Mapping[str, Mapping[str, Any]], current: Mapping[str, Mapping[str, int]]
                 ) -> List[Tuple[str, Mapping[str, Any], Mapping[str, int]]]:
    cur = {k.casefold(): v for k, v in current.items()}
    out = []
    for desc, e in desired.items():
        have = cur.get(desc.casefold(), {"allow": 0, "deny": 0})
        if (have.get("allow", 0), have.get("deny", 0)) != (e["allow"], e["deny"]):
            out.append((desc, e, have))
    return out


def _ace_view(e: Mapping[str, Any], baseline: Any = UNKNOWN_BASELINE) -> Dict[str, Any]:
    before = (_baseline_map(baseline).get(e["group"].casefold(), "absent")
              if isinstance(baseline, list) else baseline)
    out = {"group": e["group"], "source": e["source"], "mapping": e["mapping"],
           "allow": bit_names(e["allow"]), "deny": bit_names(e["deny"]),
           "before": _bits_view(before), "after": _bits_view(e)}
    if e.get("descriptor"):
        out["descriptor"] = e["descriptor"]
    return out


def _inherit_warning(tpl: Optional[bool], client: Optional[bool], name: str) -> Optional[str]:
    if tpl is None or client is None or tpl == client:
        return None
    return (f"inheritPermissions differs: template {tpl}, {name} {client}. This tool does not change it "
            "(LIVE CHECK); set it in Azure DevOps if needed")


def _inherit_block(tpl: Optional[bool], client: Optional[bool], name: str) -> Optional[str]:
    """Fail-closed reason when the template does NOT inherit but the client does: the client
    would keep inherited permissions the template lacks, and there is no setter yet."""
    if tpl is False and client is True:
        return (f"inheritPermissions: the template repo does not inherit permissions but {name} does; "
                "this tool cannot turn inheritance off (no setter, LIVE CHECK). Turn it off on "
                f"{name} in Azure DevOps, then re-run")
    return None


def _baseline(desired: Mapping[str, Mapping[str, Any]], current: Mapping[str, Mapping[str, int]]
              ) -> List[Dict[str, Any]]:
    """The live client ACEs of the managed entries, sorted by group name:
    ``[{group, allow, deny}]`` or ``[{group, absent: True}]``. A list, not a mapping keyed by
    group name, so no display name is ever a params key."""
    cur = {k.casefold(): v for k, v in current.items()}
    out: List[Dict[str, Any]] = []
    for desc, e in desired.items():
        have = cur.get(desc.casefold())
        out.append({"group": e["group"], "absent": True} if have is None else
                   {"group": e["group"], "allow": int(have.get("allow", 0)), "deny": int(have.get("deny", 0))})
    return sorted(out, key=lambda b: b["group"].casefold())


def _baseline_map(baseline: Any) -> Dict[str, Any]:
    """{casefolded group: {allow, deny} | "absent"} from a stored or live baseline list."""
    out: Dict[str, Any] = {}
    for b in baseline if isinstance(baseline, list) else []:
        if isinstance(b, Mapping) and isinstance(b.get("group"), str):
            out[b["group"].casefold()] = ("absent" if b.get("absent") else
                                          {"allow": b.get("allow"), "deny": b.get("deny")})
    return out


def _bits_view(v: Any) -> Any:
    if isinstance(v, Mapping):
        return {"allow": bit_names(v.get("allow")), "deny": bit_names(v.get("deny"))}
    return v


def _perm_steps(ado: Any, settings: Settings, name: str, first_id: int) -> Tuple[List[Step], Dict[str, Any]]:
    pid = _project_id(ado)
    groups = _project_groups(ado, _scope(ado, pid))
    r = _acl_render(ado, settings, name, pid, groups)
    info: Dict[str, Any] = {"warnings": list(r["warnings"]), "unchanged": [], "extra": {}}
    entries = r["entries"]
    if not entries:
        info["warnings"].append(f"the repo template {settings.repo_template} has no explicit permission "
                                "entries; nothing to copy")
        return [], info
    repo, desired, missing = _client_desired(ado, name, groups, entries)
    remapped = sum(1 for e in entries if e["mapping"] == "client group")
    summary = (f"set {len(entries)} permission entr{'y' if len(entries) == 1 else 'ies'} on repo {name} "
               f"from {settings.repo_template} ({remapped} remapped to client groups, "
               f"{len(entries) - remapped} kept as-is; other entries are left alone)")
    baseline: Any = UNKNOWN_BASELINE
    if missing and repo is not None:
        # The repo exists: record what the managed entries hold now, so apply cannot
        # silently overwrite a hand-made change; groups not created yet are "absent".
        if repo["id"] == r["template_repo_id"]:
            raise ValueError(f"{name} resolves to the template repo itself; refusing")
        _inh, current = _read_acl(ado, pid, repo["id"])
        resolved = {e["group"].casefold() for e in desired.values()}
        baseline = sorted(_baseline(desired, current)
                          + [{"group": e["group"], "absent": True} for e in entries
                             if e["mapping"] == "client group" and e["group"].casefold() not in resolved],
                          key=lambda b: b["group"].casefold())
    if missing:
        state = f"pending: needs {', '.join(missing)} (created by an earlier step)"
        summary += pending_note(state)
    else:
        if repo["id"] == r["template_repo_id"]:
            raise ValueError(f"{name} resolves to the template repo itself; refusing")
        inherit, current = _read_acl(ado, pid, repo["id"])
        diffs = _differences(desired, current)
        baseline = _baseline(desired, current)
        w = _inherit_warning(r["inherit"], inherit, name)
        if w:
            info["warnings"].append(w)
        block = _inherit_block(r["inherit"], inherit, name)
        if block:
            state = f"blocked: {block}"
        elif diffs:
            state = f"would change {len(diffs)} entr{'y' if len(diffs) == 1 else 'ies'}: " + ", ".join(
                sorted(e["group"] for _d, e, _h in diffs))
        else:
            state = "unchanged"
            info["unchanged"].append(f"repo {name} permissions")
    params = {**_base_params(settings, name), "repo_name": name, "acl_hash": r["hash"],
              "inherit_permissions": r["inherit"], "client_baseline": baseline,
              "aces": [{k: e[k] for k in ("group", "source", "mapping", "allow", "deny", "descriptor") if k in e}
                       for e in entries]}
    sid = str(first_id)
    step = Step(id=sid, kind=PERMS, target=name, summary=_summary(summary),
                permission=PERMISSION_PERMS, params=params)
    info["extra"][sid] = {"state": state, "aces": [_ace_view(e, baseline) for e in entries],
                          "inherit_permissions": r["inherit"]}
    return [step], info


def steps_permissions_apply(ado: Any, settings: Settings, client: str, *, first_id: int = 1) -> List[Step]:
    """The ``ensure_repo_permissions`` step for ``client`` (none when the template repo
    has no explicit ACEs). Reads only; raises ValueError on guard or template errors."""
    name = client_name(client)
    _guard_or_value_error(settings, name)
    return _build(_perm_steps, ado, settings, name, first_id)[0]


def collect_permissions_apply(ado: Any, settings: Settings, client: str, *, first_id: int = 1) -> StepSet:
    """The ``ensure_repo_permissions`` step when it still has something to do. State:
    ``would_change``, ``pending: needs ...`` (groups or repo not created yet) or the
    plan-time ``blocked: ...`` text; matching permissions are left out (``unchanged``)."""
    name = client_name(client)
    _guard_or_value_error(settings, name)
    steps, info = _build(_perm_steps, ado, settings, name, first_id)
    return collect_from_info(steps, info, first_id)


def plan_permissions_apply(ado: Any, settings: Settings, client: str) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to copy the repo template's explicit permissions to the client repo, with
    client-specific groups remapped. Saves the plan; changes nothing in Azure DevOps."""
    name = client_name(client)
    _guard_or_value_error(settings, name)
    steps, info = _build(_perm_steps, ado, settings, name, 1)
    notes = ["Only the permission entries listed here are managed; other entries on the client repo "
             "are never changed or removed.",
             "inheritPermissions is reported, never changed."]
    return _finish(settings, f"Repo permissions for {name}", steps, name, info, notes)


class RepoPermissionsEnsurer:
    """``ensure_repo_permissions``: the managed ACEs on the client repo equal the template's."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def _live(self, step: Step, ado: Any):
        pid = _project_id(ado)
        groups = _project_groups(ado, _scope(ado, pid))
        r = _acl_render(ado, self.settings, step.target, pid, groups)
        if r["hash"] != step.params["acl_hash"]:
            raise ValueError(f"{STALE} (the template repo's permissions differ from the plan)")
        if step.params["repo_name"] != step.target:
            raise ValueError(f"step repo {step.params['repo_name']!r} is not {step.target}")
        planned = {str(a.get("group")).casefold(): a for a in step.params["aces"] if isinstance(a, Mapping)}
        for e in r["entries"]:
            if e["mapping"] != "as-is":
                continue
            p = planned.get(e["group"].casefold()) or {}
            if str(p.get("descriptor") or "").casefold() != e["descriptor"].casefold():
                raise ValueError(f"{STALE} (the identity named {e['group']!r} has a different descriptor "
                                 "than when the plan was made)")
        return pid, groups, r

    def _client(self, step: Step, ado: Any, pid: str, groups: List[Dict[str, Any]], r: Mapping[str, Any]):
        repo, desired, missing = _client_desired(ado, step.target, groups, r["entries"])
        if missing:
            return repo, desired, missing, None, None
        if repo["id"] == r["template_repo_id"]:
            raise PermissionError(f"write guard: {step.target} resolves to the template repo; refusing")
        inherit, current = _read_acl(ado, pid, repo["id"])
        block = _inherit_block(r["inherit"], inherit, step.target)
        if block:
            raise ValueError(block)
        return repo, desired, missing, inherit, current

    def check(self, step: Step, ado: Any):
        _verify(step, self.settings)
        pid, groups, r = self._live(step, ado)
        repo, desired, missing, inherit, current = self._client(step, ado, pid, groups, r)
        if missing:
            return Pending(f"needs {', '.join(missing)} (created by an earlier step)")
        if _differences(desired, current):
            return False
        detail = f"{len(desired)} managed permission entries on {step.target} match the template"
        w = _inherit_warning(r["inherit"], inherit, step.target)
        return f"{detail}; {w}" if w else detail

    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        name = step.target
        guard_step(step, self.settings)
        _verify(step, self.settings)
        pid, groups, r = self._live(step, ado)
        repo, desired, missing, inherit, current = self._client(step, ado, pid, groups, r)
        if missing:
            raise ValueError(f"pending: needs {', '.join(missing)} (created by an earlier step); "
                             "nothing was written")
        planned = step.params.get("client_baseline")
        if isinstance(planned, list):
            live, want = _baseline_map(_baseline(desired, current)), _baseline_map(planned)
            if live != want:
                changed = sorted(k for k in set(live) | set(want) if live.get(k) != want.get(k))
                raise ValueError("client permissions changed: create a new plan "
                                 f"({', '.join(changed)})")
        elif planned != UNKNOWN_BASELINE:
            raise ValueError(f"plan step {step.id} has no client baseline; create a new plan")
        diffs = _differences(desired, current)
        if not diffs:
            return {"repo": name, "entries_set": 0}
        guard_not_template(self.settings, repo.get("name") or name)
        if repo["id"] == r["template_repo_id"]:
            raise PermissionError(f"write guard: {name} resolves to the template repo; refusing")
        tok = _acl_token(pid, repo["id"])
        body = {"token": tok, "merge": False,
                "accessControlEntries": [{"descriptor": d, "allow": e["allow"], "deny": e["deny"],
                                          "extendedinfo": {}} for d, e, _h in diffs]}
        url = f"{ado.org_api}/accesscontrolentries/{GIT_NAMESPACE}"
        # Documented response is AccessControlEntry[]; post_json returns {"value": [...]}
        # (or {} on 204). Either way the result is verified by reading the ACL back.
        ado.post_json(url, body)
        # Azure DevOps can show the new entries a few seconds late: poll before judging.
        after = read_back(lambda: _read_acl(ado, pid, repo["id"])[1],
                          lambda acl: not _differences(desired, acl))
        left = _differences(desired, after)
        if left:
            raise ValueError(f"ACE Set on {name} was accepted, but after {READBACK_ATTEMPTS} reads "
                             f"{len(left)} entr(ies) still read back different: "
                             + ", ".join(sorted(e["group"] for _d, e, _h in left))
                             + ". Azure DevOps may be slow to show it: create a new permissions plan "
                             "to confirm (it shows unchanged if the write landed)")
        out = {"repo": name, "entries_set": len(diffs), "groups": sorted(e["group"] for _d, e, _h in diffs)}
        w = _inherit_warning(r["inherit"], inherit, name)
        if w:
            out["warning"] = w
        return out


def registry(settings: Settings) -> Dict[str, Any]:
    return {GROUP: GroupEnsurer(settings), PERMS: RepoPermissionsEnsurer(settings)}
