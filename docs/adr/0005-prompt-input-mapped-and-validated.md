# ADR-0005: Take input from the developer's prompt, mapped and validated by Claude

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Developers should describe a client in plain words rather than fill in configuration files.

## Decision

Skills define the required fields and derivation rules (e.g. repo = `PHR-<CODE>`). Claude maps prompt values to fields and asks for anything missing or ambiguous; it never guesses. The tools validate values against Azure DevOps, and the plan shows each mapping before apply. Prompts never contain secrets; secrets are generated or set in Key Vault.

## Alternatives considered

- YAML files per client: extra artifacts that drift from reality.

## Consequences

- Mapping mistakes are caught by validation and the confirmed plan, not afterwards.
