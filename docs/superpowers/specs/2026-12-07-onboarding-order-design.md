# Onboarding order: groups after the release pipeline (design)

- **Date:** 2026-12-07
- **Status:** Approved by the Senior DevOps Engineer
- **Size:** small change

## Intent

The DevOps Engineer wants a new client's security groups created after the CD (release) pipeline, then given their permissions on the repo, each pipeline and the project ("View project-level information").

The onboarding order changes from:

repo → groups → permissions → CI → policies → release → access

to:

**repo → CI → release → groups → permissions → policies → access**

## Goals and non-goals

- **Goal:** `client_plan_onboard` (and every batch onboarding) composes the steps in the new order, and every tool description, message, skill and doc says the same order.
- **Non-goal:** new permissions. The groups keep exactly what they get today:
  - the repo permissions copied from the repo template (ADR-0018);
  - the fixed read-only standard of ADR-0019, applied by `access_plan_apply`: "View project-level information" on the project, "View builds" and "View build pipeline" on the CI, and "View release pipeline" and "View releases" on the release.
- **Anti-goal:** any change to what a step writes, or to the plan and apply safety rules (ADR-0020).

## What the checks found

The code was read before this design, in three separate checks:

- **CI and release do not need groups, repo permissions or policies.**
  - CI needs the client repo.
  - Release needs the client CI.
  - Release approvers come only from e-mail addresses the user supplies. The DevOps Engineer confirms that client releases have no approvals.
- **The later steps still find what they need:**
  - groups need only the project;
  - permissions need the repo and the groups;
  - policies need the repo, the CI (build validation) and the groups (required reviewers);
  - access needs the groups, the CI and the release.
- **Nothing at run time depends on the order** besides `ONBOARD_ORDER`:
  - `core/plans.py` `execute` runs the steps in plan order and stops at the first failure;
  - `compose` only renumbers the steps;
  - batch apply runs one plan per client.
- **One behaviour change:** a failure in groups, permissions or policies now leaves the repo, CI and release already created. A re-run is safe, because every step is an idempotent `ensure_*`.

## Approaches

1. **Reorder the existing steps (chosen).** Change `ONBOARD_ORDER` and the text that states it. No step changes, so the risk is small.
2. **Fold the security steps into the CI and release create plans.** Rejected:
   - it rebuilds tested steps;
   - it duplicates `access_plan_apply`;
   - ADR-0019 already rejected adding access steps to those plans.

## Changes

### Code (`plugins/phr-fleet/server/phr_fleet/`)

- `toolsets/clients/plans.py`: set `ONBOARD_ORDER = ("repo", "ci", "release", "groups", "permissions", "policies", "access")` and update the module docstring.
- `mcp_support.py`: the order in `PENDING_NOTE`.
- Order text in the tool docstrings. The new step numbers:
  - repo: 1;
  - CI (`pipelines/tools.py`): 2;
  - release: 3 (`release_plan_create` may gain the "step 3 of 7" line);
  - groups (`security/tools.py`): 4;
  - permissions: 5;
  - policies (`policies/tools.py`): 6;
  - access: 7.
- The order text also changes in `clients/tools.py` (two places) and in the `security/access.py` docstring.
- Optional: prose lists in `batch/batches.py` and `batch/sheet.py`.

### Tests (`plugins/phr-fleet/server/tests/`)

- `test_client_plans.py`: reorder `KINDS` and update the `ORDER` string.
- `test_provisioning_tools.py`: update the `ORDER` string.

### Docs

- **New ADR-0022** ("Onboarding order: groups after the release"). It supersedes only the order lines of ADR-0018 and ADR-0019. Add it to the index in `docs/adr/README.md`, and note it against 0018 and 0019 there. The accepted ADRs are not rewritten.
- `plugins/phr-fleet/server/README.md`:
  - the order mentions;
  - the order table, renumbered;
  - the "template for steps 1–5" wording;
  - the live-check order steps.
- `plugins/phr-fleet/skills/client-onboard/SKILL.md`: the description and the order line.
- Root `CLAUDE.md`: the order line.
- `docs/PLAN.md`: add a note against the ticked Phase 6 item. Its history is not rewritten.
- The historical design specs are not changed.

## Constraints

- Nothing touches Azure DevOps. Only the plan order changes.
- Run the tests after each change: `cd plugins/phr-fleet/server && uv run --frozen pytest`.
- Run `claude plugin validate .` before committing plugin changes.
- Work on branch `onboarding-order` and open a PR to `main`.

## Left to the builder

- The exact wording of ADR-0022 and of the README rows.
- Whether to touch the optional batch prose lists.
