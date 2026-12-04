# ADR-0001: Deliver the tooling as a Claude Code plugin in a private marketplace

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Client onboarding and release-pipeline maintenance across 100+ PHR clients is manual. The tooling must reach several developers, grow to cover more Azure DevOps tasks over time, and stay private to the organization.

## Decision

Ship one plugin, `phr-devops`, from the private GitHub repo `PHR-DEVOPS-PLUGINS`, which acts as a plugin marketplace able to hold more plugins later. The plugin bundles skills, standards and one MCP server. New capabilities are added as toolsets (`release`, `repos`, `pipelines`, `policies`, `security`, `onboarding`) inside that one server, not as new servers.

## Alternatives considered

- A standalone CLI only: no guided workflow, no prompt-driven input.
- One plugin per capability, each with its own server: installed plugins are copied into Claude Code's cache, so plugins can't share server code by path.

## Consequences

- Skills and server are versioned and shipped together, so they can't drift apart.
- One server grows over time; toolsets must stay loosely coupled and switchable.
