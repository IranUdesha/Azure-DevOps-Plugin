# ADR-0012: Seed new client repos from a clean PHR-TEMPLATE repo

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

PHR-ABC is a real client repo with client-specific scripts.

## Decision

New client repos are imported from a clean `PHR-TEMPLATE` repo: folder skeleton, empty `dep.xml` files, a generic CI that validates both `dep.xml` files (fixes gap G1), `.gitignore` and README.

## Alternatives considered

- Import from PHR-ABC: copies client-specific content.

## Consequences

- One more repo to maintain; template changes apply to new clients only.
