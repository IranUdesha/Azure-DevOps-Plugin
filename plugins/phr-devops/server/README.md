# phr-devops server

Python server and CLI for the `phr-devops` plugin. Today it creates, updates and bulk-syncs the **PHR classic release pipelines** in Azure DevOps (org `PeoplesHR`, project `Production-Customizations`), using the `PHR-ABC` release definition as the template.

Created by Iran Udesha, Senior DevOps Engineer.

> **Every target is PRODUCTION Azure DevOps.** Every write command is a **dry run** unless you pass `--apply` and type the confirmation token. Test writes only against `PHR-ZZTEST`.

Coming in Phase 1: the MCP server on top of the same `core/` code. It does not exist yet.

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

An empty value counts as unset, so the default applies.

| Variable | Default | Purpose |
|---|---|---|
| `ADO_PAT` | none | Azure DevOps personal access token. Required for any Azure DevOps call. |
| `ADO_ORG` | `PeoplesHR` | Azure DevOps organization. |
| `ADO_PROJECT` | `Production-Customizations` | Azure DevOps project. |
| `PHR_TEMPLATE` | `PHR-ABC` | Template release definition. |
| `PHR_DEVOPS_HOME` | `~/.phr-devops` | Runtime data folder (backups, plans, audit). |

Set the PAT in your session, replacing the placeholder. Never put it in a file or commit it. Typing secrets into a terminal can expose them in its history.

PowerShell:

```powershell
$env:ADO_PAT = "<your-PAT>"
```

bash:

```bash
export ADO_PAT="<your-PAT>"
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

> **Draft — awaiting sign-off by the Senior DevOps Engineer.** Verified against the Azure DevOps REST API 7.1 docs on 2026-12-04.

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
  cli.py                    argparse CLI (entry point: phr-devops)
  core/                     shared by the CLI and, later, the MCP server; no MCP code
    ado.py                  Azure DevOps REST client (retries, 409 handling)
    backup.py               backups before every PUT
    diff.py                 masked diffs
    settings.py             environment-variable settings
  toolsets/release/         classic release pipelines
    client_config.py        client YAML loading and validation
    transform.py            build create/update/sync/rollback plans
    service.py              plan and apply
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
