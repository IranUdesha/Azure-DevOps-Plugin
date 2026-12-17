"""Pure functions that turn the release template (or an existing definition) into a target definition.

No network calls here: everything external is resolved up front into a Context,
so this module is fully unit-testable against an exported JSON.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from ...core.naming import client_code
from .client_config import ClientConfig

# Azure DevOps enums: the REST API returns names ("artifact"), UI exports use numbers (4).
DEPLOYMENT_GROUP_PHASE = (4, "machinegroupbaseddeployment")
ARTIFACT_CONDITION = (4, "artifact")
READONLY_TOP = ("url", "_links", "createdBy", "createdOn", "modifiedBy", "modifiedOn", "lastRelease")
READONLY_ENV = ("currentRelease", "badgeUrl")
VAR_REF = re.compile(r"\$\(([^)]+)\)")

Mode = str  # "create" | "sync" | "update"


@dataclass
class Context:
    """Everything resolved from Azure DevOps / the environment before rendering."""
    release_template_name: str
    project_id: Optional[str] = None
    ci_definition_id: Optional[int] = None
    ci_definition_name: Optional[str] = None
    ci_pending: bool = False          # the CI does not exist yet (an earlier plan step creates it)
    deployment_group_id: Optional[int] = None
    approver_ids: Dict[str, str] = field(default_factory=dict)        # email -> identity id


@dataclass
class Plan:
    mode: Mode
    name: str
    body: Dict[str, Any]
    current: Optional[Dict[str, Any]] = None
    warnings: List[str] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


# --------------------------------------------------------------------- helpers
def _is(value: Any, enum: Tuple[int, str]) -> bool:
    """Match an ADO enum given either as its number or its (case-insensitive) name."""
    if isinstance(value, str):
        return value.strip().lower() == enum[1] or value.strip() == str(enum[0])
    return value == enum[0]


def _is_artifact_condition(c: Dict[str, Any]) -> bool:
    return _is(c.get("conditionType"), ARTIFACT_CONDITION)


def _is_deployment_group_phase(ph: Dict[str, Any]) -> bool:
    return _is(ph.get("phaseType"), DEPLOYMENT_GROUP_PHASE)


def primary_alias(d: Dict[str, Any]) -> str:
    prim = [a for a in d.get("artifacts", []) if a.get("isPrimary")]
    if len(prim) != 1:
        raise ValueError("Definition must have exactly one primary artifact")
    return prim[0]["alias"]


def _phases(d):
    for env in d.get("environments", []):
        for ph in env.get("deployPhases", []):
            yield env, ph


def _env_by_name(d) -> Dict[str, Dict[str, Any]]:
    return {e["name"]: e for e in d.get("environments", [])}


def rename_alias(d: Dict[str, Any], old: str, new: str) -> None:
    """Rename the primary artifact alias everywhere it is referenced."""
    for a in d.get("artifacts", []):
        if a.get("alias") == old:
            a["alias"] = new
    for t in d.get("triggers", []):
        if t.get("artifactAlias") == old:
            t["artifactAlias"] = new
    for env in d.get("environments", []):
        for c in env.get("conditions", []):
            if _is_artifact_condition(c) and c.get("name") == old:
                c["name"] = new
    for _env, ph in _phases(d):
        dl = (ph.get("deploymentInput") or {}).get("artifactsDownloadInput") or {}
        for x in dl.get("downloadInputs", []) or []:
            if x.get("alias") == old:
                x["alias"] = new


def set_primary_artifact(d: Dict[str, Any], ctx: Context) -> None:
    a = next(a for a in d["artifacts"] if a.get("isPrimary"))
    a["sourceId"] = f"{ctx.project_id}:{ctx.ci_definition_id}"
    ref = a.setdefault("definitionReference", {})
    ref["definition"] = {"id": str(ctx.ci_definition_id), "name": ctx.ci_definition_name}
    url = (ref.get("artifactSourceDefinitionUrl") or {}).get("id")
    if url:
        ref["artifactSourceDefinitionUrl"]["id"] = re.sub(
            r"definitionId=\d+", f"definitionId={ctx.ci_definition_id}", url)


def set_branch(d: Dict[str, Any], alias: str, branch: str) -> None:
    for t in d.get("triggers", []):
        if t.get("artifactAlias") == alias:
            for c in t.get("triggerConditions") or []:
                c["sourceBranch"] = branch
    for env in d.get("environments", []):
        for c in env.get("conditions", []):
            if _is_artifact_condition(c) and c.get("name") == alias and c.get("value"):
                v = json.loads(c["value"])
                v["sourceBranch"] = branch
                c["value"] = json.dumps(v, separators=(",", ":"))


def find_strings(obj: Any, needle: str, path: str = "$") -> List[str]:
    hits: List[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            hits += find_strings(v, needle, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hits += find_strings(v, needle, f"{path}[{i}]")
    elif isinstance(obj, str) and needle.lower() in obj.lower():
        hits.append(path)
    return hits


def strip_readonly(d: Dict[str, Any]) -> None:
    for k in READONLY_TOP:
        d.pop(k, None)
    for env in d.get("environments", []):
        for k in READONLY_ENV:
            env.pop(k, None)


def reset_ids(d: Dict[str, Any]) -> None:
    """For POST: let the server assign ids."""
    d.pop("id", None)
    d.pop("revision", None)
    for env in d.get("environments", []):
        env["id"] = 0
        for key in ("preDeployApprovals", "postDeployApprovals"):
            for a in (env.get(key) or {}).get("approvals", []):
                a["id"] = 0
        if isinstance(env.get("deployStep"), dict):
            env["deployStep"]["id"] = 0
        for key in ("preDeploymentGates", "postDeploymentGates"):
            if isinstance(env.get(key), dict):
                env[key]["id"] = 0


# ------------------------------------------------------------------- variables
# A new client must give its own value for each of these (ADR-0029): the release template's value
# is the template's own server, database or site, so inheriting it would deploy to the wrong place
# (and the onboarding plan's Onboarding release publishes it). Checked only when the template has
# the variable.
REQUIRED_NEW_CLIENT_VARS: Tuple[str, ...] = ("db_server_name", "db_name", "db_server_ip", "dab_server_name",
                                            "web_server_name", "job_server_name", "site_name", "port")
# Set from the client code when not given (``PHR-RIL`` -> ``ril``), never the template's.
CLIENT_NAME_VAR = "client_name"
# Secrets the client's release reads from App Configuration at run time (the Onboarding release
# generates them): created empty like every secret, but nobody sets them in Azure DevOps.
RUNTIME_SECRETS: Tuple[str, ...] = ("db_user_pw",)
EMPTY_SECRET = "set its value in Azure DevOps before the first release"


def _given(cfg: ClientConfig, name: str) -> bool:
    value = cfg.variables.get(name)
    return isinstance(value, str) and value.strip() != ""


def build_variables(base_vars: Dict[str, Any], cfg: ClientConfig, ctx: Context, mode: Mode,
                    existing: Optional[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[str], List[str]]:
    warnings: List[str] = []
    errors: List[str] = []
    out: Dict[str, Any] = {}

    secret_names = {k for k, v in base_vars.items() if v.get("isSecret")} | set(cfg.secrets)
    unknown_secrets = set(cfg.secrets) - set(base_vars) - set(existing or {})
    inherited: List[str] = []

    for k, v in base_vars.items():
        meta = {kk: vv for kk, vv in v.items() if kk != "value"}
        if k in secret_names:
            meta["isSecret"] = True
            if mode == "create":
                # Secrets are never supplied by the caller: create them empty and flag them,
                # except those the release reads from App Configuration at run time.
                out[k] = {**meta, "value": ""}
                if k not in RUNTIME_SECRETS:
                    warnings.append(f"secret variable '{k}' is created EMPTY: {EMPTY_SECRET}")
            else:
                # Azure DevOps keeps the stored value when it receives null.
                out[k] = {**meta, "value": None}
                warnings.append(f"secret '{k}' not supplied; "
                                "sending null so Azure DevOps keeps the stored value")
            if not (base_vars[k].get("isSecret")) and k in cfg.secrets:
                warnings.append(f"variable '{k}' will be converted to a SECRET")
        elif k in cfg.variables:
            out[k] = {**meta, "value": cfg.variables[k]}
        elif mode == "create" and k == CLIENT_NAME_VAR:
            out[k] = {**meta, "value": client_code(cfg.name).lower()}
        elif existing is not None and k in existing:
            out[k] = {**meta, "value": existing[k].get("value")}
        else:
            out[k] = {**meta, "value": v.get("value")}
            if v.get("value"):
                inherited.append(k)

    if mode == "create":
        missing = [k for k in REQUIRED_NEW_CLIENT_VARS
                   if k in base_vars and not base_vars[k].get("isSecret") and not _given(cfg, k)]
        if missing:
            errors.append(f"a new client needs its own value for {', '.join(missing)}: the release template's "
                          "values are the template's own servers, database and site")
    if inherited:
        label = "inherited from release template" if mode == "create" else "NEW variable(s) added with release template value"
        warnings.append(f"{label}: {sorted(inherited)}")

    for k in sorted(set(cfg.variables) - set(base_vars)):
        out[k] = {"value": cfg.variables[k]}
        warnings.append(f"variable '{k}' is in client config but not in the release template; added")
    for k in sorted(unknown_secrets):
        out[k] = {"value": "" if mode == "create" else None, "isSecret": True}
        warnings.append(f"secret '{k}' is in client config but not in the release template; added")
        if mode == "create" and k not in RUNTIME_SECRETS:
            warnings.append(f"secret variable '{k}' is created EMPTY: {EMPTY_SECRET}")

    if existing is not None:
        extra = sorted(set(existing) - set(out))
        for k in extra:
            out[k] = copy.deepcopy(existing[k])
        if extra:
            warnings.append(f"kept client-only variables not in release template: {extra}")
    return out, warnings, errors


# ------------------------------------------------------------------- approvals
# Azure DevOps REST 7.1: approvers with the same rank approve in parallel ("Same rank
# denotes parallel approval", ReleaseApproval.rank); ranks 1..n approve in sequence.
# ApprovalOptions.requiredApproverCount: "'0' means all approvals required".
# So: all (any order) = every rank 1, count 0; any (any one user) = every rank 1,
# count 1; sequence = ranks 1..n, count 0. isNotificationOn is False, as for the
# manual approver in the REST 7.1 GET sample (the fixture has automated steps only);
# approver e-mails come from project notification subscriptions.
def _approval_block(emails: List[str], ctx: Context, mode: str = "all") -> List[Dict[str, Any]]:
    if not emails:
        return [{"rank": 1, "isAutomated": True, "isNotificationOn": False, "id": 0}]
    return [{"rank": i + 1 if mode == "sequence" else 1, "isAutomated": False,
             "isNotificationOn": False, "id": 0,
             "approver": {"id": ctx.approver_ids[e]}} for i, e in enumerate(emails)]


def _required_approver_count(emails: List[str], mode: str) -> Optional[int]:
    if not emails:
        return None        # automated: as Azure DevOps returns it (fixture)
    return 1 if mode == "any" else 0


def apply_approvals(d, cfg: ClientConfig, ctx: Context, keep_from: Optional[Dict[str, Any]]) -> List[str]:
    errors: List[str] = []
    envs = _env_by_name(d)
    keep_envs = _env_by_name(keep_from) if keep_from else {}
    for stage in cfg.approvals:
        if stage not in envs:
            errors.append(f"approvals: stage '{stage}' does not exist (stages: {list(envs)})")
    for name, env in envs.items():
        sa = cfg.approvals.get(name)
        for kind, key in (("pre", "preDeployApprovals"), ("post", "postDeployApprovals")):
            emails = getattr(sa, kind) if sa else None
            if emails is not None:
                block = env.setdefault(key, {"approvals": [], "approvalOptions": {}})
                block["approvals"] = _approval_block(emails, ctx, sa.mode)
                opts = block.setdefault("approvalOptions", {}) or {}
                opts["requiredApproverCount"] = _required_approver_count(emails, sa.mode)
                block["approvalOptions"] = opts
            elif name in keep_envs:
                # Not managed by config: keep what the client pipeline already has.
                env[key] = copy.deepcopy(keep_envs[name].get(key))
    return errors


# ------------------------------------------------------ template's deployment target
def machine_tag_variables(d: Dict[str, Any]) -> List[str]:
    """Names of the variables used as machine tags ``$(name)`` in deployment-group phases."""
    out: List[str] = []
    for _env, ph in _phases(d):
        if not _is_deployment_group_phase(ph):
            continue
        for tag in (ph.get("deploymentInput") or {}).get("tags") or []:
            for ref in VAR_REF.findall(str(tag)):
                if ref not in out:
                    out.append(ref)
    return out


def template_target_warnings(release_template: Dict[str, Any], d: Dict[str, Any], ctx: Context) -> List[str]:
    """Create: warn (names only) when the new pipeline would deploy to the release template's
    machines: machine-tag variables that keep the release template's value, or the release template's
    deployment group."""
    warnings: List[str] = []
    tvars = {k.lower(): v for k, v in (release_template.get("variables") or {}).items()}
    dvars = {k.lower(): v for k, v in (d.get("variables") or {}).items()}
    same = []
    for ref in machine_tag_variables(d):
        t, n = tvars.get(ref.lower()), dvars.get(ref.lower())
        if not isinstance(t, dict) or not isinstance(n, dict) or t.get("isSecret") or n.get("isSecret"):
            continue
        value = str(t.get("value") or "").strip()
        if value and str(n.get("value") or "").strip() == value:
            same.append(ref)
    if same:
        warnings.append(f"machine-tag variable(s) {same} keep the release template's value: this pipeline "
                        f"would deploy to the release template's ({ctx.release_template_name}) servers; pass the "
                        "client's server names in variables")
    tqueues = {(ph.get("deploymentInput") or {}).get("queueId") for _e, ph in _phases(release_template)
               if _is_deployment_group_phase(ph)} - {None}
    if ctx.deployment_group_id is not None and ctx.deployment_group_id in tqueues:
        warnings.append(f"deployment group {ctx.deployment_group_id} is the release template's "
                        f"({ctx.release_template_name}) deployment group")
    return warnings


# -------------------------------------------------------------------- validate
def validate(d: Dict[str, Any]) -> Tuple[List[str], List[str]]:
    warnings, errors = [], []
    vars_ = {k.lower(): v for k, v in (d.get("variables") or {}).items()}
    for env, ph in _phases(d):
        if not _is_deployment_group_phase(ph):
            continue
        di = ph.get("deploymentInput") or {}
        for tag in di.get("tags") or []:
            for ref in VAR_REF.findall(tag):
                v = vars_.get(ref.lower())
                if v is not None and not v.get("isSecret") and not (v.get("value") or "").strip():
                    errors.append(f"stage '{env['name']}' / phase '{ph['name']}' targets machine tag "
                                  f"$({ref}) but that variable is empty: it would deploy to no machine")
        if not di.get("queueId"):
            errors.append(f"stage '{env['name']}' / phase '{ph['name']}' has no deployment group (queueId)")

    # Artifact filters (stage conditions) must point at an existing artifact alias:
    # Azure DevOps silently DROPS a condition whose alias does not exist.
    aliases = {a.get("alias") for a in d.get("artifacts", [])}
    for env in d.get("environments", []):
        for c in env.get("conditions") or []:
            if _is_artifact_condition(c) and c.get("name") not in aliases:
                errors.append(f"stage '{env['name']}' has an artifact filter on '{c.get('name')}', "
                              f"which is not an artifact of this pipeline (artifacts: {sorted(aliases)}); "
                              "Azure DevOps would silently drop it")

    referenced = {r for r in VAR_REF.findall(json.dumps(d.get("environments", [])))
                  if "." not in r and ":" not in r}
    undefined = sorted(r for r in referenced if r.lower() not in vars_)
    has_groups = any(e.get("variableGroups") for e in d.get("environments", [])) or d.get("variableGroups")
    if undefined:
        where = "expected from variable groups" if has_groups else "NOT DEFINED anywhere"
        warnings.append(f"variables referenced by tasks but not defined in the pipeline ({where}): {undefined}")
    return warnings, errors


# ---------------------------------------------------------------------- render
def render(base: Dict[str, Any], cfg: ClientConfig, ctx: Context, mode: Mode,
           target: Optional[Dict[str, Any]] = None, allow_stage_removal: bool = False) -> Plan:
    """
    create : base = template, target = None      -> body for POST
    sync   : base = template, target = client def -> template structure + client values, body for PUT
    update : base = client def (== target)        -> only client-config values change, body for PUT
    """
    d = copy.deepcopy(base)
    plan = Plan(mode=mode, name=cfg.name, body=d, current=target)

    new_alias = f"_{cfg.name}"
    if mode in ("create", "sync"):
        rename_alias(d, primary_alias(d), new_alias)
        set_primary_artifact(d, ctx)
        d["name"] = cfg.name
        d["path"] = cfg.path or (target or {}).get("path") or f"\\{cfg.name}"
    alias = primary_alias(d)

    if cfg.trigger_branch:
        set_branch(d, alias, cfg.trigger_branch)

    # deployment groups
    target_envs = _env_by_name(target) if target else {}
    for env, ph in _phases(d):
        if not _is_deployment_group_phase(ph):
            continue
        di = ph.setdefault("deploymentInput", {})
        if ctx.deployment_group_id:
            di["queueId"] = ctx.deployment_group_id
        elif mode == "sync" and env["name"] in target_envs:
            tph = {p["name"]: p for p in target_envs[env["name"]].get("deployPhases", [])}.get(ph["name"])
            if tph:
                di["queueId"] = tph.get("deploymentInput", {}).get("queueId", di.get("queueId"))

    # variables
    existing = (target or {}).get("variables") if mode in ("sync", "update") else None
    d["variables"], w, e = build_variables(base.get("variables") or {}, cfg, ctx, mode, existing)
    plan.warnings += w
    plan.errors += e
    if mode == "create":
        plan.warnings += template_target_warnings(base, d, ctx)

    # variable groups
    for stage in cfg.variable_groups:
        if stage not in _env_by_name(d):
            plan.errors.append(f"variable_groups: stage '{stage}' does not exist")
    for env in d.get("environments", []):
        if env["name"] in cfg.variable_groups:
            env["variableGroups"] = cfg.variable_groups[env["name"]]
        elif mode == "sync" and env["name"] in target_envs:
            env["variableGroups"] = target_envs[env["name"]].get("variableGroups", [])

    # approvals
    plan.errors += apply_approvals(d, cfg, ctx, keep_from=target if mode == "sync" else None)

    # identity / ids
    if mode == "create":
        reset_ids(d)
    elif mode == "sync":
        d["id"], d["revision"] = target["id"], target["revision"]
        for env in d["environments"]:
            t = target_envs.get(env["name"])
            if t:
                env["id"] = t["id"]
                env["owner"] = t.get("owner", env.get("owner"))
                if isinstance(env.get("deployStep"), dict) and isinstance(t.get("deployStep"), dict):
                    env["deployStep"]["id"] = t["deployStep"]["id"]
                for key in ("preDeploymentGates", "postDeploymentGates"):
                    if isinstance(env.get(key), dict) and isinstance(t.get(key), dict):
                        env[key]["id"] = t[key].get("id", 0)
                for key in ("preDeployApprovals", "postDeployApprovals"):
                    managed = cfg.approvals.get(env["name"])
                    if managed and getattr(managed, "pre" if key.startswith("pre") else "post") is not None:
                        continue  # new approvals from config, ids stay 0
                # (unmanaged approvals were copied from target with their ids)
            else:
                plan.warnings.append(f"NEW stage '{env['name']}' will be added")
                env["id"] = 0
                for key in ("preDeployApprovals", "postDeployApprovals"):
                    for a in (env.get(key) or {}).get("approvals", []):
                        a["id"] = 0
                if isinstance(env.get("deployStep"), dict):
                    env["deployStep"]["id"] = 0
        removed = sorted(set(target_envs) - set(_env_by_name(d)))
        if removed:
            msg = f"stage(s) {removed} exist in {cfg.name} but not in the release template and will be REMOVED"
            (plan.warnings if allow_stage_removal else plan.errors).append(
                msg + ("" if allow_stage_removal else " (use --allow-stage-removal)"))

    strip_readonly(d)

    if mode in ("create", "sync"):
        left = find_strings(d, ctx.release_template_name)
        if left:
            plan.warnings.append(f"release template name '{ctx.release_template_name}' still referenced at: {left}")

    w, e = validate(d)
    plan.warnings += w
    plan.errors += e
    return plan
