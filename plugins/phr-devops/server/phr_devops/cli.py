"""phr-devops: plan/apply for PHR classic release pipelines.

Every write command is a dry run unless --apply is given.

Environment variables (no built-in defaults for the first three):
  ADO_ORG          Azure DevOps organization (required)
  ADO_PROJECT      Azure DevOps project (required)
  PHR_TEMPLATE     template release definition, e.g. PHR-ABC (required)
  ADO_PAT          Azure DevOps personal access token (required for any Azure DevOps call)
  PHR_DEVOPS_HOME  runtime data folder: backups, plans, audit (default ~/.phr-devops)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List

from .core import backup
from .core.ado import AdoClient, AdoError, RevisionConflict
from .core.diff import masked, unified
from .core.settings import ConfigError, Settings
from .toolsets.release import service
from .toolsets.release.client_config import client_files, load_client
from .toolsets.release.transform import Plan


def _client(settings: Settings) -> AdoClient:
    return AdoClient(settings.org, settings.project, settings.pat())


def _print_plan(plan: Plan, show_diff: bool) -> None:
    status = "ERRORS" if plan.errors else "ok"
    print(f"\n=== {plan.mode.upper()} {plan.name}: {status}")
    for e in plan.errors:
        print(f"  ERROR   {e}")
    for w in plan.warnings:
        print(f"  WARN    {w}")
    if plan.ok and show_diff:
        d = unified(plan.current, plan.body, plan.name)
        print(d if d else "  (no changes)")


def _has_changes(plan: Plan) -> bool:
    return plan.mode == "create" or bool(unified(plan.current, plan.body, plan.name))


def _confirm(args, what: str, token: str) -> bool:
    if args.yes:
        return True
    try:
        answer = input(f"\nAbout to {what}. These pipelines deploy to PRODUCTION.\nType '{token}' to continue: ")
    except EOFError:
        return False
    return answer.strip() == token


def _apply(args, settings, ado, plans: List[Plan]) -> int:
    todo = [p for p in plans if p.ok and _has_changes(p)]
    blocked = [p for p in plans if not p.ok]
    print(f"\nSummary: {len(todo)} to change, {len(plans) - len(todo) - len(blocked)} unchanged, "
          f"{len(blocked)} with errors")
    if not args.apply:
        print("Dry run only. Re-run with --apply to make these changes.")
        return 1 if blocked else 0
    if not todo:
        return 1 if blocked else 0
    token = todo[0].name if len(todo) == 1 else f"APPLY {len(todo)}"
    if not _confirm(args, f"{todo[0].mode} {', '.join(p.name for p in todo)}", token):
        print("Aborted.")
        return 1
    failed = 0
    for p in todo:
        try:
            res = service.apply_plan(ado, settings, p,
                                     on_backup=lambda f: print(f"  backup: {f}"))
            print(f"  {p.name}: done (id {res.get('id')}, revision {res.get('revision')})")
        except RevisionConflict:
            failed += 1
            print(f"  {p.name}: CONFLICT - changed by someone else since plan. Re-run plan.")
        except (AdoError, RuntimeError) as e:
            failed += 1
            print(f"  {p.name}: FAILED - {e}")
            if not args.continue_on_error:
                print("Stopping (use --continue-on-error for bulk runs).")
                break
    return 1 if (failed or blocked) else 0


def _client_paths(args) -> List[Path]:
    if getattr(args, "all", False):
        return client_files(args.clients_dir)
    return [Path(p) for p in args.clients]


# ---------------------------------------------------------------- commands
def cmd_list(args, settings):
    ado = _client(settings)
    for d in ado.list_release_definitions(args.search):
        print(f"{d['id']:>6}  {d['name']:<30} {d.get('path', '')}")
    return 0


def cmd_show(args, settings):
    ado = _client(settings)
    d = ado.find_release_definition(args.name)
    if not d:
        print(f"{args.name} not found")
        return 1
    if args.json:
        print(json.dumps(masked(d), indent=2))
        return 0
    prim = next((a for a in d.get("artifacts", []) if a.get("isPrimary")), {})
    print(f"{d['name']}  id={d['id']}  revision={d['revision']}  path={d.get('path')}")
    print(f"primary artifact: {prim.get('alias')}  ->  {prim.get('sourceId')}")
    for t in d.get("triggers", []):
        for c in t.get("triggerConditions") or []:
            print(f"trigger: {t.get('artifactAlias')} branch={c.get('sourceBranch')} tags={c.get('tags')}")
    for env in d.get("environments", []):
        pre = [a.get("approver", {}).get("displayName", "auto") if not a.get("isAutomated") else "auto"
               for a in env.get("preDeployApprovals", {}).get("approvals", [])]
        print(f"  stage {env['rank']}: {env['name']}  pre-approval={pre}  varGroups={env.get('variableGroups')}")
        for ph in env.get("deployPhases", []):
            di = ph.get("deploymentInput", {})
            print(f"      phase: {ph['name']}  deploymentGroup={di.get('queueId')}  tags={di.get('tags')}")
    print("variables:")
    for k, v in sorted(d.get("variables", {}).items()):
        print(f"  {k} = {'<secret>' if v.get('isSecret') else v.get('value')}")
    return 0


def cmd_export(args, settings):
    ado = _client(settings)
    d = ado.find_release_definition(args.name)
    if not d:
        print(f"{args.name} not found")
        return 1
    Path(args.output).write_text(json.dumps(d, indent=2), encoding="utf-8")
    print(f"written {args.output}")
    return 0


def cmd_create(args, settings):
    ado = _client(settings)
    plans = []
    for p in args.clients:
        plan = service.plan_create(ado, settings, load_client(p))
        _print_plan(plan, show_diff=args.show_body)
        plans.append(plan)
    return _apply(args, settings, ado, plans)


def cmd_update(args, settings):
    ado = _client(settings)
    plans = []
    for p in args.clients:
        plan = service.plan_update(ado, settings, load_client(p))
        _print_plan(plan, show_diff=not args.no_diff)
        plans.append(plan)
    return _apply(args, settings, ado, plans)


def cmd_sync(args, settings):
    ado = _client(settings)
    paths = _client_paths(args)
    if not paths:
        print("no client configs selected (pass files or --all)")
        return 1
    template = service._template(ado, settings)
    print(f"template {template['name']} revision {template['revision']}")
    plans = []
    for p in paths:
        try:
            cfg = load_client(p)
            plan = service.plan_sync(ado, settings, cfg, template=template,
                                     allow_stage_removal=args.allow_stage_removal)
        except (ConfigError, AdoError) as e:
            plan = Plan("sync", str(p), {})
            plan.errors.append(str(e))
        _print_plan(plan, show_diff=not args.no_diff)
        plans.append(plan)
    return _apply(args, settings, ado, plans)


def cmd_rollback(args, settings):
    ado = _client(settings)
    files = backup.list_backups(settings.backup_dir, args.name)
    if args.list:
        for f in files:
            print(f)
        return 0
    file = Path(args.backup) if args.backup else (files[-1] if files else None)
    if not file:
        print(f"no backups for {args.name} in {settings.backup_dir}")
        return 1
    print(f"restoring from {file}")
    plan = service.plan_rollback(ado, args.name, file)
    _print_plan(plan, show_diff=not args.no_diff)
    return _apply(args, settings, ado, [plan])


# -------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="phr-devops", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    def write_flags(p):
        p.add_argument("--apply", action="store_true", help="make the change (default: dry run)")
        p.add_argument("--yes", action="store_true", help="skip the typed confirmation (CI use)")
        p.add_argument("--continue-on-error", action="store_true")
        p.add_argument("--no-diff", action="store_true")

    p = sub.add_parser("list", help="list release definitions")
    p.add_argument("--search")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="summarise a release definition")
    p.add_argument("name")
    p.add_argument("--json", action="store_true", help="full JSON (secrets masked)")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("export", help="save a definition as JSON")
    p.add_argument("name")
    p.add_argument("-o", "--output", required=True)
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("create", help="create client pipeline(s) from the template")
    p.add_argument("clients", nargs="+", help="client YAML file(s)")
    p.add_argument("--show-body", action="store_true", help="print the full proposed definition")
    write_flags(p)
    p.set_defaults(func=cmd_create)

    p = sub.add_parser("update", help="apply client config (vars/secrets/approvals/trigger/DG) only")
    p.add_argument("clients", nargs="+")
    write_flags(p)
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("sync", help="push template structure to client pipeline(s), keeping client values")
    p.add_argument("clients", nargs="*")
    p.add_argument("--all", action="store_true", help="every YAML in --clients-dir")
    p.add_argument("--clients-dir", type=Path, default=Path("clients"),
                   help="folder of client YAML used with --all (removed in Phase 2)")
    p.add_argument("--allow-stage-removal", action="store_true")
    write_flags(p)
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("rollback", help="restore a definition from a backup")
    p.add_argument("name")
    p.add_argument("--backup", help="backup file (default: latest)")
    p.add_argument("--list", action="store_true", help="list available backups")
    write_flags(p)
    p.set_defaults(func=cmd_rollback)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = Settings.from_env()
        return args.func(args, settings)
    except (ConfigError, AdoError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
