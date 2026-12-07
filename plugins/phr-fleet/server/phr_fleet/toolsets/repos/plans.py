"""Repos plans and ensurers: create a client repo and seed it from the repo template.

PRODUCTION Azure DevOps. Plan builders only read; writes happen only in
``RepoEnsurer.apply`` (the combined registry runs the shared write guard first, and
the ensurer guards again).

Kinds (both carry ``target`` == ``repo_name`` == ``Step.target``, plus ``org``,
``project`` and ``repo_template``, checked against the settings at apply):

* ``ensure_repo``: create ``PHR-<CODE>`` in the project if it does not exist. An
  existing repo is left alone (unchanged).
* ``ensure_repo_seed``: if the client repo has NO refs (branches or tags), push the
  repo template's default branch tree (as-is, nothing rewritten, every file
  base64encoded) as ONE initial commit on the same branch name. A repo with any ref
  is unchanged ("repo already has commits; not seeded"). Refs are re-read right
  before the POST; the returned treeId must equal the template's (unless executable
  bits were lost). Extra params: ``template_branch``, ``template_commit``, ``template_hash``
  (sha256 of ``{branch, commit}``), ``file_count``, ``total_bytes``. At apply the tip
  is re-read (a moved tip: "template changed: create a new plan") and the tree is read
  at the stored commit (``versionType=commit``); each blob's git sha1 is verified.

REST (Azure DevOps REST 7.1, learn.microsoft.com, see
``.superpowers/sdd/phase-5/rest-reference.md``):

* Repositories - Get   ``GET  {core}/git/repositories/{name}``
* Repositories - Create ``POST {core}/git/repositories`` ``{"name", "project": {"id"}}``
* Projects - Get       ``GET  {org_api}/projects/{project}`` (project id for the create)
* Refs - List          ``GET  .../refs?filter=heads/...`` (filter is a PREFIX match)
* Items - List         ``GET  .../items?scopePath=/&recursionLevel=Full&versionDescriptor...``
* Commits - Get        ``GET  .../commits/{commitId}`` -> ``treeId`` (LIVE CHECK)
* Trees - Get          ``GET  .../trees/{treeId}?recursive=true`` -> ``treeEntries[].size``
* Blobs - Get          ``GET  .../blobs/{sha}?$format=octetstream`` (binary-safe)
* Pushes - Create      ``POST .../pushes`` with ``oldObjectId`` all zeros (initial commit)

NOT DOCUMENTED (fail closed, LIVE CHECK): what refs/commits return for an empty repo
(no ``heads/`` ref = empty); the commit's ``treeId`` as the Trees - Get key; Pushes
size limits (plan-time limits below are our own, conservative).
"""
from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

import requests

from ...core.ado import AdoError, seg
from ...core.guard import TARGET_PARAM, guard_not_template, guard_step, guard_target
from ...core.naming import client_code, client_name, mentions_template
from ...core.plans import Pending, Plan, PlanStore, Step, StepSet, new_plan
from ...core.redact import scrub
from ...core.settings import Settings

__all__ = ["KINDS", "ENSURE_REPO", "ENSURE_REPO_SEED", "MAX_TOTAL_BYTES", "MAX_FILES",
           "MAX_FILE_BYTES", "MAX_BODY_BYTES", "SCAN_MAX_FILE_BYTES", "SCAN_MAX_FILES", "ZERO_OBJECT_ID",
           "NOT_EMPTY", "REQUIRED_PARAMS", "template_hash", "estimated_body_bytes", "is_text", "plan_repo_create",
           "steps_repo_create", "collect_repo_create", "RepoEnsurer", "registry"]

KINDS: Tuple[str, ...] = ("ensure_repo", "ensure_repo_seed")
ENSURE_REPO, ENSURE_REPO_SEED = KINDS

# Plan-time limits (our own: the Pushes page documents none; Azure Repos asks for
# files <= 100 MB and repos <= 5 GB). One push carries every file, base64 grows
# binary content by a third, and AdoClient times out after 60 s.
MAX_TOTAL_BYTES = 50 * 1024 * 1024
MAX_FILES = 2000
MAX_FILE_BYTES = 25 * 1024 * 1024
# Content scan for the template code at plan time (ADR-0018: list every file whose
# path or content mentions it). It reads every file within the seed limits above, so
# it is complete for any template the seed accepts; "content scan limited" can only
# appear if these are lowered.
SCAN_MAX_FILE_BYTES = MAX_FILE_BYTES
SCAN_MAX_FILES = MAX_FILES
# Every file is sent base64encoded (the only byte-exact documented form), so the JSON
# push body is about 4/3 of the content plus per-file overhead. Refused above this,
# at plan time (estimate) and at apply (the real body).
MAX_BODY_BYTES = 70 * 1024 * 1024
PER_FILE_OVERHEAD = 120   # bytes of JSON around each file's content, plus its path

ZERO_OBJECT_ID = "0" * 40
HEADS = "refs/heads/"
LFS_POINTER_PREFIX = b"version https://git-lfs.github.com/spec/"
SYMLINK_MODE = "120000"
SUBMODULE_MODE = "160000"
EXEC_MODE = "100755"

PERMISSION_REPO = "Git Repositories: Create repository (project level)"
PERMISSION_SEED = "Git Repositories: Contribute and Create branch (on the client repo)"
ROUTE = "local"
ROUTE_REASON = "pipeline route arrives in Phase 7"
MAX_SUMMARY = 300

EXISTS_DETAIL = "repo exists; not created by this apply"
SEEDED_DETAIL = "repo already has commits; not seeded"
NOT_EMPTY = "repo is no longer empty; not seeded"
STALE_MESSAGE = "template changed: create a new plan"

_TARGET_KEYS = ("org", "project", "repo_template")
_BASE_KEYS = (TARGET_PARAM, "repo_name", *_TARGET_KEYS)
REQUIRED_PARAMS: Dict[str, Tuple[str, ...]] = {
    ENSURE_REPO: _BASE_KEYS,
    ENSURE_REPO_SEED: (*_BASE_KEYS, "template_branch", "template_commit", "template_hash"),
}


# ------------------------------------------------------------------ helpers
def _pending(name: str) -> Pending:
    return Pending(f"pending: needs repo {name} (created by an earlier step)")


def template_hash(branch: str, commit: str) -> str:
    """sha256 hex of the template's ``{branch, commit}`` (the stale-check key)."""
    data = json.dumps({"branch": branch, "commit": commit}, sort_keys=True)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def is_text(data: bytes) -> bool:
    """Valid UTF-8 with no NUL byte counts as text. Used only by the plan-time content
    scan; every file is PUSHED base64encoded."""
    if b"\x00" in data:
        return False
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _git_blob_sha1(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


def _repo_url(ado: Any, repo: Any) -> str:
    return f"{ado.core}/git/repositories/{seg(repo)}"


def _get_repo(ado: Any, name: str) -> Optional[Dict[str, Any]]:
    """The repo by name, or None on 404 (other errors propagate)."""
    try:
        return ado.get_json(_repo_url(ado, name))
    except AdoError as e:
        if e.status == 404:
            return None
        raise


def _heads(ado: Any, repo_id: str, prefix: str = "heads/") -> List[Dict[str, Any]]:
    refs = ado.get_paged(f"{_repo_url(ado, repo_id)}/refs", {"filter": prefix})
    return [r for r in refs if isinstance(r, dict) and str(r.get("name", "")).startswith(HEADS)]


def _any_refs(ado: Any, repo_id: str) -> List[Dict[str, Any]]:
    """Every ref of the repo (branches, tags, anything): no filter. Empty = an empty repo
    (LIVE CHECK: what an empty repo returns)."""
    refs = ado.get_paged(f"{_repo_url(ado, repo_id)}/refs")
    return [r for r in refs if isinstance(r, dict) and r.get("name")]


def _may_have_pushed(name: str, why: str) -> ValueError:
    return ValueError(f"push to {name} did not complete cleanly ({why}); the push may have been "
                      f"applied: check repo {name} before re-planning")


def _summary(text: str) -> str:
    return scrub(text, cap=MAX_SUMMARY)


def _mb(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MB"


@dataclass
class _Entry:
    path: str          # "/src/a.txt" (Pushes item.path form)
    object_id: str
    size: int


@dataclass
class _Template:
    repo_id: str
    branch: str        # refs/heads/<name>
    commit: str
    tree_id: str
    files: List[_Entry] = field(default_factory=list)
    exec_paths: List[str] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(f.size for f in self.files)

    @property
    def hash(self) -> str:
        return template_hash(self.branch, self.commit)


def _template_tip(ado: Any, settings: Settings) -> Tuple[str, str, str]:
    """(repo id, default branch ref, tip commit id) of the repo template. ValueError on problems."""
    tpl_name = settings.repo_template
    repo = _get_repo(ado, tpl_name)
    if repo is None:
        raise ValueError(f"repo template {tpl_name!r} not found")
    branch = repo.get("defaultBranch")
    if not isinstance(branch, str) or not branch.startswith(HEADS) or len(branch) <= len(HEADS):
        raise ValueError(f"repo template {tpl_name} has no default branch (empty repo?); nothing to seed from")
    # filter is a prefix match (heads/main also returns heads/main-old): pick the exact ref.
    matches = [r for r in _heads(ado, repo["id"], branch[len("refs/"):]) if r.get("name") == branch]
    if len(matches) != 1 or not isinstance(matches[0].get("objectId"), str):
        raise ValueError(f"repo template {tpl_name}: default branch {branch} not found among its refs")
    return repo["id"], branch, matches[0]["objectId"]


def _read_tree(ado: Any, settings: Settings, repo_id: str, branch: str, commit: str) -> _Template:
    """The template tree at ``commit`` (versionType=commit). Refuses submodules and
    symlinks; enforces the limits. ValueError on any problem."""
    tpl_name = settings.repo_template
    base = _repo_url(ado, repo_id)
    items = ado.get_paged(f"{base}/items", {
        "scopePath": "/", "recursionLevel": "Full",
        "versionDescriptor.version": commit, "versionDescriptor.versionType": "commit"})
    c = ado.get_json(f"{base}/commits/{seg(commit)}")
    tree_id = c.get("treeId")
    if not isinstance(tree_id, str) or not tree_id:
        raise ValueError(f"repo template {tpl_name}: commit {commit} has no treeId; cannot list sizes")
    tree = ado.get_json(f"{base}/trees/{seg(tree_id)}", {"recursive": "true"})
    sizes: Dict[str, int] = {}
    tree_blobs: Dict[str, str] = {}
    problems: List[str] = []
    exec_paths: List[str] = []
    for t in tree.get("treeEntries") or []:
        if not isinstance(t, dict):
            continue
        mode, rel = str(t.get("mode") or ""), str(t.get("relativePath") or "?")
        if mode == SYMLINK_MODE:
            problems.append(f"symlink /{rel.lstrip('/')}")
        elif mode == SUBMODULE_MODE or t.get("gitObjectType") == "commit":
            problems.append(f"submodule /{rel.lstrip('/')}")
        elif mode == EXEC_MODE:
            exec_paths.append("/" + rel.lstrip("/"))
        if t.get("gitObjectType") == "blob":
            tree_blobs["/" + rel.lstrip("/")] = str(t.get("objectId") or "")
            if isinstance(t.get("size"), int):
                sizes[str(t.get("objectId"))] = t["size"]
    files: List[_Entry] = []
    for it in items:
        if not isinstance(it, dict) or it.get("isFolder") or it.get("gitObjectType") == "tree":
            continue
        path = str(it.get("path") or "")
        kind = it.get("gitObjectType")
        if kind == "commit":
            problems.append(f"submodule {path}")
            continue
        if it.get("isSymLink"):
            problems.append(f"symlink {path}")
            continue
        if kind != "blob":
            problems.append(f"unsupported object {kind!r} at {path}")
            continue
        oid = str(it.get("objectId") or "")
        if oid not in sizes:
            problems.append(f"no size for {path}")
            continue
        files.append(_Entry(path=path, object_id=oid, size=sizes[oid]))
    if problems:
        uniq = sorted(set(problems))
        raise ValueError(f"repo template {tpl_name} cannot be copied by a push (symlinks and submodules "
                         f"are not supported): {'; '.join(uniq[:20])}"
                         + (f" (+{len(uniq) - 20} more)" if len(uniq) > 20 else ""))
    item_blobs = {f.path: f.object_id for f in files}
    if item_blobs != tree_blobs:
        only_items = sorted(set(item_blobs) - set(tree_blobs))
        only_tree = sorted(set(tree_blobs) - set(item_blobs))
        differ = sorted(p for p in set(item_blobs) & set(tree_blobs) if item_blobs[p] != tree_blobs[p])
        raise ValueError(f"repo template {tpl_name}: Items and Trees disagree at {commit[:8]} (only in "
                         f"Items: {only_items[:5]}, only in the tree: {only_tree[:5]}, different objects: "
                         f"{differ[:5]}); refusing to seed an incomplete copy")
    files.sort(key=lambda f: f.path)
    t = _Template(repo_id=repo_id, branch=branch, commit=commit, tree_id=tree_id, files=files,
                  exec_paths=sorted(set(exec_paths)))
    _check_limits(tpl_name, t)
    return t


def _check_limits(tpl_name: str, t: _Template) -> None:
    if not t.files:
        raise ValueError(f"repo template {tpl_name} branch {t.branch} has no files; nothing to seed")
    if len(t.files) > MAX_FILES:
        raise ValueError(f"repo template {tpl_name} has {len(t.files)} files, above the limit of "
                         f"{MAX_FILES} for one initial push; seed this repo another way")
    big = [f for f in t.files if f.size > MAX_FILE_BYTES]
    if big:
        listed = ", ".join(f"{f.path} ({_mb(f.size)})" for f in big[:10])
        raise ValueError(f"repo template {tpl_name}: file(s) above the {_mb(MAX_FILE_BYTES)} per-file "
                         f"limit: {listed}; seed this repo another way")
    if t.total_bytes > MAX_TOTAL_BYTES:
        raise ValueError(f"repo template {tpl_name} holds {_mb(t.total_bytes)}, above the "
                         f"{_mb(MAX_TOTAL_BYTES)} limit for one initial push; seed this repo another way")
    body = estimated_body_bytes(t.files)
    if body > MAX_BODY_BYTES:
        raise ValueError(f"repo template {tpl_name}: the base64 push body would be about {_mb(body)}, "
                         f"above the {_mb(MAX_BODY_BYTES)} limit; seed this repo another way")


def estimated_body_bytes(files: List[_Entry]) -> int:
    """Upper estimate of the JSON push body: base64 content + path + per-file overhead."""
    return sum(4 * ((f.size + 2) // 3) + len(f.path.encode("utf-8")) + PER_FILE_OVERHEAD for f in files) + 1024


def _blob(ado: Any, repo_id: str, f: _Entry, max_bytes: int) -> bytes:
    data = ado.get_bytes(f"{_repo_url(ado, repo_id)}/blobs/{seg(f.object_id)}",
                         {"$format": "octetstream"}, max_bytes=max_bytes)
    if not isinstance(data, (bytes, bytearray)):
        raise ValueError(f"blob {f.path}: unexpected response")
    return bytes(data)


def _scan(ado: Any, settings: Settings, t: _Template) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Files mentioning the template code (path for every file; content best-effort)
    and warnings (scan limits, LFS)."""
    code = client_code(settings.repo_template)
    hits: Dict[str, List[str]] = {}
    warnings: List[str] = []
    for f in t.files:
        if mentions_template(f.path, code):
            hits.setdefault(f.path, []).append("path")
    candidates = [f for f in t.files if f.size <= SCAN_MAX_FILE_BYTES]
    # .gitattributes first: it tells whether Git LFS is in use.
    candidates.sort(key=lambda f: (not f.path.endswith("/.gitattributes"), f.path))
    scanned, lfs_pointers, lfs_attr = candidates[:SCAN_MAX_FILES], [], []
    for f in scanned:
        data = _blob(ado, t.repo_id, f, SCAN_MAX_FILE_BYTES)
        if data.startswith(LFS_POINTER_PREFIX):
            lfs_pointers.append(f.path)
        if not is_text(data):
            continue
        text = data.decode("utf-8")
        if f.path.endswith("/.gitattributes") and "filter=lfs" in text:
            lfs_attr.append(f.path)
        if mentions_template(text, code):
            hits.setdefault(f.path, []).append("content")
    too_big = len(t.files) - len(candidates)
    note = (f"content scan is best-effort: scanned {len(scanned)} of {len(t.files)} file(s) "
            f"(text files up to {_mb(SCAN_MAX_FILE_BYTES)}, at most {SCAN_MAX_FILES})")
    if len(candidates) > SCAN_MAX_FILES or too_big:
        note = "content scan limited: " + note
    warnings.append(note)
    if hits:
        warnings.append(f"{len(hits)} file(s) mention the template code {code} (see "
                        "files_mentioning_template); files are copied as-is and nothing is rewritten")
    if lfs_pointers or lfs_attr:
        warnings.append("Git LFS: pointer files are copied as-is (the LFS objects are NOT copied): "
                        + ", ".join(sorted(set(lfs_pointers + lfs_attr))[:20]))
    if t.exec_paths:
        warnings.append("executable bit is lost (a push has no file mode): "
                        + ", ".join(t.exec_paths[:20])
                        + (f" (+{len(t.exec_paths) - 20} more)" if len(t.exec_paths) > 20 else ""))
    files = [{"path": p, "where": w} for p, w in sorted(hits.items())]
    return files, warnings


def _is_repo_template(settings: Settings, name: Any) -> bool:
    """``name`` is the repo template, compared canonically (``ABC`` == ``PHR-ABC``)."""
    try:
        return client_name(name) == client_name(settings.repo_template)
    except ValueError:
        return False


def _verify_names(settings: Settings, client: Any) -> str:
    name = client_name(client)
    if _is_repo_template(settings, name):
        raise ValueError(f"{name} is the repo template (PHR_REPO_TEMPLATE); it is never a target")
    try:
        guard_target(settings, name)
    except PermissionError as e:
        raise ValueError(str(e)) from None
    return name


def _base_params(settings: Settings, name: str) -> Dict[str, Any]:
    return {TARGET_PARAM: name, "repo_name": name, "org": settings.org,
            "project": settings.project, "repo_template": settings.repo_template}


def _build(ado: Any, settings: Settings, client: Any):
    """(name, steps, warnings, files_mentioning_template, template). Reads only."""
    name = _verify_names(settings, client)
    repo = _get_repo(ado, name)
    if repo is not None and repo.get("isDisabled"):
        raise ValueError(f"repository {name} exists but is disabled; enable it in Azure DevOps first")
    if repo is not None and _any_refs(ado, repo["id"]):
        # Already created and seeded: nothing to do, and a template problem must not block it.
        return name, [], [], [], None
    try:
        repo_id, branch, commit = _template_tip(ado, settings)
        t = _read_tree(ado, settings, repo_id, branch, commit)
        files, warnings = _scan(ado, settings, t)
    except AdoError as e:
        raise ValueError(f"{name}: reading repo template {settings.repo_template}: {scrub(str(e))}") from None
    base = _base_params(settings, name)
    s1 = Step(id="1", kind=ENSURE_REPO, target=name, permission=PERMISSION_REPO, params=dict(base),
              summary=_summary(f"create repo {name} in {settings.project} (if missing)"))
    seed_params = {**base, "template_branch": t.branch, "template_commit": t.commit,
                   "template_hash": t.hash, "file_count": len(t.files), "total_bytes": t.total_bytes}
    s2 = Step(id="2", kind=ENSURE_REPO_SEED, target=name, permission=PERMISSION_SEED, params=seed_params,
              summary=_summary(f"seed {name} from {settings.repo_template} {t.branch[len(HEADS):]}"
                               f"@{t.commit[:8]}: {len(t.files)} file(s), {_mb(t.total_bytes)}, one initial "
                               "commit (only if the repo has no refs; files copied as-is, base64)"))
    return name, [s1, s2], warnings, files, t


# -------------------------------------------------------------- plan builders
def steps_repo_create(ado: Any, settings: Settings, client: Any) -> List[Step]:
    """Both steps (``ensure_repo``, ``ensure_repo_seed``) for ``client``, for composing a
    larger plan (Phase 6); none when the repo already exists and has refs (nothing to
    do; the template is not read). Same refusals as ``plan_repo_create``. Reads only."""
    return _build(ado, settings, client)[1]


def collect_repo_create(ado: Any, settings: Settings, client: Any, *, first_id: int = 1) -> StepSet:
    """The repo steps still to do for ``client``, as a ``StepSet`` for composing a larger
    plan. Decided by ``RepoEnsurer.check``: a step already right is left out (its detail in
    ``unchanged``); a step needing a resource an earlier step creates is kept with state
    ``pending: needs ...``; the others are ``would_change``. Ids start at ``first_id``.
    Reads only; ValueError on the same refusals as ``plan_repo_create``."""
    name, steps, warnings, _files, _t = _build(ado, settings, client)
    out = StepSet([], [scrub(w) for w in warnings])
    if not steps:
        out.unchanged.append(f"{name}: {SEEDED_DETAIL}")
        return out
    ens = RepoEnsurer(settings)
    for s in steps:
        done = ens.check(s, ado)
        if done and not isinstance(done, Pending):
            out.unchanged.append(f"{name}: {scrub(str(done))}")
            continue
        s.id = str(first_id + len(out.steps))
        out.states[s.id] = _pending_state(done) if done else "would_change"
        out.steps.append(s)
    return out


def _pending_state(pending: Any) -> str:
    text = str(pending)
    return text if text.startswith("pending:") else f"pending: {text}"


def plan_repo_create(ado: Any, settings: Settings, client: Any) -> Tuple[Plan, Dict[str, Any]]:
    """Plan to create ``PHR-<CODE>`` and seed it from the repo template. Saves the plan;
    never writes to Azure DevOps. Steps already in place are left out (``unchanged``
    names the client when nothing is left). Raises ValueError on refusals."""
    name, steps, warnings, files, _t = _build(ado, settings, client)
    ens = RepoEnsurer(settings)
    keep: List[Step] = []
    states: Dict[str, str] = {}
    for s in steps:
        done = ens.check(s, ado)
        if done and not isinstance(done, Pending):
            continue
        states[s.kind] = str(done) if done else "would change"
        keep.append(s)
    for n, s in enumerate(keep, 1):
        s.id = str(n)
    plan = new_plan(f"Repo create: {name}", keep, route=ROUTE, route_reason=ROUTE_REASON)
    PlanStore(settings.plans_dir).save(plan)
    result = {
        "plan_id": plan.id,
        "title": plan.title,
        "steps": [{"id": s.id, "kind": s.kind, "target": s.target, "summary": s.summary,
                   "state": states[s.kind]} for s in keep],
        "warnings": {name: [scrub(w) for w in warnings]} if warnings else {},
        "unchanged": [] if keep else [name],
        "step_errors": {},
        "files_mentioning_template": files,
        "route": ROUTE,
    }
    return plan, result


# ------------------------------------------------------------------ ensurer
class RepoEnsurer:
    """``core.plans.Ensurer`` for ``ensure_repo`` and ``ensure_repo_seed``."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def _verify_step(self, step: Step) -> None:
        p = step.params
        required = REQUIRED_PARAMS.get(step.kind)
        if required is None:
            raise ValueError(f"unknown repos step kind {step.kind!r}")
        missing = [k for k in required if p.get(k) is None]
        if missing:
            raise ValueError(f"plan step {step.id} is missing {missing}; create a new plan")
        if p[TARGET_PARAM] != step.target or p["repo_name"] != step.target:
            raise ValueError(f"step params name repo {p['repo_name']!r} / target {p[TARGET_PARAM]!r}, "
                             f"not {step.target}")
        if _is_repo_template(self.settings, step.target):
            raise ValueError(f"{step.target} is the repo template; it is never a target")
        s = self.settings
        now = {"org": s.org, "project": s.project, "repo_template": s.repo_template}
        diff = [f"{k} {p[k]!r} (now {now[k]!r})" for k in _TARGET_KEYS if p[k] != now[k]]
        if diff:
            raise ValueError("plan was made for a different target: " + ", ".join(diff)
                             + "; create a new plan with the current settings")

    # -- check (reads only)
    def check(self, step: Step, ado: Any):
        self._verify_step(step)
        name = step.params["repo_name"]
        repo = _get_repo(ado, name)
        if step.kind == ENSURE_REPO:
            return EXISTS_DETAIL if repo is not None else False
        if repo is None:
            return _pending(name)
        if repo.get("isDisabled"):
            raise ValueError(f"repository {name} is disabled")
        return SEEDED_DETAIL if _any_refs(ado, repo["id"]) else False

    # -- apply (writes)
    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        guard_step(step, self.settings)
        self._verify_step(step)
        if step.kind == ENSURE_REPO:
            return self._apply_repo(step, ado)
        return self._apply_seed(step, ado)

    def _apply_repo(self, step: Step, ado: Any) -> Dict[str, Any]:
        name = step.params["repo_name"]
        if _get_repo(ado, name) is not None:
            raise ValueError(f"repo {name} appeared after the check (created by someone else); "
                             "nothing was created by this apply")
        proj = ado.get_json(f"{ado.org_api}/projects/{seg(ado.project)}")
        project_id = proj.get("id")
        guard_not_template(self.settings, name)
        if not isinstance(project_id, str) or not project_id:
            raise ValueError(f"project {ado.project!r}: no id in the response")
        try:
            # Repositories - Create (7.1): POST {core}/git/repositories, scope vso.code_manage.
            out = ado.post_json(f"{ado.core}/git/repositories",
                                {"name": name, "project": {"id": project_id}})
        except AdoError as e:
            if e.status != 409:
                raise
            # Created concurrently (or a name clash): report it, never retry the POST.
            raise ValueError(f"repo {name} already exists (HTTP 409); nothing was created by this apply") from None
        return {"id": out.get("id"), "name": out.get("name") or name, "created": True}

    def _apply_seed(self, step: Step, ado: Any) -> Dict[str, Any]:
        # The push itself turns every failure into "may have been applied" (_may_have_pushed),
        # so a network error that gets here came from a read before the push.
        try:
            return self._seed(step, ado)
        except requests.RequestException as e:
            raise ValueError(f"network error while reading before the push ({type(e).__name__}, after "
                             "retries); nothing was pushed: create a new plan and apply it again") from None

    def _seed(self, step: Step, ado: Any) -> Dict[str, Any]:
        p, s = step.params, self.settings
        name = p["repo_name"]
        repo = _get_repo(ado, name)
        if repo is None:
            raise ValueError(f"repo {name} does not exist (ensure_repo must run first); nothing was pushed")
        if repo.get("isDisabled"):
            raise ValueError(f"repository {name} is disabled; nothing was pushed")
        repo_name = repo.get("name")
        if not isinstance(repo_name, str) or not repo_name.strip():
            raise ValueError(f"repo {name}: the response has no name; refusing to push")
        guard_not_template(self.settings, repo_name)
        if _any_refs(ado, repo["id"]):
            # A ref appeared after check: pushing would create a second root. Leave it.
            raise ValueError(f"{NOT_EMPTY} (a ref appeared after the check); nothing was pushed")
        tpl_repo_id, branch, commit = _template_tip(ado, s)
        if template_hash(branch, commit) != p["template_hash"] or branch != p["template_branch"] \
                or commit != p["template_commit"]:
            raise ValueError(f"{STALE_MESSAGE} (repo template {s.repo_template} {p['template_branch']}"
                             f"@{str(p['template_commit'])[:8]} is now {branch}@{commit[:8]})")
        t = _read_tree(ado, s, tpl_repo_id, p["template_branch"], p["template_commit"])
        changes = []
        for f in t.files:
            data = _blob(ado, tpl_repo_id, f, MAX_FILE_BYTES)
            if _git_blob_sha1(data) != f.object_id:
                raise ValueError(f"blob {f.path}: content does not match its object id; nothing was pushed")
            # base64encoded for EVERY file: the only byte-exact documented form.
            content = {"content": base64.b64encode(data).decode("ascii"), "contentType": "base64encoded"}
            changes.append({"changeType": "add", "item": {"path": f.path}, "newContent": content})
        body = {
            "refUpdates": [{"name": t.branch, "oldObjectId": ZERO_OBJECT_ID}],
            "commits": [{"comment": f"Initial commit from template {s.repo_template}", "changes": changes}],
        }
        size = len(json.dumps(body).encode("utf-8"))
        if size > MAX_BODY_BYTES:
            raise ValueError(f"push body is {_mb(size)}, above the {_mb(MAX_BODY_BYTES)} limit; nothing was pushed")
        guard_not_template(self.settings, name)
        guard_not_template(self.settings, repo_name)
        # Late race: blob downloads take time. Re-read EVERY ref right before the POST.
        if _any_refs(ado, repo["id"]):
            raise ValueError(f"{NOT_EMPTY} (a ref appeared while reading the template); nothing was pushed")
        # Pushes - Create (7.1): POST .../pushes, scope vso.code_write. Not retried.
        try:
            out = ado.post_json(f"{_repo_url(ado, repo['id'])}/pushes", body)
        except AdoError as e:
            if e.status == 409 or 400 <= e.status < 500:
                raise
            raise _may_have_pushed(name, f"HTTP {e.status}") from None
        except Exception as e:   # timeout, connection reset: the server may have accepted it
            raise _may_have_pushed(name, type(e).__name__) from None
        commits = out.get("commits") or [{}]
        first = commits[0] if isinstance(commits[0], dict) else {}
        result = {"pushed": True, "pushId": out.get("pushId"), "commitId": first.get("commitId"),
                  "branch": t.branch, "file_count": len(t.files), "total_bytes": t.total_bytes,
                  "tree_matches_template": first.get("treeId") == t.tree_id}
        if not result["tree_matches_template"]:
            if not t.exec_paths:
                raise ValueError(f"seed content differs from the template; check repo {name} before "
                                 f"re-planning (tree {first.get('treeId')} != {t.tree_id})")
            result["warning"] = ("tree differs from the template, as expected: the executable bit of "
                                 f"{len(t.exec_paths)} file(s) is lost")
        return result


def registry(settings: Settings) -> Dict[str, RepoEnsurer]:
    ensurer = RepoEnsurer(settings)
    return {kind: ensurer for kind in KINDS}
