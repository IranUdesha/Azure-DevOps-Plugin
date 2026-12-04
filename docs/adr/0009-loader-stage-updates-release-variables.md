# ADR-0009: Use a loader stage that writes server names into the running release

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Deployment-group jobs choose their target machine by tag (e.g. `$(db_server_name)`) when the job starts, before any task runs. A value fetched by a task can't pick its own machine, and `task.setvariable` doesn't cross stages in classic releases.

## Decision

Each release starts with a Load Config stage on a Microsoft-hosted agent. It pulls App Configuration, fails fast naming any missing keys, reads the build tags, and updates the running release (REST `PUT …/_apis/release/releases/{id}`) with the four server names plus `run_dab` / `run_customizations`. Later jobs use those flags in their conditions. Only the release is changed, never the definition, and secrets are never written.

## Alternatives considered

- Per-client variable group for the four server names: native and documented, but values in two places.
- Updating the release definition: changes every future run and collides with concurrent releases.

## Consequences

- Community pattern, not a documented feature: must pass the Phase 3 proof of concept; fallback is the variable group.
- The build service identity needs Manage releases on the client definitions; the loader job needs OAuth token access.
