# ADR-0006: Use live Azure DevOps definitions as the record; no client YAML or registry repo

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Once values move to App Configuration, a client's release definition holds very little of its own data. Keeping a separate client record would duplicate state.

## Decision

Client state is read from the live definitions (and App Configuration). What a correct client looks like (template IDs, branch policies, group names, permission sets) lives in `plugins/phr-devops/standards/`, versioned with the code. Release definitions are backed up before every write; Azure DevOps keeps definition revisions.

## Alternatives considered

- `PHR-Client-Registry` git repo: PR review and long history, but a second source of truth.
- App Configuration as the record: no pre-change review; developers would need write access to the whole store.

## Consequences

- No drift between a record and reality.
- No PR review of a client's desired state; the plan/approval step replaces it.
