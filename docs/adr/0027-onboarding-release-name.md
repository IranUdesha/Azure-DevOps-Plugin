# ADR-0027: The database setup release is named `Onboarding`, and its second stage `DAB`

- **Status:** Accepted
- **Date:** 2026-12-12
- **Decision owner:** Senior DevOps Engineer
- **Amends:** ADR-0025 (the `PHR_INITIATE_RELEASE` default) and ADR-0026 (the release's name); both are kept as written
- **Design:** [docs/superpowers/specs/2026-12-09-pipeline-runs-design.md](../superpowers/specs/2026-12-09-pipeline-runs-design.md)

## Context

ADR-0025 and ADR-0026 call the classic release that creates a new client's database users and DAB database setup `Client-Initiate`, and make `Client-Initiate` the default of `PHR_INITIATE_RELEASE` (plugin option `phr_initiate_release`). In Azure DevOps that release definition is named `Onboarding` (definition id 32, in the folder `\Client-Initiate`). No release definition named `Client-Initiate` exists, so with the old default `run_plan_initiate`, its history and `client_inspect`'s `last_runs` cannot find the release.

The design and the code also expected the second stage to be named `DAB Init`. The releases of definition 32 that have a second stage name it `DAB` (checked on releases 343 and 360; older ones, such as 320 and 325, have only `DB User`). The code matched the stage on `dab init` only, so it never found a succeeded DAB stage. The re-run rule (design decision 6) then planned `run_dab=true` for a client whose DAB is already live: the exact re-run the rule exists to prevent.

## Decision

- The release is named `Onboarding` everywhere in the plugin: the `PHR_INITIATE_RELEASE` default, the plugin option's default and title, messages, docstrings, skills and docs. In prose it is "the Onboarding release", so it is not confused with client onboarding as a whole (`client_plan_onboard`, onboarding steps 1 to 10) or the planned `PHR-Onboarding` pipeline.
- Identifiers keep their names: the tool `run_plan_initiate`, the step kind `run_initiate`, the setting `PHR_INITIATE_RELEASE`, the plugin option `phr_initiate_release` and the `last_runs.client_initiate` key. Renaming them would break saved plans, saved plugin options and the skills, and the names still describe what the release does.
- The DAB stage is matched by name, ignoring case and surrounding spaces, as `DAB` or `DAB Init`. Accepting both can only find more history (the safe direction for the re-run rule). The verdict, the history and the "still running" check use the same set of names.
- Accepted ADRs 0024 to 0026 are not rewritten. Read `Client-Initiate` in them as the `Onboarding` release, and `DAB Init` as the `DAB` stage. ADR-0024's link to the PHR-Pipelines design file `2026-12-08-client-initiate-design.md` is that file's real path and stays.
- Plugin version 0.11.1 becomes 0.11.2.

## Consequences

- An installed plugin whose `phr_initiate_release` option was saved as `Client-Initiate` keeps that value; a new default does not replace a saved value. Set it to `Onboarding` (`/phr-fleet:setup` says so). CLI users who set `PHR_INITIATE_RELEASE=Client-Initiate` change it the same way.
- Run plans saved before 0.11.2 carry `definition_name` `Client-Initiate`; make them again.
- The run tools' live check still applies. This ADR fixes the name and the stage match. It does not lift the test phase of ADR-0026.
