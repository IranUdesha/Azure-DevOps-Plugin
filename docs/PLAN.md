# PHR-DEVOPS Plugin – Solution Design & Delivery Plan

Created by Iran Udesha, Senior DevOps Engineer.

Repo copy of the design doc (as of 2026-12-04). Tick the checklists here as work completes. Diagrams: `docs/diagrams/` (open in draw.io).

## Summary

A developer describes a client in Claude Code, and the `phr-fleet` plugin builds and maintains everything for it in Azure DevOps. Every release pipeline then reads that client's values from Azure App Configuration at run time.

**The problem today**

- Each of the 100+ client release pipelines (one per `PHR-<CLIENT>` repo) holds its own copy of server names, DB names and credentials.
- A DB move or a password change means editing every affected pipeline by hand.
- Onboarding a client (repo, CI, branch policies, groups, permissions, release pipeline) is manual and easy to get wrong.

**The solution**

- **Pipelines become structure only.** Every client's release pipeline is a copy of one template. Only `client_code` differs.
- **Values live in one place.** One App Configuration store holds each client's values under a label equal to its client code. Secrets stay in Key Vault and are referenced from App Configuration.
- **A Claude Code plugin does the work.** `phr-fleet` bundles an MCP server that creates and maintains repos, CI, policies, groups, permissions and release pipelines. Every change is planned first and applied only after confirmation.
- **Admin rights stay contained.** People without admin rights get their changes applied by a locked-down pipeline after approval.

## Solution diagram

See `docs/diagrams/solution-overview.drawio`.

Read it top to bottom. A developer asks Claude Code, and the plugin's MCP server builds repos, CI, policies, groups and release pipelines through the Azure DevOps REST API. Without admin rights, the server queues `PHR-Onboarding`, which applies the same plan after approval. Releases then deploy through agents on the client servers; those agents read each client's values from App Configuration, which points to Key Vault for secrets.

## What each part does

| Part | What it is | What it does |
| --- | --- | --- |
| Claude Code | The developer's AI coding tool (CLI, IDE or the desktop Code tab) | Takes the developer's request, runs the plugin's skills and calls its tools |
| PHR-DEVOPS-PLUGINS | A private GitHub repo that works as a plugin marketplace | Distributes `phr-fleet` and any future plugins, with versions |
| `phr-fleet` plugin | One installable package: skills + MCP server + standards | Everything a developer needs; installed with one command |
| Skills | Step-by-step instructions Claude follows (`SKILL.md`) | Map the values in the prompt to fields, ask for what's missing, enforce plan → confirm → apply |
| Standards | Versioned files in the plugin | Define what a correct client looks like: template IDs, branch policy settings, group names, permission sets |
| MCP server | A Python program started locally with `uv` | Calls the Azure DevOps REST API with the developer's PAT; plans, applies, backs up and rolls back changes |
| Azure DevOps (Production-Customizations) | The service hosting repos, CI and release pipelines | The target of every change the plugin makes |
| `PHR-TEMPLATE` repo | A clean seed repo | New client repos are imported from it |
| `PHR-Pipelines` repo | Shared pipeline scripts (exists today) | Checked out by every client CI and release |
| Client repos + CI | `PHR-<CLIENT>` repo and its YAML CI pipeline | Validates scripts and tags the build `dab` or `customizations` |
| Release pipelines | One classic release per client, all copied from the PHR-ABC v2 template | Deploy DB scripts, the DAB container, web config, alerts and reports |
| Loader stage | The first stage of every release, on a Microsoft-hosted agent | Reads App Configuration, checks required keys, writes server names and run flags into the running release |
| `PHR-Onboarding` pipeline | A YAML pipeline that runs the plugin's code as a service principal | Applies admin-level changes for people without admin rights, after approval |
| Deployment-group agents | Azure Pipelines agents on the DB, web, job and DAB servers | Run the deployment tasks on each server |
| Azure App Configuration | One key-value store; label = client code | Holds runtime values (server names, DB name, site) and references to secrets |
| Azure Key Vault | Secret store | Holds DB passwords and API keys; pipelines reach it only through App Configuration references |

## Key decisions

Full records with context, alternatives and consequences: `docs/adr/`.

| # | Decision | Why |
| --- | --- | --- |
| 1 | One plugin, `phr-fleet`, in the private `PHR-DEVOPS-PLUGINS` marketplace; one MCP server split into toolsets | One version for skills and server; new capabilities are added as toolsets |
| 2 | Python MCP server run with `uv run --frozen` | Developers install only `uv`: no Docker, Node, Git or Azure CLI |
| 3 | Microsoft's ADO MCP server is not bundled | Our server calls the Azure DevOps REST API directly |
| 4 | Claude Code only | Chat has no access to the plugin's tools; skills redirect anyone asking in chat |
| 5 | Input comes from the developer's prompt, mapped by Claude to fields | Values are validated against Azure DevOps and shown in the plan; never guessed. No secrets in prompts. |
| 6 | No client YAML or registry repo | The live definitions are the record; what "correct" means lives in `standards/` |
| 7 | One App Configuration store, label = client code, plus a `shared` label | One place for runtime values; Free tier for the PoC only, Standard for production |
| 8 | Secrets in Key Vault, referenced from App Configuration | Pipelines read App Configuration only; the export task resolves the references |
| 9 | A loader stage writes server names into the running release via the REST API | Deployment-group targets are chosen when a job starts, and `setvariable` doesn't cross stages |
| 10 | SQL scripts keep running on the DB server agent, using one SQL login per client with `db_owner` on its DB only | No runner pool is available; a shared login would expose every client |
| 11 | Hybrid privileged writes: local if you hold every permission, otherwise the `PHR-Onboarding` pipeline. Approver: the DevOps Engineer | Admins stay fast; nobody else needs admin rights |
| 12 | New client repos are seeded from a clean `PHR-TEMPLATE` | Nothing client-specific is copied from PHR-ABC |

Note on decision 12: until `PHR-TEMPLATE` exists, the provisioning tools copy the repo, CI, branch policies, groups and permissions from PHR-ABC (the `PHR_REPO_TEMPLATE` setting). This is a temporary exception recorded in ADR-0018; decision 12 stays the target state.

## Repository and plugin layout

**`PHR-DEVOPS-PLUGINS` (private GitHub repo = the marketplace)**

```
PHR-DEVOPS-PLUGINS/
├─ .claude-plugin/marketplace.json     lists every plugin in the repo
├─ plugins/
│  └─ phr-fleet/
│     ├─ .claude-plugin/plugin.json    name, version, description
│     ├─ .mcp.json                     starts the server:
│     │                                  uv run --frozen --project ${CLAUDE_PLUGIN_ROOT}/server phr-fleet-mcp
│     ├─ skills/                       client-onboard, client-inspect, release-sync, release-update
│     ├─ standards/                    template ids, branch policies, group names, permission sets
│     └─ server/
│        ├─ pyproject.toml · .python-version · uv.lock
│        ├─ phr_fleet/core/           Azure DevOps client, auth, retries, backups, audit, plan/apply, routing
│        ├─ phr_fleet/toolsets/       release · repos · pipelines · policies · security · onboarding
│        ├─ phr_fleet/server.py       MCP entry point
│        ├─ phr_fleet/cli.py          phr-fleet CLI (same core; used by PHR-Onboarding)
│        └─ tests/
├─ pipelines/phr-onboarding.yml        the privileged pipeline
├─ docs/diagrams/                      editable .drawio sources of the diagrams
├─ .gitignore
└─ README.md
```

Proposed (open question): the `PHR-Onboarding` pipeline's YAML lives in this repo, and Azure DevOps runs it through a GitHub service connection.

**On each developer's machine (outside the plugin)**

- `~/.phr-fleet/backups/` holds the JSON of every definition before it is overwritten.
- `~/.phr-fleet/plans/` and `~/.phr-fleet/audit/` hold saved plans and the local audit log.
- They sit outside the plugin because a plugin update replaces its cached folder.

**Azure DevOps, Production-Customizations project**

```
PHR-TEMPLATE                   new clean seed repo
├─ azure-pipelines.yml         generic CI; validates BOTH dep.xml files (fixes gap G1)
├─ dab/dab-config.json         skeleton
├─ db/dep.xml                  empty
├─ customizations/db/dep.xml   empty
├─ customizations/alerts/
├─ customizations/reports/
├─ .gitignore
└─ README.md

PHR-Pipelines                  shared scripts (exists)
PHR-<CLIENT> repos + CI        created by the plugin
\PHR-<CLIENT> release          copies of the PHR-ABC v2 template
PHR-Onboarding pipeline        runs the plugin's code as a service principal
```

## Toolsets and tools

Every write tool only produces a plan; nothing changes until `apply` runs that plan. Every apply step is an idempotent `ensure_*` action, so re-running a plan skips what is already done. A run step (`run_*`, ADR-0025) starts a pipeline run exactly once: re-applying it finds the run it already started.

| Toolset | Tools | Read or write | Purpose |
| --- | --- | --- | --- |
| core | `whoami`, `check_connection`, `plan_show`, `apply` (`apply_status` in Phase 7) | Both | Who the PAT belongs to and which scopes respond; apply a plan or batch (typed id and client count, ADR-0020) |
| release | `release_list`, `release_show`, `release_diff` | Read | List client release pipelines, show one with secrets masked, diff a client against the template |
| release | `release_plan_create`, `release_plan_sync`, `release_plan_update`, `release_plan_rollback` | Write (plan) | Create from the template; push template changes to a list of clients (makes a batch); change approvals or deployment group; restore from a backup |
| repos | `repo_show`, `repo_plan_create` | Read / write | Inspect a repo; create `PHR-<CLIENT>` and import it from `PHR-TEMPLATE` |
| pipelines | `ci_show`, `ci_plan_create` | Read / write | Create the YAML CI in `\PHR-<CLIENT>` and authorize it to check out `PHR-Pipelines` |
| policies | `policy_show`, `policy_plan_apply` | Read / write | Apply the branch policies from `standards/` to `main`: reviewers, squash-only merge, build validation |
| security | `group_show`, `group_plan_create`, `permissions_plan_apply`, `group_plan_add_members`, `group_plan_remove_members` | Read / write | Create the client's security groups; set repo permissions from `standards/`; add users to the client's group by e-mail (onboarding step 8, ADR-0023); remove them only in a removal-only plan the user explicitly approved |
| clients | `client_inspect`, `client_plan_onboard`, `client_plan_change` | Read / write | Show a client's state; one plan to onboard a new client (every step in order) or change an existing one |
| batch | `batch_sheet_template`, `batch_plan_from_sheet`, `batch_show`, `batch_plan_replace`, `batch_plan_sync_all`, `batch_plan_rollback` | Read / write (plan) | Spreadsheet batches, template-wide sync in rounds, batch rollback |
| runs | `run_list`, `run_show`, `run_status`, `run_explain`, `run_plan_ci`, `run_plan_release`, `run_plan_redeploy`, `run_plan_initiate` | Read / write (plan) | Read builds and releases, their verdicts and failures; plan queuing a client's CI, creating a release, redeploying a stage or running the Onboarding release (`apply` starts it). Test phase: only the template's pipelines may run (ADR-0026) |

**Skills**

| Skill | Used when |
| --- | --- |
| `client-onboard` | A developer asks for a new client; maps the prompt, asks for missing values, shows one plan, applies after confirmation |
| `client-inspect` | Someone asks what a client looks like or whether it drifted from the standards |
| `client-change` | One existing client: template sync and/or new values |
| `client-members` | Add users to, or remove users from, one client's group by e-mail; asks for explicit approval before any removal plan |
| `client-runs` | Read builds and releases and why one failed; queue a client's CI, create a release, redeploy a stage or run the Onboarding release, each only after the user's typed approval; poll until the run is final |
| `bulk-change` | Many clients at once: a sheet, a list sync or a sync of every client, reviewed and approved as one batch |
| `setup` | First-time settings and PAT scopes |

Every skill starts with the same check: if the `phr-fleet` tools are missing, stop and tell the user to run the task in Claude Code.

## Release pipeline v2

See `docs/diagrams/release-pipeline-v2.drawio`.

Every client's release pipeline is the same template. The only per-client value inside it is `client_code`; every job fetches the rest when it starts. The loader runs first and picks the servers; the `dab` branch and the `customizations` branch then run only when the build carries that tag.

**Loader stage, step by step**

1. Pull keys from App Configuration: label `shared` first, then `$(client_code)`; the later pull wins.
2. Check that every required key exists. If any is missing, fail and name each one, e.g. `label ril: missing db_server_name, db_name`.
3. Read this build's tags (`dab`, `customizations`).
4. Update the running release through the REST API (`PUT …/_apis/release/releases/{Release.ReleaseId}`) with `db_server_name`, `web_server_name`, `job_server_name`, `dab_server_name`, `run_dab` and `run_customizations`. Never secrets.

**What the release definition holds**

- `client_code`, and the App Configuration endpoint from a shared variable group.
- Empty placeholders for the 4 server names and 2 run flags, so every tag reference resolves.
- A condition on each job, e.g. `and(succeeded(), eq(variables['run_dab'], 'true'))`.
- An App Configuration export task as the first task of every job, because a variable set by a task lasts only for its job.

**Example App Configuration entries**

| Key | Label | Value |
| --- | --- | --- |
| `db_server_name` | `ril` | `sql-prod-05` |
| `db_name` | `ril` | `PHR_RIL_PROD` |
| `site_name` | `ril` | `ril.peopleshr.com` |
| `db_user` | `ril` | `PHR_RIL` |
| `db_user_pw` | `ril` | Key Vault reference → `ril-db-user-pw` |
| `dab_image` | `shared` | `mcr.microsoft.com/azure-databases/data-api-builder:1.7.93` |

## Hybrid privileged writes

See `docs/diagrams/privileged-routing.drawio`.

The route is picked per plan: local when you hold every permission it needs, otherwise the `PHR-Onboarding` pipeline. Both routes run the same `ensure_*` code. A local apply that is refused partway hands the same plan to the pipeline, which skips the steps already done.

**How the route is chosen**

1. Plan locally. Anyone can do this; it only reads.
2. Map each planned write to the permission it needs (table below) and check them all in one call: `POST _apis/security/permissionevaluationbatch`.
3. All granted: route = local. Any missing: route = pipeline for the whole plan. A plan is never split on purpose.
4. The plan shows the route and the reason, e.g. `Route: pipeline (missing: Manage permissions on PHR-RIL)`. The user confirms, then applies.
5. A PAT can't list its own scopes, so `whoami` runs a cheap read probe in each scope area and reports gaps early. The fallback covers what a probe can't see.

**Override:** `route=pipeline` sends any plan through the pipeline for a full audit trail. There is no override the other way.

| Planned step | Permission checked |
| --- | --- |
| Create a repo, set repo permissions | Git Repositories: Create repository, Manage permissions |
| Branch policies | Git Repositories: Edit policies |
| CI definition | Build: Edit build pipeline |
| Release definition | Release Management: Edit release pipeline |
| Security groups and members | Identity: Manage membership |

## Security and access

Admin rights live in two places only: the PATs of admins who use the local route, and one service principal behind an approval. Everyone else plans and queues.

| Identity | Used for | Needs |
| --- | --- | --- |
| Developer's PAT (no admin rights) | Reading, planning, queuing `PHR-Onboarding` | Read scopes for Code, Build, Release, Graph and Project; Build read & execute to queue. Final scope list fixed in Phase 0. |
| Admin's PAT (local route) | Applying plans locally | The write scopes for Code, Build, Release, Graph and Security, plus project rights to create repos, groups, policies and definitions |
| `PHR-Onboarding` service principal | Applying plans for people without admin rights | An Azure DevOps org identity with those same project rights; connects through workload identity federation, so no stored secret |
| `PHR-Onboarding` service connection | Letting only that pipeline use the service principal | Pipeline permission for `PHR-Onboarding` only; an approval check (DevOps Engineer); a branch control check (`main` only) |
| Release ARM service connection | The App Configuration export task in every release | App Configuration Data Reader on the store; Key Vault Secrets User on the vault |
| Project build service identity | The loader stage's REST call that updates the running release | Manage releases on the client release definitions, nothing broader; "Allow scripts to access the OAuth token" on the loader job |
| Deployment-group agents | Running tasks on DB, web, job and DAB servers | Outbound access to `*.azconfig.io` and `*.vault.azure.net` (confirmed) |
| Per-client SQL login | Running SQL scripts on the DB server | `db_owner` on that client's database only; password in Key Vault |

**Rules that never bend**

- No secret goes into a prompt, a repo, a plan file or a release variable.
- The PAT is read from the `ADO_PAT` environment variable on the developer's machine; it never ships with the plugin.
- Release definitions are backed up before every write, and every apply is logged.

## Delivery plan

See `docs/diagrams/delivery-roadmap.drawio`.

Ten phases in two tracks: read-only tools first, the loader proved early in parallel, existing clients migrated last. No dates are set yet; each phase ends when its "Done when" line holds. Track A builds the plugin; Track B changes how pipelines get their values. Phase 4 is split (ADR-0018): 4a, template-driven provisioning, does not wait for Phase 3; 4b, template v2 and `PHR-TEMPLATE`, follows Phase 3. Phase 5 waits for 4a only, and Phase 8 waits for pinned item 3.

**Why this order**

- Read-only tools can't break production, and they prove auth, packaging and `uv` on real data.
- Everything in Track B depends on the loader, so its proof of concept runs early.
- Provisioning tools copy the live PHR-ABC template first (4a), so new clients don't wait for template v2; once `PHR-TEMPLATE` (4b) exists, only the repo template setting changes.
- The privileged pipeline reuses tools that already work locally.
- The 100+ live pipelines move last, after every tool is proven on `PHR-ZZTEST`.

### Phase 0 · Foundations

- [x] Lay out the marketplace repo: `.claude-plugin/marketplace.json`, `plugins/phr-fleet/.claude-plugin/plugin.json`, `.gitignore`, `CLAUDE.md`, `docs/`
- [x] Move `phr-release-tool` into `plugins/phr-fleet/server/` as package `phr_fleet` (tests pass)
- [ ] Create the private GitHub repo `PHR-DEVOPS-PLUGINS` and push the first commit
- [x] Split the package into `core/` and `toolsets/release/`
- [x] Switch to `uv`: `pyproject.toml` (`requires-python >=3.12`), `.python-version`, `uv.lock`
- [x] Replace the `phr-release.yaml` settings file with environment variables and defaults
- [x] Move backups and plans to `~/.phr-fleet/`; read the PAT from `ADO_PAT` only (backups written there now; `plans/` and `audit/` reserved for later phases)
- [x] Rewrite `server/README.legacy.md` as the server README (`server/README.md`)
- [x] Fix the final PAT scope lists (developer and admin): in `server/README.md`, signed off 2026-12-04 by the Senior DevOps Engineer

Done when: `uv run --frozen pytest` passes and `phr-fleet list` works with a PAT.

### Phase 1 · Read-only MCP server

- [x] `server.py` serving the tools over stdio; `.mcp.json` starting it with `uv run --frozen`
- [x] Core plan/apply engine and the `whoami` scope probe
- [x] Read tools: `release_list`, `release_show`, `release_diff`, `repo_show`, `ci_show`, `policy_show`, `group_show`, `client_inspect`
- [ ] Install the plugin from the marketplace in Claude Code

Done when: from one prompt, Claude shows PHR-ABC or any client and diffs a client against the template.

### Phase 2 · Release write tools

- [x] `release_plan_create`, `release_plan_sync`, `release_plan_update` on plan/apply, taking input from the prompt and live definitions (no YAML)
- [x] `apply` (local route only for now), backups, `rollback`, local audit log (code-complete; live check pending)
- [x] Bulk sync for one, several or all clients, with continue-on-error

Done when: create, sync and rollback are verified on `PHR-ZZTEST`.

### Phase 3 · Runtime config PoC (in parallel with Phases 1–2)

- [ ] Free App Configuration store, Key Vault and an ARM service connection (workload identity federation)
- [ ] Loader stage on a test copy of the release; export task in every job
- [ ] Every item in the proof-of-concept checklist below

Done when: the checklist is fully ticked. This is the gate for Phase 4b.

### Phase 4a · Template-driven provisioning (ADR-0018)

- [x] `PHR_RELEASE_TEMPLATE` (renamed release template setting) and `PHR_REPO_TEMPLATE` (repo template, PHR-ABC for now), both never writable
- [x] One write guard on `params.target` for every step kind; one combined registry for apply
- [x] Shared template-code substitution (`ABC` -> `<CODE>`, whole tokens only)

Done when: the Phase 5 tools can copy from the template named in `PHR_REPO_TEMPLATE`.

### Phase 4b · Template v2 and PHR-TEMPLATE (after Phase 3)

- [ ] Release template v2: loader stage, export task first in every job, job conditions, no per-client values
- [ ] `PHR-TEMPLATE` repo: skeleton, empty `dep.xml` files, generic CI that validates both `dep.xml` files (fixes G1)
- [ ] `standards/`: template IDs, branch policies including squash-only merge (fixes G2), group names, permission sets

Done when: `PHR-ZZTEST`, created from v2, deploys end to end with values from App Configuration.

### Phase 5 · Provisioning tools (depends on 4a)

- [x] repos: create `PHR-<CLIENT>` and seed it from the repo template in one fresh commit; list files that mention the template code (code-complete; live check pending)
- [x] pipelines: CI definition in `\PHR-<CLIENT>` cloned from the template's, authorized to check out `PHR-Pipelines` (code-complete; live check pending)
- [x] policies: branch policies copied from the template repo (`standards/` from 4b later) (code-complete; live check pending)
- [x] security: client groups created empty from the template's, and repo permissions copied from the template repo (code-complete; live check pending)
- [x] access: client groups get a fixed read-only standard on the project, CI and release (`access_plan_apply`, ADR-0019) (code-complete; live check pending)
- [x] group members: `group_plan_add_members` and `group_plan_remove_members`, onboarding step 8 of 8, the sheet `members` column and action, skill `client-members`, plugin 0.10.0 (ADR-0023) (code-complete; live check pending)

Done when: each tool creates on its first run and changes nothing on a second run.

### Phase 6 · Client plans, bulk onboarding and skills (ADR-0020)

Design: `docs/superpowers/specs/2026-12-07-phase-6-bulk-onboarding-design.md`.

- [x] Write rule: the approved client list replaces `PHR_WRITE_TARGETS`; every apply needs the typed id and client count (ADR-0020) (code-complete; live check pending)
- [x] `client_plan_onboard`: every plan in order (repo → groups → permissions → CI → policies → release → access; CI before policies, ADR-0018; access last, ADR-0019) (code-complete; live check pending)
  - Order changed by ADR-0022 (2026-12-07): repo → CI → release → groups → permissions → policies → access.
- [x] `client_plan_change`: sync and/or values in one release step, with the sync-loss check (code-complete; live check pending)
- [x] Spreadsheet: `batch_sheet_template`, reader and checks for `Clients`, `Variables`, `Approvals`, `VariableGroups` (code-complete; live check pending)
- [x] Batches: `batch_plan_from_sheet`, `batch_show`, `batch_plan_replace`; `release_plan_sync` for a list of clients makes a batch; `batch_plan_sync_all` for every client, with a canary first batch (code-complete; live check pending)
- [x] Parallel batch apply (`PHR_APPLY_WORKERS`), resume, the MCP size limit (`PHR_MCP_BATCH_MAX`) with the CLI route, and `batch_plan_rollback` (code-complete; live check pending)
- [x] Skills `bulk-change`, `client-onboard`, `client-change`, `client-inspect` and the updated `setup`, each starting with `check_connection`; the sheet and the skills are the prompt mapping (required fields, checks, review before apply) (code-complete; live check pending)
- [x] README, `CLAUDE.md` and plugin 0.8.0
- [ ] Live check on throwaway clients (README, "Live check for Phase 6"), then a first real round of 1–2 clients

Done when: one sheet onboards two throwaway test clients, a second sheet changes them, a failed client resumes, and a batch rollback restores the release definitions.

### Pipeline runs (ADR-0025, ADR-0026, ADR-0028; after Phase 6, before Phase 7)

Design: `docs/superpowers/specs/2026-12-09-pipeline-runs-design.md`. Plugin 0.11.0.

- [x] `run_list`, `run_show`, `run_status`, `run_explain`: read builds and releases, expected stages from the build tags, the verdict (`passed`, `failed`, `running`, `waiting_for_approval`, `no_stages_selected`, `unknown`) and the failure text, with `log_tail` masked (code-complete; live check pending)
- [x] `run_plan_ci`, `run_plan_release`, `run_plan_redeploy`, `run_plan_initiate`: run plans started by `apply` after the typed `"<plan id> 1"`; run records written before the start call so a plan never starts two runs; the Onboarding re-run rule (code-complete; live check pending)
- [x] Run guard and the test-phase scope: `RUN_SCOPE = "template"`, only the template's pipelines may run, with a database lock on the Onboarding release (ADR-0026) (code-complete; live check pending)
- [x] `client_inspect` last runs, a `runs` probe in `check_connection`, setting `PHR_INITIATE_RELEASE`
- [x] Skill `client-runs`; onboarding steps 9 (the Onboarding release) and 10 (the client's CI and automatic release) in `client-onboard`
- [x] README, `CLAUDE.md`, ADR-0025, ADR-0026 and plugin 0.11.0
- [x] Live check on the template `PHR-ABC` (README, "Live check for the run tools"; passed 2026-12-12), then lifting the scope: `RUN_SCOPE = "project"` and the client database check replacing the template lock, plugin 0.12.0 (ADR-0028, supersedes ADR-0026 in part)

Done when: the eight items of the live check (design section 7) pass on the template.

### Phase 7 · Hybrid privileged route

- [ ] A service principal, added to Azure DevOps with the needed project rights
- [ ] A service connection limited to this pipeline, with an approval check (DevOps Engineer) and branch control (`main`)
- [ ] `pipelines/phr-onboarding.yml` running the same core through the CLI, with the plan as a parameter
- [ ] Routing: permission check, `route=pipeline` override, 401/403 fallback, `apply_status`

Done when: a non-admin test user onboards a client through the pipeline, and an admin through the local route.

### Phase 8 · Migrate existing clients (blocked on pinned item 3)

- [ ] Upgrade the App Configuration store to Standard
- [ ] Confirm that every client's keys and Key Vault secrets exist
- [ ] Sync 1–2 canary clients to v2 and run a real release on each
- [ ] Sync the rest in batches, removing old per-client variables; keep backups for rollback

Done when: every client runs on v2 and `release_diff` shows no drift.

### Phase 9 · Rollout to developers

- [ ] Install guide: `uv`, PAT scopes, plugin install
- [ ] A backup approver (pinned item 5) and a decision on the central audit log (pinned item 4)
- [ ] First developers onboard a client with support

Done when: a developer who didn't build the plugin onboards a client alone.

## Proof-of-concept checklist (Phase 3, on `PHR-ZZTEST`)

The template v2 work starts only when every box below is ticked. A failed item sends us back to the design before Phase 4b.

- [ ] A Free App Configuration store holds keys under the labels `zztest` and `shared`
- [ ] Key Vault holds `zztest-db-user-pw`, and App Configuration key `db_user_pw` (label `zztest`) is a Key Vault reference to it
- [ ] An ARM service connection (workload identity federation) has App Configuration Data Reader and Key Vault Secrets User
- [ ] The export task runs on a Microsoft-hosted agent (loader) and on a deployment-group agent on the DB server
- [ ] The Key Vault reference resolves, and its value is masked in the logs
- [ ] The loader fails fast, naming every missing key, when a required key is absent
- [ ] The loader's REST call updates the running release, and the next stage's `$(db_server_name)` tag targets the right server
- [ ] `run_dab` and `run_customizations` skip the right jobs for builds tagged `dab`, `customizations` and both
- [ ] The build service identity has Manage releases on the test definition only
- [ ] Two releases running at the same time each update only their own release
- [ ] `execute_sql_files.ps1` runs against `localhost` with the per-client SQL login read through App Configuration

## Pinned and out of scope

| # | Pinned item | Today | Needed before |
| --- | --- | --- | --- |
| 1 | Config toolset and how it signs in to App Configuration (service principal or built-in sign-in) | The loader stage checks keys instead | Optional; any time after Phase 6 |
| 2 | Creating per-client SQL logins and users (`sysadmin` path, stored SID) | Manual | Onboarding new clients without manual DB work |
| 3 | Filling App Configuration and Key Vault for each client | Separate automation, not built yet | **Phase 8 (migration) is blocked on it** |
| 4 | A central audit log for local applies | Local log only | Phase 9 (rollout) |
| 5 | A backup approver for pipeline-routed changes | DevOps Engineer only | Phase 9 (rollout) |

**Out of scope:** other pipeline types, moving CD from classic releases to YAML, hooks, Microsoft's ADO MCP server, and use from Claude chat or Cowork.

## Risks and mitigations

| Risk | Impact | Mitigation |
| --- | --- | --- |
| The loader's REST update is a community pattern, not a documented feature | Releases may target the wrong servers or none | Phase 3 proves it first; fallback = the 4 server names in a per-client variable group |
| App Configuration Free tier caps at 1,000 requests a day, with no SLA | Once the cap is hit, every release fails until midnight UTC | Free for the PoC only; upgrade to Standard before Phase 8 |
| Old per-client values left in release definitions | Old and new values compete and confuse | Migration removes them; `release_diff` flags any that remain |
| A shared DB server's single agent runs one job at a time | Releases for many clients queue | Register a second agent on busy servers if needed |
| Admin PATs on laptops (local route) | A leaked PAT gives admin rights | Short expiry, minimum scopes; `route=pipeline` for sensitive changes |
| One approver | Pipeline-routed changes wait when the approver is away | Backup approver before rollout (pinned item 5) |
| A failure partway through onboarding | A half-built client | Idempotent `ensure_*` steps: re-run the same plan; backups for release definitions |
| Claude maps a prompt value to the wrong field | Wrong server or DB configured | Validation against Azure DevOps, the mapping shown in the plan, confirmation before apply |
| `uv`'s first run needs GitHub and PyPI | Install fails behind a strict proxy | Check early; use internal mirrors if blocked |
| Migrating 100+ production pipelines | A bad change spreads widely | Canary clients first, then batches, backups and `rollback` |

## Glossary

| Term | Meaning |
| --- | --- |
| Azure DevOps | Microsoft's service for repos and pipelines; our organization is `PeoplesHR`, project Production-Customizations |
| Classic release pipeline | The older, UI-defined kind of CD pipeline; one exists per client |
| Release vs release definition | The definition is the pipeline's design; a release is one run of it. The loader changes the release only. |
| Stage / job | A release has stages (Deploy DB, Deploy DAB…); each stage runs one or more jobs on agents |
| Deployment group / machine tag | A set of agents on target servers; a job picks its server by tag, e.g. `$(db_server_name)` |
| CI build tags `dab` / `customizations` | Added by CI from what changed; they decide which release stages run |
| `dep.xml` | The ordered list of SQL scripts a release executes |
| DAB | Microsoft Data API Builder, run as a Docker container per client |
| App Configuration | Azure key-value store; a key plus a label is one entry, e.g. `db_server_name` + `ril` |
| Key Vault reference | An App Configuration value that points at a Key Vault secret instead of holding it |
| MCP server | A program that gives Claude tools; ours is `phr-fleet`, written in Python |
| Plugin / marketplace | An installable bundle of skills and an MCP server / the repo that lists plugins |
| Skill | Written steps Claude follows for one kind of task |
| `uv` | A small tool that downloads the right Python and libraries and runs the server |
| PAT | Personal access token for Azure DevOps |
| Service principal | A non-human Entra identity; `PHR-Onboarding` runs as one |
| Workload identity federation | Lets a pipeline sign in as a service principal without a stored secret |
| Plan / apply | A plan lists exact changes; apply makes them after confirmation |
| Idempotent (`ensure_*`) | Safe to run again: anything already in place is left alone |
