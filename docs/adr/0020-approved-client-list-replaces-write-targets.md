# ADR-0020: Replace the `PHR_WRITE_TARGETS` allowlist with an approved client list and a typed client count

- **Status:** Accepted
- **Date:** 2026-12-07
- **Decision owner:** Senior DevOps Engineer
- **Supersedes:** ADR-0015, in part (the `PHR_WRITE_TARGETS` allowlist). The saved plans, hashes and per-step target check of ADR-0015 and ADR-0018 stay.
- **Replaces:** `CLAUDE.md` hard rule 10 ("Test writes only against `PHR-ZZTEST` until Phase 8")

## Context

ADR-0015 lets `apply` write only to clients listed in `PHR_WRITE_TARGETS`, default `PHR-ZZTEST`. That was the right brake while the tool was new. Phase 6 onboards and changes many clients at once. An allowlist that must list every client before a batch can run is in the way: it is edited outside the conversation, it says nothing about how many clients one apply touches, and it does not stop a plan that grew after it was reviewed.

The DevOps Engineer decided that the safety is better placed in the approval itself: the person who approves sees the clients, and types how many there are.

## Decision

- **`PHR_WRITE_TARGETS` is removed as a gate.**
  - The setting and the plugin option go. `Settings` has no `write_targets`; `can_write(name)` is true for any client name that is not a template.
  - A value that is still set is ignored, with one notice: "PHR_WRITE_TARGETS is no longer used (ADR-0020): every apply asks for the plan id and the number of clients".
- **Templates stay blocked.**
  - `PHR_RELEASE_TEMPLATE` and `PHR_REPO_TEMPLATE`, and any resource that resolves to a template's id, are never written: at plan time, at apply, and in every ensurer (ADR-0018).
- **Every plan and batch lists the clients it changes, and apply asks for the count.**
  - `confirm` is the plan id (or batch id) followed by the number of distinct clients with at least one step, for example `20261207-093000-a1b2c3 1` or `B20261207-093000-d4e5f6 42`.
  - The number is fixed when the plan is made (`affected_clients(plan)`). A wrong id, a wrong count or a plan that grew is refused before anything runs.
  - The user types it. The `next` text the plan tools return names the clients and the format, and never fills the confirmation in for the model.
  - The CLI's `--yes` becomes `--confirm "<id> <n>"`; without it the CLI prompts for the same text.
- **Batch settings.** `PHR_BATCH_MAX` (default 100 clients), `PHR_APPLY_WORKERS` (default 4, allowed 1 to 8) and `PHR_MCP_BATCH_MAX` (default 20) are plugin options, passed to the server as environment variables. An empty value means the default; an invalid one is refused naming the variable.
- **Wider writes must not hide losses.** A template-wide sync can now reach any client, so `release_plan_sync` runs the same sync-loss check as a single-client change. A client whose sync would drop a stage secret variable or a release variable group is listed in `step_errors` and gets no step, unless `allow_sync_loss` is set. Other losses are warnings.
- **Recommended, not enforced:** run a new kind of change on one or two clients first.

## Alternatives considered

- **Keep the allowlist and add the typed count.** Rejected: two gates for one question; the list would still have to be edited before each batch.
- **Allow any client with the plan id alone as confirmation (no count).** Rejected: the count is what makes the approver look at how far a plan reaches, and it catches a plan that grew.
- **Keep the typed text out of the model's reach by a separate channel.** Not possible in the MCP tool contract; instead the instructions to the model say the user types it, and the CLI prompts the user directly.

## Consequences

- No client needs to be allowed before it can be written; `PHR-ZZTEST` is no longer special. The only hard block is the templates.
- Existing plan files stay valid; the count is derived from the plan's steps.
- The apply tool's `confirm` format changes (`<id> <n>`), and so do the CLI flags (`--yes` removed). Callers of the CLI in CI must pass `--confirm`.
- Tests that asserted "not in PHR_WRITE_TARGETS" now assert the template refusal or the count refusal.
- Rule 10 in `CLAUDE.md` is reworded to match.
