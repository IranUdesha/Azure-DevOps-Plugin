---
name: client-runs
description: Read, queue and check PHR pipeline runs in Azure DevOps: list builds and releases, show why one failed, queue a client's CI, create a release, redeploy a stage or run the Onboarding release. Use when the user asks about a build or release, whether a deployment passed, why it failed, or wants to run or redeploy one.
---

# phr-fleet pipeline runs

Look at runs (CI builds and classic releases) and, after the user's typed approval, start one. Every target is PRODUCTION Azure DevOps: a CI run on `main` creates a release and deploys to the client's servers. Claude explains; the tools check.

**Start with `check_connection`.** If it is not `OK`, stop and point the user to `/phr-fleet:setup`. A 403 on the `runs` line names the missing scope: Build (Read) or Release (Read).

**Any client.** Run plans may target any client (ADR-0028 lifted the ADR-0026 test phase); the template's pipelines may be run too, never written. One plan is one client, and every start needs the user's typed `"<plan id> 1"`. `run_plan_initiate` refuses a `db_server_name` or `db_name` that differs from the client's own release definition variables; when the definition lacks one, the plan warns (`attention:`) and you confirm the value with the user. Never change a value just to get past a refusal. Reading (`run_list`, `run_show`, `run_status`, `run_explain`) works for every client.

## Read

1. `run_list` for a client (`client`, `kind="ci"` or `"release"`) or for a named definition such as `Onboarding` (`definition`, `kind="release"`). Newest first; `top` and `status` narrow it.
2. `run_show` for one run (`build_id` or `release_id`). A release lists every stage, the tags of the build it came from, which stages those tags expect, and the verdict.
3. `run_status` is the short form for polling.
4. `run_explain` says why a run failed: the failed stage, job and task, the messages Azure DevOps recorded, and the step that failed first.

Verdicts: `passed` (every expected stage succeeded), `failed`, `running`, `waiting_for_approval`, `no_stages_selected` (the build's tags selected no stage, so nothing was deployed: a failure for onboarding) and `unknown` (a stage trigger the plugin cannot read; never read it as passed, look at the release in Azure DevOps). Stages the tags did not select are listed for information and not counted. Approvals are given by a person in Azure DevOps: say who it is waiting for and stop.

**`log_tail`.** `run_explain` returns the messages Azure DevOps recorded. Use `log_tail=True` only when they are not enough, and tell the user first: release logs are known to print credentials, and the masking is best-effort. Never repeat a log line elsewhere (a plan, a note, a message to another person) and never ask for one.

## Start a run

Each plan tool saves a one-step plan and starts nothing:

| Want | Tool |
|---|---|
| Queue the client's CI (on `main` this deploys) | `run_plan_ci` |
| Create a release when the automatic one did not happen | `run_plan_release` |
| Redeploy one stage of an existing release | `run_plan_redeploy` |
| Create the client's database users and DAB database (Onboarding; needs `default_schema` and the client's location values) | `run_plan_initiate` |

Read the plan with the user: the step, the warnings and what it will deploy. A redeploy reuses the variables copied when the release was created. The Onboarding release always runs with `rotate_password` and `update_location` off; they stay manual, never offer to turn them on. Whether DAB runs follows the client's history (a re-run after a success skips it), and a client whose earlier DAB failed is flagged in the plan. While an earlier Onboarding release for the client is still running, the plan is refused: wait for it to finish. If it will never finish, the user may abandon that release in Azure DevOps themselves; Claude never does it and never plans around the refusal.

Then ask the user to type `"<plan id> 1"`: the plan id, a space, and 1 (a run plan changes one client). Never fill in the confirmation yourself. Call `apply` only after the user typed it and answered the permission prompt for `apply` themselves. `apply` returns at once with the run id and link: it does not wait for the run.

**Apply twice never starts two runs.** Each started run is recorded locally, before the start call. If the answer was lost, the step fails with "outcome unknown": run `run_list` to see whether it started (`run_list(client=..., kind="ci")` for a CI run, `run_list(client=..., kind="release")` for a release or a redeploy, `run_list(definition="Onboarding", kind="release")` for the Onboarding release; the message names the call), and do not apply the plan again; a re-apply refuses until the run is found. If `run_list` shows the run, poll it with `run_status`; do not make a new plan. Make a new plan only when no run started.

## Watch the run

Call `run_status` with the run id, then again every 30 to 60 seconds until the state is final. A release takes minutes; do not poll faster.
- For a build: when it succeeds, the state is `waiting_for_release` until the automatic release exists, and `run_status` then gives its `release_id`. Keep polling with `run_status(release_id=...)` until the verdict is final. No release 10 minutes after the build finished is a failure ("no release was created: check the CD trigger"); a build on a branch other than `main` may not trigger a release at all.
- A failed run, or a build that is `partially_succeeded` (a failure here too): call `run_explain`, tell the user what failed and stop. Do not redeploy or re-queue unless the user asks.
- `waiting_for_approval`: report who the stage waits on (see `run_show`) and stop polling until the user says it was approved.
- If the user leaves while the run is still going, do not keep polling: give the run id and say to ask again for `run_status` of it later.

For onboarding steps 9 and 10, use the `client-onboard` skill: for a new client they are the last two steps of its onboarding plan, approved once (ADR-0029).
