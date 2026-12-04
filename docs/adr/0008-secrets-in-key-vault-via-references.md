# ADR-0008: Keep secrets in Key Vault, referenced from App Configuration

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Passwords and API keys must not live in pipeline definitions or in plain configuration.

## Decision

Secrets live in Key Vault (e.g. `ril-db-user-pw`). App Configuration holds a Key Vault reference under the generic key (`db_user_pw`). Pipelines read App Configuration only; the export task resolves the references on the agent and registers the values as secrets.

## Alternatives considered

- Locked secrets in per-client variable groups: still stored in Azure DevOps, rotation per client.
- A Key Vault task per pipeline with client-specific secret names: breaks the identical template.

## Consequences

- The release service connection needs App Configuration Data Reader and Key Vault Secrets User.
- Agents need outbound access to `*.azconfig.io` and `*.vault.azure.net` (confirmed).
