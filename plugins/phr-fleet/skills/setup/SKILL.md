---
name: setup
description: Set up or repair the phr-fleet plugin's Azure DevOps connection. Use when the user installs or enables the plugin, creates, rotates or re-enters an Azure DevOps PAT, sees "PAT not configured", "PAT invalid or expired", 401, 403 or "missing a required scope" errors, has the wrong organization or project, or the phr-fleet tools cannot connect.
---

# phr-fleet setup

Help the user connect the phr-fleet plugin to Azure DevOps, then check the connection with the `check_connection` tool. Every target is PRODUCTION Azure DevOps. Setup itself changes nothing in Azure DevOps.

**Never ask the user to paste the PAT into the chat, and never echo, log or store it.** The PAT is entered only in the plugin's options dialog.

## What the plugin needs, and why

| Option | Default | Why |
| --- | --- | --- |
| Azure DevOps organization (`ado_org_url`) | `https://dev.azure.com/PeoplesHR` | The organization every call goes to. A URL or just the name (`PeoplesHR`) both work. |
| Azure DevOps project (`ado_project`) | `Production-Customizations` | The project that holds the client repos and release pipelines. |
| Template release pipeline (`phr_release_template`) | `PHR-ABC` | The release definition that client release pipelines are built from (`release_plan_*`). It is never written, but it may be run (ADR-0025). The run tools' test phase, when it was the one pipeline they could run (ADR-0026), ended in 0.12.0 (ADR-0028). |
| Template repository (`phr_repo_template`) | `PHR-ABC` | The repo that new client repos, CI, branch policies, groups and permissions are copied from (`repo_plan_create`, `group_plan_create`, `permissions_plan_apply`, `ci_plan_create`, `policy_plan_apply`); later `PHR-TEMPLATE`. It is never written. |
| Most clients in one batch (`batch_max`, `PHR_BATCH_MAX`) | `100` | The largest sheet or batch. A bigger sheet is refused: split it. Leave the default. |
| Clients applied at once (`apply_workers`, `PHR_APPLY_WORKERS`) | `4` | How many clients a batch applies in parallel, 1 to 8. Leave the default. |
| Most clients in one batch run from Claude Code (`mcp_batch_max`, `PHR_MCP_BATCH_MAX`) | `20` | A bigger batch is applied with the `phr-fleet` command line in the user's own terminal. Leave the default. |
| Onboarding release pipeline (`phr_initiate_release`, `PHR_INITIATE_RELEASE`) | `Onboarding` | The release definition `run_plan_initiate` queues. It is only run, never written. Leave the default. If it was saved as `Client-Initiate` (the default before 0.11.2), change it to `Onboarding`: a saved value is not replaced by the new default (ADR-0027). |
| Personal access token (`ado_pat`) | none | Signs every Azure DevOps call as the user. Stored by Claude Code as a sensitive value. |

There is no write allowlist. `PHR_WRITE_TARGETS` is no longer used (ADR-0020): if it is still set, it is ignored with a notice, and no option for it exists. Every apply instead needs the user to type the plan or batch id and the number of clients it changes. The two templates are never written.

## Create the PAT

1. In Azure DevOps, open **User settings** (top right) → **Personal access tokens** → **New Token**.
2. **Name:** for example `phr-fleet`. **Organization:** `PeoplesHR` (one organization, not "All accessible organizations").
3. **Expiration:** as short as practical. The organization's policy sets the maximum.
4. **Scopes:** choose **Custom defined**, click **Show all scopes**, and tick:

   **Everyone (read and plan):**

   | Scope (as on the token page) | Access | Used by |
   | --- | --- | --- |
   | Code | Read | `repo_show`, `policy_show`, `ci_show`, `client_inspect`, `repo_plan_create`, `policy_plan_apply` |
   | Build | Read | `ci_show` (CI definitions and pipeline permissions), release plans (CI lookup), `ci_plan_create`, `policy_plan_apply`; the run tools (`run_list`, `run_show`, `run_status`, `run_explain`, `run_plan_*`), `client_inspect` last runs |
   | Release | Read | `release_list`, `release_show`, `release_diff`, `release_plan_*`; the run tools (releases, stages, task logs) |
   | Graph | Read | **Privileged read:** security groups and members (`group_show`, `group_plan_create`, `permissions_plan_apply`, `policy_plan_apply`) |
   | Identity | Read | approver e-mails to identities (`release_plan_*` with approvals); identities behind repo permissions and policy reviewers; member e-mails to users |
   | Project and Team | Read | project lookups (`group_show`, `whoami`, `check_connection`, the provisioning plans) |
   | Deployment Group | Read & manage | **Privileged:** deployment group lookups by name (`release_plan_*`, `client_plan_onboard`), the agent tagged with `db_server_name` (`run_plan_initiate` and the onboarding plan's Onboarding release) and the `check_connection` probe. Microsoft documents no read-only scope for them. |
   | Variable Groups | Read | the batch sheet's `VariableGroups` tab (each group id is read by `batch_plan_from_sheet`) and the `check_connection` probe |

   `permissions_plan_apply` and `access_plan_apply` read permissions, and Microsoft documents no scope for that. It may need Security (Manage) even to plan; until the live check answers this, a developer PAT may get a 403 there.

   **Admin-only: only for users who apply changes or start runs** (`apply`; DevOps Engineer approval). Leave these out otherwise.

   | Scope (as on the token page) | Access | Used by `apply` of |
   | --- | --- | --- |
   | Code | Read, write & manage | `repo_plan_create`: create the repo and push the seed commit |
   | Code | Read & write | `policy_plan_apply`: branch policies (included in Read, write & manage) |
   | Build | Read & execute | `ci_plan_create`: the CI definition and its folder; `run_plan_ci` and the onboarding plan's first CI build: queue the build and tag it |
   | Pipeline Resources | Use & manage | `ci_plan_create`: authorize the CI definition to check out `PHR-Pipelines` |
   | Graph | Read & manage | `group_plan_create`: create security groups; the member steps of onboarding and of the `client-members` skill: add and remove group members |
   | Security | Manage | `permissions_plan_apply` and `access_plan_apply`: set repo, project, CI and release permissions |
   | Release | Read, write & execute | `release_plan_*`, `client_plan_*`, `batch_plan_*`: create, update, sync, rollback release definitions; `run_plan_release`, `run_plan_redeploy`, `run_plan_initiate` and the onboarding plan's Onboarding release: create a release, redeploy a stage |

5. Click **Create** and **copy the token immediately**: Azure DevOps shows it only once.

## Enter the values

- **First time:** when the plugin is enabled, Claude Code shows an options dialog. Keep the defaults unless told otherwise, and paste the PAT into the token field.
- **After rotating the PAT, or to change a value:**
  - in a terminal: `claude plugin configure phr-fleet@phr-devops-plugins` (Claude Code v2.1.285 or later), or
  - in a session: `/plugin` → **Installed** → **phr-fleet** → **Configure options**.

  Then **restart Claude Code** so the MCP server starts with the new values.
- **Upgrading from 0.4.0 or earlier:** if you set `ADO_ORG`, `ADO_PROJECT`, the template variable or `ADO_PAT` as environment variables, fill in the dialog once. The MCP server no longer reads those variables, but the `phr-fleet` CLI still does. The CLI now needs `PHR_RELEASE_TEMPLATE` (the template variable's new name) and `PHR_REPO_TEMPLATE`.
- **Upgrading from 0.7.0 or earlier:** the three batch options are new and optional; the defaults are fine. `PHR_WRITE_TARGETS` is ignored. A release create plan saved before 0.8.0 is refused at apply: create it again.
- **Upgrading from 0.5.0:** the `phr_template` option is now `phr_release_template`, and `phr_repo_template` is new. Re-enter both template options once (both default to `PHR-ABC`), then restart Claude Code. Plans saved by 0.5.0 cannot be applied: create them again.

**Where the PAT is stored:** Claude Code keeps sensitive options in the macOS Keychain, and elsewhere in `~/.claude/.credentials.json`. Anthropic does not document the Windows behaviour; it is most likely that file, so keep your Windows user profile protected and do not share or sync it.

## Check the connection

Call the `check_connection` tool. It is read-only. It returns `status` (`OK` or `FAILED`), the org, project and user, one result per probe, and for each problem the scope needed and a one-line fix. Explain each problem to the user:

| What you see | Meaning | Fix |
| --- | --- | --- |
| `Azure DevOps PAT not configured` | No token was entered, or Claude Code did not pass it (an unexpanded value counts as missing). | Enter the PAT in the options (see above) and restart Claude Code. |
| `Missing required environment variable(s): ...` or `ADO_ORG is not a valid ...` | An option is empty, or the organization is not a name or `https://dev.azure.com/<org>` URL. | Re-enter the options and restart Claude Code. |
| `PAT invalid or expired` (HTTP 401 or 203) | The token is wrong, expired or revoked, or was made for another organization. | Create a new PAT (above), re-enter it, restart Claude Code. |
| A probe `missing` with a `scope` (HTTP 403) | The PAT lacks that scope, or the user lacks that permission in the project. | Edit the token in Azure DevOps and add the scope shown (or create a new one and re-enter it). If the scope is already there, ask the DevOps Engineer for the project permission. |
| Organization not found, or `project` HTTP 404 | The organization or project option is wrong. | `check_connection` shows the org and project in use (even without a PAT); re-enter the options. |
| `Could not reach Azure DevOps (...)` | Network, VPN or proxy problem. | Check the connection to `dev.azure.com`, then try again. |

`create_repository` in the result is for information only: it says whether the user may create repositories in the project.

When `check_connection` returns `OK`, setup is done. Suggest `whoami` for more detail, or `client_inspect` on a client to try the tools.
