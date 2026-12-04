# ADR-0007: Keep runtime values in one Azure App Configuration store, one label per client

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Server names, DB names and credentials are copied into every release pipeline. A DB move or password change means editing each pipeline.

## Decision

One App Configuration store holds runtime values. The key names are the same for every client; the label is the client code (e.g. `db_server_name` / `ril`), plus a `shared` label for common values. Each job pulls `shared`, then its client label. The Free tier is used for the proof of concept only; production uses Standard.

## Alternatives considered

- Key Vault for every value: all values become secrets and are masked in logs (e.g. a client code `abc` or port `4001` everywhere).
- Key prefixes per client: harder to query one key across all clients.
- Separate prod/non-prod stores: deferred; one store for now.

## Consequences

- A DB move becomes a change to App Configuration only (plus targeting, see ADR-0009).
- Free tier: 1,000 requests/day and no SLA, so Standard is required before migrating clients.
- Store-level access: anyone who can read the store reads every client's values.
