# ADR-0014: Take the Azure DevOps target only from environment variables

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Phase 0 read the organization, project and template release definition from environment variables, falling back to built-in defaults (`PeoplesHR`, `Production-Customizations`, `PHR-ABC`). Every target is production, so a silent fallback can point a user at the wrong organization or project without them noticing, and it ties the plugin to one organization.

## Decision

`ADO_ORG`, `ADO_PROJECT` and `PHR_TEMPLATE` are required environment variables with no built-in defaults. A value that is empty, blank or an unexpanded `${...}` counts as missing. Missing variables are reported together, by name: the CLI exits with an error, and each MCP tool returns the error while the server itself still starts. The plugin's `.mcp.json` forwards each variable as `${NAME:-}`. `ADO_PAT` keeps its existing rule (environment variable only); `PHR_DEVOPS_HOME` keeps its default `~/.phr-devops`.

## Alternatives considered

- Keep the defaults: simplest, but a missing variable is silently replaced with production values.
- A settings file in the plugin: replaced on every plugin update, and a place where secrets could be stored by mistake.
- Plugin `userConfig` prompts: possible later for onboarding convenience; it still needs no built-in target.

## Consequences

- Every user sets three more user environment variables once; the install guide lists the PeoplesHR values.
- The target is always explicit, and `whoami` shows it.
- The plugin can point at another organization or project without a code change.
