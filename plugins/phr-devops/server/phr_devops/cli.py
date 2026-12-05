"""phr-devops: read PHR classic release pipelines and apply saved plans.

Read-only: list, show, export, plans, plan-show. plan-rollback saves a plan and changes
nothing. Other plans (release, repo, groups, permissions, CI, policies) are made in
Claude Code with the *_plan_* tools; `plans`, `plan-show` and `apply` handle every kind.
Only `apply <plan id>` writes to Azure DevOps (it asks you to type the plan id
unless --yes); a plan with any target the write guard refuses is not applied at all.
Exit codes: 0 ok, 1 step failed/skipped or aborted, 2 config error.

Environment variables (no built-in defaults for the first four):
  ADO_ORG               Azure DevOps organization (required)
  ADO_PROJECT           Azure DevOps project (required)
  PHR_RELEASE_TEMPLATE  release template: the release definition clients copy, e.g. PHR-ABC (required)
  PHR_REPO_TEMPLATE     repo template: repo, CI, policies, groups, permissions, e.g. PHR-ABC (required)
  ADO_PAT               Azure DevOps personal access token (required for any Azure DevOps call)
  PHR_DEVOPS_HOME       runtime data folder: backups, plans, audit (default ~/.phr-devops)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core.ado import AdoClient, AdoError
from .core.diff import masked
from .core.guard import guard_plan
from .core.plans import PlanStore, mask_secret_keys
from .core.redact import scrub
from .core.settings import ConfigError, Settings
from .toolsets.release import plans


def _client(settings: Settings) -> AdoClient:
    return AdoClient(settings.org, settings.project, settings.pat())


def _store(settings: Settings) -> PlanStore:
    return PlanStore(settings.plans_dir)


def _print_plan_text(plan) -> None:
    print(plan.render_text())


def _confirm(args, plan) -> bool:
    if args.yes:
        return True
    try:
        answer = input(f"\nThis plan changes PRODUCTION Azure DevOps.\nType the plan id ({plan.id}) to apply: ")
    except EOFError:
        return False
    return answer.strip() == plan.id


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


def cmd_plans(args, settings):
    rows = sorted(_store(settings).list(), reverse=True)
    for plan_id, title, created in rows:
        print(f"{plan_id}  {created}  {scrub(title, cap=200)}")
    return 0


def cmd_plan_show(args, settings):
    try:
        plan = _store(settings).load(args.id)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    _print_plan_text(plan)
    for s in plan.steps:
        params = {k: v for k, v in s.params.items() if k != "inputs"}
        print(f"\nStep {s.id} params ({s.kind}, inputs not shown):")
        print(json.dumps(mask_secret_keys(params), indent=2, sort_keys=True))
    print("\nWarnings are shown when a plan is made; they are not saved in the plan file.")
    return 0


def cmd_plan_rollback(args, settings):
    ado = _client(settings)
    try:
        plan, result = plans.plan_rollback(ado, settings, args.client, args.backup)
    except ValueError as e:
        print(f"error: {scrub(str(e), cap=500)}", file=sys.stderr)
        return 1
    print(f"plan id: {result['plan_id']}")
    print(plan.render_text())
    print(f"\nReview it, then run: phr-devops apply {result['plan_id']}")
    return 0


def cmd_apply(args, settings):
    try:
        plan = _store(settings).load(args.id)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    try:
        guard_plan(plan, settings)   # the whole plan is refused up front (ADR-0018)
    except PermissionError as e:
        print(f"error: {scrub(str(e), cap=500)}", file=sys.stderr)
        return 1
    ado = _client(settings)
    if not args.yes:
        _print_plan_text(plan)
    if not _confirm(args, plan):
        print("Aborted.")
        return 1
    try:
        results = plans.apply_plan_id(ado, settings, args.id,
                                      continue_on_error=args.continue_on_error)
    except ValueError as e:
        print(f"error: {scrub(str(e), cap=500)}", file=sys.stderr)
        return 1
    bad = 0
    for r in results:
        line = f"  step {r['step_id']}: {r['status']}"
        if r.get("detail"):
            line += f" - {r['detail']}"
        print(line)
        backup_file = (r.get("result") or {}).get("backup")
        if backup_file:
            print(f"    backup: {backup_file}")
        warning = (r.get("result") or {}).get("warning")
        if warning:
            print(f"    warning: {scrub(str(warning), cap=500)}")
        if r["status"] in ("failed", "skipped"):
            bad += 1
    print(f"\nSummary: {len(results) - bad} ok, {bad} failed or skipped")
    return 1 if bad else 0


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

    p = sub.add_parser("plans", help="list saved plans, newest first")
    p.set_defaults(func=cmd_plans)

    p = sub.add_parser("plan-show", help="show a saved plan (input values are not shown)")
    p.add_argument("id")
    p.set_defaults(func=cmd_plan_show)

    p = sub.add_parser("plan-rollback", help="plan a restore from a backup (changes nothing)")
    p.add_argument("client")
    p.add_argument("--backup", help="backup file (default: latest)")
    p.set_defaults(func=cmd_plan_rollback)

    p = sub.add_parser("apply", help="apply a saved plan (writes to PRODUCTION)")
    p.add_argument("id")
    p.add_argument("--yes", action="store_true", help="skip the typed plan id (CI use)")
    p.add_argument("--continue-on-error", action="store_true")
    p.set_defaults(func=cmd_apply)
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
