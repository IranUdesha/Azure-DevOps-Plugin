# ADR-0029: Onboarding runs (steps 9 and 10) are part of the onboarding plan and approved once

- **Status:** Accepted
- **Date:** 2026-12-13
- **Decision owner:** Senior DevOps Engineer
- **Supersedes in part:** ADR-0025 (onboarding steps 9 and 10 as separate run plans, each approved on its own); ADR-0020 (a typed confirmation on every apply), for this one kind of plan only. Both are kept as written.
- **Depends on:** ADR-0020, ADR-0022, ADR-0023, ADR-0025, ADR-0027, ADR-0028

## Context

Onboarding a client took three approvals: the setup plan (steps 1 to 8), the Onboarding release (step 9) and the first CI build (step 10). The DevOps Engineer approves all three anyway, in that order, so the extra approvals added typing, not safety.

Step 10 may start only after step 9's release passed, which takes minutes, and `apply` returns as soon as a run starts. So one plan cannot finish in one `apply`.

While planning step 9, the skill also asked the user to confirm two things before the Onboarding release:

- that the `srv-<db_server_name>` App Configuration entries exist (the DB server's provisioning login);
- that the client's database exists.

The provisioning login (the "SA login") comes from a variable group that every run uses. A missing prerequisite fails the release's first stage before it changes anything. The plans also told the user to set `db_user_pw` in Azure DevOps. But the Onboarding release generates it and pushes it to App Configuration, and the client's release reads it from there at release time.

A new client that was not given its own values inherited the release template's `db_server_name`, `db_name`, `db_server_ip`, the server names, `site_name`, `port` and `client_name`. For example, `PHR-ABC`'s `db_server_name` is `az-qa-db02`, and its `client_name` is `abc`. Only a warning said so. With step 9 in the same plan, the Onboarding release would publish those template values to App Configuration under the new client's label.

## Decision

- **One plan.** With `email` and `default_schema`, `client_plan_onboard` ends with two run steps after the setup steps:
  - `run_initiate`, the Onboarding release (step 9);
  - `run_first_ci`, the client's first CI build on `main` (step 10).

  `skip_runs=True` plans the setup only. Batches never add runs (`guard_plan(..., allow_runs=False)` is unchanged).
- **Values given once.** Step 9 takes `db_server_name`, `db_name`, `site_name`, `db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name` and `port` from the client's own variables, the same values the new release definition gets. At plan time it does not read the client's release definition, which an earlier step creates. Apply still compares them (ADR-0028).
- **`run_first_ci`.**
  - The step names the client's CI definition and resolves it by name when it runs.
  - It starts only when step 9's own Onboarding release passed. That release is found through step 9's run record, never as "the latest release for the code".
  - While that release runs, waits for an approval or has a verdict the plugin cannot read yet (`unknown`), the step is `waiting`. If it fails, the step fails and the build never starts.
  - No definition id is pinned at plan time, so two CI definitions with the client's name refuse the step.
  - The run guard treats it like `run_ci`: the definition must be the client's own.
- **A `waiting` status** (`core.plans.Waiting`):
  - The step's check returns it while a run started by an earlier step has not finished.
  - It is not a failure, and nothing is changed. The later steps of the plan are `waiting` too.
  - Applying the same plan again later continues.
- **Runs follow only a fully successful plan.** Every run step requires that every earlier step succeeded (`requires_prior_success`), even with `continue_on_error`.
- **Approved once.**
  - The user types `"<plan id> 1"` once.
  - When that typed confirmation is accepted for a plan that holds a `run_first_ci` step, the server records it in `~/.phr-fleet/approvals/<plan id>.json`.
  - For 24 hours, `apply` of that same plan may leave `confirm` empty, but only once the plan's Onboarding release has started (its run record says `started`). Until then the setup steps may still run, and they need the typed confirmation: a first apply that stopped before step 9 is re-applied with the typed text, as before.
  - Only the MCP `apply` writes the record. A plan applied from the terminal (`phr-fleet apply`) asks for the typed confirmation every time.
  - Every other plan, and every batch, still needs the typed confirmation on every apply.
  - Claude never re-sends the user's typed text. It calls `apply` with no `confirm`, and only after `run_status` says step 9 passed.
- **No confirmation questions for prerequisites the run checks itself.** The `srv-<db_server_name>` and "database exists" prompts are removed from the plan text and the skill. `db_user_pw` (`RUNTIME_SECRETS`) is still created empty, without the "set its value in Azure DevOps" warning. The general secrets note appears only when another secret needs a value.
- **A new client gives its own values.**
  - A release create (single plan, onboarding or batch) is refused unless the client gives non-empty values for `db_server_name`, `db_name`, `db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name`, `site_name` and `port` (where the template has them).
  - `client_name` is set from the client code unless given.
  - Sync and update are unchanged.
- Plugin version 0.13.0 becomes 0.14.0.

## Alternatives considered

- **Keep three approvals.** Rejected: the user asked for one, and the order and gates are enforced by the server, not by the approval.
- **Let `apply` wait inside the server until step 9 finishes, then start step 10.** Rejected: an MCP call that blocks for many minutes can time out, and it holds the session.
- **Have Claude re-send the user's typed confirmation on the second apply.** Rejected: that is Claude filling in the confirmation, which ADR-0020 forbids. The server-side record is narrower: one plan, 24 hours, only plans with a gated step.
- **Make the onboarding plan refuse a missing value only for step 9.** Rejected: the same wrong value in the release definition would still deploy to the template's servers.

## Consequences

- A new client is onboarded and proven with one typed approval and two `apply` calls.
- A failed Onboarding release stops the plan at step 10. If someone redeploys the failed stage in that same release in Azure DevOps and it passes within 24 hours, applying the plan again starts the build: the gate reads that release's current verdict. Otherwise the fix is a new `run_plan_initiate`, then `run_plan_ci`, each approved on its own.
- Every client onboarding, batch rows included, must now give the eight client values. Plans that relied on inherited template values are refused with the names of the missing values.
- A release-create step saved by 0.13.0 (`release_plan_create`, an onboarding plan or a batch onboard row) that has not been applied is re-rendered at apply. It is now refused as stale (missing client values, or the `client_name` default changes the body): make the plan again. Other plans are unaffected. A 0.13.0 onboarding plan has no run steps.
