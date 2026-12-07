"""CI pipeline plans and ensurers (Phase 5 Task 2, ADR-0018): ``ci_plan_create``.

The client CI build definition is a clone of the TEMPLATE CI definition: the one
build definition named like the repo template (``settings.repo_template``, e.g.
``PHR-ABC``, the same naming ``ci_show`` uses) whose repository is the template repo.

Step kinds (in this order):

1. ``ensure_build_folder``: the client folder (the template's ``path`` with the
   template code swapped, e.g. ``\\PHR-ABC`` -> ``\\PHR-RIL``) exists. Folders - Create
   (PUT, 7.1-preview.2) only when Folders - List does not show it.
2. ``ensure_ci_definition``: the client definition ``PHR-<CODE>`` exists in that
   folder. Created (POST) as a clone of the template: ``name``/``path`` swapped, the
   repository pointed at the client repo (resolved BY NAME at apply), process (YAML
   path), queue, triggers, tags, options, retention and the rest kept verbatim,
   non-secret variables copied, secret variables created EMPTY (``isSecret`` with a
   null value), read-only fields stripped. An existing definition in the client
   folder is never overwritten: the step is unchanged and any drift from the
   template rendering is reported.
3. ``ensure_pipelines_repo_permission``: the client definition (resolved BY NAME at
   apply) is authorized to check out ``PHR-Pipelines`` (pipelinePermissions PATCH).

Every target is PRODUCTION: plan builders only read; writes happen only in
``CiEnsurer.apply`` (the combined registry wraps it with the write guard, and the
ensurer guards again). Plans store inputs, the template definition id and revision
and a hash of the id-free client rendering (``render_hash``), never a body or a
secret value. At apply the template is re-read and re-rendered; a different id,
revision or hash refuses the step ("template changed: create a new plan").

REST (learn.microsoft.com, azure-devops-rest-7.1; see .superpowers/sdd/phase-5/rest-reference.md):

* Definitions - List/Get: ``GET {core}/build/definitions?name=`` / ``.../definitions/{id}`` (7.1).
* Definitions - Create: ``POST {core}/build/definitions`` (7.1). Which fields must be
  stripped is NOT DOCUMENTED (LIVE CHECK); ``process.yamlFilename`` is NOT DOCUMENTED
  (read from the live template, fail closed when absent).
* Folders - List: ``GET {core}/build/folders/{path}?api-version=7.1-preview.2``
  (build/folders/list). UNVERIFIED: whether the path is matched exactly or as a
  prefix (we filter exactly, case-insensitively) and how the backslash path segment
  must be encoded (we send it %-encoded) (LIVE CHECK).
* Folders - Create: ``PUT {core}/build/folders?path={path}&api-version=7.1-preview.2``,
  body Folder ``{"path"}`` (build/folders/create).
* Pipeline Permissions - Update: ``PATCH {core}/pipelines/pipelinePermissions/repository/
  {projectId}.{repoId}?api-version=7.1-preview.1``, body ``{"pipelines": [{"id", "authorized"}]}``.
  The ``repository`` resource type and id format are NOT DOCUMENTED (LIVE CHECK); the
  read code (``service._authorized_for_pipelines_repo``) uses the same URL for GET.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from ...core.ado import PIPELINE_PERMISSIONS_API_VERSION, AdoError, seg
from ...core.guard import TARGET_PARAM, guard_not_template, guard_step, guard_target
from ...core.naming import client_code, client_name, is_template_token, mentions_template, swap_template
from ...core.plans import Pending, Plan, PlanStore, Step, StepSet, new_plan, pending_note
from ...core.redact import scrub
from ...core.settings import Settings
from .service import PIPELINES_REPO, _authorized_for_pipelines_repo

__all__ = ["KINDS", "FOLDER", "DEFINITION", "REPO_PERMISSION", "REQUIRED_PARAMS", "READ_ONLY_FIELDS",
           "FOLDERS_API_VERSION", "TEMPLATE_CHANGED", "render_hash", "steps_ci_create",
           "collect_ci_create", "plan_ci_create", "CiEnsurer", "registry"]

KINDS: Tuple[str, ...] = ("ensure_build_folder", "ensure_ci_definition", "ensure_pipelines_repo_permission")
FOLDER, DEFINITION, REPO_PERMISSION = KINDS

FOLDERS_API_VERSION = "7.1-preview.2"
ROUTE = "local"
ROUTE_REASON = "pipeline route arrives in Phase 7"
MAX_SUMMARY = 300
TEMPLATE_CHANGED = "template changed: create a new plan"

PERMISSIONS = {
    FOLDER: "Build: Edit build pipeline (create folder)",
    DEFINITION: "Build: Edit build pipeline",
    REPO_PERMISSION: f"Pipelines: manage pipeline permissions of the {PIPELINES_REPO} repository",
}

# Fields of a build definition GET that a create must not send (rest-reference.md §2).
READ_ONLY_FIELDS = ("id", "revision", "_links", "url", "uri", "authoredBy", "createdDate",
                    "latestBuild", "latestCompletedBuild", "metrics", "draftOf", "drafts",
                    "queueStatus", "project")
# Repository fields kept from the template besides type/defaultBranch (plain flags).
_REPO_KEEP = ("type", "defaultBranch", "clean", "checkoutSubmodules")

_BASE_KEYS = ("client", TARGET_PARAM, "org", "project", "repo_template")
_TARGET_KEYS = ("org", "project", "repo_template")
_STALE_KEYS = ("folder_path", "template_definition_id", "template_revision", "render_hash")
REQUIRED_PARAMS: Dict[str, Tuple[str, ...]] = {
    FOLDER: (*_BASE_KEYS, *_STALE_KEYS),
    DEFINITION: (*_BASE_KEYS, *_STALE_KEYS, "ci_definition_name", "repo_name", "repo_url_field"),
    REPO_PERMISSION: (*_BASE_KEYS, "folder_path", "ci_definition_name", "pipelines_repo"),
}


# ------------------------------------------------------------------- helpers
def _summary(text: str) -> str:
    return scrub(text, cap=MAX_SUMMARY)


def _norm_path(path: Any) -> str:
    """Folder path for comparison: leading ``\\``, no trailing ``\\`` (except root), lower case."""
    p = str(path or "").replace("/", "\\").strip()
    if not p.startswith("\\"):
        p = "\\" + p
    if len(p) > 1:
        p = p.rstrip("\\") or "\\"
    return p.lower()


def _same_path(a: Any, b: Any) -> bool:
    return _norm_path(a) == _norm_path(b)


def _defs_url(ado: Any) -> str:
    return f"{ado.core}/build/definitions"


def _find_by_name(ado: Any, name: str) -> List[Dict[str, Any]]:
    """Build definitions named exactly ``name`` (case-insensitive), as ``show_ci`` finds them."""
    found = ado.get_paged(_defs_url(ado), {"name": name})
    return [d for d in found if isinstance(d, dict) and str(d.get("name", "")).lower() == name.lower()]


def _get_definition(ado: Any, def_id: Any, what: str) -> Dict[str, Any]:
    try:
        return ado.get_json(f"{_defs_url(ado)}/{seg(def_id)}")
    except AdoError as e:
        if e.status == 404:
            raise ValueError(f"{what} (id {def_id}) not found") from None
        raise


def _get_repo(ado: Any, name: str) -> Optional[Dict[str, Any]]:
    """Git repository by name, or None when it does not exist (404)."""
    try:
        return ado.get_json(f"{ado.core}/git/repositories/{seg(name)}")
    except AdoError as e:
        if e.status == 404:
            return None
        raise


def _pending_repo(repo: str) -> str:
    return f"needs repo {repo} (created by an earlier step)"


def _pending_definition(name: str, folder: str) -> str:
    return f"needs CI definition {name} in {folder} (created by an earlier step)"


def _guard_or_value_error(settings: Settings, name: str) -> None:
    try:
        guard_target(settings, name)
    except PermissionError as e:
        raise ValueError(str(e)) from None


# ----------------------------------------------------------------- template
def _load_template(ado: Any, settings: Settings) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """(template CI definition, template repo). Exactly one build definition named
    like the repo template, whose repository is the template repo; else ValueError."""
    tname = client_name(settings.repo_template)
    matches = _find_by_name(ado, tname)
    if not matches:
        raise ValueError(f"template CI build definition {tname} not found: expected exactly one build "
                         f"definition named {tname} whose repository is {tname}")
    if len(matches) > 1:
        listing = ", ".join(f"{d.get('id')} ({d.get('path', '')})" for d in matches)
        raise ValueError(f"{len(matches)} CI build definitions are named {tname}: {listing}; the template "
                         "must be exactly one, so nothing was planned")
    defn = _get_definition(ado, matches[0].get("id"), f"template CI build definition {tname}")
    repo = defn.get("repository") or {}
    if str(repo.get("name") or "").lower() != tname.lower():
        raise ValueError(f"template CI build definition {tname} (id {defn.get('id')}) uses repository "
                         f"{repo.get('name')!r}, not the template repo {tname}")
    tpl_repo = _get_repo(ado, tname)
    if tpl_repo is None:
        raise ValueError(f"template repo {tname} not found")
    if repo.get("id") != tpl_repo.get("id"):
        raise ValueError(f"template CI build definition {tname} points at repository id {repo.get('id')!r}, "
                         f"not the template repo's id {tpl_repo.get('id')!r}")
    return defn, tpl_repo


_URL_FIELDS = ("remoteUrl", "url", "webUrl")
_USERINFO_RE = re.compile(r"^(https?://)[^/@]*@", re.I)
_LEGACY_HOST_RE = re.compile(r"^(https?://)([A-Za-z0-9-]+)\.visualstudio\.com/", re.I)


def _norm_url(url: Any) -> str:
    """URL for comparison: lower case, no user info (``org@``), no trailing ``/``, the
    legacy ``https://{org}.visualstudio.com/`` host as ``https://dev.azure.com/{org}/``."""
    u = str(url or "").strip().lower()
    u = _USERINFO_RE.sub(r"\1", u)
    u = _LEGACY_HOST_RE.sub(lambda m: f"{m.group(1)}dev.azure.com/{m.group(2)}/", u)
    return u.rstrip("/")


def _url_field(defn: Mapping[str, Any], tpl_repo: Mapping[str, Any]) -> str:
    """Which GitRepository field (``remoteUrl``, ``url`` or ``webUrl``) the template
    definition's ``repository.url`` holds; the same field of the client repo is used at
    apply. An exact match (case-insensitive) wins over a normalised one (``_norm_url``)."""
    raw = str((defn.get("repository") or {}).get("url") or "").strip()
    if raw:
        exact = raw.rstrip("/").lower()
        for f in _URL_FIELDS:
            if tpl_repo.get(f) and str(tpl_repo[f]).strip().rstrip("/").lower() == exact:
                return f
        want = _norm_url(raw)
        for f in _URL_FIELDS:
            if tpl_repo.get(f) and _norm_url(tpl_repo[f]) == want:
                return f
    raise ValueError("the template CI definition's repository.url matches none of the template repo's "
                     "remoteUrl, url or webUrl; cannot tell which client repo URL to use, nothing was planned")


@dataclass
class _TemplateRefs:
    """What identifies the template repo; none of it may appear in a client body."""
    repo_ids: List[str]
    urls: List[str]        # normalised (``_norm_url``)
    markers: List[str]     # raw and normalised strings, for the rest of the body


def _template_refs(defn: Mapping[str, Any], tpl_repo: Mapping[str, Any]) -> _TemplateRefs:
    drepo = defn.get("repository") or {}
    ids = sorted({str(x).lower() for x in (tpl_repo.get("id"), drepo.get("id")) if x})
    raw_urls = [u for u in [*(tpl_repo.get(f) for f in _URL_FIELDS), drepo.get("url")] if u]
    urls = sorted({_norm_url(u) for u in raw_urls})
    markers = sorted({*ids, *urls, *(str(u).strip().rstrip("/").lower() for u in raw_urls)})
    return _TemplateRefs(repo_ids=ids, urls=urls, markers=markers)


def _template_leaks(body: Mapping[str, Any], refs: _TemplateRefs) -> List[str]:
    """Where ``body`` still references the template repo. ``repository.id``/``url`` are
    compared by equality; every other value by a boundary-aware match (the marker may not
    be followed by a letter, digit or ``-``, so ``.../_git/PHR-ABC-UK`` and ``PHR-ABCD``
    are not the template's ``.../_git/PHR-ABC``)."""
    out: List[str] = []
    repo = body.get("repository") or {}
    if repo.get("id") and str(repo["id"]).lower() in refs.repo_ids:
        out.append("repository.id")
    if repo.get("url") and _norm_url(repo["url"]) in refs.urls:
        out.append("repository.url")
    rest = {k: v for k, v in body.items() if k != "repository"}
    rest["repository"] = {k: v for k, v in repo.items() if k not in ("id", "url")}
    text = json.dumps(rest, default=str).lower()
    for m in refs.markers:
        if re.search(re.escape(m) + r"(?![a-z0-9-])", text):
            out.append(f"a value equal to the template repo's {'id' if m in refs.repo_ids else 'url'}")
    return sorted(set(out))


def _variables(variables: Any) -> Tuple[Dict[str, Any], List[str]]:
    """(client variables, secret variable names): non-secret ones copied verbatim,
    secret ones as ``{"isSecret": true, "value": null}`` (+ ``allowOverride``)."""
    out: Dict[str, Any] = {}
    secret_names: List[str] = []
    for vname, v in (variables or {}).items() if isinstance(variables, Mapping) else []:
        v = v if isinstance(v, Mapping) else {}
        if v.get("isSecret"):
            entry: Dict[str, Any] = {"isSecret": True, "value": None}
            if "allowOverride" in v:
                entry["allowOverride"] = v["allowOverride"]
            out[vname] = entry
            secret_names.append(vname)
        else:
            out[vname] = copy.deepcopy(dict(v))
    return out, sorted(secret_names, key=str.lower)


def render_hash(body: Mapping[str, Any]) -> str:
    """sha256 of the id-free client rendering (sorted keys). It holds no secret value:
    secret variables are rendered with a null value."""
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")).hexdigest()


@dataclass
class _Rendered:
    body: Dict[str, Any]                 # id-free: repository has no id/url yet
    name: str
    folder: str
    yaml: str
    repo_url_field: str
    template_id: Any
    template_revision: Any
    refs: _TemplateRefs
    secret_names: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def hash(self) -> str:
        return render_hash(self.body)


def _render(defn: Mapping[str, Any], tpl_repo: Mapping[str, Any], settings: Settings,
            client: str) -> _Rendered:
    """The client clone of the template definition, without ids. ``swap_template``
    touches only ``name`` and ``path``; nothing else (YAML path, variable values) is
    rewritten. Raises ValueError (fail closed) when it cannot be rendered safely."""
    name = client_name(client)
    tcode = settings.repo_template
    tname = client_name(tcode)
    warnings: List[str] = []
    body = {k: copy.deepcopy(v) for k, v in defn.items() if k not in READ_ONLY_FIELDS}

    new_name = swap_template(str(defn.get("name") or ""), tcode, name)
    if new_name.lower() != name.lower():
        raise ValueError(f"template CI definition name {defn.get('name')!r} renders as {new_name!r}, not "
                         f"{name}; ci_show finds a client's CI definition by its client name")
    body["name"] = name

    path = str(defn.get("path") or "\\")
    folder = swap_template(path, tcode, name)
    if _same_path(folder, path):
        raise ValueError(f"the template CI definition's folder {path!r} does not contain the template code "
                         f"{client_code(tcode)}; the client folder cannot be derived, nothing was planned")
    body["path"] = folder

    process = defn.get("process")
    yaml = process.get("yamlFilename") if isinstance(process, Mapping) else None
    if not isinstance(yaml, str) or not yaml.strip():
        raise ValueError(f"the template CI definition {tname} has no process.yamlFilename (not a YAML "
                         "pipeline, or the field is missing); nothing was planned")

    src_repo = defn.get("repository") or {}
    repo: Dict[str, Any] = {"name": name}
    for k in _REPO_KEEP:
        if k in src_repo:
            repo[k] = copy.deepcopy(src_repo[k])
    body["repository"] = repo
    props = src_repo.get("properties")
    if isinstance(props, Mapping) and props:
        warnings.append(f"repository.properties of {tname} are not copied ({', '.join(sorted(props))}); "
                        "Azure DevOps fills them for the client repo")

    variables, secret_names = _variables(defn.get("variables"))
    if "variables" in defn:
        body["variables"] = variables
    for s in secret_names:
        warnings.append(f"secret variable {s} is created EMPTY: set its value in Azure DevOps")
    for vname, v in variables.items():
        value = str(v.get("value") or "")
        if v.get("isSecret") or not mentions_template(value, tcode):
            continue
        if is_template_token(value, tcode):
            warnings.append(f"variable {vname} value mentions the template code {client_code(tcode)}; "
                            "copied unchanged")
        else:
            warnings.append(f"not treated as the template's: variable {vname} (value copied unchanged)")
    for k in sorted(set(body) - {"name", "path", "repository", "variables"}):
        if mentions_template(json.dumps(body[k], default=str), tcode):
            warnings.append(f"{k} mentions the template code {client_code(tcode)}; copied unchanged")

    refs = _template_refs(defn, tpl_repo)
    leaked = _template_leaks(body, refs)
    if leaked:
        raise ValueError(f"the client rendering still references the template repo ({', '.join(leaked)}); "
                         "nothing was planned")
    return _Rendered(body=body, name=name, folder=folder, yaml=yaml, repo_url_field=_url_field(defn, tpl_repo),
                     template_id=defn.get("id"), template_revision=defn.get("revision"),
                     refs=refs, secret_names=secret_names, warnings=warnings)


def _comparable(d: Mapping[str, Any]) -> Dict[str, Any]:
    """A definition reduced like the rendering (for drift): read-only fields, repo ids
    and urls dropped; secret variable values nulled."""
    out = {k: copy.deepcopy(v) for k, v in d.items() if k not in READ_ONLY_FIELDS}
    src_repo = d.get("repository") or {}
    repo = {"name": str(src_repo.get("name") or "")}
    repo.update({k: src_repo[k] for k in _REPO_KEEP if k in src_repo})
    out["repository"] = repo
    if "variables" in d:
        out["variables"] = _variables(d.get("variables"))[0]
    return out


def _drift(existing: Mapping[str, Any], rendered: Mapping[str, Any]) -> List[str]:
    """Names (never values) of what differs between a live client definition and the
    template rendering."""
    a, b = _comparable(existing), _comparable(rendered)
    a["repository"]["name"] = a["repository"]["name"].lower()
    b["repository"]["name"] = b["repository"]["name"].lower()
    out: List[str] = []
    for k in sorted(set(a) | set(b)):
        x, y = a.get(k), b.get(k)
        if k == "path":
            if not _same_path(x, y):
                out.append("path")
            continue
        if x == y:
            continue
        if k == "variables" and isinstance(x, Mapping) and isinstance(y, Mapping):
            out += [f"variable {v}" for v in sorted(set(x) | set(y)) if x.get(v) != y.get(v)]
        else:
            out.append(k)
    return out


# ---------------------------------------------------------- client lookups
def _client_definition(ado: Any, name: str, folder: str) -> Optional[Dict[str, Any]]:
    """The client definition reference in ``folder``, or None. ValueError when the name
    is used only in another folder (a second one would break ``ci_show``) or twice."""
    matches = _find_by_name(ado, name)
    here = [d for d in matches if _same_path(d.get("path"), folder)]
    if len(here) > 1:
        raise ValueError(f"{len(here)} CI build definitions named {name} are in {folder}; fix this in "
                         "Azure DevOps first")
    if here:
        return here[0]
    if matches:
        listing = ", ".join(f"{d.get('id')} ({d.get('path', '')})" for d in matches)
        raise ValueError(f"a CI build definition named {name} already exists outside {folder}: {listing}; "
                         "nothing is created (a second one would make the name ambiguous)")
    return None


def _folder_exists(ado: Any, folder: str) -> bool:
    if _norm_path(folder) == "\\":
        return True
    try:
        found = ado.get_paged(f"{ado.core}/build/folders/{seg(folder)}", {"api-version": FOLDERS_API_VERSION})
    except AdoError as e:
        if e.status == 404:   # Folders - List: 404 means the folder does not exist
            return False
        raise
    return any(isinstance(f, dict) and _same_path(f.get("path"), folder) for f in found)


# ------------------------------------------------------------- step building
def _base_params(settings: Settings, name: str) -> Dict[str, Any]:
    return {"client": name, TARGET_PARAM: name, "org": settings.org, "project": settings.project,
            "repo_template": settings.repo_template}


def _build(ado: Any, settings: Settings, client: str) -> Tuple[List[Step], _Rendered]:
    name = client_name(client)
    _guard_or_value_error(settings, name)
    defn, tpl_repo = _load_template(ado, settings)
    r = _render(defn, tpl_repo, settings, name)
    tname = client_name(settings.repo_template)
    stale = {"folder_path": r.folder, "template_definition_id": r.template_id,
             "template_revision": r.template_revision, "render_hash": r.hash}
    n_vars = len(r.body.get("variables") or {})
    steps = [
        Step("1", FOLDER, name, _summary(f"ensure build folder {r.folder} exists"), PERMISSIONS[FOLDER],
             {**_base_params(settings, name), **stale}),
        Step("2", DEFINITION, name,
             _summary(f"create CI definition {name} in {r.folder} from {tname} (YAML {r.yaml}, repo {name}; "
                      f"{n_vars} variable(s), {len(r.secret_names)} secret(s) created EMPTY)"),
             PERMISSIONS[DEFINITION],
             {**_base_params(settings, name), **stale, "ci_definition_name": name, "repo_name": name,
              "repo_url_field": r.repo_url_field}),
        Step("3", REPO_PERMISSION, name, _summary(f"authorize {name} to check out {PIPELINES_REPO}"),
             PERMISSIONS[REPO_PERMISSION],
             {**_base_params(settings, name), "folder_path": r.folder, "ci_definition_name": name,
              "pipelines_repo": PIPELINES_REPO}),
    ]
    return steps, r


def steps_ci_create(ado: Any, settings: Settings, client: str) -> List[Step]:
    """Every step (folder, definition, PHR-Pipelines permission) for ``client``, ids
    "1".."3", whatever exists already (``check`` decides at run time). For Phase 6
    composition. Reads only; ValueError for the write guard or an unusable template."""
    return _build(ado, settings, client)[0]


def collect_ci_create(ado: Any, settings: Settings, client: str, *, first_id: int = 1) -> StepSet:
    """The CI steps still to do for ``client``, decided by ``CiEnsurer.check`` like
    ``plan_ci_create``: done steps are left out (detail in ``unchanged``), a step whose
    dependency is not there yet is kept as ``pending: needs ...`` (and carries the pending
    note in its summary), the rest are ``would_change``. Ids start at ``first_id``."""
    steps, r = _build(ado, settings, client)
    ensurer = CiEnsurer(settings)
    out = StepSet([], list(r.warnings))
    for s in steps:
        detail = ensurer.check(s, ado)
        state = "would_change"
        summary = s.summary
        if isinstance(detail, Pending):
            summary = _summary(s.summary + pending_note(detail))
            state = str(detail) if str(detail).startswith("pending:") else f"pending: {detail}"
        elif detail:
            text = detail if isinstance(detail, str) else "unchanged"
            out.unchanged.append(scrub(text))
            if s.kind == DEFINITION and "differs from the template" in text:
                out.warnings.append(text)
            continue
        sid = str(first_id + len(out.steps))
        out.states[sid] = state
        out.steps.append(Step(sid, s.kind, s.target, summary, s.permission, s.params))
    out.warnings = [scrub(w) for w in out.warnings]
    return out


def plan_ci_create(ado: Any, settings: Settings, client: str) -> Tuple[Plan, Dict[str, Any]]:
    """Plan the client CI definition from the template CI definition and save it.

    Reads only. Steps already done (``check`` true) are left out and listed in
    ``unchanged_steps``; when all are done the plan has no steps and ``unchanged``
    names the client. Steps whose dependency (client repo, client definition) does
    not exist yet stay in with "pending: needs ..." in their summary.
    """
    steps, r = _build(ado, settings, client)
    name = r.name
    ensurer = CiEnsurer(settings)
    keep: List[Step] = []
    done: List[Dict[str, str]] = []
    warnings = list(r.warnings)
    for s in steps:
        detail = ensurer.check(s, ado)
        if isinstance(detail, Pending):
            summary = _summary(s.summary + pending_note(detail))
            keep.append(Step(str(len(keep) + 1), s.kind, s.target, summary, s.permission, s.params))
            continue
        if detail:
            text = detail if isinstance(detail, str) else "unchanged"
            done.append({"kind": s.kind, "detail": scrub(text)})
            if s.kind == DEFINITION and "differs from the template" in text:
                warnings.append(scrub(text))
            continue
        keep.append(Step(str(len(keep) + 1), s.kind, s.target, s.summary, s.permission, s.params))
    plan = new_plan(f"CI create: {name}", keep, route=ROUTE, route_reason=ROUTE_REASON)
    PlanStore(settings.plans_dir).save(plan)
    result = {
        "plan_id": plan.id,
        "title": plan.title,
        "steps": [{"id": s.id, "kind": s.kind, "target": s.target, "summary": s.summary} for s in keep],
        "warnings": {name: [scrub(w) for w in warnings]} if warnings else {},
        "unchanged": [] if keep else [name],
        "unchanged_steps": done,
        "step_errors": {},
        "route": ROUTE,
    }
    return plan, result


# ------------------------------------------------------------------ ensurer
class CiEnsurer:
    """``core.plans.Ensurer`` for every kind in KINDS. ``check`` only reads."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def _verify(self, step: Step) -> None:
        p = step.params
        required = REQUIRED_PARAMS.get(step.kind)
        if required is None:
            raise ValueError(f"unknown CI step kind {step.kind!r}")
        missing = [k for k in required if p.get(k) is None]
        if missing:
            raise ValueError(f"plan step {step.id} is missing {missing}; create a new plan")
        if p["client"] != step.target or p[TARGET_PARAM] != step.target:
            raise ValueError(f"step params name {p['client']!r} / target {p[TARGET_PARAM]!r}, not {step.target}")
        for k in ("ci_definition_name", "repo_name"):
            if k in p and str(p[k]).lower() != step.target.lower():
                raise ValueError(f"step param {k} {p[k]!r} is not the client {step.target}; create a new plan")
        if "pipelines_repo" in p and p["pipelines_repo"] != PIPELINES_REPO:
            raise ValueError(f"step param pipelines_repo {p['pipelines_repo']!r} is not {PIPELINES_REPO}")
        s = self.settings
        now = {"org": s.org, "project": s.project, "repo_template": s.repo_template}
        diff = [f"{k} {p[k]!r} (now {now[k]!r})" for k in _TARGET_KEYS if p[k] != now[k]]
        if diff:
            raise ValueError("plan was made for a different target: " + ", ".join(diff)
                             + "; create a new plan with the current settings")

    def _fresh(self, step: Step, ado: Any) -> Tuple[_Rendered, Dict[str, Any]]:
        """Re-read and re-render the template; refuse when it changed since the plan."""
        p = step.params
        defn, tpl_repo = _load_template(ado, self.settings)
        r = _render(defn, tpl_repo, self.settings, step.target)
        reasons = []
        if r.template_id != p["template_definition_id"]:
            reasons.append(f"template definition id {p['template_definition_id']} -> {r.template_id}")
        if r.template_revision != p["template_revision"]:
            reasons.append(f"template revision {p['template_revision']} -> {r.template_revision}")
        if r.hash != p["render_hash"]:
            reasons.append("rendered definition differs")
        if not _same_path(r.folder, p["folder_path"]):
            reasons.append(f"folder {p['folder_path']} -> {r.folder}")
        if step.kind == DEFINITION and r.repo_url_field != p["repo_url_field"]:
            reasons.append(f"repository url field {p['repo_url_field']} -> {r.repo_url_field}")
        if reasons:
            raise ValueError(f"{TEMPLATE_CHANGED} ({'; '.join(reasons)})")
        return r, tpl_repo

    # ----------------------------------------------------------------- check
    def check(self, step: Step, ado: Any):
        """A detail string when nothing is left to do; ``Pending`` when a resource an
        earlier step creates (client repo, client definition) does not exist yet;
        False when the step would change something."""
        self._verify(step)
        p = step.params
        if step.kind == FOLDER:
            return f"build folder {p['folder_path']} exists" if _folder_exists(ado, p["folder_path"]) else False
        if step.kind == DEFINITION:
            ref = _client_definition(ado, p["ci_definition_name"], p["folder_path"])
            if ref is not None:
                return self._exists_detail(step, ado, ref)
            if _get_repo(ado, p["repo_name"]) is None:
                return Pending(_pending_repo(p["repo_name"]))
            return False
        ref = _client_definition(ado, p["ci_definition_name"], p["folder_path"])
        if ref is None:
            return Pending(_pending_definition(p["ci_definition_name"], p["folder_path"]))
        defn = _get_definition(ado, ref.get("id"), f"CI build definition {p['ci_definition_name']}")
        if _authorized_for_pipelines_repo(ado, defn).get("pipelines_repo_authorized") is True:
            return f"{p['ci_definition_name']} is authorized to use {PIPELINES_REPO}"
        return False

    def _existing_on_client_repo(self, step: Step, ado: Any, ref: Mapping[str, Any]) -> Dict[str, Any]:
        """The live existing client definition; ValueError when it builds another repo
        than the client repo (never reported as unchanged)."""
        p = step.params
        live = _get_definition(ado, ref.get("id"), f"CI build definition {p['ci_definition_name']}")
        lrepo = live.get("repository") or {}
        repo = _get_repo(ado, p["repo_name"])
        wrong = str(lrepo.get("name") or "").lower() != str(p["repo_name"]).lower()
        if repo is not None and lrepo.get("id") and str(lrepo["id"]).lower() != str(repo.get("id") or "").lower():
            wrong = True
        if wrong:
            raise ValueError(f"CI definition {p['ci_definition_name']} (id {ref.get('id')}) in {p['folder_path']} "
                             f"builds repository {lrepo.get('name')!r}, not {p['repo_name']}; fix it in Azure "
                             "DevOps first, nothing is changed")
        return live

    def _exists_detail(self, step: Step, ado: Any, ref: Mapping[str, Any]) -> str:
        p = step.params
        live = self._existing_on_client_repo(step, ado, ref)
        detail = (f"CI definition {p['ci_definition_name']} exists in {p['folder_path']} (id {ref.get('id')}); "
                  "not created by this apply")
        try:
            r, _ = self._fresh(step, ado)
            drift = _drift(live, r.body)
        except (ValueError, AdoError) as e:
            return f"{detail}; drift not checked: {scrub(str(e), cap=200)}"
        if drift:
            detail += f"; differs from the template rendering (not overwritten): {', '.join(drift)}"
        return detail

    # ----------------------------------------------------------------- apply
    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        guard_step(step, self.settings)
        self._verify(step)
        if step.kind == FOLDER:
            return self._apply_folder(step, ado)
        if step.kind == DEFINITION:
            return self._apply_definition(step, ado)
        return self._apply_permission(step, ado)

    def _apply_folder(self, step: Step, ado: Any) -> Dict[str, Any]:
        self._fresh(step, ado)
        folder = step.params["folder_path"]
        if _folder_exists(ado, folder):
            return {"path": folder, "created": False}
        guard_not_template(self.settings, step.target)
        for part in str(folder).replace("/", "\\").split("\\"):
            if part.strip():
                guard_not_template(self.settings, part)
        try:
            # Folders - Create: PUT {core}/build/folders?path={path}&api-version=7.1-preview.2
            ado.put_json(f"{ado.core}/build/folders", {"path": folder},
                         {"path": folder, "api-version": FOLDERS_API_VERSION})
        except AdoError as e:
            if e.status == 409 and _folder_exists(ado, folder):
                return {"path": folder, "created": False}
            raise
        return {"path": folder, "created": True}

    def _apply_definition(self, step: Step, ado: Any) -> Dict[str, Any]:
        p = step.params
        r, _ = self._fresh(step, ado)
        name = p["ci_definition_name"]
        if r.body.get("name") != step.target:
            raise ValueError(f"rendered definition is named {r.body.get('name')!r}, not {step.target}")
        ref = _client_definition(ado, name, p["folder_path"])
        if ref is not None:
            self._existing_on_client_repo(step, ado, ref)
            return {"id": ref.get("id"), "name": name, "created": False}
        repo = _get_repo(ado, p["repo_name"])
        if repo is None:
            raise ValueError("dependency missing: " + _pending_repo(p["repo_name"]) + "; it does not exist, nothing was written")
        url = repo.get(p["repo_url_field"])
        if not repo.get("id") or not url:
            raise ValueError(f"repo {p['repo_name']} has no id or {p['repo_url_field']}; nothing was written")
        body = copy.deepcopy(r.body)
        body["repository"].update(id=repo["id"], name=repo.get("name") or p["repo_name"], url=url)
        leaked = _template_leaks(body, r.refs)
        if leaked:
            raise ValueError(f"the client definition still references the template repo ({', '.join(leaked)}); "
                             "nothing was written")
        guard_not_template(self.settings, body["name"])
        guard_not_template(self.settings, body["repository"]["name"])
        # Definitions - Create: POST {core}/build/definitions?api-version=7.1 (not retried)
        res = ado.post_json(_defs_url(ado), body)
        if not res.get("id"):   # empty/204 body: look the new definition up by name
            res = _client_definition(ado, name, p["folder_path"]) or {}
            if not res.get("id"):
                raise ValueError(f"the create of {name} returned no id and {name} is not found in "
                                 f"{p['folder_path']}: created? verify in Azure DevOps before re-applying")
        return {"id": res.get("id"), "name": res.get("name") or name, "path": res.get("path") or p["folder_path"],
                "revision": res.get("revision"), "created": True,
                "variables_created_empty": list(r.secret_names)}

    def _apply_permission(self, step: Step, ado: Any) -> Dict[str, Any]:
        p = step.params
        name, folder = p["ci_definition_name"], p["folder_path"]
        ref = _client_definition(ado, name, folder)
        if ref is None:
            raise ValueError("dependency missing: " + _pending_definition(name, folder) + "; it does not exist, nothing was written")
        defn = _get_definition(ado, ref.get("id"), f"CI build definition {name}")
        if str(defn.get("name", "")).lower() != step.target.lower() or not _same_path(defn.get("path"), folder):
            raise ValueError(f"definition {ref.get('id')} is not {name} in {folder}; nothing was written")
        state = _authorized_for_pipelines_repo(ado, defn)
        if state.get("pipelines_repo_authorized") is True:
            return {"definition_id": defn.get("id"), "repository": PIPELINES_REPO, "authorized": True,
                    "changed": False}
        if state.get("pipelines_repo_authorized") is not False:
            note = str(state.get("note") or "")
            if "HTTP 403" in note:
                raise ValueError(f"cannot read {PIPELINES_REPO}'s pipeline permissions (HTTP 403): the PAT is "
                                 "missing a scope (likely Pipeline Resources: Use and manage, "
                                 "vso.pipelineresources_manage); nothing was written")
            raise ValueError(f"the current pipeline permissions of {PIPELINES_REPO} are unknown ({note}); "
                             "refusing to update them blind, nothing was written")
        project_id = (defn.get("project") or {}).get("id")
        repo = _get_repo(ado, PIPELINES_REPO)
        if not project_id or not repo or not repo.get("id"):
            raise ValueError(f"could not resolve the project id or the {PIPELINES_REPO} repo id; "
                             "nothing was written")
        url = f"{ado.core}/pipelines/pipelinePermissions/repository/{seg(f'{project_id}.{repo['id']}')}"
        guard_not_template(self.settings, defn.get("name"))
        res = ado.patch_json(url, {"pipelines": [{"id": defn.get("id"), "authorized": True}]},
                             {"api-version": PIPELINE_PERMISSIONS_API_VERSION})
        ok = (res.get("allPipelines") or {}).get("authorized") is True or any(
            isinstance(x, dict) and x.get("id") == defn.get("id") and x.get("authorized") is True
            for x in res.get("pipelines") or [])
        if not ok and "pipelines" not in res and "allPipelines" not in res:
            # empty/204 body: read the permissions back
            ok = _authorized_for_pipelines_repo(ado, defn).get("pipelines_repo_authorized") is True
        if not ok:
            raise ValueError(f"the permission update returned without authorizing {name}; check "
                             f"{PIPELINES_REPO}'s pipeline permissions in Azure DevOps")
        return {"definition_id": defn.get("id"), "repository": PIPELINES_REPO, "authorized": True,
                "changed": True}


def registry(settings: Settings) -> Dict[str, CiEnsurer]:
    ensurer = CiEnsurer(settings)
    return {kind: ensurer for kind in KINDS}
