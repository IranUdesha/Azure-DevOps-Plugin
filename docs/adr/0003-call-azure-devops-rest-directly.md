# ADR-0003: Call the Azure DevOps REST API directly; don't bundle Microsoft's ADO MCP server

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Microsoft's Azure DevOps MCP server exists, but it is Node-based, can't manage classic release definitions, and has no plan/apply safety.

## Decision

`phr-devops` calls the Azure DevOps REST API itself, authenticating with the developer's PAT from the `ADO_PAT` environment variable. Microsoft's server is not bundled.

## Alternatives considered

- Bundle Microsoft's server: needs Node; skills could drift onto tools without plan/apply.

## Consequences

- Every tool the workflows need must be built in `phr-devops`.
- Developers who want general Azure DevOps browsing can install Microsoft's server separately.
