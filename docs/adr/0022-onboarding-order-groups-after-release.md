# ADR-0022: Onboard a client with its groups after the release pipeline

- **Status:** Accepted
- **Date:** 2026-12-07
- **Decision owner:** Senior DevOps Engineer
- **Supersedes in part:** ADR-0018 and ADR-0019 (the onboarding order only)

## Context

ADR-0018 set the onboarding order. ADR-0019 added the access step at the end. Together they give:

repo → groups → permissions → CI → policies → release → access

The DevOps Engineer wants the client's security groups created after the CD (release) pipeline exists. The groups then get their permissions on:

- the repo (copied from the repo template, ADR-0018);
- each pipeline;
- the project ("View project-level information").

The pipeline and project permissions are the fixed read-only standard of ADR-0019.

## Decision

- **The onboarding order is now repo → CI → release → groups → permissions → policies → access.**
  - It is `ONBOARD_ORDER` in `toolsets/clients/plans.py`.
  - `client_plan_onboard` and every batch onboarding compose their plan in this order.
  - The "Onboarding step N of 7" line in each tool's description follows it, and `release_plan_create` now states it is step 3.
- **No step changes.** Each step writes what it wrote before. Only its place in the plan moves.
- **Why the order is safe** (checked in the code):
  - **CI** needs only the client repo.
  - **Release** needs only the client CI. Its approvers come only from e-mail addresses the user supplies, never from client groups, and client releases have no approvals.
  - **Groups** need only the project.
  - **Permissions** need the repo and the groups.
  - **Policies** need the repo, the CI (build validation) and the groups (required reviewers).
  - **Access** needs the groups, the CI and the release.
  - Apply runs the steps in plan order and stops at the first failure. No code besides `ONBOARD_ORDER` depends on the order.

## Alternatives considered

- **Add the group and access steps to the CI and release create plans.** Rejected:
  - it rebuilds tested steps;
  - it duplicates `access_plan_apply`;
  - ADR-0019 already rejected it.
- **Keep the old order.** Rejected: the DevOps Engineer wants the groups made once the pipelines they are given access to exist.

## Consequences

- If groups, permissions, policies or access fail, the client already has its repo, CI and release. Before, a failed groups step left only the repo.
- `client_plan_onboard` (and a batch `onboard` row) still refuses a client that has a release definition, because that is how an existing client is recognised (Phase 6). So the way to finish such a client is:
  - apply the same plan or batch id again (every step is an idempotent `ensure_*`, so finished steps come back unchanged);
  - or, if that plan is out of date, plan the rest with `group_plan_create`, `permissions_plan_apply`, `policy_plan_apply` and `access_plan_apply`, in that order.

  The refusal message, the server README and the `client-onboard` skill say so. Letting onboarding accept a client that already has a release is a separate decision.
- Branch policies are now created after the client's release pipeline, so the client repo has no branch policies until late in the plan. Onboarding is one plan, applied in one run, so this window is short.
- The step numbers in the tool descriptions and the server README change. Plugin version 0.9.1.
- The permissions are unchanged: what ADR-0018 and ADR-0019 give is still all the groups get.
