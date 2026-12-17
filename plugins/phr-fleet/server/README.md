# phr-fleet server

Python MCP server and CLI for the `phr-fleet` plugin. The MCP server plans and applies changes to PHR clients in Azure DevOps:
- the **classic release pipelines** (create, update, bulk sync, rollback), copied from a release template: a template release definition (PHR-ABC at PeoplesHR);
- **provisioning a new client** (repo, security groups, repo permissions, CI definition, branch policies), copied from a repo template (PHR-ABC for now, later PHR-TEMPLATE; ADR-0018).

The CLI lists, shows, and applies or rolls back saved plans. The organization, project, release template, repo template and PAT come from the plugin's options, entered in Claude Code when the plugin is enabled (ADR-0017); the CLI reads the same values from environment variables. The Python code has no built-in defaults.

Created by Iran Udesha, Senior DevOps Engineer.

> **Every target is PRODUCTION Azure DevOps.** Planning changes nothing. Only `apply` writes, after you confirm a saved plan by typing its id and the number of clients it changes. The two templates are never written.

> **WARNING: the Claude Code permission prompt on `apply` is the human gate.**
> - **Never allowlist the `apply` tool** (`mcp__plugin_phr-fleet_phr-fleet__apply`, or any wildcard that matches it, such as `mcp__plugin_phr-fleet_phr-fleet__*`) in any settings file.
> - **Never run a session that writes in auto-accept or bypass permission modes** (`acceptEdits`/auto, `bypassPermissions`, `--dangerously-skip-permissions`).
> - Claude reads the plan id from the plan tool's output, so it cannot tell that you approved. `confirm` is `<plan id> <n>`: the count makes you check how many clients change. The gate is your own typing plus the permission prompt for `apply`: approve only by answering the permission prompt for `apply` yourself, after you read the plan, and type that text yourself; Claude must never fill it in on its own.

## MCP server

`phr-fleet-mcp` is a stdio MCP server that the plugin's `.mcp.json` starts with `uv`. It gives Claude Code 40 tools for the PRODUCTION Azure DevOps organization and project set in the plugin's options. Thirty-nine are read-only or only save a plan (the one local file write is `batch_sheet_template`); `apply` is the one tool that writes. Clients may be named `RIL`, `ril` or `PHR-RIL`.

| Tool | What it does |
|---|---|
| `whoami` | Shows the identity behind the PAT and probes which scopes and permissions work. |
| `check_connection` | Checks the connection and PAT: OK or FAILED, with the missing PAT scope and a one-line fix per problem. Includes a read-only `runs` probe (one build and one release of the release template); a 403 names Build (Read) or Release (Read). |
| `release_list` | Lists classic release pipelines, optionally filtered by name. |
| `release_show` | Summarises a release pipeline (artifact, triggers, stages, approvals, variables), secrets masked. |
| `release_diff` | Diffs a client's release pipeline against the release template (structure only, no values). |
| `repo_show` | Shows a client repo: default branch, size, branches, whether `main` exists. |
| `ci_show` | Shows a client's CI pipeline: triggers, variables (names only) and permissions. |
| `policy_show` | Shows the branch policies on a client repo's branch (default `main`). |
| `group_show` | Shows the client's security groups and members. |
| `client_inspect` | Runs the repo, CI, policy, group, release and release-diff checks in one call, plus a `last_runs` line (latest CI build, latest release, Onboarding release state; ids and states only). Reports facts, no pass/fail. |
| `release_plan_create` | Plans a new client release pipeline from the release template. Secrets are passed as names only and are created empty. |
| `release_plan_sync` | Plans pushing the release template structure to a list of clients (at most `PHR_BATCH_MAX`) and returns a **batch**. Keeps each client's CI definition, trigger branch and secret names. For every client use `batch_plan_sync_all`. |
| `release_plan_update` | Plans a change to a client's own values: variables, secret names, approvals, branch, deployment group. |
| `release_plan_rollback` | Plans a restore from a backup (default: the latest). Lists the available backups. |
| `repo_plan_create` | Plans the client repo `PHR-<CODE>` and its seed: the repo template's default branch as one fresh commit. Lists the files that mention the template code. |
| `group_plan_create` | Plans the client's security groups: the repo template's client-specific groups, renamed and created empty. |
| `permissions_plan_apply` | Plans the client repo's permissions, copied from the repo template's repo permissions with client groups swapped in. |
| `access_plan_apply` | Plans read access for the client groups on the project, the client CI and the client release: a fixed standard (ADR-0019), not copied. |
| `group_plan_add_members` | Plans adding users, by e-mail, to the client's security group (onboarding step 8 of 8). Users only; a user who is not in the Azure DevOps organization refuses the plan and is never added to it. Needs an enabled, blocking branch policy on the client repo's `main` first (refused with "apply policy_plan_apply first" otherwise). Already a member: unchanged. Never removes anyone. |
| `group_plan_remove_members` | Plans REMOVING users from the client's security group. A removal-only plan, made only after the user explicitly approved removing these people. Not a member: unchanged. |
| `ci_plan_create` | Plans the client CI definition in `\PHR-<CODE>`, cloned from the repo template's, and its authorization to check out `PHR-Pipelines`. |
| `policy_plan_apply` | Plans the branch policies on the client repo's `main`, copied from the repo template's. |
| `client_plan_onboard` | Plans onboarding ONE new client in one plan: repo, CI, release, groups, permissions, policies, access, members when `members` e-mails are given, then (unless `skip_runs`) the Onboarding release and the first CI build (ADR-0029). What the client already has is left out. |
| `client_plan_change` | Plans a release change for ONE existing client: sync with the release template and/or set values, in one step. Refuses a sync that would drop a stage secret variable or a release variable group unless `allow_sync_loss`. |
| `batch_sheet_template` | Writes a blank batch sheet (`.xlsx`) at a new local path. Changes nothing in Azure DevOps. |
| `batch_plan_from_sheet` | Plans a batch from a filled-in sheet (`.xlsx` or `.csv`): one client plan per row. Any error in any row saves nothing. |
| `batch_show` | Shows a saved batch for review: counts, grouped changes, one line per client, warnings. No Azure DevOps call. |
| `batch_plan_replace` | Re-plans one client of a batch into a NEW batch that supersedes it. |
| `batch_plan_sync_all` | Plans a template sync for EVERY client, as batches of at most `PHR_BATCH_MAX`; `first_batch_size` makes a small canary batch first. |
| `batch_plan_rollback` | Plans a batch that restores the release definitions a batch changed. |
| `run_list` | Lists recent CI builds or releases of a client, or of a named definition such as `Onboarding`, newest first. Read-only. |
| `run_show` | Shows one build (status, tags, commit, timeline summary, the releases it created) or one release (every stage, attempt, pending approvals, expected stages, verdict). Read-only. |
| `run_status` | The short form for polling: state, verdict once finished, and for a build the id of the release it triggered. Read-only. |
| `run_explain` | Why a build or release failed: failed stage, job and task, the messages Azure DevOps recorded, the first failure. `log_tail=True` adds the last 50 lines of each failed task's log, masked best-effort. Read-only. |
| `run_plan_ci` | Plans queuing a client's CI (step `run_ci`). On `main` it creates a release and deploys to the client's servers. |
| `run_plan_release` | Plans creating a release from a succeeded build (step `run_release`), for when the automatic release did not happen. |
| `run_plan_redeploy` | Plans redeploying one stage of an existing release (step `run_redeploy`). |
| `run_plan_initiate` | Plans an Onboarding release (step `run_initiate`): the client's database users and DAB database setup. Takes the client's `default_schema` and location (`db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name`, `port`) as well (since 0.13.0). Never rotates a password or updates a location. |
| `plan_show` | Shows a saved plan: steps, summaries and masked parameters. |
| `apply` | Applies a saved plan or batch, including a run plan (it starts the run). The only write tool. |

### Plan and apply

1. Ask for a plan tool (`client_plan_*`, `release_plan_*`, a provisioning plan tool: see "Provisioning a new client"; or a batch tool: see "Batches"). It saves a plan in `~/.phr-fleet/plans/` and returns the plan id and a one-line summary per step (names only, never values). It changes nothing.
2. Review the plan in the plan tool's own result: its warnings, errors and per-step state are shown there. `plan_show` shows the saved steps (summary, changes, pending). A client plan (`client_plan_*`, and every plan of a batch) also saves its warnings and plan-time step states (for example `blocked: ...`), and `plan_show` shows them. A plan made by a per-area plan tool (`release_plan_*` for one client, the provisioning plan tools) does **not** save its warnings in the plan file: to see them again, make the plan again. `batch_show` lists, per client, its plan id, the `allow_stage_removal` / `allow_sync_loss` flags set and any blocked or pending step; clients with a blocked step are counted and listed first.
3. Call `apply` with `plan_id` and `confirm` set to what you typed: the plan id, a space, and the number of clients the plan changes (for example `20261207-093000-a1b2c3 2`). Claude must ask you first and must not apply a plan you did not approve. A wrong `confirm` stops the call after the plan file is read and before any Azure DevOps access.
4. `apply` re-renders each step and refuses it as stale if the target or release template changed since the plan. A create then POSTs the new definition (there is nothing to back up, so no backup is made). A sync, update or rollback saves a backup of the current definition and then PUTs. A 409 revision conflict fails that step and is never forced. Pass `continue_on_error` to carry on after a failed step in a bulk run; a group-member step still never runs after an earlier failed or skipped step of its plan (it comes back `skipped`), so members are added only once every earlier step succeeded. Provisioning steps follow the same pattern; their checks are described under "Provisioning a new client".

The result lists each step as `changed`, `unchanged`, `failed` or `skipped`, with the backup paths and the audit log folder. Re-running a finished plan changes nothing. See ADR-0015.

**Release create plans made before 0.8.0 must be made again.** A release create plan saved by an earlier version is refused at apply with "create a new plan": create steps now record whether the client CI definition existed at plan time (`ci_pending`) and hash the rendered body without its CI reference, so a create planned before its CI pipeline exists is applied once an earlier step has created it.

### Write rule (ADR-0020)

Any client may be written except the release template (`PHR_RELEASE_TEMPLATE`) and the repo template (`PHR_REPO_TEMPLATE`), which are never writable. There is no allowlist: `PHR_WRITE_TARGETS` is no longer used, and when it is still set it is ignored with a one-line notice. Instead, every apply needs `confirm` to be the plan id followed by the number of distinct clients the plan changes (`<plan id> <n>`); a wrong id or count applies nothing. One exception (ADR-0029): an onboarding plan with a first CI step is approved once. The accepted typed confirmation is recorded in `~/.phr-fleet/approvals/<plan id>.json`, and for 24 hours, once the plan's Onboarding release has started, `apply` of that same plan may leave `confirm` empty, so the first CI build can start once that release passed. Only the MCP `apply` records it: the CLI asks for the typed confirmation every time. Run a new kind of change on one or two clients first. Every step names its client in `params.target`; the MCP `apply` tool and the CLI `apply` both refuse the whole plan, before any step runs, if any step's target is a template, and each step is guarded again right before it writes (ADR-0018). A plan saved by an earlier version, without `target`, is refused: create a new plan. A sync (`release_plan_sync`, `client_plan_change`, `batch_plan_sync_all`) that would drop a stage secret variable or a release variable group is refused for that client unless `allow_sync_loss` is set; `release_plan_sync` and `batch_plan_sync_all` then refuse the batch holding that client and name it.

Tools return compact summaries because Claude Code limits MCP output to 25,000 tokens by default (`MAX_MCP_OUTPUT_TOKENS`). The `full` flag on the show tools returns the whole JSON, with secrets masked.

### Client plans

- `client_plan_onboard` makes one plan for a new client, in the order repo, CI, release, groups, permissions, policies, access, members. Its release inputs are those of `release_plan_create` (`deployment_group` is required); it also takes an optional `members` list of e-mails (see "Group members"). With no `members` there is no member step and the group stays empty. A client that already has a release definition is refused: it is an existing client. A repo or CI that already exists comes back `unchanged`, so a client whose onboarding stopped before the release plans only what is missing. If it stopped after the release step (at groups, permissions, policies, access or members), the client now has a release and is refused: apply the same plan id again (finished steps come back unchanged), or, if that plan is out of date, plan the rest with `group_plan_create`, `permissions_plan_apply`, `policy_plan_apply` and `access_plan_apply`, then `group_plan_add_members` if it had members, in that order.
- **Steps 9 and 10 in the same plan (ADR-0029).** With `email` and `default_schema` (required unless `skip_runs=True`), the plan ends with `run_initiate` (the Onboarding release) and `run_first_ci` (the client's first CI build on `main`). The Onboarding values `db_server_name`, `db_name`, `site_name`, `db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name` and `port` are taken from the client's `variables`; the result lists them as `onboarding_release_values`. Both run steps start only after every earlier step succeeded. The first apply starts the Onboarding release and returns `run_first_ci` as `waiting` (not a failure). After `run_status` says that release passed, `apply` the same plan again without `confirm`: the build starts only if the plan's own Onboarding release passed, and it fails without starting when that release failed. Batches never add runs.
- **A new client gives its own values (ADR-0029).** Every release create (`client_plan_onboard`, `release_plan_create`, batch `onboard` rows) is refused unless `variables` give non-empty `db_server_name`, `db_name`, `db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name`, `site_name` and `port` (those the release template has); the template's own values are never inherited. `client_name` defaults to the client code in lower case. `db_user_pw` is created empty without a "set it" warning: the Onboarding release generates it and the client's release reads it from App Configuration.
- `client_plan_change` takes no members: it makes one release step: sync with the release template (default), then set the values given. It is one PUT per client, with a backup first; a 409 revision conflict aborts that client. `sync=False` only sets values. A client with no release definition is refused. Members of an existing client are added with `group_plan_add_members` and removed with `group_plan_remove_members`.
- **What a sync would drop** is listed by name. Refused unless `allow_sync_loss`: stage **secret** variables (their value is lost for good; backups hold no secrets) and release-level variable groups. Warnings only: non-secret stage variables, stage gates, conditions and schedules. Stages the release template no longer has are removed only with `allow_stage_removal`.

### Batches

A batch is many client plans approved and applied together. Each client keeps its own saved plan; the batch record (`~/.phr-fleet/batches/<batch id>.json`) lists them with each plan's SHA-256, and is never changed. The batch id looks like `B20261207-093000-d4e5f6`.

1. **Sheet.** `batch_sheet_template` (MCP) or `phr-fleet sheet-template PATH` (CLI) writes a blank `.xlsx`. Fill it in (see "The sheet").
2. **Plan.** `batch_plan_from_sheet` (or `phr-fleet batch-plan SHEET`) checks every row, plans one client per row, saves the plans and the batch, and returns the review. Any error in any row refuses the whole sheet and saves nothing; the errors are listed by tab and row, and every client that cannot be planned is listed with its sheet row. For a large sheet, plan it with the CLI, `phr-fleet batch-plan SHEET`: planning a 100-row onboarding sheet in one MCP call can be slow. Then review the batch with `batch_show` in Claude Code or `phr-fleet batch-show ID`.
3. **Review.** `batch_show` (or `phr-fleet batch-show ID`): counts, grouped changes (for example "30 clients: sync adds stage UAT"), one line per client, warnings. The full review is written to a file under `~/.phr-fleet/batches/`. For one client's detail use `plan_show` with its plan id.
4. **Fix one client.** `batch_plan_replace` (or `phr-fleet batch-replace ID CLIENT`) re-plans that client into a NEW batch; approve the new batch. An `onboard` client whose release definition now exists (an earlier apply created it) is refused, because onboarding refuses an existing client: finish it with the per-area plan tools (`repo_plan_create`, `group_plan_create`, `permissions_plan_apply`, `ci_plan_create`, `policy_plan_apply`, `access_plan_apply`, `group_plan_add_members`), each of which plans only what is missing.
5. **Apply.** `apply` with the batch id and `confirm` = `<batch id> <count>`, typed by you. Up to `PHR_APPLY_WORKERS` clients run at once; within a client, steps run in order and stop at the first failure; one failed client never stops the others. The result lists each client as done, unchanged, failed (step and reason) or not run, with totals and a result file. One apply of a batch runs at a time (a lock file).
6. **Resume.** Apply the same batch id again with the same confirmation. Finished steps are unchanged; failed and not-run clients continue.

**Size limits.** A batch holds at most `PHR_BATCH_MAX` clients (default 100): a larger sheet is refused, split it. Over MCP, a batch of more than `PHR_MCP_BATCH_MAX` clients (default 20) is refused by `apply`: apply it from your own terminal (see "Applying a large batch from your terminal"). The CLI prints progress per client.

#### Applying a large batch from your terminal

You run this; Claude never runs it, and never hands you a command with the confirmation filled in.

1. Open a terminal in the server folder: `plugins/phr-fleet/server` in this repo. For the installed plugin it is inside Claude Code's plugin cache and changes with each plugin version; the `apply` refusal names the exact folder.
2. Set the environment variables to **exactly** the values of the plugin options (see "Settings and environment variables"): `ADO_ORG`, `ADO_PROJECT`, `PHR_RELEASE_TEMPLATE`, `PHR_REPO_TEMPLATE`, `PHR_FLEET_HOME` (only if you set it for Claude Code) and `ADO_PAT`. The batch record names the organization, project and templates it was planned for, and the CLI looks for it under `PHR_FLEET_HOME`: any difference refuses the batch and applies nothing.
3. Run `uv run --frozen phr-fleet apply <batch id>` and type `<batch id> <count>` (the batch id, a space, the number of clients it changes) at the prompt.

**Template sync to every client.** `batch_plan_sync_all` lists every `PHR-*` release definition except the templates, in name order, and splits them into batches of at most `PHR_BATCH_MAX`. `first_batch_size` (for example 2) makes a small first batch to look at first. Each batch is approved and applied on its own. A batch holding a refused client (for example a sync loss not allowed) is not saved; the refused clients are listed (over MCP the first 50, with a count of the rest). A definition whose name is not canonical (for example lowercase `phr-x`, or `PHR-ZzTest`) is listed as refused: rename it in Azure DevOps first. `release_plan_sync` no longer has `all_clients`; for a list of clients it makes one batch.

**Batch rollback.** `batch_plan_rollback` (or `phr-fleet batch-rollback ID`) makes a batch that restores the release definitions the batch changed, from the oldest backup that batch's applies wrote (including those of a batch it superseded). Approve and apply it like any batch.
- It restores **release definitions only**. Repos, groups, CI definitions and policies created by onboarding are not deleted (the only removal the plugin ever makes is a group member, and only in a removal-only plan the user explicitly approved (see "Group members")); the plan lists them so a person can decide. Group members added by an onboarding batch are left in place, and the rollback result says so.
- It **cannot restore secret values**: backups hold none. Set them again in Azure DevOps.

### The sheet

A workbook (`.xlsx`) or a `.csv` (the `Clients` tab only, comma-separated). `.xlsm` and other macro formats are refused; the file is at most 5 MB; cell values are read, never formulas. Row 1 is the header.

| Tab | Columns | Notes |
|---|---|---|
| `Clients` | `client`, `action` (`onboard`, `change` or `members`), `sync` (`yes`/`no`; default `yes` for `change`), `deployment_group`, `trigger_branch`, `secrets` (names, `;`-separated), `members` (e-mails, `;`-separated), `allow_stage_removal` (`yes`/`no`), `allow_sync_loss` (`yes`/`no`, default `no`), `notes` (ignored) | One row per client. `deployment_group` is required for `onboard`. `members` is allowed on `onboard` rows (added as the last onboarding step) and on `members` rows, which add people to an existing client's group and read only `client` and `members` (no other tab may name that client). A `change` row with members is an error. The sheet never removes anyone. |
| `Variables` | `client`, `name`, `value` | One release-level variable value per row. |
| `Approvals` | `client`, `stage`, `pre`, `post`, `mode` | Optional. `pre` and `post` are approver e-mails, `;`-separated. `mode` is `all`, `any` or `sequence`. |
| `VariableGroups` | `client`, `stage`, `group_ids` | Optional. Group ids, `;`-separated. |

The checks, before any plan is made:
- client names are valid, unique in `Clients`, and never a template; every `Variables`, `Approvals` and `VariableGroups` row names a client listed in `Clients`;
- `onboard` needs no release definition; `change` needs an existing one; `members` needs the client's group to exist (else: finish onboarding first);
- every `members` e-mail is a user already in the Azure DevOps organization (an address that is not is an error on its row; invite them first);
- the deployment group exists, every approver e-mail resolves, variable group ids exist and stage names exist in the template;
- **secrets are names only**: a variable name that looks like a credential, a variable that is both a value and a secret, and a cell value that looks like a credential are all refused (the value is never repeated in the error);
- a `deployment_group`, `trigger_branch` or variable name that looks like a credential is refused too;
- at most `PHR_BATCH_MAX` client rows. The sheet lists clients explicitly: there is no "all clients" row; use `batch_plan_sync_all`.

Not a sheet check but a **plan-time warning**, shown in the review: for `onboard`, a machine-tag variable (such as `db_server_name`) that keeps the template's value.

### Provisioning a new client

`client_plan_onboard` composes the tools below into one plan. Seven plan tools build a client: six copy from the templates (ADR-0018), the seventh applies a fixed read-only standard (ADR-0019). An eighth step, adding members, is in the plan only when e-mails are given (ADR-0023). Each one reads the live template, swaps the template code for the client code, and saves a plan. Nothing is written until you `apply` that plan.

| Order | Tool | Creates | Copied from the template |
|---|---|---|---|
| 1 | `repo_plan_create` | repo `PHR-<CODE>`, then its seed commit | the repo template's default branch, as one fresh initial commit |
| 2 | `ci_plan_create` | folder `\PHR-<CODE>`, the CI definition, its authorization to check out `PHR-Pipelines` | the template CI definition: YAML path, pool/queue, triggers, tags, variables, variable groups; repo, name and folder point at the client |
| 3 | `release_plan_create` | the client's release pipeline | the release template (`PHR_RELEASE_TEMPLATE`); see "What each plan does" |
| 4 | `group_plan_create` | the client's security groups | every project group whose name holds the template code as a token (`PHR-ABC Developers` → `PHR-RIL Developers`), with its description |
| 5 | `permissions_plan_apply` | the client repo's explicit permissions | the template repo's explicit ACEs; client-specific groups are swapped for the client's, other identities are kept as they are |
| 6 | `policy_plan_apply` | the branch policies on the client repo's `main` | every policy on the template repo's `main`; the repo, the build-validation definition (template CI → client CI) and client-specific reviewer groups are remapped |
| 7 | `access_plan_apply` | Allow for every client group: "View project-level information" on the project; "View builds" and "View build pipeline" on the client CI; "View release pipeline" and "View releases" on the client release | nothing: a fixed standard (ADR-0019). Only Allow bits are added; other permissions and every Deny are kept, and an explicit Deny on a required permission fails the step |
| 8 | `group_plan_add_members` | the members of the client group, one step per user | nothing: only the e-mails the user supplies, and only users already in the Azure DevOps organization (ADR-0023). No e-mails, no step |

The template for the repo, CI, groups, permissions and policies steps is `PHR_REPO_TEMPLATE` (plugin option `phr_repo_template`, default `PHR-ABC`).

**Order matters.** Run them as repo → CI → release → groups → permissions → policies → access → members (ADR-0022, ADR-0023). CI comes before the release and the policies, because the release artifact and the build-validation policy point at the client's CI definition. The groups come before permissions, policies and access, which grant to them or name them as reviewers. Members come last, so nobody has access to the repo before the branch policies are on `main`.
- A step that needs something an earlier step creates (the repo, a group, the CI definition) shows as `pending: needs ... (created by an earlier step)`.
- Apply the earlier plan first. The pending step looks the resource up by name when it runs, so a plan made before the dependency existed still works once it does.
- If the dependency is still missing at apply, that step fails and writes nothing.

**Never copied:**
- **Group members.** Groups are created empty. Members are never copied from the template's group; they come only from e-mails the user supplies (`members` or `group_plan_add_members`), as the last step, and only for users who are already in the Azure DevOps organization. The plugin never adds a user to the organization: such an e-mail refuses the whole plan and the plan says to invite them with the appropriate access level first. Members get repo rights, so they are added only to a client whose `main` already has an enabled, blocking branch policy: a standalone `group_plan_add_members` and a sheet `members` row are refused until `policy_plan_apply` has been applied, and in an onboarding plan the member steps are `pending` until the policies step has run. A member step never runs after an earlier step of its plan failed or was skipped, even with `continue_on_error` (it comes back `skipped`); apply the same plan again once the problem is fixed. The only removal is `group_plan_remove_members`: a plan that holds only removals, never mixed with other steps, made only after the user explicitly approved removing exactly these people, and applied with the usual typed `<plan id> <n>`. No onboarding, sheet, batch or sync ever removes a member.
- **Secret values.** CI secret variables are created with no value (`null`). Set them in Azure DevOps afterwards.
- **History.** The repo gets one fresh commit, "Initial commit from template <repo template>", with no template history.
- Also not copied: Git LFS objects (pointer files only) and the executable bit (`100755` files). The plan warns about both.

**What is left alone:**
- A repo that already has any ref (branch or tag) is never seeded; the plan says it is unchanged without reading the template.
- A group that already exists is unchanged; a different description is only a warning.
- An existing client CI definition is never overwritten; drift is reported by field or variable name.
- Client policies that are not in the template are reported and left alone. Permission entries for identities the template has no entry for are left alone.
- If the template repo inherits permissions and the client repo does not, the plan only warns. If the template does not inherit and the client does, the permissions step is blocked: there is no setter for inheritance.

**Safety rules**
- **Plans only.** The plan tools are read-only: they save a plan and change nothing.
- **`apply` needs the typed plan id and client count** as `confirm`, `<plan id> <n>` (see "Plan and apply"), and the write guard checks the whole plan first.
- **Templates are never writable.** Neither the release template nor the repo template can be a target. Each step checks again, on the resolved repo, definition or folder name, right before it writes.
- **Stale template refused.** Apply re-reads the template. If it changed since the plan (the branch tip, the CI definition's revision or rendering, a policy, a group or the template ACL), the step fails with "template changed: create a new plan".
- **Client changed refused.** If the client changed since the plan, the step fails with "client changed: create a new plan" or "client permissions changed: create a new plan". Examples: a policy the plan would update was edited; a policy the plan would create now exists; a managed permission entry changed.
- **Nothing is deleted, except a group member in a removal-only plan.** No repo, branch, definition, group, policy or permission entry is removed. A member is removed only by `group_plan_remove_members` (see "Group members"). Two writes replace rather than merge:
  - A policy update is a full PUT of that policy, so a settings key only the client's copy has is dropped. The plan lists it as `(absent)`.
  - A managed permission entry (an identity the template has an ACE for) is set to the template's allow and deny (`merge: false`). Entries for other identities are never sent.
- **Pending fails at apply.** A dependency still missing at apply fails that step; nothing is written for it.
- **POSTs are never retried.** A push that times out or gets a 5xx fails with "the push may have been applied: check repo ... before re-planning".

**Naming rules.** The template code (`ABC` of `PHR-ABC`) is swapped for the client code only as a whole, upper-case token, and `-` is part of a client code:
- Swapped: `PHR-ABC` → `PHR-RIL`, `PHR-ABC Developers` → `PHR-RIL Developers`, `ABC_DB`, `src/ABC/x`.
- Not swapped: `ABCD`, `FABC`, `ABC1`, `abc`, and anything where `-` joins the code to more letters or digits:
  - `PHR-ABC-UK` is another client, not the template;
  - `PHR-ABC-Developers` is not treated as the template's group.
- **Near misses** (the code in another case or joined by `-`):
  - a group with such a name is not copied, with the warning "not treated as the template's: <name>";
  - a permission entry or a policy reviewer with such a name fails closed: the permissions plan or that policy is refused, because copying it would give another client's group access.

**Limits (repo seed)**
- At most 50 MB of content, 2,000 files, 25 MB per file, and a 70 MB push body (every file is sent base64-encoded, about a third larger). Over a limit, the plan is refused and gives the actual numbers.
- Files are copied as-is; nothing is rewritten. The plan lists every file whose path or content mentions the template code (`files_mentioning_template`) for a developer to review after the repo is created. The content scan reads every file the seed accepts (within the limits above), so the list is complete.
- Symlinks and submodules are refused.
- The pushed tree is compared with the template's. A mismatch fails the step, unless the template has executable files, which only gives a warning.

### Pipeline runs

Design: `docs/superpowers/specs/2026-12-09-pipeline-runs-design.md`. Decisions: ADR-0025 (runs are plan steps), ADR-0026 (test phase), ADR-0028 (scope lifted; client database check) and ADR-0029 (onboarding steps 9 and 10 in the onboarding plan, approved once; step kind `run_first_ci`; status `waiting`). The skill is `client-runs`; onboarding steps 9 and 10 are in `client-onboard`.

**Read tools** (`run_list`, `run_show`, `run_status`, `run_explain`) change nothing and need only Build (Read) and Release (Read). **Plan tools** (`run_plan_ci`, `run_plan_release`, `run_plan_redeploy`, `run_plan_initiate`) read Azure DevOps and save a one-step plan; only `apply` starts the run, after you type `<plan id> 1` (a run plan changes one client). `apply` returns at once with the run id and link and does not wait: `run_status` is called again every 30 to 60 seconds until the run is final. Starting a run is a production deployment: a CI run on `main` creates a release, and the release deploys to the client's servers.

| Step kind | Tool | What apply does |
|---|---|---|
| `run_ci` | `run_plan_ci` | Queues the client's CI definition on a branch (default `main`). Refused at plan time when the client has no succeeded `main` build and no passed Onboarding release. On a branch other than `main` the plan says that no release may follow (the CD trigger is expected on `main`). |
| `run_release` | `run_plan_release` | Creates a release of the client's release definition from a succeeded build (default: the newest succeeded `main` build), sent as the primary build artifact (alias and build id). At apply, the build must be a build of the client's own CI definition, resolved again by name. |
| `run_redeploy` | `run_plan_redeploy` | Redeploys one stage of an existing release. Allowed for a stage that is `succeeded`, `partiallySucceeded`, `rejected` or `canceled`; refused for one running or never deployed. A redeploy reuses the variables copied when the release was created. |
| `run_initiate` | `run_plan_initiate` | Creates an Onboarding release (`PHR_INITIATE_RELEASE`) with `client_code`, `db_server_name`, `db_name`, `site_name`, `email` and (since 0.13.0) `default_schema`, `db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name`, `port`: the release's first job publishes the location to App Configuration and refuses a required value left empty. The six are checked as the Onboarding tool checks them (PHR-Pipelines `client-config/phrvars/types.py`): server names lower case, `db_server_ip` an IPv4 address, `port` 1 to 65535, `default_schema` sent as typed without leading or trailing spaces. The plan, and apply again, refuses when the Onboarding definition has no release variable for one of the six or it is not settable at release time. A plan saved by 0.12.0 lacks them and is refused at apply: make it again. `rotate_password` and `update_location` are always `false`. `run_dab` is `true` with no earlier release for the code, `false` after an earlier succeeded DAB, and `true` (flagged in the plan) after an earlier DAB that failed or never ran. The release uses the Onboarding definition's default artifacts (none are sent). The plan, and apply again, refuses when the deployment group has no agent tagged with `db_server_name`, while an earlier Onboarding release for the code still has DB User or DAB unfinished (running, queued, scheduled, not started or waiting for an approval; abandon a release in Azure DevOps that will never finish), and when any Onboarding release has no readable `client_code` (the error names the release). |

**Scope (ADR-0028, since 0.12.0).** Any client may be planned and run: its CI, its release and the Onboarding release for its code. The templates may be run too, never written. `RUN_SCOPE = "project"` in `core/runguard.py` is a code constant, not a setting. The ADR-0026 test phase (`"template"`, only the template's pipelines) stays in the code so the scope can be narrowed again by a one-line change; any other value refuses every run. Each plan is one client and needs the typed `<plan id> 1`.

**Client database check (ADR-0028).** `run_plan_initiate` reads the client's own release definition `PHR-<CODE>` in full (the definitions list leaves variables out) and compares its release-level `db_server_name` (ignoring case) and `db_name` (exactly) with the values given. A difference refuses, naming both values; nothing is planned. A variable that is absent, empty, secret or a macro (`$(...)`) is not compared: the plan carries an `attention:` warning naming it, to confirm with the user. Apply checks again, so a variable added or changed after the plan refuses the apply. This replaces the ADR-0026 database lock (the template's own values).

**One run per apply.** A run record is written to `~/.phr-fleet/runs/<plan id>-<step id>.json` before the start call (exclusive create), and POSTs are never retried. A re-apply of a started step is `unchanged` and names the run id. If the start call fails in any way other than a 4xx answer (timeout, dropped connection, 5xx), the record stays "outcome unknown" and a re-apply refuses until the run is found (a build tag, or a release description, `phr-fleet-<plan id>-<step id>`; a redeploy: the stage's attempt number) or you make a new plan. The refusal names where to look: `run_list(client=..., kind="ci")` for `run_ci`, `run_list(client=..., kind="release")` for `run_release` and `run_redeploy`, `run_list(definition="<PHR_INITIATE_RELEASE>", kind="release")` for `run_initiate`; an unreadable run record says the same. If `run_list` shows the run, poll it with `run_status`; do not make a new plan. Make a new plan only when no run started. A 4xx answer, where nothing started, removes the record. Before it starts, apply checks the definition's id and revision, and, per kind, the build, the release and stage, or the Onboarding release history, against the plan.

**Verdicts.** A build's tags (`dab`, `customizations`) select the release stages that run: the run passes only when every selected stage `succeeded`. States: `passed`, `failed`, `running`, `waiting_for_approval`, `no_stages_selected` (the tags selected no stage: nothing was deployed) and `unknown` (a stage trigger the plugin cannot read: never treated as passed). Stages not selected are listed, never counted. Approvals are given by a person in Azure DevOps. For a build, `run_status` reports `waiting_for_release` for up to 10 minutes after it finishes; no release by then is `failed` ("no release was created: check the CD trigger"; for a build on a branch other than `main` the detail adds that such builds may not trigger a release). A client CI build with no release definition is `failed`; a build of a definition with no release definition and no client (not a client CI) is `succeeded` with "no release expected". A `partiallySucceeded` build still looks for its release. DAB counts as passed when Azure DevOps reports it succeeded, or when it succeeded with every job skipped and `run_dab` is `false`; one marked rejected or `partiallySucceeded` is failed.

**Failure text.** `run_explain` returns the messages Azure DevOps recorded. `log_tail=True` adds the last 50 lines of each failed task's log, masked best-effort: release logs are known to print credentials, so do not paste them anywhere. Log text never goes into a plan, a run record or the audit log, which hold ids and statuses only (the audit line of a run step that started a run carries its `run_id`). `apply` (MCP and CLI) shows a run step's run id, link and any note, such as a build tag that could not be added.

**Not done by the plugin:** approving or rejecting approvals, cancelling runs, deleting releases, batch runs, rotating passwords, moving databases, or editing any definition.

### Installation & first-time setup

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/). Nothing else is needed.
2. Add the marketplace and install the plugin (the marketplace name is `phr-devops-plugins`):

   ```powershell
   claude plugin marketplace add "<path to this repo>"
   claude plugin install phr-fleet@phr-devops-plugins --scope user
   ```

   Inside a Claude Code session, `/plugin marketplace add` and `/plugin install` do the same.
3. Fill in the options dialog that Claude Code shows when the plugin is enabled. Keep the defaults (`https://dev.azure.com/PeoplesHR`, `Production-Customizations`, `PHR-ABC`) and paste your PAT (see "PAT scopes"). Never type the PAT into a Claude Code prompt.
4. Restart Claude Code, then run `/phr-fleet:setup`. It explains the PAT and runs `check_connection`.

To re-enter a value later (for example after rotating the PAT): `claude plugin configure phr-fleet@phr-devops-plugins` (Claude Code v2.1.285 or later), or `/plugin` → Installed → phr-fleet → Configure options; then restart Claude Code. If you set `ADO_*` environment variables for 0.4.0 or earlier, fill in the dialog once: the MCP server no longer reads them. Upgrading from 0.5.0: the `phr_template` option is now `phr_release_template`, and `phr_repo_template` is new. Re-enter both template options once (both default to `PHR-ABC`).

### Troubleshooting

Run `check_connection` first; it names the problem and the fix.

| Symptom | Cause | Fix |
|---|---|---|
| "Azure DevOps PAT not configured. Run /phr-fleet:setup." | No PAT entered, or Claude Code did not pass it. | Enter the PAT in the plugin options; restart Claude Code. |
| "PAT invalid or expired" (HTTP 401/203) | Token wrong, expired, revoked, or for another organization. | Create a new PAT and re-enter it; restart Claude Code. |
| "PAT is missing a required scope for ... (likely: ...)" (HTTP 403) | The PAT lacks that scope, or you lack the project permission. | Add the named scope to the PAT. If it is already there, ask the DevOps Engineer for the permission. |
| Wrong organization or project; "ADO_ORG is not a valid Azure DevOps organization" | An option is wrong. | `check_connection` shows the org and project in use (even without a PAT); re-enter the options. |
| "Missing required environment variable(s): ..." | An option is empty, or left as an unexpanded `${user_config.<key>}` (Claude Code did not substitute it). | Re-enter the options; restart Claude Code. For the CLI, set the environment variables. |
| "... was renamed to PHR_RELEASE_TEMPLATE" | The release template variable has a new name; the old one is not read. | CLI: set `PHR_RELEASE_TEMPLATE` (and `PHR_REPO_TEMPLATE`). Claude Code: re-enter the plugin options. |
| "write guard: plan step ... has no target param" | The plan was saved by an earlier version. | Create a new plan. |
| "template changed: create a new plan" or "client changed: create a new plan" | The template or the client changed after the plan was made. | Create a new plan and read it again. |
| "dependency missing" or "pending: needs ..." at apply | An earlier provisioning step (repo, CI, release, groups) has not been applied. | Apply the earlier plans first, in order (see "Provisioning a new client"). |

- **Server missing or "failed" in `/mcp`:** the first start installs the server's dependencies with `uv`, which can exceed the startup timeout. Run `uv sync --frozen` once in `plugins/phr-fleet/server`, or raise `MCP_TIMEOUT` (milliseconds).
- **OneDrive or cross-drive hardlink warning:** `.mcp.json` already sets `UV_LINK_MODE=copy`.
- **Logs:** the server writes only to stderr; stdout is the MCP channel. After a plugin change, run `/reload-plugins`; check the server with `/mcp` or `claude mcp list`.

## What it is

A CLI, `phr-fleet`, and the MCP server for the release-pipeline toolset (`toolsets/release/`), the provisioning toolsets (`toolsets/{repos,security,pipelines,policies}/`) and the pipeline-run toolset (`toolsets/runs/`), built on a shared `core/` (Azure DevOps client, settings, write guard, plan/apply engine, backups, diff). The CLI `apply` runs plans of every kind. The same CLI is what the `PHR-Onboarding` pipeline will run in a later phase.

## Requirements

- [uv](https://docs.astral.sh/uv/). Nothing else: no Docker, Node or Azure CLI.
- Python 3.12. The version is pinned in `.python-version` (`requires-python >=3.12`); uv downloads it if it is missing.
- Works on Windows and Linux.

## Development setup

Run everything from `plugins/phr-fleet/server`.

```powershell
uv sync
uv run --frozen pytest
```

`uv run --frozen` uses `uv.lock` as it is and never changes it. The tests use fixtures only and make no network calls.

If the repo is on OneDrive, or the uv cache is on another drive than the repo, uv may warn that it cannot hardlink. Set `UV_LINK_MODE=copy` (`$env:UV_LINK_MODE = "copy"` in PowerShell, `export UV_LINK_MODE=copy` in bash) before running uv.

## Settings and environment variables

The Azure DevOps target has **no built-in defaults in the code** (ADR-0014). Where the values come from (ADR-0017):

- **MCP server (Claude Code):** the plugin options. `.mcp.json` passes them to the server as environment variables: `ado_org_url` → `ADO_ORG`, `ado_project` → `ADO_PROJECT`, `phr_release_template` → `PHR_RELEASE_TEMPLATE`, `phr_repo_template` → `PHR_REPO_TEMPLATE`, `ado_pat` → `ADO_PAT`. The defaults are in `plugin.json` and shown in the enable dialog. Your own `ADO_*`, `PHR_RELEASE_TEMPLATE` and `PHR_REPO_TEMPLATE` environment variables are not read by the MCP server. The batch options `batch_max`, `apply_workers` and `mcp_batch_max` become `PHR_BATCH_MAX`, `PHR_APPLY_WORKERS` and `PHR_MCP_BATCH_MAX`; `phr_initiate_release` becomes `PHR_INITIATE_RELEASE`. `PHR_FLEET_HOME` still comes from your environment.
- **CLI (and the `PHR-Onboarding` pipeline):** the environment variables below.

A value that is empty, blank or an unexpanded `${...}` counts as unset. A missing value is reported by name: the CLI exits with code 2, and each MCP tool returns the error (the server itself still starts). `ADO_ORG` accepts a name (`PeoplesHR`) or URL (`https://dev.azure.com/PeoplesHR`, `https://PeoplesHR.visualstudio.com`).

| Variable | Required | PeoplesHR value | Purpose |
|---|---|---|---|
| `ADO_ORG` | yes | `PeoplesHR` | Azure DevOps organization (name or URL). |
| `ADO_PROJECT` | yes | `Production-Customizations` | Azure DevOps project. |
| `PHR_RELEASE_TEMPLATE` | yes | `PHR-ABC` | Template release definition. Never written. |
| `PHR_REPO_TEMPLATE` | yes | `PHR-ABC` | Template repository: new client repos, CI, branch policies, groups and permissions are copied from it (later `PHR-TEMPLATE`, ADR-0018). Never written. |
| `ADO_PAT` | for any Azure DevOps call | your PAT | Azure DevOps personal access token. The only source of the PAT. |
| `PHR_FLEET_HOME` | no (default `~/.phr-fleet`) | | Runtime data folder (backups, plans, audit). |
| `PHR_BATCH_MAX` | no (default `100`) | | Most clients one batch may hold (ADR-0020). |
| `PHR_APPLY_WORKERS` | no (default `4`, 1 to 8) | | Clients a batch applies at once. |
| `PHR_MCP_BATCH_MAX` | no (default `20`) | | Most clients a batch run from the MCP server may hold. |
| `PHR_INITIATE_RELEASE` | no (default `Onboarding`) | `Onboarding` | Name of the Onboarding release definition. Only run, never written (ADR-0025). A client name (`PHR-<CODE>`) or either template is refused. |

`PHR_WRITE_TARGETS` was removed (ADR-0020); a value still set is ignored with a notice.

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

Run as `uv run --frozen phr-fleet <command>` from `plugins/phr-fleet/server`.

| Command | What it does |
|---|---|
| `list [--search X]` | Lists release definitions. |
| `show NAME [--json]` | Shows stages, deployment groups, approvals and variables, with secrets masked. |
| `export NAME -o FILE` | Saves the raw definition as JSON. |
| `plans` | Lists saved plans, newest first. |
| `plan-show ID` | Shows a saved plan (input values are not shown). |
| `plan-rollback CLIENT [--backup FILE]` | Plans a restore from a backup (default: the latest). Changes nothing. |
| `sheet-template PATH` | Writes a blank batch sheet (`.xlsx`) to fill in. |
| `batch-plan SHEET` | Plans a batch from a sheet (`.xlsx` or `.csv`). Changes nothing. |
| `batch-show ID` | Shows a saved batch for review. |
| `batch-replace ID CLIENT` | Re-plans one client of a batch into a new batch. Changes nothing. |
| `sync-all [--first N] [--allow-stage-removal] [--allow-sync-loss]` | Plans a template sync for every client, as batches. Changes nothing. |
| `batch-rollback ID` | Plans restoring the release definitions a batch changed. Changes nothing. |
| `apply ID [--confirm "<id> <n>"] [--continue-on-error]` | Applies a saved plan or a batch (`B...`) to PRODUCTION. |

Client plans are made with the MCP tools; batches can be planned with either. For a batch of more than `PHR_MCP_BATCH_MAX` clients the CLI is the way to apply: run `phr-fleet apply <batch id>` and type `<batch id> <count>` at the prompt. `apply` prints the plan and asks you to type the plan id and the number of clients it changes (`<plan id> <n>`); `--confirm "<id> <n>"` gives that text instead (for CI). A run plan is applied the same way (the id and `1`). `--continue-on-error` applies to plans only. It exits 0 when every step is `changed` or `unchanged`, and 1 when any step fails or is skipped. Like the MCP `apply`, the CLI refuses the whole plan (exit 1, nothing applied) if any step's target is refused by the write guard (ADR-0018). Without `--continue-on-error` the steps after a failed one are `skipped`; with it they run. A 409 revision conflict fails that step and is never forced.

Example flow, starting with the test client `PHR-ZZTEST`:

```powershell
uv run --frozen phr-fleet show PHR-ABC
# ask Claude: release_plan_create client=PHR-ZZTEST deployment_group=<ZZTEST group>
#   variables={db_server_name, dab_server_name, web_server_name, job_server_name: ZZTEST servers, ...}
#   (saves a plan, changes nothing; refused without deployment_group)
uv run --frozen phr-fleet plans
uv run --frozen phr-fleet plan-show <plan id>
uv run --frozen phr-fleet apply <plan id>        # type the plan id and the client count to confirm
uv run --frozen phr-fleet show PHR-ZZTEST
uv run --frozen phr-fleet plan-rollback PHR-ZZTEST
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

Runtime data lives in `~/.phr-fleet/` (or `PHR_FLEET_HOME`), never inside the plugin folder, because the installed plugin cache is replaced on every update.

| Path | Content |
|---|---|
| `backups/<definition name>/<timestamp>_rev<N>.json` | Full definition saved before every PUT. |
| `plans/<plan id>.json` | Saved plans: inputs, revisions and a body hash, never a definition body. |
| `audit/` | One audit line per applied step; a batch adds one line per client and one for the batch. |
| `batches/<batch id>.json` | A saved batch record (immutable), plus its review file and its apply result file. Holds no secrets. |
| `runs/<plan id>-<step id>.json` | Which run a run plan step started (run id, kind, definition, state `started` or `unknown`). Written before the start call. Ids and states only, never a log line. |

## PAT scopes

> **Signed off by the Senior DevOps Engineer on 2026-12-04.** Verified against the Azure DevOps REST API 7.1 docs on 2026-12-04. **Revised on 2026-12-05** to the minimum for today's tools, including the provisioning tools (ADR-0017, ADR-0018); Variable Groups (Read) added on 2026-12-07 for the batch sheet's `VariableGroups` tab; not yet re-signed.

Use an organization-scoped PAT (organization `PeoplesHR`) with an expiry as short as practical; the organization's policy sets the maximum. Choose **Custom defined** scopes. Names are as the Azure DevOps token page shows them.

**Plan and read scopes (everyone).** Enough for every read tool and every plan tool.

| Scope | Scope id | Needed for |
|---|---|---|
| Code (Read) | `vso.code` | `repo_show`, `policy_show`, `ci_show`, `client_inspect`; reading the template repo, its files and policies in `repo_plan_create` and `policy_plan_apply` |
| Build (Read) | `vso.build` | `ci_show` (definitions, pipeline permissions); CI lookup in release plans; `ci_plan_create`, `policy_plan_apply`; `run_list`, `run_show`, `run_status`, `run_explain`, the `run_plan_*` tools, `client_inspect` last runs and the `check_connection` runs probe |
| Release (Read) | `vso.release` | `release_list`, `release_show`, `release_diff`, `release_plan_*`; the run read and plan tools above (releases, stages, task logs) |
| Graph (Read) | `vso.graph` | security groups and members (`group_show`, `group_plan_create`, `permissions_plan_apply`, `policy_plan_apply`); member lookups in `group_plan_add_members` and `group_plan_remove_members`. Privileged read. |
| Identity (Read) | `vso.identity` | approver e-mails to identities; identities behind ACEs and policy reviewers; member e-mails to users |
| Project and Team (Read) | `vso.project` | project lookups (`group_show`, `whoami`, the provisioning plans) |
| Deployment Group (Read & manage) | `vso.machinegroup_manage` | deployment group lookups; `run_plan_initiate` and the onboarding plan's Onboarding release (ADR-0029) check that the deployment group has an agent tagged with `db_server_name`. Microsoft documents no read-only scope: high privilege. |
| Variable Groups (Read) | `vso.variablegroups_read` | `batch_plan_from_sheet`: reading each variable group id of the sheet's `VariableGroups` tab; the `check_connection` probe |

`permissions_plan_apply` and `access_plan_apply` read permissions (ACL Query, and Security Namespaces for `access_plan_apply`), and Microsoft documents no scope for that call. It may need **Security (Manage)** even to plan, so a developer PAT may get a 403 there. The live check on PHR-ZZTEST answers this.

**Scopes for applying plans (admin-only: only those who apply, the DevOps Engineer).** Leave them out of a developer's PAT.

| Scope | Scope id | Needed for |
|---|---|---|
| Code (Read, write & manage) | `vso.code_manage` | `apply` of `repo_plan_create`: creating the repo and pushing the seed commit |
| Code (Read & write) | `vso.code_write` | `apply` of `policy_plan_apply`: creating and updating branch policies (covered by Code (Read, write & manage)) |
| Build (Read & execute) | `vso.build_execute` | `apply` of `ci_plan_create`: creating the CI definition and its folder; `apply` of a `run_plan_ci` plan and of an onboarding plan's `run_first_ci` step: queuing the build and tagging it |
| Pipeline Resources (Use & manage) | `vso.pipelineresources_manage` | `apply` of `ci_plan_create`: authorizing the CI definition to check out `PHR-Pipelines` |
| Graph (Read & manage) | `vso.graph_manage` | `apply` of `group_plan_create`: creating security groups; `apply` of `group_plan_add_members` and `group_plan_remove_members`: adding and removing group members |
| Security (Manage) | `vso.security_manage` | `apply` of `permissions_plan_apply` and `access_plan_apply`: setting repo, project, CI and release permissions |
| Release (Read, write & execute) | `vso.release_execute` | `apply` of `release_plan_*`: create, update, sync, rollback release definitions; `apply` of `run_plan_release`, `run_plan_redeploy` and `run_plan_initiate`, and an onboarding plan's `run_initiate` step: creating a release and redeploying a stage |

The run plans need no new scope: the execute scopes above also serve their applies. A 403 on a write names the operation and the scope it most likely needs. The `PHR-Onboarding` pipeline (Phase 7) will also need Build (Read & execute) to queue it.

Not needed: `vso.release_manage` (only adds deleting release artifacts), Full access. Group members need no new scope: the developer PAT plans with Identity (Read) and Graph (Read), and the admin PAT already carries Graph (Read & manage). Identity (Manage membership, `vso.identity_manage`) is not expected to be needed; the live check under "Group members" confirms it.

The permission-evaluation probe in `whoami` (`POST _apis/security/permissionevaluationbatch`) has no documented scope; `check_connection` reports it for information only.

### Open questions

1. `POST _apis/security/permissionevaluationbatch` (route choice) lists no OAuth scope in Microsoft's docs. Phase 1's `whoami` probe must test it with a developer PAT. If it needs `vso.security_manage`, the routing design (PLAN.md § Hybrid privileged writes, step 2) has to change for non-admins.
2. Deployment groups list/get needs `vso.machinegroup_manage`, a high-privilege manage scope, even for reads. Options: accept it for developers, or read the deployment group id from existing release definitions instead of the deployment-groups API.

## Package layout

```
phr_fleet/
  server.py                 MCP server (stdio; entry point: phr-fleet-mcp); loads every toolset
  mcp_support.py            shared MCP helpers: get_ado, run_tool, ToolError, READ_ONLY annotations
  cli.py                    argparse CLI (entry point: phr-fleet)
  core/                     shared by the CLI and the MCP server; no MCP code, no toolset imports
    ado.py                  Azure DevOps REST client (paging, retries, 409 handling, api-versions)
    settings.py             environment-variable settings (org name or URL)
    naming.py               client names (RIL / ril / PHR-RIL -> PHR-RIL); swap_template, mentions_template
    guard.py                the one write guard: guard_target, guard_step, guard_plan (params.target); sends run_ kinds to the run guard
    runguard.py             the run guard (guard_run) and the run scope RUN_SCOPE (ADR-0025, ADR-0026, ADR-0028)
    plans.py                plan/apply engine (saved plans, audit log on apply)
    redact.py               secret name/value patterns, message scrubbing, definition masking
    backup.py               backups before every PUT
    diff.py                 masked diffs
  toolsets/                 each: service.py (pure functions) + tools.py (MCP wrappers)
    core_tools/             whoami, check_connection, plan_show, apply
    release/                release_list, release_show, release_diff, release_plan_* (service, plans, transform)
    repos/                  repo_show, repo_plan_create (plans.py: ensure_repo, ensure_repo_seed)
    pipelines/              ci_show, ci_plan_create (plans.py: folder, CI definition, PHR-Pipelines authorization)
    policies/               policy_show, policy_plan_apply (plans.py: ensure_branch_policy)
    security/               group_show, group_plan_create, permissions_plan_apply (plans.py: ensure_group, ensure_repo_permissions),
                            group_plan_add_members, group_plan_remove_members (members.py: ensure_group_member, ensure_group_member_removed),
                            access_plan_apply (access.py: ensure_project_access, ensure_ci_access, ensure_release_access)
    onboarding/             client_inspect (with last_runs)
    runs/                   run_list, run_show, run_status, run_explain, run_plan_* (service.py, rest.py, verdict.py, logs.py, records.py, plans.py, initiate.py)
    clients/                client_plan_onboard, client_plan_change (plans.py: compose the per-client plan)
    batch/                  batch_* tools (sheet.py: read, check and write the sheet; batches.py: batch record, plan, show, replace, sync-all, rollback; apply.py: parallel apply)
    registry.py             combined ensurer registry for apply (every toolset's plans.py)
tests/                      pytest; fixtures hold no real secrets
```

## Safety rules

- **Production target:** planning changes nothing; only `apply` writes, after the plan id and the number of clients are typed back.
- **Write guard:** the release template and the repo template are never written.
- **Run guard:** run steps never write a definition; any client's pipelines may run (ADR-0028; the ADR-0026 test phase is kept in the code as `RUN_SCOPE = "template"`).
- **Stale plans:** apply re-renders and refuses a step if the target or release template revision changed, or a required value is missing. Provisioning steps refuse when the repo template or the client changed since the plan (see "Provisioning a new client").
- **Backups:** the full definition JSON is saved before every PUT. `plan-rollback` plans a restore with the current revision.
- **Conflicts:** a 409 revision conflict (someone edited the pipeline after the plan) fails that item. It is never forced.
- **Retries:** GET and PUT retry on 429/5xx. A GET also retries on a dropped connection or timeout (up to 3 attempts). POST, PUT and PATCH are never retried on a dropped connection, and POST is never retried at all, so a timeout cannot create a duplicate pipeline, repo, group or push.
- **Read-back after a permission write:** Azure DevOps can show new permission entries a few seconds late, so `ensure_repo_permissions` reads the ACL up to 5 times, 3 s apart. If it still differs, the step fails with "was accepted, but ... still read back different": create a new permissions plan to confirm (it shows unchanged if the write landed).
- **Pending notes:** a step planned before its dependency existed carries ` [pending: needs ...]` in its summary. Once the step is applied, the note is dropped from its detail.
- **Secrets:** the PAT comes only from `ADO_PAT`. Tokens and secret variable values are masked in output and never committed. Secrets are passed as names only and are created empty, in release pipelines and in CI definitions.
- **Nothing deleted, except one thing:** no provisioning tool deletes a repo, branch, definition, group, policy or permission entry. The only removal is a group member, and only in a plan made by `group_plan_remove_members` after the user explicitly approved it. A policy update can still drop a client-only settings key (see "Provisioning a new client"), and release sync replaces stage variables (see "What sync replaces").
- **Empty machine tags:** the plan fails if a machine-tag variable such as `$(db_server_name)` is empty, because that stage would deploy to no servers.
- **Leftover release template name:** you get a warning if the release template name is still referenced after rendering.

### Known limits

- If a PUT is applied by the server but the response is lost, the step is reported as failed. Re-running the plan then reports a stale plan or no change. It never double-writes, because the revision is checked.
- Plain variable values are stored in plan inputs. Pass secrets as secret names only.
- **What sync replaces (ADR-0016):** sync replaces each client's stage-scoped variables (including stage secret variables) and release-level variable groups with the release template's, keeping only the client's identity fields: name, ids, path, CI definition, trigger branch, deployment group, approvals, stage variable groups, release-level variable values and secret names. Other stage settings (conditions, options, gates, schedules, retention) also come from the release template. Each sync or update step lists what changes in `changes` (in the plan tool result and in `plan_show`), by name only: per stage, the variables added, removed or changed, the variable groups, and the names of the settings keys that differ. Read it before you approve a sync. Values are never shown; for a secret, only its name.

## Live check on PHR-ZZTEST

The code is tested against fakes only. Some REST behaviour is not documented by Microsoft, so the first real run on `PHR-ZZTEST` is also the check of those details. Run it with a PAT that has the admin-only apply scopes, and apply to `PHR-ZZTEST` only (type its client count, 1). Never edit the templates (`PHR-ABC`) as part of the test. `PHR-ZZTEST` does not exist yet: it is created from scratch.

Some plans refuse with a message asking for a change to the template, for example stale permission entries for deleted identities, a group name the tool cannot classify, or a reviewer that cannot be resolved. Such a change is a template edit: only the DevOps Engineer makes it, deliberately and outside the test, and then the plan is made again. Never work around a refusal by editing the plan file.

**Pre-flight (read-only):** run `check_connection`, then `repo_show`, `ci_show`, `policy_show` and `group_show` for `PHR-ABC`. Confirm: the default branch is `main` (branch policies are copied for `refs/heads/main` only); the repo is under 50 MB and 2,000 files; the CI definition is named `PHR-ABC` in a folder whose name contains `ABC`; which variable groups the CI uses (they are linked to the client CI as-is: check none of them is client-specific). Then run all five plan tools for `PHR-ZZTEST` before any apply: they only read, pending steps are expected, and every refusal shows up before `PHR-ZZTEST` is half-built. Write down how to remove each created object by hand (repo, CI definition and folder, groups, policies, the `PHR-Pipelines` permission) before the first apply: the only removal the plugin ever makes is a group member, and only in a removal-only plan the user explicitly approved (see "Group members").

**Policy re-plans:** if the re-plan after applying branch policies shows updates, do **not** apply them. Azure DevOps may add settings keys of its own; record the keys and the policy type so they can be added to `SERVER_DEFAULT_KEYS`.

**Required reviewers:** a client group is created empty unless the onboarding plan had `members`, so a required-reviewer policy that names it blocks pull requests into `PHR-ZZTEST` `main` until it has members. Onboard with `members` (or run `group_plan_add_members`) and the manual step in Azure DevOps goes away.

### Order

Plan, read, apply, then re-plan each step before going on. Every re-plan must show nothing left to change.

1. `repo_plan_create PHR-ZZTEST` → apply. Read `files_mentioning_template` and the warnings.
2. `ci_plan_create PHR-ZZTEST` → apply. `ci_show PHR-ZZTEST` should show the folder `\PHR-ZZTEST`, the client repo, the YAML path and `pipelines_repo_authorized: true`.
3. Release create (Phase 2): plan and apply `release_plan_create` with an explicit `deployment_group` and the ZZTEST server-name variables. Check it in the Azure DevOps UI. Then plan `release_plan_sync` and expect it to be unchanged; if it never is, Azure DevOps returns fields that differ from what was sent, and the step's `changes` list names them.
4. `group_plan_create PHR-ZZTEST` → apply. The groups are empty (members are added in step 10 below).
5. `permissions_plan_apply PHR-ZZTEST` → apply.
6. `policy_plan_apply PHR-ZZTEST` → apply. `policy_show PHR-ZZTEST` should match the template's policies.
7. Re-plan the repo, CI, group, permissions and policy steps: everything is unchanged. The repo, CI and policy plans come back with no steps. The group and permissions plans still list their steps, each with state `unchanged`; applying them writes nothing.
8. Release change steps (Phase 2):
   1. **Change:** edit `PHR-ZZTEST` in the UI (for example, change a task setting) and set a secret value there.
   2. **Sync:** plan and apply `release_plan_sync`. It writes, saves a backup and restores the release template's structure. Plan the sync again and expect unchanged. Run a release and confirm the secret still works: sync sends `null` for secrets and relies on Azure DevOps keeping the stored value. Optionally, apply a `release_plan_update` of one variable (or of approvals, then re-plan and expect unchanged).
   3. **Rollback:** run `plan-rollback` (or `release_plan_rollback`) and `apply`, and confirm the definition is restored. A rollback needs a backup, and a backup exists only after a PUT that changed something, which is why it comes after the sync.
9. `access_plan_apply PHR-ZZTEST` → apply. Re-plan: every step `unchanged`. Add a test user to `PHR-ZZTEST` and confirm they can open the project, the `PHR-ZZTEST` CI pipeline and its builds, and the `PHR-ZZTEST` release pipeline and its releases, and nothing more.
10. `group_plan_add_members PHR-ZZTEST` with the test user's e-mail → apply, then re-plan: unchanged. See "Group members" below.

### What to check

Note each answer. A "no" means a code change before production use.

**Repo (`repo_plan_create`)**
- Empty repo refs: on a just-created repo, do `refs` (no filter), `refs?filter=heads/` and `commits` return empty lists? The code treats "no refs" as empty.
- Does the first push set the repo's `defaultBranch`?
- Max-size push: a seed near the limits (about 50 MB of content, about 67 MB of base64 JSON, 2,000 files). Does Pushes accept a body that size, and does it finish inside the 60 s client timeout? If it times out, confirm that a re-plan is unchanged once the push has landed.
- Items - List with `recursionLevel=Full`: does it truncate or page on a large tree? The Items-vs-Trees check fails closed if it does.
- Items - List at `versionType=commit`: does it return `isSymLink`, and `gitObjectType` `commit` for submodules?
- Trees - Get (`recursive=true`): does it return `size` for blobs, and is `relativePath` the full path from the root?
- Blobs - Get returns the raw bytes, and their sha1 matches the `objectId`.
- After the push, `tree_matches_template` is true (unless the template has executable files).

**CI (`ci_plan_create`)**
- Folders - List with the encoded path (`build/folders/%5CPHR-ZZTEST`): is it accepted, matched exactly or as a prefix, and does a missing folder return 404 or an empty list?
- Folders - Create (PUT): does it succeed, and does a second create of the same folder return 409? Does a definition POST create its folder by itself?
- Is `process.yamlFilename` present on the template CI definition?
- Which `repository.url` form does the template use: the repo's `remoteUrl`, `url` or `webUrl`? Check for a `/DefaultCollection/` or `visualstudio.com` form too.
- Definitions - Create with the stripped body: does the server reject any field left in it (e.g. `queue._links`, `quality`)? Is `project` optional?
- Tags on POST: does the new definition keep `tags` (e.g. `customizations`), or do they need the Tags API?
- Secret variables sent as `null`: accepted, and empty in the UI?
- A freshly created definition: does the re-plan report cosmetic drift from defaults the server adds?
- pipelinePermissions: the PATCH on `repository/{projectId}.{repoId}` with `{"pipelines":[{"id":..,"authorized":true}]}`: does it work, and what does the response look like?
- Variable groups, service connections and the agent queue are copied by id. Does the first run ask to "Permit" any of them? Record which ones need a pipelinePermissions PATCH as well.

**Policies (`policy_plan_apply`)**
- Server-default keys and nulls: POST one policy of each type, read it back and diff the settings keys. Only the keys in `SERVER_DEFAULT_KEYS` (Minimum number of reviewers) may be added. Does the server keep or drop an explicit `null`? Either one would make every re-plan show an update.
- Reviewer identity ids: does `identities?identityIds=` return `providerDisplayName` as `[Project]\Name` and `isContainer` for groups? Do `requiredReviewerIds` equal the `id` from `identities?subjectDescriptors=`?
- Scope entries with `matchKind` `DefaultBranch` and no `refName`: are they returned for `refName=refs/heads/main`, and copied correctly?
- Writes go to `policy/configurations` (no `git/`): does a PUT accept the full object with `id` and no `revision`?
- Does the build definitions `?name=` listing return `repository.id`, or is the follow-up GET by id needed?

**Groups and permissions (`group_plan_create`, `permissions_plan_apply`)**
- ACL Query scope: which PAT scope does it need (Security (Manage)?), and does `recurse=false` return the repo token entry with `acesDictionary` keyed by descriptor?
- Identities echo fields: does every non-null identity echo `descriptor` (for `descriptors=`) and `subjectDescriptor` (for `subjectDescriptors=` and `descriptors=`)? Is the name in `providerDisplayName` as `[Project]\Name`? Are unknown descriptors returned as `null`? Without the echo the plan fails closed.
- `inheritPermissions`: is it present on the repo ACL? Is there a supported setter? Until there is, a template that does not inherit blocks a client repo that does.
- ACE Set response: a JSON array or a 204? The apply reads the ACL back either way.
- Team groups: does Graph Groups - List with the project `scp.` descriptor include team groups? A team named with the template code would be treated as a template group.
- Duplicate group: does Groups - Create with an existing name return 400 or 409? Only 409 is handled as "already exists"; a 400 fails the step.
- Is a newly created group visible at once in Groups - List and Identities, so the permissions step can follow straight after?
- Group descriptions: `""` or `null`? Both count as empty.

**Read access (`access_plan_apply`)**
- Security Namespaces: do the Project, Build and ReleaseManagement namespaces name the actions `GENERIC_READ`, `ViewBuilds`, `ViewBuildDefinition`, `ViewReleaseDefinition` and `ViewReleases`?
- Build token for a definition in a folder: is it `{projectId}/PHR-ZZTEST/{definitionId}`? The plan checks this against PHR-ABC's CI token; if PHR-ABC's CI has no explicit entries it warns instead.
- After apply, does a member of `PHR-ZZTEST` see the CI and release pipelines (and nothing else)?

**PAT scopes**
- Confirm each write scope in "PAT scopes" against the 403 messages, and whether `permissions_plan_apply` plans with a developer PAT.

### Group members

Live check for `group_plan_add_members`, `group_plan_remove_members` and the members step of onboarding (ADR-0023). Run by the DevOps Engineer on `PHR-ZZTEST` only, with a PAT that has Graph (Read & manage), and never on the templates. Member steps are applied only on the test client until every answer below is a yes: the organization check fails closed, and if Graph cannot tell an outside directory user from an organization user, the fallback is a new ADR. Use a test user who is in the organization, and a second directory user who is NOT. Everything below is marked UNVERIFIED in `toolsets/security/members.py` until then. Note each answer; a "no" means a code change before production use.

**Resolving an e-mail**
- Identities search (`identities?searchFilter=General&filterValue=<email>`): does it return `subjectDescriptor` and `isContainer`? Does it return directory (Entra) users who are NOT in the organization?
- Graph Users - Get: does it return 404 (or a deleted or inactive flag) for a directory user who was never added to the organization? This is the organization check.

**Adding**
- Memberships - Add (`PUT graph/memberships/{subject}/{container}`): does it add a directory user to the organization as a side effect? The plan's organization check must stop this before the call: confirm the plan is refused for the outside user and nothing is written.
- Memberships - Check (`HEAD`): does it report direct or transitive membership? (The code uses the group's down list until this is known.)
- Does the PUT succeed with Graph (Read & manage) alone? Identity (Manage membership) is not expected to be needed; a 403 on the PUT is the sign that it is.
- Graph delay between creating the group (step 4) and adding members (step 8) in one onboarding run, and between the PUT and the member showing in the down list (apply reads back up to 5 times).
- One page of the memberships list (`direction=down`): does it hold all members of a group, or is there a continuation token?
- Branch-policy precondition: a standalone add (and a sheet `members` row) is refused unless `main` of the client repo has an enabled, blocking branch policy, and a member step in an onboarding plan is `pending` or refused until then. Can the policy list (`git/policy/configurations`) lag just after step 6 (`policy_plan_apply`) of the same onboarding run? If it does, the member step fails closed ("needs branch policies on main") and applying the same plan again adds the members.
- A member step is skipped (never run) after any earlier step of its plan failed, even with `continue_on_error`: confirm by applying an onboarding plan with a deliberately failing earlier step on `PHR-ZZTEST` and check no member was added.

**Removing**
- Memberships - Remove (`DELETE`): the response shape, and whether removing a non-member is a 404 (the code treats a non-member as unchanged before it writes).
- A member whose Graph user record returns 404 (for example a user who left the organization) is skipped by removal, so that e-mail reads as "not a member". Does that happen, and is it acceptable?
- A member that is not a user (a descriptor that does not start with `vssgp.` or `aadgp.` is read as a user): Graph Users may answer such a descriptor with a 400 or 403, which would abort a removal plan. Check a group that holds a non-user member.
- Does a removed user's Graph user record keep `mailAddress` and `principalName`, so a user who left the organization can still be removed by e-mail?

**After apply**
- A member can see the client repo, CI and release (ADR-0019), and a required-reviewer policy that names the group no longer blocks pull requests into `main`.
- Re-plan the add: every user is `unchanged`. Re-plan the removal: nothing to change.

## Live check for the run tools

**Passed on 2026-12-12**, all eight items and the LIVE CHECK list below. ADR-0028 then lifted the test-phase scope of ADR-0026 in 0.12.0. Run it again on the template (`PHR-ABC`) after any change to the run tools, with an admin PAT that has Build (Read & execute) and Release (Read, write & execute). Claude never runs `apply` against Azure DevOps during development. The code is tested against fakes only. Note each answer; a "no" means a code change. Item 7 now holds only with `RUN_SCOPE = "template"`: in the project scope a plan for another client is accepted, and the run guard still refuses a step whose definition is not the target's own.

1. `run_list`, `run_show` and `run_explain` on existing `PHR-ABC` builds and releases, including a failed one.
2. `run_plan_ci` for `PHR-ABC`, apply, the automatic release appears, and the verdict matches what the UI shows. A commit touching only `customizations/` shows the DAB stages as not expected.
3. Apply the same CI plan again: `unchanged`, no second build.
4. `run_plan_redeploy` of one stage: the stage runs again.
5. `run_plan_release` from an older succeeded build.
6. `run_plan_initiate` for `abc`: first with no history (`run_dab=true`), then again after the first release has finished (`run_dab=false`; while it still runs, the plan is refused). Confirm the release is not marked failed when DAB's job is skipped by `run_dab=false` (the verdict counts that as a pass).
7. Any plan tool for another client is refused at plan time; a hand-edited plan file targeting another client is refused by the run guard at apply.
8. `run_explain(log_tail=True)` on a DAB stage: no credential appears unmasked.

**LIVE CHECK: Azure DevOps behaviour the code assumes and the unit tests only fake.** Mark each yes or no.
- Release task logs (`.../releases/{id}/environments/{envId}/deployPhases/{phaseId}/tasks/{taskId}/logs`) and the deployment targets list (`distributedtask/deploymentgroups/{id}/targets?tags=`) answer at api-version 7.1.
- Releases - List returns `description` for each release (the marker search for an unknown outcome relies on it).
- Build definitions - List includes `revision` (the stale check compares it).
- `tagFilters` on Builds - List is an exact match (a build with extra tags, such as the marker tag, still matches `dab`).
- `deploySteps[].attempt`, `queuedOn` and `lastModifiedOn` are present on a release stage (the latest attempt is judged).
- The `artifactVersionId` filter on Releases - List narrows to one build's releases without `artifactTypeId` and `sourceId`.
- Releases - Create for `run_release` with `artifacts` (the primary alias and the build id) uses the build the plan named.
- Releases - Create for `run_initiate` with no `artifacts` uses the Onboarding definition's default artifacts and accepts the queue-time variables.
- Releases - Get returns the queue-time `client_code` (and the other queue-time values) in the release's `variables` (the Onboarding release history matches on it; a release without it refuses every Onboarding plan).
- Releases - List paging (`x-ms-continuationtoken`, no `$top`) returns every Onboarding release, past the first page.
- `deploymentInput.queueId` of a deployment-group job is the deployment group id.
- The Onboarding release's DAB job targets `$(db_server_name)` as its machine tag, and the second stage is named `DAB` (checked on definition 32, 2026-12-12; `DAB Init` is also accepted, ADR-0027). The verdict, the history and the tag check look for these.
- Export the real `PHR-ABC` release definition's stage conditions and replace `tests/fixtures/runs/release_abc.json` with a scrubbed copy; the verdict tests then run against the real conditions. Any condition the verdict module reads as `unknown` is a finding.
- A 403 at apply names Build (Read & execute) or Release (Read, write & execute); `check_connection` names Build (Read) or Release (Read) on its `runs` line.

## Live check for Phase 6 (batches)

Run by the DevOps Engineer after Phase 6 is merged, with a PAT that has the admin-only apply scopes, on throwaway clients. The code is tested against fakes only. The plugin never writes the templates; the one template change in step 2 is a manual, deliberate step outside the plugin. Write down how to remove each created object by hand before the first apply: the only removal the plugin ever makes is a group member, and only in a removal-only plan the user explicitly approved (see "Group members").

1. **Make test clients.** A sheet with two throwaway `onboard` rows (for example `PHR-ZZTEST2` and `PHR-ZZTEST3`). Run `batch_plan_from_sheet`, review, then apply by typing `<batch id> 2`.
2. **Change both.** The DevOps Engineer makes one small change to the release template **by hand in Azure DevOps**, deliberately, and writes down how to revert it (or points `PHR_RELEASE_TEMPLATE`, the `phr_release_template` option, at a throwaway copy of the release template and changes that copy). Then run a `change` sheet for the same two clients with one variable. Expect "sync adds ..." and the variable in the review. Apply.
3. **Resume.** Force a failure (for example remove an approver identity), then apply the same batch again.
4. **Roll back.** `batch_plan_rollback`, then apply it. Confirm the release definitions are restored.
5. **Re-plan.** After the onboarding (step 1), the per-area plan tools (`repo_plan_create`, `group_plan_create`, `permissions_plan_apply`, `ci_plan_create`, `policy_plan_apply`, `access_plan_apply`, `group_plan_add_members`) and `client_plan_change` with `sync=False` come back unchanged for both clients (`client_plan_onboard` refuses them: they have a release). After the rollback (step 4), `client_plan_change` (a sync) shows the step-2 change again. Then revert the step-2 template change by hand (or drop the throwaway copy and point `PHR_RELEASE_TEMPLATE` back).
6. **Report what Azure DevOps actually did on:**
   - creating the release without its CI at plan time (the release create step resolves the CI at apply);
   - the Graph delay between creating a group and the permissions step in one plan;
   - the sync-loss lists, compared with the Azure DevOps UI;
   - the apply duration at 4 workers;
   - a sheet with a `VariableGroups` row, planned with a PAT that has Variable Groups (Read) (`vso.variablegroups_read`), and once without it: `check_connection` should name the missing scope, and the sheet check should report the group id as not readable.

Then a first real round of one or two real clients.
