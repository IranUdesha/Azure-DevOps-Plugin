"""phr-fleet: read PHR classic release pipelines and apply saved plans.

Read-only: list, show, export, plans, plan-show, batch-show. plan-rollback saves a plan and
changes nothing; batch-plan, batch-replace, sync-all and batch-rollback save batches and change
nothing; sheet-template writes a blank local .xlsx. Other plans (release, repo, groups,
permissions, CI, policies) are made in Claude Code with the *_plan_* tools; `plans`,
`plan-show` and `apply` handle every kind.
Only `apply <plan id>` and `apply <batch id>` write to Azure DevOps. Each needs the plan
or batch id and the number of clients it changes, typed as "<id> <n>" (prompted, or given
with --confirm); a plan with any target the write guard refuses (a template) is not applied
at all. A batch applies its clients in parallel, prints each client as it finishes, and is
resumed by applying the same batch id again.
Exit codes: 0 ok, 1 step failed/skipped or aborted, 2 config error.

Environment variables (no built-in defaults for the first four):
  ADO_ORG               Azure DevOps organization (required)
  ADO_PROJECT           Azure DevOps project (required)
  PHR_RELEASE_TEMPLATE  release template: the release definition clients copy, e.g. PHR-ABC (required)
  PHR_REPO_TEMPLATE     repo template: repo, CI, policies, groups, permissions, e.g. PHR-ABC (required)
  ADO_PAT               Azure DevOps personal access token (required for any Azure DevOps call)
  PHR_FLEET_HOME       runtime data folder: backups, plans, audit, batches (default ~/.phr-fleet)
  PHR_BATCH_MAX         most clients one batch may hold (default 100)
  PHR_APPLY_WORKERS     clients a batch applies at once, 1-8 (default 4)
  PHR_MCP_BATCH_MAX     most clients a batch run from the MCP server may hold (default 20)
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core.ado import AdoClient, AdoError
from .core.diff import masked
from .core.guard import check_confirm, expected_confirm, guard_plan
from .core.plans import PlanStore, affected_clients, mask_secret_keys
from .core.redact import scrub
from .core.settings import ConfigError, Settings
from .toolsets.batch import batches
from .toolsets.batch.apply import BatchLocked, apply_batch
from .toolsets.batch.batches import BATCH_ID_RE, BatchStore
from .toolsets.batch.sheet import write_template
from .toolsets import registry as combined
from .toolsets.release import plans


def _client(settings: Settings) -> AdoClient:
    return AdoClient(settings.org, settings.project, settings.pat())


def _store(settings: Settings) -> PlanStore:
    return PlanStore(settings.plans_dir)


def _print_plan_text(plan) -> None:
    print(plan.render_text())


def _confirm(args, plan) -> bool:
    """True when the typed confirmation (``--confirm`` or the prompt) is the plan id and the
    number of clients the plan changes (ADR-0020)."""
    n = len(affected_clients(plan))
    answer = args.confirm
    if answer is None:
        try:
            answer = input(f"\nThis plan changes {n} client(s) in PRODUCTION Azure DevOps: "
                           f"{', '.join(affected_clients(plan))}.\n"
                           f'Type the plan id and the number of clients, like "{expected_confirm(plan.id, n)}", '
                           "to apply: ")
        except EOFError:
            return False
    try:
        check_confirm(plan.id, answer, n)
    except PermissionError as e:
        print(f"error: {e}; nothing was applied", file=sys.stderr)
        return False
    return True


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
    if plan.states:
        print("\nStep states when planned:")
        for step_id, state in plan.states.items():
            print(f"  step {step_id}: {scrub(str(state), cap=500)}")
    if plan.warnings:
        print("\nWarnings when planned:")
        for client, warnings in plan.warnings.items():
            for w in warnings:
                print(f"  {client}: {scrub(str(w), cap=500)}")
    if not (plan.states or plan.warnings):
        print("\nWarnings are not saved in the plan file of a per-area plan (release, repo, groups, "
              "permissions, CI, policies, access, members); make the plan again to see them. Client and batch "
              "plans save theirs.")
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
    print(f"\nReview it, then run: phr-fleet apply {result['plan_id']}")
    return 0


def _print_batch(shown) -> None:
    """The whole review (its file), then how to approve it."""
    print(Path(shown["review_file"]).read_text(encoding="utf-8"), end="")
    print()
    if shown["count"]:
        print(f"Review it, then run: phr-fleet apply {shown['batch_id']}")
    else:
        print("Nothing to change: no client in this batch has steps.")


def _batch_cmd(fn) -> int:
    """Run a batch planner; a refusal is printed, nothing was saved (exit 1)."""
    try:
        _batch, shown = fn()
        _print_batch(shown)
    except (ValueError, OSError) as e:   # OSError: e.g. a sheet open in Excel, a folder not writable
        print(f"error: {scrub(str(e), cap=4000)}", file=sys.stderr)
        return 1
    return 0


def cmd_batch_plan(args, settings):
    sheet = Path(args.sheet)
    if not sheet.is_file():
        print(f"error: sheet {sheet} not found", file=sys.stderr)
        return 1
    return _batch_cmd(lambda: batches.plan_batch_from_sheet(_client(settings), settings, sheet))


def cmd_batch_show(args, settings):
    return _batch_cmd(lambda: (None, batches.batch_show(settings, args.id)))


def cmd_batch_replace(args, settings):
    return _batch_cmd(lambda: batches.plan_batch_replace(_client(settings), settings, args.id, args.client))


def cmd_batch_rollback(args, settings):
    return _batch_cmd(lambda: batches.plan_batch_rollback(_client(settings), settings, args.id))


def cmd_sync_all(args, settings):
    try:
        out = batches.plan_batch_sync_all(_client(settings), settings, first_batch_size=args.first,
                                          allow_stage_removal=args.allow_stage_removal,
                                          allow_sync_loss=args.allow_sync_loss)
    except (ValueError, OSError) as e:
        print(f"error: {scrub(str(e), cap=4000)}", file=sys.stderr)
        return 1
    print(f"{out['clients']} client(s); {len(out['batches'])} batch(es) saved:")
    for b in out["batches"]:
        first, last = b["clients_first_last"]
        print(f"  {b['batch_id']}  {b['count']} client(s) change  ({first} .. {last})")
    for client, reasons in out["refused"].items():
        for r in reasons:
            print(f"refused {client}: {scrub(r, cap=500)}")
    if out["batches"]:
        print()
        print("Review each batch (phr-fleet batch-show <batch id>), then apply it on its own, first one "
              "first: phr-fleet apply <batch id>")
    return 1 if out["refused"] else 0


def cmd_sheet_template(args, settings):
    try:
        path = write_template(Path(args.path))
    except (ValueError, OSError) as e:   # FileExistsError: never written over an existing file
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"written {path}")
    return 0


MAX_PROMPT_CLIENTS = 20


def _apply_batch(args, settings) -> int:
    """``apply <batch id>``: confirm, then every client in parallel with one line per client."""
    if args.continue_on_error:
        print("error: --continue-on-error is not used for a batch: each client stops at its first "
              "failed step and the other clients go on; nothing was applied", file=sys.stderr)
        return 1
    try:
        batch = BatchStore(settings.batches_dir).load(args.id)
    except (ValueError, OSError) as e:
        print(f"error: {scrub(str(e), cap=500)}", file=sys.stderr)
        return 1
    settings.pat()   # a missing PAT is a config error (exit 2) before anything runs
    answer = args.confirm
    if answer is None:
        changing = [e.client for e in batch.entries if e.steps]
        shown = ", ".join(changing[:MAX_PROMPT_CLIENTS])
        if len(changing) > MAX_PROMPT_CLIENTS:
            shown += f" and {len(changing) - MAX_PROMPT_CLIENTS} more"
        try:
            answer = input(f"\nBatch {batch.id} changes {batch.count} client(s) in PRODUCTION Azure DevOps: "
                           f"{shown}.\nType the batch id and the number of clients, like "
                           f'"{expected_confirm(batch.id, batch.count)}", to apply: ')
        except EOFError:
            print("Aborted.")
            return 1
    total, seen = len(batch.entries), []

    def progress(client: str, status: str) -> None:   # called from this thread as clients finish
        seen.append(client)
        print(f"[{len(seen)}/{total}] {client}: {status}", flush=True)
    try:
        out = apply_batch(settings, batch.id, answer, ado_factory=lambda: _client(settings),
                          on_progress=progress)
    except KeyboardInterrupt as e:   # Ctrl-C: the workers finished, the result file was written
        print("\nInterrupted: clients that had not started did not run.", file=sys.stderr)
        if getattr(e, "result_file", None):
            print(f"Result file: {e.result_file}", file=sys.stderr)
        print(f"Resume with: phr-fleet apply {batch.id}", file=sys.stderr)
        return 130
    except BatchLocked as e:
        print(f"error: {e}; lock file {e.path}: delete it only if no apply is running", file=sys.stderr)
        return 1
    except PermissionError as e:
        print(f"error: {e}; nothing was applied", file=sys.stderr)
        print("Aborted.")
        return 1
    except (ValueError, OSError) as e:   # after PermissionError: the confirm refusal keeps its own path
        print(f"error: {scrub(str(e), cap=500)}", file=sys.stderr)
        return 1
    for c in out["clients"]:
        if c["status"] in ("failed", "not_run"):
            where = f" at step {c['failed_step']}" if c.get("failed_step") else ""
            print(f"  {c['client']}: {c['status']}{where} - {scrub(str(c.get('detail') or ''), cap=500)}")
        for b in c["backups"]:
            print(f"  {c['client']} backup: {b}")
    for note in out["notes"]:
        print(f"note: {scrub(note, cap=500)}")
    t = out["totals"]
    print(f"\nTotals: done {t['done']}, unchanged {t['unchanged']}, failed {t['failed']}, "
          f"not run {t['not_run']}")
    if out["result_file"]:
        print(f"Result file: {out['result_file']}")
    if not out["ok"]:
        print(f"Fix what failed, then resume with: phr-fleet apply {batch.id}")
    return 0 if out["ok"] else 1


def cmd_apply(args, settings):
    if BATCH_ID_RE.fullmatch(args.id):
        return _apply_batch(args, settings)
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
    if args.confirm is None:
        _print_plan_text(plan)
    if not _confirm(args, plan):
        print("Aborted.")
        return 1
    try:
        # The plan loaded, guarded and confirmed above is the one applied (no second read).
        results = combined.apply_plan(ado, settings, plan, continue_on_error=args.continue_on_error)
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
        run_id = (r.get("result") or {}).get("run_id")
        if run_id is not None:                   # a run step: the run it started
            web = (r.get("result") or {}).get("web_url")
            print(f"    run id: {run_id}" + (f"  {scrub(str(web), cap=500)}" if web else ""))
        note = (r.get("result") or {}).get("detail")
        if note:
            print(f"    note: {scrub(str(note), cap=500)}")
        if r["status"] in ("failed", "skipped"):
            bad += 1
    print(f"\nSummary: {len(results) - bad} ok, {bad} failed or skipped")
    if any(r["status"] == "waiting" for r in results):
        print("A step is waiting for a run an earlier step started: apply the same plan again once that run "
              "passed (check it with run_status).")
    return 1 if bad else 0


# -------------------------------------------------------------------- main
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="phr-fleet", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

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

    p = sub.add_parser("sheet-template", help="write a blank batch sheet (.xlsx) to fill in")
    p.add_argument("path")
    p.set_defaults(func=cmd_sheet_template)

    p = sub.add_parser("batch-plan", help="plan a batch from a sheet (changes nothing)")
    p.add_argument("sheet", help=".xlsx or .csv")
    p.set_defaults(func=cmd_batch_plan)

    p = sub.add_parser("batch-show", help="show a saved batch for review")
    p.add_argument("id")
    p.set_defaults(func=cmd_batch_show)

    p = sub.add_parser("batch-replace", help="re-plan one client of a batch into a new batch (changes nothing)")
    p.add_argument("id")
    p.add_argument("client")
    p.set_defaults(func=cmd_batch_replace)

    p = sub.add_parser("sync-all", help="plan syncing the release template onto every client, "
                                        "as batches (changes nothing)")
    p.add_argument("--first", type=int, default=0, metavar="N", help="a small first batch of N clients")
    p.add_argument("--allow-stage-removal", action="store_true")
    p.add_argument("--allow-sync-loss", action="store_true",
                   help="accept dropping stage secret variables and release variable groups")
    p.set_defaults(func=cmd_sync_all)

    p = sub.add_parser("batch-rollback", help="plan restoring what a batch changed (changes nothing)")
    p.add_argument("id")
    p.set_defaults(func=cmd_batch_rollback)

    p = sub.add_parser("apply", help="apply a saved plan or batch (writes to PRODUCTION)")
    p.add_argument("id", help="a plan id, or a batch id (B...)")
    p.add_argument("--confirm", metavar='"<id> <n>"',
                   help="the plan or batch id and the number of clients it changes, instead of the prompt (CI use)")
    p.add_argument("--continue-on-error", action="store_true", help="plans only: run the steps after a failed one")
    p.set_defaults(func=cmd_apply)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        try:
            settings = Settings.from_env()
        except ValueError as e:   # an invalid batch setting names its variable
            raise ConfigError(str(e)) from None
        for notice in settings.notices:
            print(f"notice: {notice}", file=sys.stderr)
        return args.func(args, settings)
    except (ConfigError, AdoError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
