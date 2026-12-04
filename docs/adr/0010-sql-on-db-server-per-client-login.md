# ADR-0010: Run SQL scripts on the DB server agent with a per-client SQL login

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

No central runner pool is available, so SQL scripts keep running on the DB server's deployment-group agent against `localhost`. Production SQL servers are shared, some hosting about 100 client databases.

## Decision

Each client has its own SQL login with `db_owner` on its own database only. The password lives in Key Vault and reaches the pipeline through App Configuration. Creating these logins is a pinned item (manual today).

## Alternatives considered

- One SQL login for all databases: one leak exposes every client; rotation touches all at once.
- Remote execution from a runner pool: not available.

## Consequences

- DB moves must recreate the login with the same SID so the database user isn't orphaned.
- One agent on a shared DB server runs one job at a time, so releases may queue.
