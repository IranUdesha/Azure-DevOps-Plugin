# ADR-0013: Make every change plan-first, idempotent and backed up

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Every target is production Azure DevOps, and an onboarding run touches many resources.

## Decision

Write tools only produce plans; only `apply` changes Azure DevOps, after confirmation. Every apply step is an idempotent `ensure_*` action, so re-running a plan skips completed steps. Release definitions are backed up to `~/.phr-devops/backups/` before every PUT, and a 409 revision conflict aborts that item.

## Alternatives considered

- Direct writes: no review, no safe re-run after partial failure.

## Consequences

- Partial failures are recovered by re-running the same plan.
- Runtime data lives outside the plugin folder, because plugin updates replace it.
