"""Orchestration: resolve context from Azure DevOps, build plans, apply them safely."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from ...core import backup
from ...core.ado import AdoClient, AdoError, seg
from ...core.settings import Settings
from .client_config import ClientConfig
from .transform import Context, Plan, render, strip_readonly


def find_ci(ado: AdoClient, name: str) -> Optional[Dict[str, Any]]:
    """The CI build definition ``name``, or None when Azure DevOps answers 404 (not
    exactly one definition by that name). Any other error propagates."""
    try:
        return ado.get_build_definition(name)
    except AdoError as e:
        if e.status == 404:
            return None
        raise


def build_context(ado: AdoClient, settings: Settings, cfg: ClientConfig, need_ci: bool,
                  ci_optional: bool = False) -> Context:
    """Resolve everything ``render`` needs. With ``ci_optional`` a missing CI definition
    is not an error: ``ci_definition_id`` stays None, ``ci_pending`` is True and the
    project id comes from the project itself (the CI is resolved by name at apply)."""
    ctx = Context(release_template_name=settings.release_template)
    if need_ci:
        bd = find_ci(ado, cfg.ci_definition) if ci_optional else ado.get_build_definition(cfg.ci_definition)
        if bd is None:
            project_id = ado.get_json(f"{ado.org_api}/projects/{seg(ado.project)}").get("id")
            if not project_id:
                raise AdoError(404, f"project {ado.project!r} not found")
            ctx.project_id = project_id
            ctx.ci_definition_name = cfg.ci_definition
            ctx.ci_pending = True
        else:
            ctx.project_id = bd["project"]["id"]
            ctx.ci_definition_id = int(bd["id"])
            ctx.ci_definition_name = bd["name"]
    dg = cfg.deployment_group
    if isinstance(dg, int) or (isinstance(dg, str) and dg.isdigit()):
        ctx.deployment_group_id = int(dg)
    elif dg:
        ctx.deployment_group_id = int(ado.get_deployment_group(str(dg))["id"])
    for stage in cfg.approvals.values():
        for email in (stage.pre or []) + (stage.post or []):
            if email not in ctx.approver_ids:
                ctx.approver_ids[email] = ado.resolve_identity(email)
    return ctx


def _release_template(ado: AdoClient, settings: Settings) -> Dict[str, Any]:
    t = ado.find_release_definition(settings.release_template)
    if not t:
        raise AdoError(404, f"Release template definition {settings.release_template!r} not found")
    return t


def plan_create(ado: AdoClient, settings: Settings, cfg: ClientConfig, ci_optional: bool = False) -> Plan:
    """Render the create body. ``ci_optional``: see ``build_context``."""
    if ado.find_release_definition(cfg.name):
        p = Plan("create", cfg.name, {})
        p.errors.append(f"release definition {cfg.name!r} already exists; use 'sync' or 'update'")
        return p
    ctx = build_context(ado, settings, cfg, need_ci=True, ci_optional=ci_optional)
    return render(_release_template(ado, settings), cfg, ctx, "create")


def plan_sync(ado: AdoClient, settings: Settings, cfg: ClientConfig,
              release_template_def: Optional[Dict[str, Any]] = None,
              allow_stage_removal: bool = False) -> Plan:
    if cfg.name.lower() == settings.release_template.lower():
        p = Plan("sync", cfg.name, {})
        p.errors.append("refusing to sync the release template onto itself")
        return p
    target = ado.find_release_definition(cfg.name)
    if not target:
        p = Plan("sync", cfg.name, {})
        p.errors.append(f"release definition {cfg.name!r} does not exist; use 'create'")
        return p
    ctx = build_context(ado, settings, cfg, need_ci=True)
    return render(release_template_def or _release_template(ado, settings), cfg, ctx, "sync",
                  target=target, allow_stage_removal=allow_stage_removal)


def plan_update(ado: AdoClient, settings: Settings, cfg: ClientConfig) -> Plan:
    target = ado.find_release_definition(cfg.name)
    if not target:
        p = Plan("update", cfg.name, {})
        p.errors.append(f"release definition {cfg.name!r} does not exist; use 'create'")
        return p
    ctx = build_context(ado, settings, cfg, need_ci=False)
    return render(target, cfg, ctx, "update", target=target)


def plan_rollback(ado: AdoClient, name: str, backup_file: Path) -> Plan:
    current = ado.find_release_definition(name)
    if not current:
        raise AdoError(404, f"release definition {name!r} not found")
    body = backup.load(backup_file)
    if body.get("id") != current["id"]:
        raise AdoError(400, f"backup is for definition id {body.get('id')}, current is {current['id']}")
    body = copy.deepcopy(body)
    body["revision"] = current["revision"]
    strip_readonly(body)
    p = Plan("rollback", name, body, current=current)
    p.warnings.append("secret values are not in backups; Azure DevOps keeps the stored values "
                      "(re-supply them with 'update' if a secret changed after the backup)")
    return p


def apply_plan(ado: AdoClient, settings: Settings, plan: Plan,
               on_backup: Optional[Callable[[Path], None]] = None) -> Dict[str, Any]:
    """Apply one plan. For an update, the current definition is backed up first;
    the backup path is passed to ``on_backup`` (before the PUT) and returned as
    ``result["_backup"]``. Nothing is printed: stdout belongs to the MCP server."""
    if not plan.ok:
        raise RuntimeError(f"plan for {plan.name} has errors; not applying")
    if plan.mode == "create":
        result = ado.create_release_definition(plan.body)
    else:
        saved = backup.save(settings.backup_dir, plan.current)
        if on_backup:
            on_backup(saved)
        result = ado.update_release_definition(plan.body)
        if plan.current and result.get("revision", 0) <= plan.current.get("revision", 0):
            raise AdoError(500, "update returned without a new revision; check the definition in the UI")
        result = {**result, "_backup": str(saved)}
    return result
