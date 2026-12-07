"""Branch policy plans and the ``ensure_branch_policy`` ensurer (Phase 5, ADR-0018).

``policy_plan_apply(client)`` copies every branch policy on the repo template's
``main`` (``settings.repo_template``) to the client repo's ``main``. Every target is
PRODUCTION: the plan builder and ``check`` only read; only ``apply`` writes.

What is copied
    Every policy configuration returned by ``GET git/policy/configurations
    ?repositoryId=<template repo>&refName=refs/heads/main`` (the read used by
    ``service.show_policies``, paged) whose scope names the template repo
    explicitly (every scope entry has ``repositoryId`` = the template repo).
    Skipped and reported: project-wide or cross-repo policies (a scope entry with
    ``repositoryId`` null or another repo: "inherited, not copied"), deleted
    policies (``isDeleted``) and enterprise-managed ones (``isEnterpriseManaged``).

The desired client policy
    The template's ``type.id``, ``isEnabled``, ``isBlocking`` and ``settings``
    verbatim, except:

    * ``settings.scope[].repositoryId`` -> the client repo id (resolved by NAME at
      apply); ``refName`` and ``matchKind`` kept.
    * ``settings.buildDefinitionId`` (build validation): when it is the template CI
      (``is_template_token`` of its name), the client CI definition named
      ``swap_template(<template CI name>)``, resolved at apply via
      ``build/definitions?name=``; it must build the client repo (``repository.id``),
      else the step fails. A definition built from the template repo whose name is
      not a template token fails closed. Any other (shared) definition is kept, with
      a warning.
    * ``settings.requiredReviewerIds``: a group identity whose display name is a
      template token -> the identity id of the client group of the swapped name
      (Graph groups of the project + ``identities?subjectDescriptors=``, at apply).
      Shared groups and users are kept, with a warning. Fail closed (the policy gets
      no step, ``step_errors`` says why): an id whose identity, group flag or name
      cannot be read, or a name that mentions the template code without being a
      template token ("not treated as the template's").
    * Display labels (``displayName``) are renamed with ``swap_template`` when the
      code is a token. Any other settings value mentioning the code is kept, with a
      warning.

Identity and writes (one step per template policy, matched over the WHOLE set so two
steps can never fight over one client policy). Candidates are the client's live,
non-enterprise-managed policies whose every scope entry is on the client repo.

    1. A candidate equal to a desired policy is claimed: unchanged. Normalised:
       read-only fields, key order, GUID case and reviewer order ignored. Every
       settings key counts, including keys set to null and keys only the client has
       (an update removes them), except a key in ``SERVER_DEFAULT_KEYS`` that only
       the client has and that holds a default value (the server adds those itself).
    2. The rest are paired by identity key: ``type.id`` + scope entries (client repo,
       ``refName``, ``matchKind``) + ``buildDefinitionId`` for build validation, or
       ``filenamePatterns`` + the remapped reviewer set for required reviewers (a
       client policy with other reviewers or paths is never rewritten: the
       template's is created and the client's is reported). Then: no candidate ->
       create (POST); one template policy and one candidate -> update (PUT of the
       full object; the plan shows the differing fields, ``old -> new`` for booleans
       and numbers; policies follow the template, so this is an explicit update
       kind); anything else fails closed, naming the policy ids.
    Client policies that match no template policy are reported and left alone.

Stale guards, at apply:
    * ``policy_hash`` (this policy's id-free, client-renamed rendering) and
      ``template_hash`` (all copied template policies) re-derived from the live
      template: "template changed: create a new plan".
    * ``planned_action``: apply only does what the plan showed; ``pending`` may
      become create or no change, anything else differing is refused ("client
      changed: create a new plan"). A plan that said create never PUTs.
    * update: ``client_policy_id`` and ``client_policy_hash`` (the client policy as
      read at plan time) must still match.

Dependencies: the client repo, CI definition and groups may not exist at plan time
(earlier onboarding steps create them). They are referenced by NAME; a dry-run
``check`` returns ``core.plans.Pending``; at apply a still-missing one fails the step.

REST (Azure DevOps 7.1, see ``.superpowers/sdd/phase-5/rest-reference.md``):
    * read  ``GET {core}/git/policy/configurations?repositoryId&refName`` (vso.code)
    * create ``POST {core}/policy/configurations`` (Policy Configurations - Create)
    * update ``PUT {core}/policy/configurations/{id}``, full object (- Update)
    * ``GET {core}/build/definitions/{id}`` and ``?name=`` (vso.build)
    * ``GET {vssps}/identities?identityIds=`` (reviewer names; LIVE CHECK) and
      ``?subjectDescriptors=`` (group descriptor -> identity id)
    * ``GET {vssps}/graph/descriptors/{projectId}``, ``GET {vssps}/graph/groups``
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from ...core.ado import GRAPH_API_VERSION, AdoError, seg
from ...core.guard import TARGET_PARAM, guard_not_template, guard_step, guard_target
from ...core.naming import client_name, is_template_token, mentions_template, swap_template
from ...core.plans import Pending, Plan, PlanStore, Step, StepSet, new_plan, pending_note
from ...core.redact import scrub
from ...core.settings import Settings
from .service import _applies

__all__ = ["KINDS", "KIND", "PERMISSION", "BRANCH", "REQUIRED_PARAMS", "BUILD_TYPE",
           "REQUIRED_REVIEWERS_TYPE", "plan_policy_apply", "steps_policy_apply", "collect_policy_apply",
           "PolicyEnsurer", "registry"]

KIND = "ensure_branch_policy"
KINDS: Tuple[str, ...] = (KIND,)
PERMISSION = "Git repositories: Edit policies"
BRANCH = "main"
REF_NAME = f"refs/heads/{BRANCH}"
ROUTE = "local"
ROUTE_REASON = "pipeline route arrives in Phase 7"
MAX_SUMMARY = 300

BUILD_TYPE = "0609b952-1397-4640-95ec-e00a01b2c241"
REQUIRED_REVIEWERS_TYPE = "fd2167ab-b0be-447a-8ec8-39368250530e"
_TYPE_NAMES = {
    "fa4e907d-c16b-4a4c-9dfa-4906e5d171dd": "Minimum number of reviewers",
    REQUIRED_REVIEWERS_TYPE: "Required reviewers",
    "fa4e907d-c16b-4a4c-9dfa-4916e5d171ab": "Require a merge strategy",
    BUILD_TYPE: "Build",
}
# Remapped settings keys; everything else in settings is copied verbatim.
_BUILD_KEY = "buildDefinitionId"
_REVIEWERS_KEY = "requiredReviewerIds"
_SCOPE_KEY = "scope"
_TARGET_KEYS = ("org", "project", "repo_template")
REQUIRED_PARAMS: Tuple[str, ...] = (
    "client", TARGET_PARAM, *_TARGET_KEYS, "repo_name", "ref_name", "template_repo_id",
    "template_policy_id", "policy_type", "policy_hash", "template_hash", "planned_action")
STALE = "template changed: create a new plan"
CLIENT_CHANGED = "client changed: create a new plan"
# Settings that are display labels: renamed with swap_template when the template code is a token.
_LABEL_KEYS = ("displayName",)
# Planned action -> live actions apply accepts (anything else: CLIENT_CHANGED).
_ALLOWED_LIVE = {"create": ("create",), "update": ("update",), "pending": ("create", "unchanged")}


# ------------------------------------------------------------------ helpers
def _hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _summary(text: str) -> str:
    return scrub(text, cap=MAX_SUMMARY)


def _lower(v: Any) -> Any:
    return v.lower() if isinstance(v, str) else v


def _strip_project(display: str) -> str:
    """``[Project]\\Name`` -> ``Name``."""
    m = re.match(r"^\[[^\]]*\]\\(.*)$", display or "")
    return m.group(1) if m else (display or "")


def _graph(extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    return {**(extra or {}), "api-version": GRAPH_API_VERSION}  # Graph REST is preview at 7.1


def _type_id(cfg: Mapping[str, Any]) -> str:
    return str((cfg.get("type") or {}).get("id") or "").lower()


def _type_name(cfg: Mapping[str, Any]) -> str:
    t = cfg.get("type") or {}
    return t.get("displayName") or _TYPE_NAMES.get(_type_id(cfg)) or t.get("id") or "unknown"


def _template_mentions(value: Any, code: str) -> bool:
    if isinstance(value, str):
        return mentions_template(value, code)
    if isinstance(value, Mapping):
        return any(_template_mentions(k, code) or _template_mentions(v, code) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_template_mentions(v, code) for v in value)
    return False


# ---------------------------------------------------------- normalisation
# Settings keys Azure DevOps may add on its own to a stored policy (per policy type),
# with the default value it adds. A key listed here that only the CLIENT policy has,
# and that holds one of the default values, is ignored when comparing; anything
# else that only the client has is a difference (the update removes it).
# LIVE CHECK: confirm this list on PHR-ZZTEST (POST a copy, read it back, diff keys).
SERVER_DEFAULT_KEYS: Dict[str, frozenset] = {
    "fa4e907d-c16b-4a4c-9dfa-4906e5d171dd": frozenset({   # Minimum number of reviewers
        "blockLastPusherVote", "requireVoteOnLastIteration", "requireVoteOnEachIteration",
        "resetRejectionsOnSourcePush", "allowDownvotes"}),
}
_DEFAULT_VALUES = (None, False, 0, [], "")


def _norm_value(v: Any) -> Any:
    if isinstance(v, Mapping):
        return {k: _norm_value(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_norm_value(x) for x in v]
    return v


def _norm_scope(scope: Any) -> List[Tuple[Any, Any, Any]]:
    out = []
    for s in scope or []:
        if isinstance(s, Mapping):
            out.append((_lower(s.get("repositoryId")), _lower(s.get("refName")),
                        _lower(s.get("matchKind"))))
    return sorted(out, key=lambda t: json.dumps(t, default=str))


def _comparable(cfg: Mapping[str, Any], desired_keys: Optional[Any] = None) -> Dict[str, Any]:
    """The part of a policy configuration that matters, in a comparable form. With
    ``desired_keys`` (for a CLIENT policy compared with a desired one), a
    ``SERVER_DEFAULT_KEYS`` key that the desired policy lacks and that holds a
    default value is dropped; every other key stays."""
    settings = dict(cfg.get("settings") or {})
    if desired_keys is not None:
        ignorable = SERVER_DEFAULT_KEYS.get(_type_id(cfg), frozenset())
        settings = {k: v for k, v in settings.items()
                    if k in desired_keys or k not in ignorable or v not in _DEFAULT_VALUES}
    scope = _norm_scope(settings.pop(_SCOPE_KEY, None))
    if isinstance(settings.get(_REVIEWERS_KEY), list):
        settings[_REVIEWERS_KEY] = sorted(str(x).lower() for x in settings[_REVIEWERS_KEY])
    return {"type": _type_id(cfg), "isEnabled": bool(cfg.get("isEnabled")),
            "isBlocking": bool(cfg.get("isBlocking")), "scope": scope,
            "settings": _norm_value(settings)}


def _desired_keys(desired: Mapping[str, Any]) -> set:
    return set((desired.get("settings") or {}).keys())


def _matches(current: Mapping[str, Any], desired: Mapping[str, Any]) -> bool:
    return _comparable(current, _desired_keys(desired)) == _comparable(desired)


def _identity_key(cfg: Mapping[str, Any]) -> Tuple[Any, ...]:
    """Type + scope; build validation adds ``buildDefinitionId``; required reviewers
    add ``filenamePatterns`` and the (remapped) reviewer set, so a client policy with
    other reviewers or paths is never rewritten into the template's."""
    c = _comparable(cfg)
    s = c["settings"]
    if c["type"] == BUILD_TYPE:
        extra: Any = s.get(_BUILD_KEY)
    elif c["type"] == REQUIRED_REVIEWERS_TYPE:
        extra = [s.get("filenamePatterns"), s.get(_REVIEWERS_KEY)]
    else:
        extra = None
    return (c["type"], json.dumps(c["scope"], default=str), json.dumps(extra, sort_keys=True, default=str))


def _shown(v: Any) -> Optional[str]:
    """A value safe to show in a plan: booleans, numbers and null only (never text)."""
    if v is None or isinstance(v, (bool, int, float)):
        return json.dumps(v)
    return None


_ABSENT = object()


def _changes(current: Mapping[str, Any], desired: Mapping[str, Any]) -> List[str]:
    """What differs, by field name; ``old -> new`` for boolean, numeric and null values
    only (never text); a key on one side only shows as ``(absent)``."""
    a, b = _comparable(current, _desired_keys(desired)), _comparable(desired)

    def item(name: str, x: Any, y: Any) -> str:
        sx = "(absent)" if x is _ABSENT else _shown(x)
        sy = "(absent)" if y is _ABSENT else _shown(y)
        return f"{name}: {sx} -> {sy}" if sx is not None and sy is not None else name

    out = [item(k, a[k], b[k]) for k in ("isEnabled", "isBlocking") if a[k] != b[k]]
    if a["scope"] != b["scope"]:
        out.append("settings.scope")
    sa, sb = a["settings"], b["settings"]
    for k in sorted(set(sa) | set(sb)):
        x, y = sa.get(k, _ABSENT), sb.get(k, _ABSENT)
        if x is _ABSENT or y is _ABSENT or x != y:
            out.append(item(f"settings.{k}", x, y))
    return out


def _client_hash(cfg: Mapping[str, Any]) -> str:
    """The client policy as read at plan time (id + normalised body): the update stale check."""
    return _hash({"id": cfg.get("id"), "body": _comparable(cfg)})


# ----------------------------------------------------------- the template
@dataclass
class _TplPolicy:
    """One template policy, id-free and client-renamed (``spec``) plus how to render it."""
    id: Any
    type_id: str
    type_name: str
    is_enabled: bool
    is_blocking: bool
    settings: Dict[str, Any]              # verbatim minus scope / build / reviewers
    scope: List[Dict[str, Any]]           # [{refName, matchKind}] (+ any other scope keys)
    build: Optional[Dict[str, Any]] = None        # {"client_ci": name} | {"keep": id}
    reviewers: Optional[List[Dict[str, Any]]] = None  # [{"group": name} | {"keep": id}]
    warnings: List[str] = field(default_factory=list)
    error: str = ""                       # set: this policy is not planned (fail closed)

    @property
    def spec(self) -> Dict[str, Any]:
        return {"type": self.type_id, "isEnabled": self.is_enabled, "isBlocking": self.is_blocking,
                "settings": self.settings, "scope": self.scope, "build": self.build,
                "reviewers": self.reviewers, "error": self.error}

    @property
    def hash(self) -> str:
        return _hash(self.spec)

    @property
    def label(self) -> str:
        extra = ""
        if self.build and "client_ci" in self.build:
            extra = f" ({self.build['client_ci']})"
        elif self.build:
            extra = f" (definition {self.build['keep']})"
        return f"{self.type_name}{extra}"

    def needs(self) -> List[Tuple[str, str]]:
        out: List[Tuple[str, str]] = []
        if self.build and "client_ci" in self.build:
            out.append(("ci", self.build["client_ci"]))
        for r in self.reviewers or []:
            if "group" in r:
                out.append(("group", r["group"]))
        return out


@dataclass
class _Template:
    repo_id: str
    policies: List[_TplPolicy]
    skipped: List[Dict[str, Any]]
    warnings: List[str]

    @property
    def hash(self) -> str:
        return _hash(sorted((p.spec for p in self.policies), key=lambda s: json.dumps(s, sort_keys=True)))

    def by_id(self, policy_id: Any) -> Optional[_TplPolicy]:
        return next((p for p in self.policies if str(p.id) == str(policy_id)), None)


def _get_repo(ado: Any, name: str) -> Optional[Dict[str, Any]]:
    try:
        repo = ado.get_json(f"{ado.core}/git/repositories/{seg(name)}")
    except AdoError as e:
        if e.status == 404:
            return None
        raise
    return repo if repo.get("id") else None


def _read_policies(ado: Any, repo_id: str) -> List[Dict[str, Any]]:
    configs = ado.get_paged(f"{ado.core}/git/policy/configurations",
                            {"repositoryId": repo_id, "refName": REF_NAME})
    return [c for c in configs if isinstance(c, dict) and _applies(c, repo_id, REF_NAME)]


def _identities_by_id(ado: Any, ids: List[str]) -> Dict[str, Dict[str, Any]]:
    """Identity records for ``ids`` (Identities - Read Identities, ``identityIds=``).
    LIVE CHECK: the response shape for group identities."""
    if not ids:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    body = ado.get_json(f"{ado.vssps}/identities",
                        {"identityIds": ",".join(ids), "queryMembership": "None"})
    for ident in body.get("value") or []:
        if isinstance(ident, dict) and ident.get("id"):
            out[str(ident["id"]).lower()] = ident
    return out


def _build_ref(ado: Any, settings: Settings, tpl_repo_id: str, client: str,
               def_id: Any, label: str) -> Tuple[Dict[str, Any], List[str]]:
    try:
        d = ado.get_json(f"{ado.core}/build/definitions/{seg(def_id)}")
    except AdoError as e:
        if e.status != 404:
            raise
        return {"keep": def_id}, [f"{label}: build definition {def_id} was not found; its id is kept as-is"]
    dname = str(d.get("name") or "")
    if is_template_token(dname, settings.repo_template):
        return {"client_ci": swap_template(dname, settings.repo_template, client)}, []
    near = ([f"{label}: not treated as the template's: {dname}"]
            if mentions_template(dname, settings.repo_template) else [])
    repo_id = str(((d.get("repository") or {}).get("id")) or "").lower()
    if repo_id and repo_id == str(tpl_repo_id).lower():
        raise ValueError(f"{label}: build definition {dname!r} ({def_id}) builds the template repo but "
                         "its name does not contain the template code, so the client CI cannot be "
                         "named; nothing was planned")
    return {"keep": def_id}, near + [f"{label}: build validation keeps the shared build definition "
                                     f"{dname or def_id!r} ({def_id})"]


def _reviewer_refs(settings: Settings, client: str, ids: List[Any],
                   idents: Mapping[str, Mapping[str, Any]],
                   label: str) -> Tuple[List[Dict[str, Any]], List[str], str]:
    """(refs, warnings, error). Fails closed (error set) when a reviewer id cannot be
    read completely, or when a kept reviewer's name mentions the template code
    without being a template token (a near miss nobody decided about)."""
    refs: List[Dict[str, Any]] = []
    kept: List[str] = []
    warnings: List[str] = []
    errors: List[str] = []
    for rid in ids:
        ident = idents.get(str(rid).lower())
        display = _strip_project(str((ident or {}).get("providerDisplayName")
                                     or (ident or {}).get("customDisplayName") or ""))
        if ident is None or not isinstance(ident.get("isContainer"), bool) or not display:
            errors.append(f"required reviewer {rid} could not be resolved (identity, group flag or name "
                          "missing)")
            continue
        if ident["isContainer"] and is_template_token(display, settings.repo_template):
            refs.append({"group": swap_template(display, settings.repo_template, client)})
            continue
        if mentions_template(display, settings.repo_template):
            warnings.append(f"{label}: not treated as the template's: {display}")
            errors.append(f"required reviewer {display!r} mentions the template code but is not the "
                          "template's; rename it or remove it from the template policy")
            continue
        refs.append({"keep": rid})
        kept.append(display)
    if kept:
        warnings.append(f"{label}: required reviewers kept as-is (shared groups or users): {', '.join(kept)}")
    error = f"{label} not planned: " + "; ".join(errors) if errors else ""
    return refs, warnings, error


def _load_template(ado: Any, settings: Settings, client: str) -> _Template:
    """Read and render the template policies for ``client``. Reads only."""
    tname = settings.repo_template
    repo = _get_repo(ado, tname)
    if repo is None:
        raise ValueError(f"repo template {tname!r} not found")
    tpl_repo_id = str(repo["id"])
    configs = _read_policies(ado, tpl_repo_id)
    skipped: List[Dict[str, Any]] = []
    kept: List[Dict[str, Any]] = []
    for c in configs:
        entry = {"id": c.get("id"), "type": _type_name(c)}
        scope = (c.get("settings") or {}).get(_SCOPE_KEY) or []
        if c.get("isDeleted"):
            skipped.append({**entry, "reason": "deleted"})
        elif c.get("isEnterpriseManaged"):
            skipped.append({**entry, "reason": "enterprise-managed, not copied"})
        elif not scope or not all(isinstance(s, Mapping) and s.get("repositoryId") is not None
                                  and str(s["repositoryId"]).lower() == tpl_repo_id.lower() for s in scope):
            skipped.append({**entry, "reason": "inherited, not copied (project-wide or cross-repo scope)"})
        else:
            kept.append(c)
    reviewer_ids = sorted({str(r) for c in kept if _type_id(c) == REQUIRED_REVIEWERS_TYPE
                           for r in ((c.get("settings") or {}).get(_REVIEWERS_KEY) or [])})
    idents = _identities_by_id(ado, reviewer_ids)
    policies: List[_TplPolicy] = []
    for c in kept:
        s = dict(c.get("settings") or {})
        scope = [{k: v for k, v in sc.items() if k != "repositoryId"} for sc in s.pop(_SCOPE_KEY)]
        tp = _TplPolicy(id=c.get("id"), type_id=_type_id(c), type_name=_type_name(c),
                        is_enabled=bool(c.get("isEnabled")), is_blocking=bool(c.get("isBlocking")),
                        settings={}, scope=scope)
        label = f"{tp.type_name} policy {tp.id}"
        if _BUILD_KEY in s and s[_BUILD_KEY] is not None:
            tp.build, w = _build_ref(ado, settings, tpl_repo_id, client, s.pop(_BUILD_KEY), label)
            tp.warnings += w
        if isinstance(s.get(_REVIEWERS_KEY), list):
            tp.reviewers, w, tp.error = _reviewer_refs(settings, client, s.pop(_REVIEWERS_KEY), idents, label)
            tp.warnings += w
        for k in _LABEL_KEYS:
            if isinstance(s.get(k), str) and is_template_token(s[k], settings.repo_template):
                s[k] = swap_template(s[k], settings.repo_template, client)
        mentioned = sorted(k for k, v in s.items() if _template_mentions(v, settings.repo_template))
        if mentioned:
            tp.warnings.append(f"{label}: setting(s) {', '.join(mentioned)} mention the template code; "
                               "kept as-is")
        tp.settings = s
        policies.append(tp)
    policies.sort(key=lambda p: (p.type_id, json.dumps(p.spec, sort_keys=True, default=str), str(p.id)))
    return _Template(tpl_repo_id, policies, skipped, [w for p in policies for w in p.warnings])


# ------------------------------------------------------- client resolution
@dataclass
class _Deps:
    repo_id: Optional[str] = None
    ci: Dict[str, Optional[int]] = field(default_factory=dict)
    groups: Dict[str, Optional[str]] = field(default_factory=dict)

    def missing(self, repo_name: str, tp: _TplPolicy) -> List[str]:
        out = [] if self.repo_id else [f"repo {repo_name}"]
        for kind, name in tp.needs():
            if kind == "ci" and self.ci.get(name) is None:
                out.append(f"CI definition {name}")
            if kind == "group" and self.groups.get(name) is None:
                out.append(f"group {name}")
        return out


def _find_ci(ado: Any, name: str, repo_id: Optional[str]) -> Optional[int]:
    """Id of the client CI definition named ``name``; None when it does not exist yet
    (or the client repo does not, so it cannot be checked). Raises ValueError when it
    does not build the client repo (``repository.id``, read from the full definition)."""
    found = ado.get_paged(f"{ado.core}/build/definitions", {"name": name})
    matches = [d for d in found if isinstance(d, dict) and str(d.get("name", "")).lower() == name.lower()]
    if len(matches) > 1:
        raise ValueError(f"{len(matches)} CI build definitions are named {name}; fix that first")
    if not matches or not repo_id:
        return None
    full = ado.get_json(f"{ado.core}/build/definitions/{seg(matches[0].get('id'))}")
    built = str(((full.get("repository") or {}).get("id")) or "").lower()
    if built != str(repo_id).lower():
        raise ValueError(f"CI definition {name} ({full.get('id')}) does not build the client repo; "
                         "fix it first (build validation would run the wrong pipeline)")
    return full.get("id")


def _find_groups(ado: Any, names: List[str]) -> Dict[str, Optional[str]]:
    """Identity id of each project group by display name (None when it does not exist)."""
    out: Dict[str, Optional[str]] = {n: None for n in names}
    if not names:
        return out
    proj = ado.get_json(f"{ado.org_api}/projects/{seg(ado.project)}")
    project_id = proj.get("id")
    if not project_id:
        raise ValueError(f"Project {ado.project} not found")
    scope = ado.get_json(f"{ado.vssps}/graph/descriptors/{seg(project_id)}", _graph()).get("value")
    if not scope:
        raise ValueError("Could not resolve the security scope of the project")
    groups = ado.get_paged(f"{ado.vssps}/graph/groups", _graph({"scopeDescriptor": scope}))
    for name in names:
        hits = [g for g in groups if isinstance(g, dict)
                and (str(g.get("displayName") or "").lower() == name.lower()
                     or _strip_project(str(g.get("principalName") or "")).lower() == name.lower())]
        descs = sorted({g.get("descriptor") for g in hits if g.get("descriptor")})
        if len(descs) > 1:
            raise ValueError(f"{len(descs)} groups are named {name!r}; fix that first")
        if not descs:
            continue
        ids = ado.get_json(f"{ado.vssps}/identities",
                           {"subjectDescriptors": descs[0], "queryMembership": "None"}).get("value") or []
        ids = [i for i in ids if isinstance(i, dict) and i.get("id")]
        if len(ids) != 1:
            raise ValueError(f"could not resolve the identity of group {name!r} (found {len(ids)})")
        out[name] = str(ids[0]["id"])
    return out


def _resolve(ado: Any, repo_name: str, tpl: _Template) -> _Deps:
    repo = _get_repo(ado, repo_name)
    deps = _Deps(repo_id=str(repo["id"]) if repo else None)
    needs = [n for p in tpl.policies for n in p.needs()]
    for name in sorted({n for k, n in needs if k == "ci"}):
        deps.ci[name] = _find_ci(ado, name, deps.repo_id)
    deps.groups = _find_groups(ado, sorted({n for k, n in needs if k == "group"}))
    return deps


def _desired(tp: _TplPolicy, deps: _Deps) -> Dict[str, Any]:
    """The full client policy body (all dependencies resolved)."""
    settings = json.loads(json.dumps(tp.settings))
    settings[_SCOPE_KEY] = [{"repositoryId": deps.repo_id, **sc} for sc in tp.scope]
    if tp.build is not None:
        settings[_BUILD_KEY] = deps.ci[tp.build["client_ci"]] if "client_ci" in tp.build else tp.build["keep"]
    if tp.reviewers is not None:
        settings[_REVIEWERS_KEY] = [deps.groups[r["group"]] if "group" in r else r["keep"]
                                    for r in tp.reviewers]
    return {"isEnabled": tp.is_enabled, "isBlocking": tp.is_blocking, "type": {"id": tp.type_id},
            "settings": settings}


# ---------------------------------------------------------------- matching
@dataclass
class _Outcome:
    action: str                       # unchanged | create | update | pending | ambiguous
    desired: Optional[Dict[str, Any]] = None
    current: Optional[Dict[str, Any]] = None
    changes: List[str] = field(default_factory=list)
    needs: List[str] = field(default_factory=list)
    error: str = ""


def _candidate(c: Mapping[str, Any], repo_id: str) -> bool:
    """A client policy that this plan may claim: live, not enterprise-managed, and
    every scope entry on the client repo."""
    scope = (c.get("settings") or {}).get(_SCOPE_KEY) or []
    return (not c.get("isDeleted") and not c.get("isEnterpriseManaged") and bool(scope)
            and all(isinstance(s, Mapping) and str(s.get("repositoryId") or "").lower() == str(repo_id).lower()
                    for s in scope))


def _match(tpl: _Template, deps: _Deps, repo_name: str,
           client_policies: List[Dict[str, Any]]) -> Tuple[Dict[str, _Outcome], List[Dict[str, Any]]]:
    """One outcome per template policy id (matched over the whole set) and the
    client policies no template policy claimed."""
    outcomes: Dict[str, _Outcome] = {}
    desired: Dict[str, Dict[str, Any]] = {}
    for tp in tpl.policies:
        miss = deps.missing(repo_name, tp)
        if tp.error:
            outcomes[str(tp.id)] = _Outcome("error", error=tp.error)
        elif miss:
            outcomes[str(tp.id)] = _Outcome("pending", needs=miss)
        else:
            desired[str(tp.id)] = _desired(tp, deps)
    cands = [c for c in client_policies if deps.repo_id and _candidate(c, deps.repo_id)]
    free = list(range(len(cands)))
    # 1. exact matches
    for tid, body in desired.items():
        hit = next((i for i in free if _matches(cands[i], body)), None)
        if hit is not None:
            free.remove(hit)
            outcomes[tid] = _Outcome("unchanged", body, cands[hit])
    # 2. pair the rest by identity key
    left = [tid for tid in desired if tid not in outcomes]
    for key in dict.fromkeys(_identity_key(desired[t]) for t in left):
        ts = [t for t in left if _identity_key(desired[t]) == key]
        cs = [i for i in free if _identity_key(cands[i]) == key]
        if not cs:
            for t in ts:
                outcomes[t] = _Outcome("create", desired[t])
        elif len(ts) == 1 and len(cs) == 1:
            free.remove(cs[0])
            outcomes[ts[0]] = _Outcome("update", desired[ts[0]], cands[cs[0]],
                                       _changes(cands[cs[0]], desired[ts[0]]))
        elif ts:
            ids = ", ".join(str(cands[i].get("id")) for i in cs)
            tids = ", ".join(ts)
            for t in ts:
                outcomes[t] = _Outcome("ambiguous", desired[t], error=(
                    f"template policies {tids} and client policies {ids} have the same type and scope "
                    "and cannot be paired; fix the client policies by hand, then plan again"))
    created = {(_comparable(o.desired)["type"], json.dumps(_comparable(o.desired)["scope"], default=str))
               for o in outcomes.values() if o.action == "create" and o.desired}
    extra = [{"id": cands[i].get("id"), "type": _type_name(cands[i]),
              "superseded": (_comparable(cands[i])["type"],
                             json.dumps(_comparable(cands[i])["scope"], default=str)) in created}
             for i in free]
    return outcomes, extra


# ----------------------------------------------------------------- plans
def _guard_or_value_error(settings: Settings, name: str) -> None:
    try:
        guard_target(settings, name)
    except PermissionError as e:
        raise ValueError(str(e)) from None


def _step_summary(name: str, tp: _TplPolicy, oc: _Outcome) -> str:
    where = f"{tp.label} on {name} {REF_NAME}"
    if oc.action == "create":
        return _summary(f"create branch policy {where}")
    if oc.action == "update":
        n = len(oc.changes)
        return _summary(f"update branch policy {where}: {n} change{'s' if n != 1 else ''} "
                        f"({', '.join(oc.changes)})")
    return _summary(f"ensure branch policy {where}" + pending_note(
        f"needs {', '.join(oc.needs)} (created by an earlier step); create or no change is decided at "
        "apply, an existing different policy needs a new plan"))


@dataclass
class _Built:
    steps: List[Step]
    unchanged: List[str]
    pending: Dict[str, List[str]]
    skipped: List[Dict[str, Any]]
    extra: List[Dict[str, Any]]
    warnings: List[str]
    step_errors: Dict[str, List[str]] = field(default_factory=dict)


def _build(ado: Any, settings: Settings, client: str) -> _Built:
    name = client_name(client)
    _guard_or_value_error(settings, name)
    try:
        tpl = _load_template(ado, settings, name)
        deps = _resolve(ado, name, tpl)
        current = _read_policies(ado, deps.repo_id) if deps.repo_id else []
    except AdoError as e:
        raise ValueError(f"{name}: {scrub(str(e))}") from None
    outcomes, extra = _match(tpl, deps, name, current)
    errors = [oc.error for oc in outcomes.values() if oc.action == "ambiguous"]
    if errors:
        raise ValueError(f"{name}: " + "; ".join(dict.fromkeys(errors)) + "; nothing was planned")
    base = {"client": name, TARGET_PARAM: name, "org": settings.org, "project": settings.project,
            "repo_template": settings.repo_template, "repo_name": name, "ref_name": REF_NAME,
            "template_repo_id": tpl.repo_id, "template_hash": tpl.hash}
    steps: List[Step] = []
    unchanged: List[str] = []
    pending: Dict[str, List[str]] = {}
    step_errors: Dict[str, List[str]] = {}
    for tp in tpl.policies:
        oc = outcomes[str(tp.id)]
        if oc.action == "unchanged":
            unchanged.append(tp.label)
            continue
        if oc.action == "error":
            step_errors.setdefault(f"{tp.label} (template policy {tp.id})", []).append(scrub(oc.error))
            continue
        params: Dict[str, Any] = {**base, "template_policy_id": tp.id, "policy_type": tp.type_id,
                                  "policy_name": tp.type_name, "policy_hash": tp.hash,
                                  "planned_action": oc.action}
        if oc.changes:
            params["changes"] = oc.changes
        if oc.action == "update":
            params["client_policy_id"] = (oc.current or {}).get("id")
            params["client_policy_hash"] = _client_hash(oc.current or {})
        if oc.needs:
            params["pending"] = oc.needs
            pending[str(len(steps) + 1)] = oc.needs
        steps.append(Step(id=str(len(steps) + 1), kind=KIND, target=name,
                          summary=_step_summary(name, tp, oc), permission=PERMISSION, params=params))
    for e in (e for e in extra if e["superseded"]):
        tpl.warnings.append(f"{name}: {e['type']} policy {e['id']} looks like the previous template "
                            "version of a policy this plan creates (other reviewers or paths); it is "
                            "left alone, remove it by hand if it is no longer wanted")
    if extra:
        tpl.warnings.append(f"{name} has {len(extra)} branch polic{'ies' if len(extra) != 1 else 'y'} on "
                            f"{BRANCH} that the template does not have; left alone: "
                            + ", ".join(f"{e['type']} {e['id']}" for e in extra))
    return _Built(steps, unchanged, pending, tpl.skipped, extra, tpl.warnings, step_errors)


def steps_policy_apply(ado: Any, settings: Settings, client: str) -> List[Step]:
    """The ``ensure_branch_policy`` steps for ``client`` (for Phase 6 composition).
    Reads only. Raises ValueError for the write guard, a missing template or an
    unpairable client policy."""
    return _build(ado, settings, client).steps


def collect_policy_apply(ado: Any, settings: Settings, client: str, *, first_id: int = 1) -> StepSet:
    """The branch-policy steps still to do for ``client``. ``_build`` already leaves out
    policies that match (their labels go in ``unchanged``); a step needing a repo, CI or
    group an earlier step creates is ``pending: needs ...``, the rest ``would_change``.
    Template policies that could not be planned (``step_errors``) raise ValueError, so an
    incomplete onboarding is never mistaken for a complete one; skipped template policies
    (deleted, enterprise-managed, inherited) are named in ``warnings``. Ids start at
    ``first_id``."""
    b = _build(ado, settings, client)
    name = client_name(client)
    if b.step_errors:
        raise ValueError(f"{name}: branch policies not planned: " + "; ".join(
            f"{label}: {scrub(e)}" for label, errs in b.step_errors.items() for e in errs))
    out = StepSet([], [scrub(w) for w in b.warnings], unchanged=[f"{name}: {u}" for u in b.unchanged])
    out.warnings.extend(scrub(f"template policy {sk['type']} ({sk['id']}) not copied: {sk['reason']}")
                        for sk in b.skipped)
    for s in b.steps:
        needs = s.params.get("pending")
        s.id = str(first_id + len(out.steps))
        out.states[s.id] = f"pending: needs {', '.join(needs)}" if needs else "would_change"
        out.steps.append(s)
    return out


def plan_policy_apply(ado: Any, settings: Settings, client: str) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to make the client's ``main`` branch policies follow the repo template's.
    Reads only; saves the plan under ``settings.plans_dir``."""
    b = _build(ado, settings, client)
    name = client_name(client)
    plan = new_plan(f"Branch policies apply: {name}", b.steps, route=ROUTE, route_reason=ROUTE_REASON)
    PlanStore(settings.plans_dir).save(plan)
    result = {
        "plan_id": plan.id,
        "title": plan.title,
        "steps": [{"id": s.id, "kind": s.kind, "target": s.target, "summary": s.summary,
                   **({"changes": s.params["changes"]} if s.params.get("changes") else {}),
                   **({"pending": s.params["pending"]} if s.params.get("pending") else {})}
                  for s in b.steps],
        "warnings": {name: [scrub(w) for w in b.warnings]} if b.warnings else {},
        "unchanged": [f"{name}: {u}" for u in b.unchanged],
        "skipped": b.skipped,
        "step_errors": b.step_errors,
        "route": ROUTE,
    }
    return plan, result


# ---------------------------------------------------------------- ensurer
class PolicyEnsurer:
    """``core.plans.Ensurer`` for ``ensure_branch_policy``."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def _verify(self, step: Step) -> None:
        guard_step(step, self.settings)   # fail closed in check too: never read for a guarded target
        p = step.params
        missing = [k for k in REQUIRED_PARAMS if p.get(k) is None]
        if missing:
            raise ValueError(f"plan step {step.id} is missing {missing}; create a new plan")
        if p["client"] != step.target or p[TARGET_PARAM] != step.target or p["repo_name"] != step.target:
            raise ValueError(f"step params name {p['client']!r} / target {p[TARGET_PARAM]!r} / repo "
                             f"{p['repo_name']!r}, not {step.target}")
        if p["ref_name"] != REF_NAME:
            raise ValueError(f"plan step {step.id} targets {p['ref_name']!r}, not {REF_NAME}")
        s = self.settings
        now = {"org": s.org, "project": s.project, "repo_template": s.repo_template}
        diff = [f"{k} {p[k]!r} (now {now[k]!r})" for k in _TARGET_KEYS if p[k] != now[k]]
        if diff:
            raise ValueError("plan was made for a different target: " + ", ".join(diff)
                             + "; create a new plan with the current settings")

    def _evaluate(self, step: Step, ado: Any) -> Tuple[_Template, _TplPolicy, _Outcome]:
        tpl = _load_template(ado, self.settings, step.target)
        tp = tpl.by_id(step.params["template_policy_id"])
        if tp is None:
            raise ValueError(f"template policy {step.params['template_policy_id']} is gone; {STALE}")
        deps = _resolve(ado, step.target, tpl)
        current = _read_policies(ado, deps.repo_id) if deps.repo_id else []
        outcomes, _extra = _match(tpl, deps, step.target, current)
        return tpl, tp, outcomes[str(tp.id)]

    def check(self, step: Step, ado: Any):
        """Truthy when the client policy already matches. Reads only; a dependency
        that does not exist yet is ``Pending`` (dry run: pending; apply: failed), never
        an error."""
        self._verify(step)
        _tpl, _tp, oc = self._evaluate(step, ado)
        if oc.action in ("ambiguous", "error"):
            raise ValueError(oc.error)
        if oc.action == "pending":
            return Pending(f"needs {', '.join(oc.needs)} (created by an earlier step)")
        return oc.action == "unchanged"

    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        """Re-check guard, target and staleness, then POST (create) or PUT (update)."""
        guard_step(step, self.settings)
        self._verify(step)
        tpl, tp, oc = self._evaluate(step, ado)
        p = step.params
        if tp.hash != p["policy_hash"] or tpl.hash != p["template_hash"] \
                or tpl.repo_id.lower() != str(p["template_repo_id"]).lower():
            raise ValueError(f"{step.target}: {STALE}")
        if oc.action == "pending":
            raise ValueError(f"{step.target}: pending: needs {', '.join(oc.needs)} "
                             "(created by an earlier step); nothing was written")
        if oc.action in ("ambiguous", "error"):
            raise ValueError(oc.error)
        planned = p["planned_action"]
        if oc.action != planned and oc.action not in _ALLOWED_LIVE.get(planned, ()):
            raise ValueError(f"{step.target}: the plan said {planned}, Azure DevOps now needs "
                             f"{oc.action}; {CLIENT_CHANGED}")
        if oc.action == "unchanged":
            return {"id": (oc.current or {}).get("id"), "action": "unchanged"}
        if oc.action == "update" and (
                p.get("client_policy_hash") != _client_hash(oc.current or {})
                or str(p.get("client_policy_id")) != str((oc.current or {}).get("id"))):
            raise ValueError(f"{step.target}: {CLIENT_CHANGED}")
        body = oc.desired or {}
        scope_repos = {str(sc.get("repositoryId")).lower() for sc in body["settings"][_SCOPE_KEY]}
        if scope_repos == {tpl.repo_id.lower()} or tpl.repo_id.lower() in scope_repos:
            raise ValueError(f"{step.target}: the rendered policy is scoped to the template repo; "
                             "nothing was written")
        # defence in depth: the policy is scoped to this repo; never a template repo
        guard_not_template(self.settings, p["repo_name"])
        if oc.action == "create":
            res = ado.post_json(f"{ado.core}/policy/configurations", body)
            return {"id": res.get("id"), "revision": res.get("revision"), "action": "created"}
        pid = (oc.current or {}).get("id")
        if pid is None:
            raise ValueError(f"{step.target}: the client policy to update has no id")
        res = ado.put_json(f"{ado.core}/policy/configurations/{seg(pid)}", {**body, "id": pid})
        return {"id": res.get("id"), "revision": res.get("revision"), "action": "updated",
                "changes": oc.changes}


def registry(settings: Settings) -> Dict[str, PolicyEnsurer]:
    return {KIND: PolicyEnsurer(settings)}
