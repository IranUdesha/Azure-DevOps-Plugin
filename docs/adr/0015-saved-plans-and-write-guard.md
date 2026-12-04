# ADR-0015: Save release plans as inputs and a hash, and guard writes by target

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

ADR-0013 makes every change plan-first. Release definitions are large and hold secret variables, so a saved plan must not copy them, and a plan made earlier must not be applied to a definition that has changed since. Every target is production, so a mistaken plan must not be able to reach a client that is not meant to be written yet.

## Decision

- **Plan files hold inputs, not bodies.** A step in `~/.phr-devops/plans/<plan_id>.json` stores the inputs it was made from, the template and target revisions, and a SHA-256 hash of the masked rendered body. It never stores a definition body.
- **Apply re-renders.** Apply builds the body again from the saved inputs and the live definitions. It stops, with "create a new plan", if the target revision, the template revision or the body hash differs, or if a required value is missing. The org, project and template must match the settings the plan was made with. A rollback step also checks the backup file's hash.
- **Write guard.** `PHR_WRITE_TARGETS` is a comma-separated list of client names that may be written. It defaults to `PHR-ZZTEST`. The template is never writable, even if listed. The guard is checked when a plan is made and again at apply.
- **Apply refuses the whole plan** if any step's target is not in `PHR_WRITE_TARGETS`. In MCP this check runs up front, before any step runs. The CLI with `--continue-on-error` skips the disallowed steps instead. Neither writes a disallowed target.
- **Secrets are created empty.** Create and sync never read or send secret values. A new secret variable is created with an empty value, and the value is set in Azure DevOps. Secrets are passed as names only.
- **Sync keeps the client's identity.** Sync keeps each client's CI definition, trigger branch and secret variable names from the live client definition. A trigger-branch change in the template does not reach clients through sync; use `release_plan_update` for that.
- **Local route only.** Plans carry `route: local` until the pipeline route arrives in Phase 7.
- **Apply needs the plan id typed back.** The MCP `apply` tool takes `confirm` equal to the plan id, and the CLI asks for the plan id unless `--yes` is passed.

## Alternatives considered

- Store the full rendered body in the plan: exact, but copies secret-bearing definitions to disk and makes stale plans harder to detect.
- Re-plan silently at apply: no review of what is actually written.
- Allow all clients by default: one mistaken `all_clients` plan could change every client.

## Consequences

- A stale plan fails closed and is replaced by a new plan; re-running a finished plan changes nothing.
- Until `PHR_WRITE_TARGETS` is widened (Phase 8), only `PHR-ZZTEST` can be written, and `all_clients` plans list every other client as a step error.
- Known limit: if a PUT is applied by the server but the response is lost, the step is reported as failed. Re-running the plan then reports a stale plan or no change. It never double-writes, because the revision is checked.
- Known limit: plain variable values are stored in plan inputs. Values whose names look secret-like are still stored when the caller passes them as plain variables. Secrets must be passed as secret names only. Values that look like credentials (for example `token=...`) are rejected.
- Backup file names have one-second resolution, so two backups of the same revision within one second overwrite each other.
