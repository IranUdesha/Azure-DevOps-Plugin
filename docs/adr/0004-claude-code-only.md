# ADR-0004: Support Claude Code only

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Plugins with local MCP servers run in Claude Code. Claude chat can read skills but has none of the plugin's tools.

## Decision

The plugin targets Claude Code (CLI, IDE or the desktop Code tab). Every skill begins with a check: if the `phr-devops` tools are missing, stop and tell the user to run the task in Claude Code.

## Alternatives considered

- Supporting chat or Cowork: would need a separate local MCP setup and can't prompt for a PAT.

## Consequences

- Requests made in chat are redirected, not executed.
