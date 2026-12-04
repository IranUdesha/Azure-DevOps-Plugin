# phr-devops server

Python MCP server and CLI for the `phr-devops` plugin. The MCP server (Phase 1) is read-only. The CLI creates, updates and bulk-syncs the **PHR classic release pipelines** in Azure DevOps, using a template release definition (PHR-ABC at PeoplesHR). The organization, project and template come from required environment variables; there are no built-in defaults.

Created by Iran Udesha, Senior DevOps Engineer.

> **Every target is PRODUCTION Azure DevOps.** Every write command is a **dry run** unless you pass `--apply` and type the confirmation token. Test writes only against `PHR-ZZTEST`.

## MCP server

`phr-devops-mcp` is a stdio MCP server that the plugin's `.mcp.json` starts with `uv`. It gives Claude Code nine **read-only** tools for the PRODUCTION Azure DevOps organization and project set in `ADO_ORG` and `ADO_PROJECT`. It has no write tools and changes nothing. Clients may be named `RIL`, `ril` or `PHR-RIL`.

| Tool | What it does |
|---|---|
| `whoami` | Shows the identity behind the PAT and probes which scopes and permissions work. |
| `release_list` | Lists classic release pipelines, optionally filtered by name. |
| `release_show` | Summarises a release pipeline (artifact, triggers, stages, approvals, variables), secrets masked. |
| `release_diff` | Diffs a client's release pipeline against the template (structure only, no values). |
| `repo_show` | Shows a client repo: default branch, size, branches, whether `main` exists. |
| `ci_show` | Shows a client's CI pipeline: triggers, variables (names only) and permissions. |
| `policy_show` | Shows the branch policies on a client repo's branch (default `main`). |
| `group_show` | Shows the client's security groups and members. |
| `client_inspect` | Runs the repo, CI, policy, group, release and release-diff checks in one call. Reports facts, no pass/fail. |

Tools return compact summaries because Claude Code limits MCP output to 25,000 tokens by default (`MAX_MCP_OUTPUT_TOKENS`). The `full` flag on the show tools returns the whole JSON, with secrets masked.

### Setup

1. Install the plugin from the local marketplace (the marketplace name is `phr-devops-plugins`):

   ```powershell
   claude plugin marketplace add "<path to this repo>"
   claude plugin install phr-devops@phr-devops-plugins --scope user
   ```

   Inside a Claude Code session you can use `/plugin marketplace add` and `/plugin install` instead.
2. Set these persistent **user** environment variables (Windows: Settings, search "environment variables", User variables). See "Environment variables" below.
   - `ADO_ORG` (for PeoplesHR: `PeoplesHR`)
   - `ADO_PROJECT` (for PeoplesHR: `Production-Customizations`)
   - `PHR_TEMPLATE` (for PeoplesHR: `PHR-ABC`)
   - `ADO_PAT`: a developer PAT (see "PAT scopes"). Never type the PAT into a Claude Code prompt.
3. Fully restart Claude Code so it sees the variables. `.mcp.json` passes each one on as `${NAME:-}`.
4. After a plugin change, run `/reload-plugins`. Check the server with `/mcp` or `claude mcp list`.
5. Ask Claude to run `whoami` first. It reports the PAT's identity and missing scopes.

### Troubleshooting

- **Server missing or "failed" in `/mcp`:** the first start installs the server's dependencies with `uv`, which can exceed the startup timeout. Run `uv sync --frozen` once in `plugins/phr-devops/server`, or raise `MCP_TIMEOUT` (milliseconds).
- **"ADO_PAT is not set" or "Missing required environment variable(s): ...":** the variables were not set before Claude Code started. Set them as user variables and restart Claude Code fully.
- **Wrong organization or project:** run `whoami`; it shows the org, project and template in use.
- **401/403 from one tool:** the PAT lacks that scope. Run `whoami`. `client_inspect` lists such sections under `warnings`.
- **OneDrive or cross-drive hardlink warning:** `.mcp.json` already sets `UV_LINK_MODE=copy`.
- **Logs:** the server writes only to stderr; stdout is the MCP channel.

## What it is

A CLI, `phr-devops`, for the release-pipeline toolset (`toolsets/release/`), built on a shared `core/` (Azure DevOps client, settings, backups, diff). The same CLI is what the `PHR-Onboarding` pipeline will run in a later phase.

## Requirements

- [uv](https://docs.astral.sh/uv/). Nothing else: no Docker, Node or Azure CLI.
- Python 3.12. The version is pinned in `.python-version` (`requires-python >=3.12`); uv downloads it if it is missing.
- Works on Windows and Linux.

## Setup

Run everything from `plugins/phr-devops/server`.

```powershell
uv sync
uv run --frozen pytest
```

`uv run --frozen` uses `uv.lock` as it is and never changes it. The tests use fixtures only and make no network calls.

If the repo is on OneDrive, or the uv cache is on another drive than the repo, uv may warn that it cannot hardlink. Set `UV_LINK_MODE=copy` (`$env:UV_LINK_MODE = "copy"` in PowerShell, `export UV_LINK_MODE=copy` in bash) before running uv.

## Environment variables

The Azure DevOps target has **no built-in defaults**: every user sets `ADO_ORG`, `ADO_PROJECT` and `PHR_TEMPLATE` (ADR-0014). A value that is empty, blank or an unexpanded `${...}` counts as unset. A missing variable is reported by name: the CLI exits with code 2, and each MCP tool returns the error (the server itself still starts).

| Variable | Required | PeoplesHR value | Purpose |
|---|---|---|---|
| `ADO_ORG` | yes | `PeoplesHR` | Azure DevOps organization. |
| `ADO_PROJECT` | yes | `Production-Customizations` | Azure DevOps project. |
| `PHR_TEMPLATE` | yes | `PHR-ABC` | Template release definition. |
| `ADO_PAT` | for any Azure DevOps call | your PAT | Azure DevOps personal access token. |
| `PHR_DEVOPS_HOME` | no (default `~/.phr-devops`) | | Runtime data folder (backups, plans, audit). |

Set the non-secret variables persistently, for your user (PowerShell):

```powershell
[Environment]::SetEnvironmentVariable('ADO_ORG', 'PeoplesHR', 'User')
[Environment]::SetEnvironmentVariable('ADO_PROJECT', 'Production-Customizations', 'User')
[Environment]::SetEnvironmentVariable('PHR_TEMPLATE', 'PHR-ABC', 'User')
```

bash (add to `~/.bashrc` or `~/.profile`):

```bash
export ADO_ORG=PeoplesHR ADO_PROJECT=Production-Customizations PHR_TEMPLATE=PHR-ABC
```

Set the PAT without it landing in your shell history. Never put it in a file or commit it.

PowerShell (persistent, user scope):

```powershell
$s = Read-Host 'ADO PAT' -AsSecureString
[Environment]::SetEnvironmentVariable('ADO_PAT', [Net.NetworkCredential]::new('', $s).Password, 'User')
```

bash (this session only):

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
| `create CLIENT.yaml [...] [--show-body]` | Creates new client pipeline(s) from the template. |
| `update CLIENT.yaml [...]` | Changes **only** config values: variables, secrets, approvals, branch and deployment group. |
| `sync CLIENT.yaml [...]` or `sync --all [--clients-dir DIR]` | Pushes the template **structure** (stages, tasks, artifacts) to clients and keeps each client's own values. `--clients-dir` defaults to `clients` and is removed in Phase 2. |
| `rollback NAME [--list] [--backup FILE]` | Restores a definition from a backup (default: the latest). |

Flags for the write commands (`create`, `update`, `sync`, `rollback`):

- `--apply`: make the change. Without it the command is a dry run.
- `--yes`: skip the typed confirmation (for CI).
- `--continue-on-error`: keep going after a failed item in a bulk run.
- `--no-diff` (`update`, `sync`, `rollback`): don't print the diff.
- `--show-body` (`create` only): print the proposed definition as a diff.
- `--allow-stage-removal` (`sync` only): allow removing a stage that exists only in the client pipeline.

Before any write you type the pipeline name (one item) or `APPLY <n>` (several items).

Example flow. Start with the test client `PHR-ZZTEST`. Copy `tests/fixtures/client_example.yaml` to a folder **outside the plugin** (the installed plugin cache is replaced on every update), for example `~/phr-clients/PHR-ZZTEST.yaml`, set `name: PHR-ZZTEST` in it, and pass that path. For `sync --all`, point `--clients-dir` at a folder outside the plugin too.

```powershell
uv run --frozen phr-devops show PHR-ABC
uv run --frozen phr-devops create ~/phr-clients/PHR-ZZTEST.yaml              # dry run
uv run --frozen phr-devops create ~/phr-clients/PHR-ZZTEST.yaml --apply      # type PHR-ZZTEST to confirm
uv run --frozen phr-devops show PHR-ZZTEST
```

Read all errors and warnings in the dry run first. Check values inherited from the template, including deployment targets and approvals. Creating a pipeline is not the same as running a release.

### What each mode changes

| | create | sync | update |
|---|---|---|---|
| Starts from | template | template | the client's current definition |
| Name, path, CI artifact, alias `_PHR-<CLIENT>` | set | set | unchanged |
| Stages, tasks, artifacts, trigger tag filters | from template | **from template** | unchanged |
| Variables not in the YAML | template value, with a warning | client's current value; new template variables are added with the template value (with a warning) | client's current value |
| Template secret with no env var set | **error** | sends `null`, so Azure DevOps keeps the stored value | same as sync |
| Approvals, deployment group, variable groups not in the YAML | from template | client's current | client's current |
| Stage that exists only in the client pipeline | n/a | **blocked** unless `--allow-stage-removal` | unchanged |

## Client YAML (until Phase 2)

Phase 2 removes client YAML. Until then each client pipeline is one YAML file, named `PHR-<CLIENT>.yaml`. A full example is [`tests/fixtures/client_example.yaml`](tests/fixtures/client_example.yaml). Files whose name starts with `_` are ignored by `sync --all`.

Keys:

- `name` (required): must look like `PHR-<CLIENTCODE>` and must equal the client's repo **and** CI build definition name. The template uses `_$(Build.Repository.Name)` in paths, so a mismatch means the DB/DAB/report steps find no files.
- `ci_definition`, `path`: optional overrides; default to `name` and `\<name>`.
- `deployment_group`: name or id. Omit to keep the template's (on `create`) or the client's own (on `sync`).
- `trigger.branch`: the branch filter. Stage tag filters come from the template.
- `variables`: plain values. A template variable not listed here is inherited from the template on `create` (with a warning) or left as the client's current value on `sync`/`update`.
- `secrets`: **names only**. Unknown keys and credential-looking variable names under `variables` are rejected.
- `approvals`, `variable_groups`: optional, per stage.

Secret values come from environment variables named `PHR_<CLIENTCODE>_<VARNAME>`: the `PHR-` prefix is stripped from the client name, non-alphanumeric characters become `_`, and everything is upper-cased. Client `PHR-HNBA` with secret `db_user_pw` reads `PHR_HNBA_DB_USER_PW`; client `PHR-HNBA-UAT` reads `PHR_HNBA_UAT_DB_USER_PW`.

```powershell
$env:PHR_ZZTEST_DB_USER_PW = "<database password>"
```

## Runtime data

Runtime data lives in `~/.phr-devops/` (or `PHR_DEVOPS_HOME`), never inside the plugin folder, because the installed plugin cache is replaced on every update.

| Path | Content |
|---|---|
| `backups/<definition name>/<timestamp>_rev<N>.json` | Full definition saved before every PUT. |
| `plans/` | Reserved for later phases. |
| `audit/` | Reserved for later phases. |

## PAT scopes

> **Signed off by the Senior DevOps Engineer on 2026-12-04.** Verified against the Azure DevOps REST API 7.1 docs on 2026-12-04.

Use organization-scoped PATs (organization `PeoplesHR`) with a short expiry.

### Developer PAT (read, plan, queue `PHR-Onboarding`)

| Scope (PAT UI name) | Scope id | Why |
|---|---|---|
| Code (read) | `vso.code` | Read repos, branches and branch policies |
| Build (read and execute) | `vso.build_execute` | Read CI definitions; queue the `PHR-Onboarding` pipeline |
| Release (read) | `vso.release` | List and read release definitions |
| Graph (read) | `vso.graph` | Read security groups and memberships |
| Identity (read) | `vso.identity` | Resolve approver e-mails to identities |
| Project and team (read) | `vso.project` | Read project details |
| Deployment group (read, manage) | `vso.machinegroup_manage` | Look up deployment groups by name. Microsoft documents no read-only scope for this call (high privilege; see open questions) |

### Admin PAT (local apply route)

Everything in the developer list, with these raised scopes:

| Scope (PAT UI name) | Scope id | Why |
|---|---|---|
| Code (read, write, and manage) | `vso.code_manage` | Create repos (`vso.code_manage`); branch policies (`vso.code_write`, included) |
| Build (read and execute) | `vso.build_execute` | Create and update CI definitions |
| Release (read, write, and execute) | `vso.release_execute` | Create and update release definitions; rollback |
| Graph (manage) | `vso.graph_manage` | Create security groups and manage members |
| Identity (read) | `vso.identity` | Resolve identities |
| Security (manage) | `vso.security_manage` | Set repo permissions (access control entries) |
| Project and team (read) | `vso.project` | Read project details |
| Deployment group (read, manage) | `vso.machinegroup_manage` | Look up deployment groups |

Not needed: `vso.release_manage` (only adds deleting release artifacts), Full access.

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
    settings.py             environment-variable settings
    naming.py               client names: RIL / ril / PHR-RIL -> PHR-RIL
    plans.py                plan/apply engine (dry run by default, audit log on apply)
    redact.py               secret name/value patterns, message scrubbing, definition masking
    backup.py               backups before every PUT
    diff.py                 masked diffs
  toolsets/                 each: service.py (pure functions) + tools.py (MCP wrappers)
    core_tools/             whoami
    release/                release_list, release_show, release_diff (+ client YAML, transform)
    repos/                  repo_show
    pipelines/              ci_show
    policies/               policy_show
    security/               group_show
    onboarding/             client_inspect
tests/                      pytest; fixtures hold no real secrets
```

## Safety rules

- **Production target:** dry run by default; a write needs `--apply` plus the typed confirmation token.
- **Backups:** the full definition JSON is saved before every PUT. `rollback` restores it with the current revision.
- **Conflicts:** a 409 revision conflict (someone edited the pipeline after the plan) aborts that item. It is never forced.
- **Retries:** GET and PUT retry on 429/5xx. POST is never retried, so a timeout cannot create a duplicate pipeline.
- **Secrets:** the PAT comes only from `ADO_PAT`. Tokens and secret variable values are masked in output, never stored in YAML, and never committed.
- **Validation:** unknown YAML keys are rejected. Credential-looking variables (`*_pw`, `*password`, `api_key` and similar) must be listed under `secrets:`.
- **Empty machine tags:** the plan fails if a machine-tag variable such as `$(db_server_name)` is empty, because that stage would deploy to no servers.
- **Leftover template name:** you get a warning if the template name is still referenced after rendering.

### Before first production use

1. Create a throw-away `PHR-ZZTEST` with `create --apply` and check it in the Azure DevOps UI.
2. On `PHR-ZZTEST`, set a secret, run `sync --apply` **without** its environment variable, then run a release and confirm the secret still works. `sync` and `update` send `null` for unset secrets and rely on Azure DevOps keeping the stored value, so verify that behaviour once before trusting it on a real client.
