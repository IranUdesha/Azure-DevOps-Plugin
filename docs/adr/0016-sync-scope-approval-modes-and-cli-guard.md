# ADR-0016: What sync replaces, approval modes, and how the CLI applies the write guard

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

The final Phase 2 review found three points that ADR-0015 leaves unclear or states imprecisely:

1. Sync rewrites more of a client definition than "settings changed" suggests.
2. Approval modes were sent with sequential ranks even when "any" was meant.
3. ADR-0015 says the CLI "skips" disallowed steps. In fact the CLI never refuses the whole plan up front.

It also found that a create without a deployment group would deploy a new client to the template's servers.

## Decision

- **Sync scope.** Sync keeps only the client's identity fields:
  - name, ids and path
  - CI definition and trigger branch
  - deployment group and approvals
  - stage variable groups
  - release-level variable values and secret names

  Everything else comes from the template. That includes stage-scoped variables (stage secret variables too), release-level variable groups, and other stage settings: conditions, options, gates, schedules and retention.

  Every sync or update step lists what will change, per stage and by name only, in `changes`. The list never shows values; a secret appears by its name only.
- **Create needs a deployment group.** `release_plan_create` refuses to plan without an explicit `deployment_group` id greater than 0. The plan warns when server-name variables or the deployment group would keep the template's values.
- **Approval modes.** Each mode maps to the Azure DevOps UI options:
  - `all`, the default: every approver, in any order.
  - `any`: any one user.
  - `sequence`: every approver, in the listed order. This is what `all` meant before this ADR.

  `isNotificationOn` is sent as `false`. Approver order does not affect the plan hash or the "unchanged" check.
- **CLI write guard.** The CLI `apply` does not check the whole plan up front:
  - Allowed steps run.
  - A step whose target is outside `PHR_WRITE_TARGETS` is reported `failed` if it would change something, or `unchanged` if it is already current.
  - Without `--continue-on-error`, the steps after the first failure are `skipped`.

  The MCP `apply` refuses the whole plan up front. Neither writes a disallowed target. This replaces the CLI wording in ADR-0015's fourth decision bullet.

## Alternatives considered

- Make sync merge client and template stage variables. That is harder to reason about and drifts from the template, which ADR-0013's single template is meant to avoid.
- Add the MCP up-front check to the CLI. That is possible later. The current behaviour is safe, and the Phase 7 pipeline route may want per-step results.

## Consequences

- Before `PHR_WRITE_TARGETS` is widened (Phase 8), check that no client relies on its own stage variables or release-level variable groups. Read `changes` before approving any sync.
- The approval-mode mapping comes from Microsoft's documentation. It is confirmed live on `PHR-ZZTEST` by applying each mode and re-planning to "unchanged".
