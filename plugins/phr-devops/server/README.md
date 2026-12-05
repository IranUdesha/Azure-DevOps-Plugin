# phr-devops server

Python MCP server and CLI for the `phr-devops` plugin. The MCP server plans and applies changes to the **PHR classic release pipelines** in Azure DevOps (create, update, bulk sync, rollback), using a release template: a template release definition (PHR-ABC at PeoplesHR). The CLI lists, shows, and applies or rolls back saved plans. The organization, project, release template, repo template and PAT come from the plugin's options, entered in Claude Code when the plugin is enabled (ADR-0017); the CLI reads the same values from environment variables. The Python code has no built-in defaults.

Created by Iran Udesha, Senior DevOps Engineer.

> **Every target is PRODUCTION Azure DevOps.** Planning changes nothing. Only `apply` writes, after you confirm a saved plan, and only to targets in `PHR_WRITE_TARGETS` (default `PHR-ZZTEST`).

> **WARNING: the Claude Code permission prompt on `apply` is the human gate.**
> - **Never allowlist the `apply` tool** (`mcp__plugin_phr-devops_phr-devops__apply`, or any wildcard that matches it, such as `mcp__plugin_phr-devops_phr-devops__*`) in any settings file.
> - **Never run a session that writes in auto-accept or bypass permission modes** (`acceptEdits`/auto, `bypassPermissions`, `--dangerously-skip-permissions`).
> - Claude reads the plan id from the plan tool's output, so `confirm=plan_id` alone does not prove that you approved. Approve only by answering the permission prompt for `apply` yourself, after you read the plan, and type the plan id yourself; Claude must never fill it in on its own.

## MCP server

`phr-devops-mcp` is a stdio MCP server that the plugin's `.mcp.json` starts with `uv`. It gives Claude Code 16 tools for the PRODUCTION Azure DevOps organization and project set in the plugin's options. Fifteen are read-only or only save a plan; `apply` is the one tool that writes. Clients may be named `RIL`, `ril` or `PHR-RIL`.

| Tool | What it does |
|---|---|
| `whoami` | Shows the identity behind the PAT and probes which scopes and permissions work. |
| `check_connection` | Checks the connection and PAT: OK or FAILED, with the missing PAT scope and a one-line fix per problem. |
| `release_list` | Lists classic release pipelines, optionally filtered by name. |
| `release_show` | Summarises a release pipeline (artifact, triggers, stages, approvals, variables), secrets masked. |
| `release_diff` | Diffs a client's release pipeline against the release template (structure only, no values). |
| `repo_show` | Shows a client repo: default branch, size, branches, whether `main` exists. |
| `ci_show` | Shows a client's CI pipeline: triggers, variables (names only) and permissions. |
| `policy_show` | Shows the branch policies on a client repo's branch (default `main`). |
| `group_show` | Shows the client's security groups and members. |
| `client_inspect` | Runs the repo, CI, policy, group, release and release-diff checks in one call. Reports facts, no pass/fail. |
| `release_plan_create` | Plans a new client release pipeline from the release template. Secrets are passed as names only and are created empty. |
| `release_plan_sync` | Plans pushing the release template structure to one, several or all clients. Keeps each client's CI definition, trigger branch and secret names. |
| `release_plan_update` | Plans a change to a client's own values: variables, secret names, approvals, branch, deployment group. |
| `release_plan_rollback` | Plans a restore from a backup (default: the latest). Lists the available backups. |
| `plan_show` | Shows a saved plan: steps, summaries and masked parameters. |
| `apply` | Applies a saved plan. The only write tool. |

### Plan and apply

1. Ask for a `release_plan_*` tool. It saves a plan in `~/.phr-devops/plans/` and returns the plan id and a one-line summary per step (names only, never values). It changes nothing.
2. Review the plan with `plan_show`. Warnings and clients with nothing to change are listed with it.
3. Call `apply` with `plan_id` and `confirm` set to the same plan id. Claude must ask you first and must not apply a plan you did not approve. A wrong `confirm` stops the call before any file or Azure DevOps access.
4. `apply` re-renders each step and refuses it as stale if the target or release template changed since the plan. A create then POSTs the new definition (there is nothing to back up, so no backup is made). A sync, update or rollback saves a backup of the current definition and then PUTs. A 409 revision conflict fails that step and is never forced. Pass `continue_on_error` to carry on after a failed step in a bulk run.

The result lists each step as `changed`, `unchanged`, `failed` or `skipped`, with the backup paths and the audit log folder. Re-running a finished plan changes nothing. See ADR-0015.

### Write guard (`PHR_WRITE_TARGETS`)

`PHR_WRITE_TARGETS` is an optional comma-separated list of client names that may be written, for example `PHR-ZZTEST,PHR-ABCD`. It defaults to `PHR-ZZTEST`. The release template (`PHR_RELEASE_TEMPLATE`) and the repo template (`PHR_REPO_TEMPLATE`) are never writable. Planning refuses a target that is not listed. Every step names its client in `params.target`; the MCP `apply` tool and the CLI `apply` both refuse the whole plan, before any step runs, if any step's target is refused, and each step is guarded again right before it writes (ADR-0018). A plan saved by an earlier version, without `target`, is refused: create a new plan. With `release_plan_sync` and `all_clients`, clients that are not listed appear under `step_errors`.

Tools return compact summaries because Claude Code limits MCP output to 25,000 tokens by default (`MAX_MCP_OUTPUT_TOKENS`). The `full` flag on the show tools returns the whole JSON, with secrets masked.

### Installation & first-time setup

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Nothing else is needed.
2. Add the marketplace and install the plugin (the marketplace name is `phr-devops-plugins`):

   ```powershell
   claude plugin marketplace add "<path to this repo>"
   claude plugin install phr-devops@phr-devops-plugins --scope user
   ```

   Inside a Claude Code session, `/plugin marketplace add` and `/plugin install` do the same.
3. Fill in the options dialog that Claude Code shows when the plugin is enabled. Keep the defaults (`https://dev.azure.com/PeoplesHR`, `Production-Customizations`, `PHR-ABC`) and paste your PAT (see "PAT scopes"). Never type the PAT into a Claude Code prompt.
4. Restart Claude Code, then run `/phr-devops:setup`. It explains the PAT and runs `check_connection`.

To re-enter a value later (for example after rotating the PAT): `claude plugin configure phr-devops@phr-devops-plugins` (Claude Code v2.1.285 or later), or `/plugin` → Installed → phr-devops → Configure options; then restart Claude Code. If you set `ADO_*` environment variables for 0.4.0 or earlier, fill in the dialog once: the MCP server no longer reads them.

### Troubleshooting

Run `check_connection` first; it names the problem and the fix.

| Symptom | Cause | Fix |
|---|---|---|
| "Azure DevOps PAT not configured. Run /phr-devops:setup." | No PAT entered, or Claude Code did not pass it. | Enter the PAT in the plugin options; restart Claude Code. |
| "PAT invalid or expired" (HTTP 401/203) | Token wrong, expired, revoked, or for another organization. | Create a new PAT and re-enter it; restart Claude Code. |
| "PAT is missing a required scope for ... (likely: ...)" (HTTP 403) | The PAT lacks that scope, or you lack the project permission. | Add the named scope to the PAT. If it is already there, ask the DevOps Engineer for the permission. |
| Wrong organization or project; "ADO_ORG is not a valid Azure DevOps organization" | An option is wrong. | `check_connection` shows the org and project in use (even without a PAT); re-enter the options. |
| "Missing required environment variable(s): ..." | An option is empty, or left as an unexpanded `${user_config.<key>}` (Claude Code did not substitute it). | Re-enter the options; restart Claude Code. For the CLI, set the environment variables. |
| "... was renamed to PHR_RELEASE_TEMPLATE" | The release template variable has a new name; the old one is not read. | CLI: set `PHR_RELEASE_TEMPLATE` (and `PHR_REPO_TEMPLATE`). Claude Code: re-enter the plugin options. |
| "write guard: plan step ... has no target param" | The plan was saved by an earlier version. | Create a new plan. |

- **Server missing or "failed" in `/mcp`:** the first start installs the server's dependencies with `uv`, which can exceed the startup timeout. Run `uv sync --frozen` once in `plugins/phr-devops/server`, or raise `MCP_TIMEOUT` (milliseconds).
- **OneDrive or cross-drive hardlink warning:** `.mcp.json` already sets `UV_LINK_MODE=copy`.
- **Logs:** the server writes only to stderr; stdout is the MCP channel. After a plugin change, run `/reload-plugins`; check the server with `/mcp` or `claude mcp list`.

## What it is

A CLI, `phr-devops`, and the MCP server for the release-pipeline toolset (`toolsets/release/`), built on a shared `core/` (Azure DevOps client, settings, backups, diff). The same CLI is what the `PHR-Onboarding` pipeline will run in a later phase.

## Requirements

- [uv](https://docs.astral.sh/uv/). Nothing else: no Docker, Node or Azure CLI.
- Python 3.12. The version is pinned in `.python-version` (`requires-python >=3.12`); uv downloads it if it is missing.
- Works on Windows and Linux.

## Development setup

Run everything from `plugins/phr-devops/server`.

```powershell
uv sync
uv run --frozen pytest
```

`uv run --frozen` uses `uv.lock` as it is and never changes it. The tests use fixtures only and make no network calls.

If the repo is on OneDrive, or the uv cache is on another drive than the repo, uv may warn that it cannot hardlink. Set `UV_LINK_MODE=copy` (`$env:UV_LINK_MODE = "copy"` in PowerShell, `export UV_LINK_MODE=copy` in bash) before running uv.

## Settings and environment variables

The Azure DevOps target has **no built-in defaults in the code** (ADR-0014). Where the values come from (ADR-0017):

- **MCP server (Claude Code):** the plugin options. `.mcp.json` passes them to the server as environment variables: `ado_org_url` → `ADO_ORG`, `ado_project` → `ADO_PROJECT`, `phr_release_template` → `PHR_RELEASE_TEMPLATE`, `phr_repo_template` → `PHR_REPO_TEMPLATE`, `ado_pat` → `ADO_PAT`. The defaults are in `plugin.json` and shown in the enable dialog. Your own `ADO_*`, `PHR_RELEASE_TEMPLATE` and `PHR_REPO_TEMPLATE` environment variables are not read by the MCP server. `PHR_DEVOPS_HOME` and `PHR_WRITE_TARGETS` still come from your environment.
- **CLI (and the `PHR-Onboarding` pipeline):** the environment variables below.

A value that is empty, blank or an unexpanded `${...}` counts as unset. A missing value is reported by name: the CLI exits with code 2, and each MCP tool returns the error (the server itself still starts). `ADO_ORG` accepts a name (`PeoplesHR`) or URL (`https://dev.azure.com/PeoplesHR`, `https://PeoplesHR.visualstudio.com`).

| Variable | Required | PeoplesHR value | Purpose |
|---|---|---|---|
| `ADO_ORG` | yes | `PeoplesHR` | Azure DevOps organization (name or URL). |
| `ADO_PROJECT` | yes | `Production-Customizations` | Azure DevOps project. |
| `PHR_RELEASE_TEMPLATE` | yes | `PHR-ABC` | Template release definition. Never written. |
| `PHR_REPO_TEMPLATE` | yes | `PHR-ABC` | Template repository: new client repos, CI, branch policies, groups and permissions are copied from it (later `PHR-TEMPLATE`, ADR-0018). Never written. |
| `ADO_PAT` | for any Azure DevOps call | your PAT | Azure DevOps personal access token. The only source of the PAT. |
| `PHR_DEVOPS_HOME` | no (default `~/.phr-devops`) | | Runtime data folder (backups, plans, audit). |
| `PHR_WRITE_TARGETS` | no (default `PHR-ZZTEST`) | `PHR-ZZTEST` | Comma-separated clients that `apply` may write (ADR-0015). |

For the CLI, set the non-secret variables persistently, for your user (PowerShell):

```powershell
[Environment]::SetEnvironmentVariable('ADO_ORG', 'PeoplesHR', 'User')
[Environment]::SetEnvironmentVariable('ADO_PROJECT', 'Production-Customizations', 'User')
[Environment]::SetEnvironmentVariable('PHR_RELEASE_TEMPLATE', 'PHR-ABC', 'User')
[Environment]::SetEnvironmentVariable('PHR_REPO_TEMPLATE', 'PHR-ABC', 'User')
```

bash (add to `~/.bashrc` or `~/.profile`):

```bash
export ADO_ORG=PeoplesHR ADO_PROJECT=Production-Customizations PHR_RELEASE_TEMPLATE=PHR-ABC PHR_REPO_TEMPLATE=PHR-ABC
```

Give the CLI the PAT for the current session only, without it landing in your shell history. Never put it in a file or commit it.

PowerShell:

```powershell
$s = Read-Host 'ADO PAT' -AsSecureString
$env:ADO_PAT = [Net.NetworkCredential]::new('', $s).Password
```

bash:

```bash
read -rs ADO_PAT && export ADO_PAT
```

## CLI commands

Run as `uv run --frozen phr-devops <command>` from `plugins/phr-devops/server`.

| Command | What it does |
|---|---|
| `list [--search X]` | Lists release definitions. |
| `show NAME [--json]` | Shows stages, deployment groups, approvals and variables, with secrets masked. |
| `export NAME -o FILE` | Saves the raw definition as JSON. |
| `plans` | Lists saved plans, newest first. |
| `plan-show ID` | Shows a saved plan (input values are not shown). |
| `plan-rollback CLIENT [--backup FILE]` | Plans a restore from a backup (default: the latest). Changes nothing. |
| `apply ID [--yes] [--continue-on-error]` | Applies a saved plan to PRODUCTION. |

Create, update and sync plans are made with the MCP tools; the CLI applies them. `apply` prints the plan and asks you to type the plan id; `--yes` skips that (for CI). It exits 0 when every step is `changed` or `unchanged`, and 1 when any step fails or is skipped. Like the MCP `apply`, the CLI refuses the whole plan (exit 1, nothing applied) if any step's target is refused by the write guard (ADR-0018). Without `--continue-on-error` the steps after a failed one are `skipped`; with it they run. A 409 revision conflict fails that step and is never forced.

Example flow, starting with the test client `PHR-ZZTEST`:

```powershell
uv run --frozen phr-devops show PHR-ABC
# ask Claude: release_plan_create client=PHR-ZZTEST deployment_group=<ZZTEST group>
#   variables={db_server_name, dab_server_name, web_server_name, job_server_name: ZZTEST servers, ...}
#   (saves a plan, changes nothing; refused without deployment_group)
uv run --frozen phr-devops plans
uv run --frozen phr-devops plan-show <plan id>
uv run --frozen phr-devops apply <plan id>        # type the plan id to confirm
uv run --frozen phr-devops show PHR-ZZTEST
uv run --frozen phr-devops plan-rollback PHR-ZZTEST
```

Read all warnings in the plan first. Check values inherited from the release template, including deployment targets and approvals. `release_plan_create` refuses to plan without an explicit `deployment_group`, and warns by name about any machine-tag variable (such as `db_server_name`) that keeps the release template's value, because the new pipeline would then deploy to the release template's servers. Creating a pipeline is not the same as running a release.

Approvals are given per stage as `{pre, post, mode}`. `mode` is `all` (every approver, any order; the default), `any` (any one approver) or `sequence` (every approver, in the listed order). These match the Azure DevOps "Any order", "Any one user" and "In sequence" options.

### What each plan does

| | create | sync | update |
|---|---|---|---|
| Starts from | release template | release template | the client's current definition |
| Stages, tasks, artifacts | from release template | **from release template** | unchanged |
| CI definition | from the inputs | kept from the client's live definition | unchanged (not an input) |
| Trigger branch, secret names | from the inputs | kept from the client's live definition | kept, unless passed |
| Deployment group | from the inputs (**required**) | kept from the client | kept, unless passed |
| Release-level variables | release template values, plus those passed | client's values; new release template variables are added | client's values, plus those passed |
| Stage-scoped variables | from release template | **replaced by the release template's** (client-only ones, including stage secrets, are removed) | unchanged |
| Release-level variable groups | from release template | **replaced by the release template's** | unchanged |
| Stage variable groups | from release template, unless passed | kept from the client | kept, unless passed |
| Approvals | from release template, unless passed | kept from the client | kept, unless passed |
| Other stage settings (conditions, options, gates, schedules, retention) | from release template | **replaced by the release template's** | unchanged |
| Secrets | created empty | kept; Azure DevOps keeps the stored value | kept |
| Stage that exists only in the client pipeline | n/a | **blocked** unless `allow_stage_removal` | unchanged |

Secrets are passed as names only. Do not pass credentials as plain variables: plain values are stored in the plan inputs, and values that look like credentials are rejected. A trigger-branch change in the release template does not reach clients through sync; use `release_plan_update` with `trigger_branch`.

## Runtime data

Runtime data lives in `~/.phr-devops/` (or `PHR_DEVOPS_HOME`), never inside the plugin folder, because the installed plugin cache is replaced on every update.

| Path | Content |
|---|---|
| `backups/<definition name>/<timestamp>_rev<N>.json` | Full definition saved before every PUT. |
| `plans/<plan id>.json` | Saved plans: inputs, revisions and a body hash, never a definition body. |
| `audit/` | One audit line per applied step. |

## PAT scopes

> **Signed off by the Senior DevOps Engineer on 2026-12-04.** Verified against the Azure DevOps REST API 7.1 docs on 2026-12-04. **Revised on 2026-12-05** to the minimum for today's tools (ADR-0017); not yet re-signed.

Use an organization-scoped PAT (organization `PeoplesHR`) with an expiry as short as practical; the organization's policy sets the maximum. Choose **Custom defined** scopes. Names are as the Azure DevOps token page shows them.

| Scope | Scope id | Needed for | Who |
|---|---|---|---|
| Code (Read) | `vso.code` | `repo_show`, `policy_show`, `ci_show`, `client_inspect` | everyone |
| Build (Read) | `vso.build` | `ci_show` (definitions, pipeline permissions); CI lookup in release plans | everyone |
| Release (Read) | `vso.release` | `release_list`, `release_show`, `release_diff`, `release_plan_*` | everyone |
| Project and Team (Read) | `vso.project` | project lookups (`group_show`, `whoami`) | everyone |
| Identity (Read) | `vso.identity` | approver e-mails to identities | everyone |
| Graph (Read) | `vso.graph` | security groups and members (`group_show`). Privileged read. | everyone |
| Deployment Group (Read & manage) | `vso.machinegroup_manage` | deployment group lookups. Microsoft documents no read-only scope: high privilege. | everyone |
| Release (Read, write & execute) | `vso.release_execute` | `apply` (create, update, sync, rollback release definitions) | only those who apply (DevOps Engineer) |

Later phases will also need **Security (Manage)** (`vso.security_manage`, repo permissions), **Build (Read & execute)** (`vso.build_execute`, CI definitions and queueing `PHR-Onboarding`), **Code (Read, write & manage)** and **Graph (Manage)**. Do not add them until those tools exist.

Not needed: `vso.release_manage` (only adds deleting release artifacts), Full access.

The permission-evaluation probe in `whoami` (`POST _apis/security/permissionevaluationbatch`) has no documented scope; `check_connection` reports it for information only.

### Open questions

1. `POST _apis/security/permissionevaluationbatch` (route choice) lists no OAuth scope in Microsoft's docs. Phase 1's `whoami` probe must test it with a developer PAT. If it needs `vso.security_manage`, the routing design (PLAN.md § Hybrid privileged writes, step 2) has to change for non-admins.
2. Deployment groups list/get needs `vso.machinegroup_manage`, a high-privilege manage scope, even for reads. Options: accept it for developers, or read the deployment group id from existing release definitions instead of the deployment-groups API.

## Package layout

```
phr_devops/
  server.py                 MCP server (stdio; entry point: phr-devops-mcp); loads every toolset
  mcp_support.py            shared MCP helpers: get_ado, run_tool, ToolError, READ_ONLY annotations
  cli.py                    argparse CLI (entry point: phr-devops)
  core/                     shared by the CLI and the MCP server; no MCP code, no toolset imports
    ado.py                  Azure DevOps REST client (paging, retries, 409 handling, api-versions)
    settings.py             environment-variable settings (org name or URL)
    naming.py               client names (RIL / ril / PHR-RIL -> PHR-RIL); swap_template, mentions_template
    guard.py                the one write guard: guard_target, guard_step, guard_plan (params.target)
    plans.py                plan/apply engine (saved plans, audit log on apply)
    redact.py               secret name/value patterns, message scrubbing, definition masking
    backup.py               backups before every PUT
    diff.py                 masked diffs
  toolsets/                 each: service.py (pure functions) + tools.py (MCP wrappers)
    core_tools/             whoami, check_connection, plan_show, apply
    release/                release_list, release_show, release_diff, release_plan_* (service, plans, transform)
    repos/                  repo_show
    pipelines/              ci_show
    policies/               policy_show
    security/               group_show
    onboarding/             client_inspect
    registry.py             combined ensurer registry for apply (every toolset's plans.py)
tests/                      pytest; fixtures hold no real secrets
```

## Safety rules

- **Production target:** planning changes nothing; only `apply` writes, after the plan id is typed back.
- **Write guard:** only clients in `PHR_WRITE_TARGETS` (default `PHR-ZZTEST`) can be written; the release template and the repo template never.
- **Stale plans:** apply re-renders and refuses a step if the target or release template revision changed, or a required value is missing.
- **Backups:** the full definition JSON is saved before every PUT. `plan-rollback` plans a restore with the current revision.
- **Conflicts:** a 409 revision conflict (someone edited the pipeline after the plan) fails that item. It is never forced.
- **Retries:** GET and PUT retry on 429/5xx. POST is never retried, so a timeout cannot create a duplicate pipeline.
- **Secrets:** the PAT comes only from `ADO_PAT`. Tokens and secret variable values are masked in output and never committed. Secrets are passed as names only and are created empty.
- **Empty machine tags:** the plan fails if a machine-tag variable such as `$(db_server_name)` is empty, because that stage would deploy to no servers.
- **Leftover release template name:** you get a warning if the release template name is still referenced after rendering.

### Before first production use

A rollback needs a backup, and a backup exists only after a PUT that changed something, so follow this order on `PHR-ZZTEST`. Never edit the release template (`PHR-ABC`).

1. **Create:** plan and apply `release_plan_create` with an explicit `deployment_group` and the ZZTEST server-name variables. Check it in the Azure DevOps UI. Then plan `release_plan_sync` and expect it to be unchanged; if it never is, Azure DevOps returns fields that differ from what was sent, and the step's `changes` list names them.
2. **Change:** edit `PHR-ZZTEST` in the UI (for example, change a task setting) and set a secret value there.
3. **Sync or update that writes (and backs up):** plan and apply `release_plan_sync`. It writes, saves a backup and restores the release template's structure. Plan the sync again and expect unchanged. Run a release and confirm the secret still works: sync sends `null` for secrets and relies on Azure DevOps keeping the stored value. Optionally, apply a `release_plan_update` of one variable (or of approvals, then re-plan and expect unchanged).
4. **Rollback:** run `plan-rollback` (or `release_plan_rollback`) and `apply`, and confirm the definition is restored.

### Known limits

- If a PUT is applied by the server but the response is lost, the step is reported as failed. Re-running the plan then reports a stale plan or no change. It never double-writes, because the revision is checked.
- Plain variable values are stored in plan inputs. Pass secrets as secret names only.
- **What sync replaces (ADR-0016):** sync replaces each client's stage-scoped variables (including stage secret variables) and release-level variable groups with the release template's, keeping only the client's identity fields: name, ids, path, CI definition, trigger branch, deployment group, approvals, stage variable groups, release-level variable values and secret names. Other stage settings (conditions, options, gates, schedules, retention) also come from the release template. Each sync or update step lists what changes in `changes` (in the plan tool result and in `plan_show`), by name only: per stage, the variables added, removed or changed, the variable groups, and the names of the settings keys that differ. Read it before you approve a sync. Values are never shown; for a secret, only its name.
