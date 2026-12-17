# Architecture decision records

Created by Iran Udesha, Senior DevOps Engineer.

Each record explains one decision: its context, what was chosen, the alternatives and the consequences. To change a decision, add a new ADR that supersedes the old one and set the old one's status to `Superseded by ADR-NNNN`. Never rewrite an accepted ADR.

| ADR | Decision | Status |
| --- | --- | --- |
| [ADR-0001](0001-deliver-as-claude-code-plugin.md) | Deliver the tooling as a Claude Code plugin in a private marketplace | Accepted |
| [ADR-0002](0002-python-mcp-server-run-with-uv.md) | Run a Python MCP server locally with uv | Accepted |
| [ADR-0003](0003-call-azure-devops-rest-directly.md) | Call the Azure DevOps REST API directly; don't bundle Microsoft's ADO MCP server | Accepted |
| [ADR-0004](0004-claude-code-only.md) | Support Claude Code only | Accepted |
| [ADR-0005](0005-prompt-input-mapped-and-validated.md) | Take input from the developer's prompt, mapped and validated by Claude | Accepted |
| [ADR-0006](0006-no-client-yaml-or-registry.md) | Use live Azure DevOps definitions as the record; no client YAML or registry repo | Accepted |
| [ADR-0007](0007-runtime-config-in-app-configuration.md) | Keep runtime values in one Azure App Configuration store, one label per client | Accepted |
| [ADR-0008](0008-secrets-in-key-vault-via-references.md) | Keep secrets in Key Vault, referenced from App Configuration | Accepted |
| [ADR-0009](0009-loader-stage-updates-release-variables.md) | Use a loader stage that writes server names into the running release | Accepted |
| [ADR-0010](0010-sql-on-db-server-per-client-login.md) | Run SQL scripts on the DB server agent with a per-client SQL login | Accepted |
| [ADR-0011](0011-hybrid-privileged-writes.md) | Route privileged writes locally or through a pipeline, by permission | Accepted |
| [ADR-0012](0012-seed-repos-from-phr-template.md) | Seed new client repos from a clean PHR-TEMPLATE repo | Accepted |
| [ADR-0013](0013-plan-apply-idempotent-writes.md) | Make every change plan-first, idempotent and backed up | Accepted |
| [ADR-0014](0014-azure-devops-target-from-environment.md) | Take the Azure DevOps target only from environment variables | Accepted |
| [ADR-0015](0015-saved-plans-and-write-guard.md) | Save release plans as inputs and a hash, and guard writes by target | Accepted (allowlist superseded by ADR-0020) |
| [ADR-0016](0016-sync-scope-approval-modes-and-cli-guard.md) | What sync replaces, approval modes, and how the CLI applies the write guard | Accepted |
| [ADR-0017](0017-plugin-settings-from-user-config.md) | Take the plugin's settings from Claude Code plugin userConfig (supersedes ADR-0014 in part) | Accepted |
| [ADR-0018](0018-template-driven-provisioning.md) | Provision clients from the live PHR-ABC template for now (Phase 4a); one write guard and registry for every step kind (supersedes ADR-0016 in part; temporary exception to ADR-0012) | Accepted (onboarding order now per ADR-0022; member line amended by ADR-0023) |
| [ADR-0019](0019-client-group-pipeline-read-access.md) | Give client groups a fixed read-only standard on the project, CI and release (`access_plan_apply`, run last) | Accepted (write guard now per ADR-0020; onboarding order per ADR-0022) |
| [ADR-0020](0020-approved-client-list-replaces-write-targets.md) | Replace the `PHR_WRITE_TARGETS` allowlist with the plan or batch id plus the number of clients typed at every apply; templates stay blocked | Accepted (an onboarding plan with runs is approved once, ADR-0029) |
| [ADR-0021](0021-rename-plugin-to-phr-fleet.md) | Rename the plugin `phr-devops` to `phr-fleet` (package, commands, skills, `PHR_FLEET_HOME`, `~/.phr-fleet/`); the marketplace keeps `phr-devops-plugins`; ADRs 0001-0020 keep the old name | Accepted |
| [ADR-0022](0022-onboarding-order-groups-after-release.md) | Onboard a client as repo → CI → release → groups → permissions → policies → access: groups after the release pipeline (supersedes the order of ADR-0018 and ADR-0019) | Accepted (order extended by ADR-0023) |
| [ADR-0023](0023-client-group-members-from-supplied-emails.md) | Add client group members from supplied e-mails as the last onboarding step (… → access → members); never add anyone to the organization; remove only in removal-only plans with explicit approval (amends ADR-0018's member line and ADR-0022's order) | Accepted |
| [ADR-0024](0024-store-names-in-shared-variable-group.md) | Keep the Key Vault and App Configuration names (`vault_name`, `appconfig_endpoint`) in one shared variable group, `PHR Azure Resources`, linked at release scope; no same-name release variables | Accepted |
| [ADR-0025](0025-runs-are-plan-steps.md) | Runs are plan steps applied by `apply` (`run_plan_*`; a run guard instead of the write guard); templates may be run, never written; onboarding steps 9 and 10 | Accepted (release name and DAB stage per ADR-0027; steps 9 and 10 in the onboarding plan per ADR-0029) |
| [ADR-0026](0026-run-tools-test-phase-scope.md) | Test phase for the run tools: `RUN_SCOPE = "template"` (only the template's pipelines may run) plus a database lock for Client-Initiate; lifted only by a later version, with its own ADR, after the live check passes | Accepted (release name per ADR-0027; scope lifted by ADR-0028) |
| [ADR-0027](0027-onboarding-release-name.md) | The database setup release is named `Onboarding` (the `PHR_INITIATE_RELEASE` default) and its second stage `DAB` (`DAB Init` also accepted); identifiers keep their names; ADRs 0024-0026 keep `Client-Initiate` | Accepted |
| [ADR-0028](0028-run-scope-lifted-client-db-check.md) | Run tools may run any client's pipelines (`RUN_SCOPE = "project"`, after the live check passed); the template database lock becomes a check against the client's own `db_server_name`/`db_name` release variables | Accepted |
| [ADR-0029](0029-onboarding-runs-in-one-plan.md) | Onboarding steps 9 and 10 (Onboarding release, first CI build) are the last steps of the onboarding plan, approved once; `run_first_ci` waits (`waiting`) for its own plan's Onboarding release to pass; a new client gives its own server, database and site values; no prompts for `srv-*` entries or `db_user_pw` | Accepted |

ADRs 0001 to 0020 were written when the plugin was called `phr-devops`; read that name as `phr-fleet` (ADR-0021). ADRs 0024 to 0026 call the `Onboarding` release `Client-Initiate` and its `DAB` stage `DAB Init` (ADR-0027).

## Pinned for later (not yet decided)

- Config toolset and how it signs in to App Configuration (service principal or built-in sign-in)
- Automating per-client SQL login creation (`sysadmin` path, stored SID)
- Filling App Configuration and Key Vault per client (blocks migration of existing clients)
- A central audit log for local applies
- A backup approver for pipeline-routed changes
- Where the `PHR-Onboarding` pipeline YAML lives (this repo or its own Azure DevOps repo)

Template for a new ADR: copy any record and keep the same headings.
