# phr-release-tool

Create, update and bulk-sync the **PHR classic release pipelines** in Production-Customizations, using the `PHR-ABC` release definition as the template.

Every write command is a **dry run** by default. Use `--apply` and confirm the change to write to Azure DevOps.

## Create a release pipeline: step by step

> **Important:** Start with a test client and test deployment targets. A pipeline can deploy to production servers if it is configured to do so.

### Step 1: Open the project

Open the `phr-release-tool` folder in VS Code. Select **Terminal > New Terminal** and make sure the terminal is PowerShell. Run the following commands from the project folder.

### Step 2: Install the tool

Install Python 3.9 or newer, then run these commands one at a time:

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e '.[dev]'
pytest
```

The installation creates the `phr-release` command. The tests run locally; they do not create a pipeline. When you open a new terminal later, activate the environment again:

```powershell
.\.venv\Scripts\Activate.ps1
```

### Step 3: Choose the template pipeline

The template is an **existing classic release pipeline** in Azure DevOps. The tool copies its stages and tasks when creating a client pipeline.

Open [`phr-release.yaml`](phr-release.yaml) and check:

```yaml
org: PeoplesHR
project: Production-Customizations
template: PHR-ABC
```

This selects `PHR-ABC` as the template. To use another template, change `template` to the name of an existing classic release pipeline in that project.

Review the template in Azure DevOps first: its stages, tasks, approvals, deployment groups and trigger settings can be copied to the new pipeline.

### Step 4: Set your Azure DevOps PAT

A personal access token (PAT) lets the tool access Azure DevOps. Create one with these scopes:

- Release (Read, write, execute & manage)
- Build (Read)
- Deployment Groups (Read)
- Identity (Read), only if you configure approvers

Set it in your PowerShell session, replacing the placeholder with your token:

```powershell
$env:ADO_PAT = "<your PAT>"
```

Do not save or share the token in a YAML file or commit it to source control. Typing secrets directly into a terminal can expose them in its history.

Check that the tool can find the template:

```powershell
phr-release show PHR-ABC
```

If you selected a different template in Step 3, use that name instead.

### Step 5: Prepare a client configuration

This example uses `PHR-ZZTEST` as the new test client. Replace that name with your client's name throughout the following steps.

First, make sure the client's CI build definition already exists in Azure DevOps. By default, the tool looks for a CI build definition with the same name as the client.

Copy the example configuration, choosing a new filename so you do not overwrite an existing client config:

```powershell
Copy-Item clients\_example.yaml clients\PHR-ZZTEST.yaml
```

Open the new file in VS Code:

```powershell
code clients\PHR-ZZTEST.yaml
```

### Step 6: Edit the client configuration

In the new file:

1. Set `name` to the new pipeline name, for example `PHR-ZZTEST`.
2. Set `trigger.branch` to the client's branch, such as `main`.
3. Replace the example values under `variables` with the correct values for the client and **test** servers.
4. Set `deployment_group` if the client needs a different one. If omitted during creation, the template's deployment group is used.
5. Review the optional approvals and variable groups.

The example contains placeholders, not valid settings for every client. Check server names, database names, paths and deployment targets with someone who knows the environment. Leave secret **names** under `secrets`; do not put their values in the file.

### Step 7: Set the secret values

For a client named `PHR-ZZTEST`, set the example secrets in PowerShell, replacing the placeholders with the actual values:

```powershell
$env:PHR_ZZTEST_DB_USER_PW = "<database password>"
$env:PHR_ZZTEST_DAB_DB_USER_PW = "<DAB database password>"
$env:PHR_ZZTEST_API_KEY = "<API key>"
```

If the template has additional secret variables, the tool may also ask you to set their corresponding environment variables. Protect these values as you would your PAT.

### Step 8: Preview the creation

```powershell
phr-release create clients\PHR-ZZTEST.yaml
```

This is a **dry run**: it checks and plans the creation but does not create the pipeline. Read all errors and warnings, correct the configuration or missing secrets, and run the dry run again. Pay particular attention to values inherited from the template, including deployment targets and approvals.

### Step 9: Create the pipeline

Only after reviewing the dry run, run:

```powershell
phr-release create clients\PHR-ZZTEST.yaml --apply
```

When prompted, type `PHR-ZZTEST` and press Enter. Use the actual pipeline name if you chose a different one. The tool creates the release pipeline in Azure DevOps.

### Step 10: Verify it

```powershell
phr-release show PHR-ZZTEST
```

Also open **Azure DevOps > Pipelines > Releases**, find the new pipeline, and check its artifact, stages, variables, approvals, triggers and deployment targets.

**Creating a pipeline is not the same as running a release.** Before running one, confirm the targets are safe and that you have permission to deploy.

## Configuration (`phr-release.yaml`)

Tool-wide settings, including **which release definition is the template**, live in `phr-release.yaml` in the current directory:

```yaml
org: PeoplesHR
project: Production-Customizations
template: PHR-ABC          # release definition used as the template
clients_dir: clients       # one YAML per client release pipeline
backup_dir: backups        # JSON of every definition before it is overwritten
pat_env: ADO_PAT            # env var that holds the Azure DevOps PAT
```

Credentials are never stored here — the PAT is always read from the environment variable named in `pat_env`. Unknown keys are rejected.

To point the tool at a different org/project/template (e.g. a second environment), either edit this file or keep a separate one and pass `--settings`:

```powershell
phr-release --settings phr-release.staging.yaml list
```

`--settings` is a global flag and must come **before** the subcommand (`list`, `create`, etc.).

## Client config (YAML)

Each client pipeline is one YAML file under `clients_dir` (default `clients`), named `PHR-<CLIENT>.yaml`. Start from [`clients/_example.yaml`](clients/_example.yaml) — files whose name starts with `_` are ignored by `sync --all`, so the example itself is never treated as a real client.

Keys:

- `name` (required): must look like `PHR-<CLIENTCODE>` and must equal the client's repo **and** CI build definition name — the template uses `_$(Build.Repository.Name)` in paths, so a mismatch means the DB/DAB/report steps find no files.
- `ci_definition`, `path`: optional overrides; default to `name` and `\<name>`.
- `deployment_group`: name or id. Omit to keep the template's (on `create`) or the client's own (on `sync`).
- `trigger.branch`: the branch filter; stage tag filters themselves come from the template.
- `variables`: plain values. Any template variable not listed here is inherited from the template on `create` (with a warning) or left as the client's current value on `sync`/`update`.
- `secrets`: **names only** — real values are never written to the YAML (unknown keys and credential-looking variable names under `variables` are rejected).
- `approvals`, `variable_groups`: optional, per stage.

**Secret values come from environment variables**, named `PHR_<CLIENTCODE>_<VARNAME>` (the `PHR-` prefix is stripped from the client name, and non-alphanumeric characters become `_`, all upper-cased). For example, client `PHR-HNBA` with secret `db_user_pw` reads `$env:PHR_HNBA_DB_USER_PW`; client `PHR-HNBA-UAT` reads `$env:PHR_HNBA_UAT_DB_USER_PW`. Supply values for all configured and template secrets when creating a pipeline. For existing secrets, `sync`/`update` send `null` when the environment variable is unset, relying on Azure DevOps to keep the stored value.

## Commands

| Command | What it does |
|---|---|
| `phr-release list [--search X]` | Lists release definitions. |
| `phr-release show PHR-HNBA [--json]` | Shows stages, deployment groups, approvals and variables, with secrets masked. |
| `phr-release export PHR-HNBA -o file.json` | Saves the raw definition. |
| `phr-release create clients/PHR-HNBA.yaml [--show-body]` | Creates a new client pipeline from PHR-ABC. |
| `phr-release update clients/PHR-HNBA.yaml` | Changes **only** config values: variables, secrets, approvals, branch and deployment group. |
| `phr-release sync clients/PHR-HNBA.yaml` or `sync --all` | Pushes the PHR-ABC **structure** (stages, tasks, artifacts) to clients and keeps each client's own values. |
| `phr-release rollback PHR-HNBA [--list] [--backup FILE]` | Plans/restores from the backup taken before the last write (also a dry run unless `--apply` is passed). |

`--settings FILE` is a global flag (before the subcommand) to use a settings file other than `phr-release.yaml` — see [Configuration](#configuration-phr-releaseyaml).

Flags for write commands (`create`, `update`, `sync`, `rollback`):

- `--apply`: make the change. Without it, the command is a dry run.
- `--yes`: skip the typed confirmation (for CI).
- `--continue-on-error`: keep going after a failed client in a bulk run.
- `--no-diff`: don't print the diff for `update`, `sync` or `rollback`.
- `--show-body` (`create` only): print the proposed definition as a masked diff.
- `--allow-stage-removal` (`sync` only): allow removing a stage that exists only in the client pipeline.

## Typical flows

```powershell
# PHR-ABC changed (e.g. new task) -> roll it out
phr-release sync --all                                  # diff per client
phr-release sync clients\PHR-HNBA.yaml --apply          # canary one client first
phr-release sync --all --apply --continue-on-error

# Rotate a password
$env:PHR_HNBA_DB_USER_PW = "<new>"
phr-release update clients\PHR-HNBA.yaml --apply
```

## What each mode changes

| | create | sync | update |
|---|---|---|---|
| Starts from | PHR-ABC | PHR-ABC | the client's current definition |
| Name, path, CI artifact, alias `_PHR-<CLIENT>` | set | set | unchanged |
| Stages, tasks, artifacts, trigger tag filters | from template | **from template** | unchanged |
| Variables not in the YAML | template value, with a warning | client's current value | client's current value |
| Template secret with no env var set | **error** | sends `null`, so Azure DevOps keeps the stored value | same as sync |
| Approvals, deployment group, variable groups not in the YAML | from template | client's current | client's current |
| Stage that exists only in the client pipeline | n/a | **blocked** unless `--allow-stage-removal` | unchanged |

## Safety built in

- **Confirmation:** dry run by default. Before any write you have to type `PHR-HNBA` (one client) or `APPLY <n>` (several clients).
- **Backups:** the full JSON is saved to `backups/<name>/` before every PUT. `rollback` restores it with the current revision.
- **Conflicts:** a 409 revision conflict (someone edited the pipeline after the plan) aborts that client.
- **Retries:** GET and PUT retry on 429/5xx. POST is never retried, so a timeout can't create a duplicate pipeline.
- **YAML validation:** unknown keys are rejected. Credential-looking variables (`*_pw`, `*password`, `api_key` and similar) must be listed under `secrets:`.
- **Empty machine tags:** the plan fails if a machine-tag variable such as `$(db_server_name)` is empty, because that stage would deploy to no servers.
- **Leftover template name:** you get a warning if `PHR-ABC` is still referenced anywhere after rendering.

## Validate before first production use

1. **Create:** run `create --apply` for a throw-away client (e.g. `PHR-ZZTEST`) that points at a test CI definition. Check it in the UI, then delete it.
2. **Secret preservation on PUT:** on that test pipeline, set a secret and run `sync --apply` without the env var. Then run a release and confirm the secret still works. The tool relies on Azure DevOps keeping a stored secret when `null` is sent.
