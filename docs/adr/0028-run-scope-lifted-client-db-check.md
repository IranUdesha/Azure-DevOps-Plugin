# ADR-0028: Run tools may run any client's pipelines; the database lock becomes a client-variable check

- **Status:** Accepted
- **Date:** 2026-12-12
- **Decision owner:** Senior DevOps Engineer
- **Supersedes in part:** ADR-0026 (the test-phase scope and its database lock); ADR-0026 is kept as written
- **Depends on:** ADR-0025, ADR-0027
- **Design:** [docs/superpowers/specs/2026-12-09-pipeline-runs-design.md](../superpowers/specs/2026-12-09-pipeline-runs-design.md)

## Context

ADR-0026 limited the run tools to the template's pipelines (`RUN_SCOPE = "template"`) until the live check passed. It also locked `run_plan_initiate` to the template's own `db_server_name` and `db_name`, so a typo could not create a login on a production database server. It said a later version, with its own ADR, lifts both after the live check.

On 2026-12-12 the DevOps Engineer reported that the run tools' live check passed on `PHR-ABC` with an admin PAT. That covers all eight numbered items and every item in the "LIVE CHECK: Azure DevOps behaviour" list of the server README.

Once the template lock is gone, nothing compares the database values with anything. Two checks would remain: the format check and the deployment group agent tag. The tag check refuses a server name no agent carries. It does not refuse a real server that belongs to another client.

## Decision

- **`RUN_SCOPE = "project"`.** It is still a module constant in `core/runguard.py`, never a setting. The run plan tools and the run guard accept any canonical client, and the templates too (templates may be run, never written, ADR-0025). Every other part of the run guard is unchanged: the canonical target, the org and project, the client's own definition (or the Onboarding release with the client's own `client_code`) and the typed `"<plan id> 1"` (ADR-0020). The `"template"` branch stays in the code, so the scope can be narrowed again by a one-line change. Any other value refuses everything.
- **The template database lock is removed and replaced by a client-variable check.** `run_plan_initiate` reads the client's own release definition `PHR-<CODE>` in full. It does not use the definitions list, because the list leaves variables out. It compares the release-level variables `db_server_name` and `db_name` with the values given:
  - Each variable is compared on its own. `db_server_name` is compared ignoring case, because the value given must be lower case and a definition may not be. `db_name` is compared exactly.
  - A difference refuses, and the refusal names both values. Nothing is planned.
  - A variable that is absent, empty, secret or a macro (`$(...)`) is not compared. The plan carries an `attention:` warning naming it, and the skill confirms that value with the user.
  - The check runs again at apply, so a variable added or changed after the plan refuses the apply. Nothing is started.
  - The template's history fallback (its latest Onboarding release) is dropped. A client's own definition is the reference.
- **Onboarding steps 9 and 10** run for every client. The `client-onboard` skill no longer stops after step 8.
- **Rollout.** As with every new kind of change (CLAUDE.md, ADR-0020), the first real-client runs are done on one or two clients before wider use.
- Plugin version 0.11.2 becomes 0.12.0.

## Alternatives considered

- **Remove the lock and add nothing, as ADR-0026 foresaw.** Rejected: the agent tag check refuses an unknown server only, not another client's real server.
- **Remove the lock and only make the plan text louder.** Rejected: it adds no check, and the typed confirmation already shows the values.
- **Use the client's latest Onboarding release as a fallback reference.** Rejected: that release may itself hold the wrong values, and a fallback would make them permanent.

## Consequences

- A client's CI, release, redeploy and Onboarding release can be started through the plugin, one client per plan, each after the user's typed approval.
- A client whose release definition lacks `db_server_name` or `db_name` can still be planned. The value is then guarded only by the format check, the agent tag check and the user's confirmation.
- Tests that cover the template scope set `RUN_SCOPE = "template"` themselves.
- `docs/adr/README.md` marks ADR-0026 "Accepted (scope lifted by ADR-0028)". `CLAUDE.md`, the server README, the skills and `docs/PLAN.md` are updated in the same change.
