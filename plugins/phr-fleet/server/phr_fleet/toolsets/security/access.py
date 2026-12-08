"""Pipeline read access for client groups (ADR-0019): ``access_plan_apply``.

A FIXED standard, not copied from the template. Every client group (each group made
from a client-specific repo-template group, e.g. ``PHR-ABC`` -> ``PHR-ZZTEST``) gets
these permissions set to Allow:

* ``ensure_project_access``: the project, "View project-level information"
  (Project namespace, action ``GENERIC_READ``).
* ``ensure_ci_access``: the client CI pipeline ``PHR-<CODE>``, "View builds" and
  "View build pipeline" (Build namespace, ``ViewBuilds``, ``ViewBuildDefinition``).
* ``ensure_release_access``: the client release pipeline ``PHR-<CODE>``, "View release
  pipeline" and "View releases" (ReleaseManagement namespace,
  ``ViewReleaseDefinition``, ``ViewReleases``).

Only Allow bits are ADDED. Every other bit of the group's entry, and every Deny, is
kept (ACE Set with ``merge: false`` and the full new value). A required bit that is
explicitly denied is never overridden: the step fails and says so. An entry that
already allows every required bit is unchanged.

Bit values are not hard-coded: they are read from Security Namespaces by action name
at plan time, stored in the plan, and checked again at apply (fail closed when a name
is missing or a value changed).

Run order: last, after the release and the groups (repo -> CI -> release -> groups
-> permissions -> policies -> access -> members; ADR-0022). Groups, the CI and the release are resolved BY NAME when a step
runs; one that does not exist yet makes the step pending.

REST (learn.microsoft.com, azure-devops-rest-7.1, and "Security namespace and
permission reference"):

* Security Namespaces - Query ``GET {org}/_apis/securitynamespaces/{namespaceId}``
  -> ``value[0].actions[{bit, name, displayName}]``.
* Access Control Lists - Query ``GET {org}/_apis/accesscontrollists/{ns}?token=``;
  Access Control Entries - Set ``POST {org}/_apis/accesscontrolentries/{ns}``.
* Tokens (namespace reference page):
  - Project ``52d39943-cb85-4d7f-8fa8-c6baac873819``: ``$PROJECT:vstfs:///Classification/TeamProject/{projectId}``.
  - Build ``33344d9c-fc72-4d6f-aba5-fa317101a7e9``: ``{projectId}/{definitionId}``. A
    definition in a folder is NOT DOCUMENTED; this code uses
    ``{projectId}/{folder}/{sub}/{definitionId}`` and checks the form against the
    template CI's own ACL token when it has one (LIVE CHECK otherwise).
  - ReleaseManagement ``c788c23e-1b46-4162-8f5e-d7585343b5de``: ``{projectId}/{definitionId}``,
    in a folder ``{projectId}/{folderName}/{definitionId}`` (documented); checked the same way.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

from ...core.ado import READBACK_ATTEMPTS, AdoError, read_back, seg
from ...core.guard import TARGET_PARAM, guard_not_template, guard_step
from ...core.naming import client_name
from ...core.plans import Pending, Plan, Step, StepSet, pending_note
from ...core.settings import Settings
from . import plans as sp

__all__ = ["KINDS", "STANDARD", "PROJECT_NAMESPACE", "BUILD_NAMESPACE", "RELEASE_NAMESPACE",
           "plan_access_apply", "steps_access_apply", "collect_access_apply", "AccessEnsurer", "registry",
           "build_token", "release_token", "project_token"]

KINDS: Tuple[str, ...] = ("ensure_project_access", "ensure_ci_access", "ensure_release_access")
PROJECT, CI, RELEASE = KINDS

PROJECT_NAMESPACE = "52d39943-cb85-4d7f-8fa8-c6baac873819"
BUILD_NAMESPACE = "33344d9c-fc72-4d6f-aba5-fa317101a7e9"
RELEASE_NAMESPACE = "c788c23e-1b46-4162-8f5e-d7585343b5de"

# kind -> (namespace id, required action names, what it is, required permission)
STANDARD: Dict[str, Tuple[str, Tuple[str, ...], str, str]] = {
    PROJECT: (PROJECT_NAMESPACE, ("GENERIC_READ",), "View project-level information",
              "Project: Manage permissions (Project Administrators; PAT: Security manage)"),
    CI: (BUILD_NAMESPACE, ("ViewBuilds", "ViewBuildDefinition"), "View builds, View build pipeline",
         "Build: Administer build permissions (PAT: Security manage)"),
    RELEASE: (RELEASE_NAMESPACE, ("ViewReleaseDefinition", "ViewReleases"),
              "View release pipeline, View releases",
              "Release: Administer release permissions (PAT: Security manage)"),
}

_BASE_KEYS = ("client", TARGET_PARAM, "org", "project", "repo_template")
REQUIRED_PARAMS: Dict[str, Tuple[str, ...]] = {
    PROJECT: (*_BASE_KEYS, "group_names", "namespace", "bits", "standard_hash"),
    CI: (*_BASE_KEYS, "group_names", "namespace", "bits", "standard_hash", "ci_definition_name"),
    RELEASE: (*_BASE_KEYS, "release_template", "group_names", "namespace", "bits", "standard_hash",
              "release_definition_name"),
}


# ------------------------------------------------------------------- tokens
def project_token(project_id: str) -> str:
    return f"$PROJECT:vstfs:///Classification/TeamProject/{project_id}"


def _folder_segments(path: Any) -> List[str]:
    return [s for s in str(path or "").replace("/", "\\").split("\\") if s]


def build_token(project_id: str, path: Any, definition_id: Any) -> str:
    """``{projectId}/{folder}/{sub}/{definitionId}``; root folder: ``{projectId}/{id}``."""
    return "/".join([project_id, *_folder_segments(path), str(definition_id)])


def release_token(project_id: str, path: Any, definition_id: Any) -> str:
    """``{projectId}/{folder}/{definitionId}`` (namespace reference); root: ``{projectId}/{id}``."""
    return "/".join([project_id, *_folder_segments(path), str(definition_id)])


def _check_token_form(ado: Any, namespace: str, project_id: str, tpl_id: Any, tpl_token: str,
                      what: str) -> Optional[str]:
    """Compare the derived token form with the template's own ACL token. None when it
    matches; a LIVE CHECK warning when the template has no explicit entries; ValueError
    when the template's token has another form (a wrong token would grant nothing)."""
    data = ado.get_json(f"{ado.org_api}/accesscontrollists/{namespace}",
                        {"token": project_id, "recurse": "true", "includeExtendedInfo": "false"})
    want = str(tpl_id)
    found = [str(a.get("token") or "") for a in data.get("value") or [] if isinstance(a, dict)]
    mine = []
    for t in found:
        parts = [x for x in re.split(r"[/\\]", t) if x]
        # Stage tokens ({...}/{defId}/Environment/{envId}) are not definition tokens.
        if not parts or any(x.casefold() == "environment" for x in parts):
            continue
        if parts[0].casefold() == project_id.casefold() and parts[-1] == want:
            mine.append(t)
    if any(t.casefold() == tpl_token.casefold() for t in mine):
        return None
    if mine:
        raise ValueError(f"the {what} template's security token is {mine[0]!r}, not the expected "
                         f"{tpl_token!r}; the token form is unknown, nothing was planned (LIVE CHECK)")
    return (f"LIVE CHECK: the {what} template has no explicit permissions, so the token form "
            f"{tpl_token!r} could not be confirmed; after apply, check the group's permissions on the "
            f"client {what} in Azure DevOps")


# ------------------------------------------------------------------- reads
def _namespace_bits(ado: Any, namespace: str, names: Tuple[str, ...]) -> Dict[str, int]:
    data = ado.get_json(f"{ado.org_api}/securitynamespaces/{seg(namespace)}")
    values = [v for v in data.get("value") or [] if isinstance(v, dict)]
    if len(values) != 1:
        raise ValueError(f"security namespace {namespace}: expected one namespace, got {len(values)}")
    actions = {str(a.get("name")): a.get("bit") for a in values[0].get("actions") or [] if isinstance(a, dict)}
    out: Dict[str, int] = {}
    for n in names:
        bit = actions.get(n)
        if not isinstance(bit, int) or bit <= 0:
            raise ValueError(f"security namespace {namespace} has no action {n!r}; nothing was planned")
        out[n] = bit
    return out


def _read_entries(ado: Any, namespace: str, token: str) -> Dict[str, Dict[str, int]]:
    data = ado.get_json(f"{ado.org_api}/accesscontrollists/{namespace}",
                        {"token": token, "recurse": "false", "includeExtendedInfo": "false"})
    acls = [a for a in data.get("value") or []
            if isinstance(a, dict) and str(a.get("token") or "").casefold() == token.casefold()]
    if len(acls) > 1:
        raise ValueError(f"more than one ACL returned for {token}")
    out: Dict[str, Dict[str, int]] = {}
    for key, ace in ((acls[0].get("acesDictionary") or {}).items() if acls else []):
        ace = ace if isinstance(ace, dict) else {}
        out[str(ace.get("descriptor") or key).casefold()] = {"allow": int(ace.get("allow") or 0),
                                                            "deny": int(ace.get("deny") or 0)}
    return out


def _client_groups(ado: Any, settings: Settings, name: str) -> Tuple[str, List[Dict[str, Any]], List[str]]:
    """(project id, every project group, client group names made from the template's)."""
    pid = sp._project_id(ado)
    groups = sp._project_groups(ado, sp._scope(ado, pid))
    names = sorted({sp._renamed(settings, sp._short(g.get("displayName") or ""), name)
                    for g in sp._template_groups(groups, settings)}, key=str.casefold)
    return pid, groups, names


def _client_ci(ado: Any, name: str) -> Optional[Dict[str, Any]]:
    found = [d for d in ado.get_paged(f"{ado.core}/build/definitions", {"name": name})
             if isinstance(d, dict) and str(d.get("name") or "").casefold() == name.casefold()]
    if len(found) > 1:
        raise ValueError(f"{len(found)} CI build definitions are named {name}; fix this in Azure DevOps first")
    return found[0] if found else None


def _release(ado: Any, name: str) -> Optional[Dict[str, Any]]:
    try:
        return ado.find_release_definition(name)
    except AdoError as e:
        if e.status == 404:
            return None
        raise ValueError(f"release definition {name}: {e}") from None


def _standard_hash(kind: str, namespace: str, bits: Mapping[str, int], group_names: List[str]) -> str:
    return sp._sha({"kind": kind, "namespace": namespace, "bits": dict(bits),
                    "groups": [g.casefold() for g in group_names]})


# ----------------------------------------------------------- resolution
class _Target:
    """What a step works on, resolved now: token, the ACE descriptor of each client group
    (missing groups listed), and the namespace bits."""

    def __init__(self, token: Optional[str], descriptors: Dict[str, str], missing: List[str],
                 need: int, label: str):
        self.token, self.descriptors, self.missing, self.need, self.label = (
            token, descriptors, missing, need, label)


def _resolve(ado: Any, settings: Settings, kind: str, name: str, pid: str, groups: List[Dict[str, Any]],
             group_names: List[str], bits: Mapping[str, int]) -> _Target:
    need = 0
    for b in bits.values():
        need |= int(b)
    missing: List[str] = []
    subjects: Dict[str, str] = {}
    for g in group_names:
        found = sp._find_group(groups, g)
        if found is None or not found.get("descriptor"):
            missing.append(f"group {g}")
        else:
            subjects[g] = found["descriptor"]
    token: Optional[str] = None
    label = ""
    if kind == PROJECT:
        token, label = project_token(pid), f"project {ado.project}"
    elif kind == CI:
        defn = _client_ci(ado, name)
        if defn is None:
            missing.append(f"CI definition {name}")
        else:
            guard_not_template(settings, defn.get("name") or name)
            tpl = _client_ci(ado, client_name(settings.repo_template))
            if tpl is not None and str(tpl.get("id")) == str(defn.get("id")):
                raise PermissionError(f"write guard: CI {name} resolves to the template CI; refusing")
            token, label = build_token(pid, defn.get("path"), defn.get("id")), f"CI pipeline {name}"
    else:
        rel = _release(ado, name)
        if rel is None:
            missing.append(f"release definition {name}")
        else:
            guard_not_template(settings, rel.get("name") or name)
            tpl = _release(ado, settings.release_template)
            if tpl is not None and str(tpl.get("id")) == str(rel.get("id")):
                raise PermissionError(f"write guard: release {name} resolves to the release template; refusing")
            token, label = release_token(pid, rel.get("path"), rel.get("id")), f"release pipeline {name}"
    idents = sp._identities(ado, sorted(set(subjects.values())), "subjectDescriptors") if subjects else {}
    descriptors: Dict[str, str] = {}
    for g, subj in subjects.items():
        desc = (idents.get(subj.casefold()) or {}).get("descriptor")
        if not desc:
            raise ValueError(f"could not resolve the ACE descriptor of group {g} (Identities); nothing was written")
        descriptors[g] = desc
    return _Target(token, descriptors, missing, need, label)


def _gaps(t: _Target, current: Mapping[str, Mapping[str, int]], bits: Mapping[str, int]
          ) -> Tuple[List[Tuple[str, str, Dict[str, int]]], List[str]]:
    """(entries to write [(group, descriptor, new value)], denied problems)."""
    writes, denied = [], []
    for g in sorted(t.descriptors, key=str.casefold):
        desc = t.descriptors[g]
        have = current.get(desc.casefold(), {"allow": 0, "deny": 0})
        blocked = [n for n, b in bits.items() if have["deny"] & b]
        if blocked:
            denied.append(f"{g}: {', '.join(blocked)} explicitly denied")
            continue
        if have["allow"] & t.need != t.need:
            writes.append((g, desc, {"allow": have["allow"] | t.need, "deny": have["deny"]}))
    return writes, denied


def _denied_error(t: _Target, denied: List[str]) -> ValueError:
    return ValueError(f"{t.label}: {'; '.join(denied)}. This tool never overrides a Deny: remove it in "
                      "Azure DevOps if the group should have read access, then re-plan")


# ------------------------------------------------------------- plan
def _base_params(settings: Settings, name: str) -> Dict[str, Any]:
    return {"client": name, TARGET_PARAM: name, "org": settings.org, "project": settings.project,
            "repo_template": settings.repo_template}


def _access_steps(ado: Any, settings: Settings, name: str, first_id: int) -> Tuple[List[Step], Dict[str, Any]]:
    pid, groups, group_names = _client_groups(ado, settings, name)
    info: Dict[str, Any] = {"warnings": [], "unchanged": [], "extra": {}}
    if not group_names:
        info["warnings"].append(f"the repo template {settings.repo_template} has no client-specific groups; "
                                "there is no client group to give read access")
        return [], info
    # Token forms: confirm against the templates' own tokens (or warn: LIVE CHECK).
    tpl_ci = _client_ci(ado, client_name(settings.repo_template))
    if tpl_ci is not None:
        w = _check_token_form(ado, BUILD_NAMESPACE, pid, tpl_ci.get("id"),
                              build_token(pid, tpl_ci.get("path"), tpl_ci.get("id")), "CI pipeline")
        if w:
            info["warnings"].append(w)
    tpl_rel = _release(ado, settings.release_template)
    if tpl_rel is not None:
        w = _check_token_form(ado, RELEASE_NAMESPACE, pid, tpl_rel.get("id"),
                              release_token(pid, tpl_rel.get("path"), tpl_rel.get("id")), "release pipeline")
        if w:
            info["warnings"].append(w)
    steps: List[Step] = []
    for i, kind in enumerate(KINDS):
        namespace, names, what, permission = STANDARD[kind]
        bits = _namespace_bits(ado, namespace, names)
        t = _resolve(ado, settings, kind, name, pid, groups, group_names, bits)
        where = t.label or {CI: f"CI pipeline {name}", RELEASE: f"release pipeline {name}"}.get(kind, "")
        summary = f"allow {what} on {where} for {', '.join(group_names)} (other bits and Deny entries are kept)"
        if t.missing:
            state = f"pending: needs {', '.join(t.missing)} (created by an earlier step)"
            summary += pending_note(state)
        else:
            current = _read_entries(ado, namespace, t.token or "")
            writes, denied = _gaps(t, current, bits)
            if denied:
                state = "blocked: " + "; ".join(denied)
            elif writes:
                state = "would add read access for " + ", ".join(g for g, _d, _v in writes)
            else:
                state = "unchanged"
                info["unchanged"].append(where)
        params = {**_base_params(settings, name), "group_names": group_names, "namespace": namespace,
                  "bits": bits, "standard_hash": _standard_hash(kind, namespace, bits, group_names)}
        if kind == CI:
            params["ci_definition_name"] = name
        if kind == RELEASE:
            params["release_definition_name"] = name
            params["release_template"] = settings.release_template
        sid = str(first_id + i)
        steps.append(Step(id=sid, kind=kind, target=name, summary=sp._summary(summary),
                          permission=permission, params=params))
        info["extra"][sid] = {"state": state, "permissions": list(names), "groups": group_names}
    return steps, info


def steps_access_apply(ado: Any, settings: Settings, client: str, *, first_id: int = 1) -> List[Step]:
    """The three access steps for ``client`` (none when the template has no client groups)."""
    name = client_name(client)
    sp._guard_or_value_error(settings, name)
    return sp._build(_access_steps, ado, settings, name, first_id)[0]


def collect_access_apply(ado: Any, settings: Settings, client: str, *, first_id: int = 1) -> StepSet:
    """The access steps still to do for ``client``: ``would_change``, ``pending: needs ...``
    or the plan-time ``blocked: ...`` text (an explicit Deny); steps already right are left
    out (``unchanged``). Ids start at ``first_id``. Reads only."""
    name = client_name(client)
    sp._guard_or_value_error(settings, name)
    steps, info = sp._build(_access_steps, ado, settings, name, first_id)
    return sp.collect_from_info(steps, info, first_id)


def plan_access_apply(ado: Any, settings: Settings, client: str) -> Tuple[Plan, Dict[str, Any]]:
    """Plan read access for the client groups on the project, the client CI and the client
    release (ADR-0019). Saves the plan; changes nothing in Azure DevOps."""
    name = client_name(client)
    sp._guard_or_value_error(settings, name)
    steps, info = sp._build(_access_steps, ado, settings, name, 1)
    notes = ["A fixed read-only standard (ADR-0019), not copied from the template: only Allow bits are "
             "added; other permissions and every Deny are kept.",
             "Groups stay EMPTY: members are added only from e-mails the user gives "
             "(group_plan_add_members, onboarding step 8); never copied."]
    return sp._finish(settings, f"Pipeline read access for {name}", steps, name, info, notes)


# ------------------------------------------------------------- ensurer
class AccessEnsurer:
    """``ensure_*_access``: every client group's entry allows the standard's bits."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def _verify(self, step: Step) -> None:
        p, s = step.params, self.settings
        required = REQUIRED_PARAMS.get(step.kind)
        if required is None:
            raise ValueError(f"unknown access step kind {step.kind!r}")
        missing = [k for k in required if p.get(k) is None]
        if missing:
            raise ValueError(f"plan step {step.id} is missing {missing}; create a new plan")
        if p["client"] != step.target or p[TARGET_PARAM] != step.target:
            raise ValueError(f"step params name {p['client']!r} / target {p[TARGET_PARAM]!r}, not {step.target}")
        if s.is_template(step.target):
            raise PermissionError(f"write guard: {step.target} is a template, never a write target")
        now = {"org": s.org, "project": s.project, "repo_template": s.repo_template,
               "release_template": s.release_template}
        keys = ("org", "project", "repo_template") + (("release_template",) if step.kind == RELEASE else ())
        diff = [f"{k} {p[k]!r} (now {now[k]!r})" for k in keys if p[k] != now[k]]
        if diff:
            raise ValueError("plan was made for a different target: " + ", ".join(diff)
                             + "; create a new plan with the current settings")
        if p["namespace"] != STANDARD[step.kind][0]:
            raise ValueError(f"plan step {step.id} names another security namespace; create a new plan")
        for k, key in ((CI, "ci_definition_name"), (RELEASE, "release_definition_name")):
            if step.kind == k and p[key] != step.target:
                raise ValueError(f"step {key} {p[key]!r} is not {step.target}")

    def _live(self, step: Step, ado: Any):
        p = step.params
        namespace, names, _what, _perm = STANDARD[step.kind]
        pid, groups, group_names = _client_groups(ado, self.settings, step.target)
        bits = _namespace_bits(ado, namespace, names)
        if _standard_hash(step.kind, namespace, bits, group_names) != p["standard_hash"]:
            raise ValueError("template changed: create a new plan (the client groups or the namespace bits "
                             "differ from the plan)")
        t = _resolve(ado, self.settings, step.kind, step.target, pid, groups, group_names, bits)
        return namespace, bits, t

    def check(self, step: Step, ado: Any):
        self._verify(step)
        namespace, bits, t = self._live(step, ado)
        if t.missing:
            return Pending(f"needs {', '.join(t.missing)} (created by an earlier step)")
        writes, denied = _gaps(t, _read_entries(ado, namespace, t.token or ""), bits)
        if denied:
            raise _denied_error(t, denied)
        if writes:
            return False
        return f"{len(t.descriptors)} client group(s) already have read access on {t.label}"

    def apply(self, step: Step, ado: Any) -> Dict[str, Any]:
        guard_step(step, self.settings)
        self._verify(step)
        namespace, bits, t = self._live(step, ado)
        if t.missing:
            raise ValueError(f"pending: needs {', '.join(t.missing)} (created by an earlier step); "
                             "nothing was written")
        writes, denied = _gaps(t, _read_entries(ado, namespace, t.token or ""), bits)
        if denied:
            raise _denied_error(t, denied)
        if not writes:
            return {"on": t.label, "entries_set": 0}
        for g in t.descriptors:
            guard_not_template(self.settings, g)
        body = {"token": t.token, "merge": False,
                "accessControlEntries": [{"descriptor": d, "allow": v["allow"], "deny": v["deny"],
                                          "extendedinfo": {}} for _g, d, v in writes]}
        ado.post_json(f"{ado.org_api}/accesscontrolentries/{namespace}", body)
        after = read_back(lambda: _read_entries(ado, namespace, t.token or ""),
                          lambda cur: not _gaps(t, cur, bits)[0])
        left, _denied = _gaps(t, after, bits)
        if left:
            raise ValueError(f"ACE Set on {t.label} was accepted, but after {READBACK_ATTEMPTS} reads "
                             f"{len(left)} group(s) still read back without access: "
                             + ", ".join(g for g, _d, _v in left)
                             + ". Azure DevOps may be slow to show it: create a new access plan to confirm "
                             "(it shows unchanged if the write landed)")
        return {"on": t.label, "entries_set": len(writes), "groups": [g for g, _d, _v in writes],
                "permissions": list(bits)}


def registry(settings: Settings) -> Dict[str, AccessEnsurer]:
    ensurer = AccessEnsurer(settings)
    return {kind: ensurer for kind in KINDS}
