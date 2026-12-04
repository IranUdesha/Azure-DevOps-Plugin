# ADR-0011: Route privileged writes locally or through a pipeline, by permission

- **Status:** Accepted
- **Date:** 2026-12-04
- **Decision owner:** Senior DevOps Engineer

## Context

Creating groups, setting permissions and editing policies need admin-level rights. Giving every developer's PAT those rights is a risk.

## Decision

Every plan is built locally (read-only). The server checks the caller's permissions for every planned write in one call (`_apis/security/permissionevaluationbatch`). All granted: apply locally. Any missing: queue the `PHR-Onboarding` pipeline, which runs the same code as a service principal (workload identity federation) after the DevOps Engineer approves. A local apply refused partway hands the same plan to the pipeline. `route=pipeline` forces the audited path.

## Alternatives considered

- Pipeline-only: one path and one audit trail, but slower for admins.
- Local-only: every task owner needs admin rights.

## Consequences

- Two execution paths to test; local applies are audited only locally until a central audit sink exists.
- One approver until a backup approver is added.
