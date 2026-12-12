# ADR-0025: Runs are plan steps applied by `apply`; templates may be run, never written

- **Status:** Accepted
- **Date:** 2026-12-09
- **Decision owner:** Senior DevOps Engineer
- **Refines:** hard rules 9 and 10 in `CLAUDE.md` (their wording; no accepted ADR is changed)
- **Design:** [docs/superpowers/specs/2026-12-09-pipeline-runs-design.md](../superpowers/specs/2026-12-09-pipeline-runs-design.md)

## Context

Every tool so far works on definitions: repos, CI definitions, release definitions, groups, policies. Nothing reads or starts runs, so a CI build, a release, a redeploy of one stage, or the Client-Initiate release is done by hand in the Azure DevOps UI, and a new client is known to work only after someone queues and watches its first release.

A run is not a definition change, but it is just as much a change to PRODUCTION: a CI run on `main` creates a release automatically, and the release deploys to the client's servers. Client-Initiate stage 2 (DAB Init) is not idempotent: it rotates the DAB user's password and overwrites `DAB_info`. The DevOps Engineer wants the plugin to queue runs, read their status and failures, and prove an onboarded client end to end, without a second write path.

Hard rule 9 says write tools only produce plans and only `apply` changes Azure DevOps. Hard rule 10 says templates are never written and every apply needs the typed plan or batch id and the number of clients (ADR-0020). Both have to keep holding.

## Decision

- **Runs are plan steps.** `run_plan_ci`, `run_plan_release`, `run_plan_redeploy` and `run_plan_initiate` read Azure DevOps and save a one-step plan (step kinds `run_ci`, `run_release`, `run_redeploy`, `run_initiate`). They start nothing. Only `apply` starts a run, after the user types `"<plan id> 1"` (ADR-0020's format; one client per run plan). Rule 9 stays true as written: a run plan is a plan.
- **Read tools are separate and read-only.** `run_list`, `run_show`, `run_status` and `run_explain` need only Build (Read) and Release (Read). `run_status` is the short form for polling: it returns at once and the skill calls it again, so no background process exists.
- **Run steps use a run guard, not the write guard.** `guard_run` replaces `guard_target` for run kinds. It checks that the plan's organization and project match the settings, the target is a canonical client name, and the definition the step names is that client's own (its CI definition, its release definition, or the Client-Initiate definition with that client's code). A step kind starting `run_` always goes to the run guard and never reaches `guard_target`, a kind starting `ensure_` never uses the run guard, and a kind that is neither raises when the registry is built.
- **Templates may be run, never written.** Rule 10 is read as: no `ensure_*` step, and no definition write, ever targets a template (`guard_target` and `guard_not_template` are unchanged). A run step may target the template, because running it changes no definition. The template is not a production environment: it may be run and re-run freely.
- **An apply never starts a run twice.** A record is written to `~/.phr-fleet/runs/<plan id>-<step id>.json` before the start call (exclusive create), POSTs are never retried, and a start whose outcome is unknown (timeout, dropped connection, 5xx) leaves the record as "outcome unknown". A re-apply then refuses until the run is found by its marker (a build tag or the release description, `phr-fleet-<plan id>-<step id>`; a redeploy: the stage's attempt number) or the user makes a new plan. If the run is found, it is polled with `run_status`; a new plan is made only when no run started. A 4xx answer, where nothing started, removes the record.
- **Success is judged by the stages the tags select.** The run passes only when every stage the build's tags select (and whose predecessors are selected) has succeeded. A stage trigger the plugin cannot read makes the verdict `unknown`, never `passed`; a build whose tags select no stage is `no_stages_selected`.
- **Failure text is scrubbed and never saved.** `run_explain` returns the issues Azure DevOps records; log lines only with `log_tail=True`, masked on a best-effort basis. Log text never goes into a plan, a run record or the audit log, which hold run ids and statuses only.
- **New setting `PHR_INITIATE_RELEASE`** (plugin option `phr_initiate_release`, default `Client-Initiate`): the name of the Client-Initiate release definition. The plugin only runs it.
- **Onboarding gets two run plans after the eight configuration steps:** step 9, Client-Initiate, and step 10, the client's CI and its automatic release. Each is approved separately, so a failed smoke test never blocks re-applying the setup, and step 10 is planned only after step 9 passed.
- **Client-Initiate always runs with `rotate_password` and `update_location` off.** `run_dab` follows the client's history: no earlier release, `true`; an earlier succeeded DAB Init, `false`; an earlier DAB Init that failed or never ran, `true`, flagged in the plan.
- **PAT scopes.** No new scope: `apply` of `run_ci` needs Build (Read & execute), and of the other kinds Release (Read, write & execute), both already on the admin PAT.

## Alternatives considered

- **B: a separate `run_queue` tool with its own confirmation.** Simpler to write, but a second write path: it breaks rule 9, and duplicates the guard, the audit and the typed confirmation that ADR-0020 keeps in one place.
- **C: hand runs to the `PHR-Onboarding` pipeline (Phase 7).** An audited service principal, but Phase 7 is not built. It can be added later on top of this decision, as ADR-0011 does for other writes.
- **Treat a run as an `ensure_*` step on the write guard.** Rejected: the write guard refuses the template, which the test phase (ADR-0026) needs to run, and widening it would weaken the rule that protects the templates from writes.
- **Wait for the run inside `apply`.** Rejected: runs take minutes, an MCP call must not hang, and the verdict has its own read tools.

## Consequences

- `apply` and the CLI `apply` handle run plans through the same core. A run plan names one client, so its confirmation is `"<plan id> 1"`; batches hold no run plans.
- `check` for a run step means "has this step already started its run?": a second apply is `unchanged` and names the run id.
- Starting a run is a production deployment. The plan text says so, and the skills ask for the typed confirmation as for every other apply.
- Hard rules 9 and 10 in `CLAUDE.md` are reworded to say that run plans are plans and that templates may be run but never written.
- Run scope is limited while the tools are checked: see ADR-0026.
- Plugin version 0.11.0.
