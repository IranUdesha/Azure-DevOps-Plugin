# ADR-0026: Run tools are in a test phase: only the template's pipelines may run

- **Status:** Accepted
- **Date:** 2026-12-09
- **Decision owner:** Senior DevOps Engineer
- **Depends on:** ADR-0025
- **Design:** [docs/superpowers/specs/2026-12-09-pipeline-runs-design.md](../superpowers/specs/2026-12-09-pipeline-runs-design.md)

## Context

ADR-0025 lets the plugin start runs. Every target is PRODUCTION Azure DevOps, and starting a client's CI on `main` deploys to that client's servers. The run tools are new and untested against the live organization: several Azure DevOps behaviours they rely on are unverified (the README's live check lists them). Client-Initiate is the sharpest risk: a typo in its database server name could create a server-level `securityadmin` login on a production database server, and a DAB Init on a client whose DAB is already live breaks that client's running DAB.

The template `PHR-ABC` (repo, CI and release) is not a production environment, and Client-Initiate runs on the QA Upgrade deployment group, so a run of the template's pipelines is safe to repeat.

## Decision

- **While the run tools are checked, only the template's pipelines may run.** A module constant in `core/runguard.py`, `RUN_SCOPE = "template"`, makes the run guard require that the target equals the release template (`PHR_RELEASE_TEMPLATE`, `PHR-ABC`) and the repo template (`PHR_REPO_TEMPLATE`); when the two settings name different clients, nothing may run. Only the template's CI, the template's release and Client-Initiate with `client_code` equal to the template's code (`abc`) can run. Every other target is refused with "run tools are in their test phase: only the template's pipelines may run".
- **Enforced in two places.** The four plan tools refuse at plan time, so no plan for another client is saved. The run guard refuses again at apply, so a hand-edited plan file is also refused. Reading (`run_list`, `run_show`, `run_status`, `run_explain`) is not limited.
- **A test-phase database lock.** During the test phase, `run_plan_initiate` for the template's code accepts `db_server_name` and `db_name` only if they equal the values the template already uses: the `db_server_name` and `db_name` variables of the template release definition or, if absent there, those of the latest Client-Initiate release for that code. Anything else is refused at plan time, so a typo cannot create `abc_user` on a production database server. It is checked again at apply.
- **The scope is code, not a setting.** No plugin option and no environment variable widens it. Lifting it is a code change in a later plugin version (`RUN_SCOPE = "project"`), recorded in a new ADR that supersedes this one in part.
- **Lifting is done only after the live check passes.** The DevOps Engineer runs the eight items of the live check (server README, "Live check for the run tools") on the template with a real admin PAT. When all eight hold, a later version, with its own new ADR, sets `RUN_SCOPE = "project"` and removes the database lock together; any CI or CD pipeline in the project may then be run, each time upon the DevOps Engineer's typed approval.
- **Onboarding steps 9 and 10 follow the same scope.** Until the scope is lifted, the `client-onboard` skill stops after step 8 for any client but the template.

## Alternatives considered

- **A setting (for example `PHR_RUN_SCOPE`).** Rejected: a setting can be changed by anyone with access to the plugin's options, and the point is a limit that code, review and an ADR must lift.
- **An allowlist of clients, like the old `PHR_WRITE_TARGETS`.** Rejected: ADR-0020 removed that style of control, and an allowlist drifts. The template is a single, known, non-production target.
- **No test phase: guard only with the typed confirmation.** Rejected: the typed confirmation proves the user read the plan, not that the run tools behave as designed against the real Azure DevOps.
- **Plan-time refusal only.** Rejected: a plan file can be edited by hand, so the guard must refuse again at apply.

## Consequences

- Until the scope is lifted, nobody can run a client's pipeline through the plugin; runs for real clients stay in the Azure DevOps UI. Reading works for every client.
- Template runs may repeat, within the same rules as any client: `run_dab` follows the re-run rule (design decision 6), the database lock holds, and a Client-Initiate run is refused while an earlier one for the template's code is still running.
- Lifting the scope needs a new ADR that supersedes this one in part. This ADR is not rewritten: `docs/adr/README.md` marks its status then (for example "Accepted (scope lifted by ADR-NNNN)"), and `CLAUDE.md` and the server README are updated in the same change.
- Plugin version 0.11.0.
