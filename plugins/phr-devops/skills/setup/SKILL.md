---
name: setup
description: Set up or repair the phr-devops plugin's Azure DevOps connection. Use when the user installs or enables the plugin, creates, rotates or re-enters an Azure DevOps PAT, sees "PAT not configured", "PAT invalid or expired", 401, 403 or "missing a required scope" errors, has the wrong organization or project, or the phr-devops tools cannot connect.
---

# phr-devops setup

Help the user connect the phr-devops plugin to Azure DevOps, then check the connection with the `check_connection` tool. Every target is PRODUCTION Azure DevOps. Setup itself changes nothing in Azure DevOps.

**Never ask the user to paste the PAT into the chat, and never echo, log or store it.** The PAT is entered only in the plugin's options dialog.

## What the plugin needs, and why

| Option | Default | Why |
| --- | --- | --- |
| Azure DevOps organization (`ado_org_url`) | `https://dev.azure.com/PeoplesHR` | The organization every call goes to. A URL or just the name (`PeoplesHR`) both work. |
| Azure DevOps project (`ado_project`) | `Production-Customizations` | The project that holds the client repos and release pipelines. |
| Template release pipeline (`phr_release_template`) | `PHR-ABC` | The release definition that client pipelines are built from. It is never written. |
| Template repository (`phr_repo_template`) | `PHR-ABC` | The repo that new client repos, CI, branch policies, groups and permissions are copied from (later `PHR-TEMPLATE`). It is never written. |
| Personal access token (`ado_pat`) | none | Signs every Azure DevOps call as the user. Stored by Claude Code as a sensitive value. |

## Create the PAT

1. In Azure DevOps, open **User settings** (top right) → **Personal access tokens** → **New Token**.
2. **Name:** for example `phr-devops`. **Organization:** `PeoplesHR` (one organization, not "All accessible organizations").
3. **Expiration:** as short as practical. The organization's policy sets the maximum.
4. **Scopes:** choose **Custom defined**, click **Show all scopes**, and tick:

   | Scope (as on the token page) | Access | Used by |
   | --- | --- | --- |
   | Code | Read | `repo_show`, `policy_show`, `ci_show`, `client_inspect` |
   | Build | Read | `ci_show` (CI definitions and pipeline permissions), release plans (CI lookup) |
   | Release | Read | `release_list`, `release_show`, `release_diff`, `release_plan_*` |
   | Project and Team | Read | project lookups (`group_show`, `whoami`, `check_connection`) |
   | Identity | Read | approver e-mails to identities (`release_plan_*` with approvals) |
   | Graph | Read | **Privileged read:** security groups and members (`group_show`) |
   | Deployment Group | Read & manage | **Privileged:** deployment group lookups by name (`release_plan_*`) and the `check_connection` probe. Microsoft documents no read-only scope for them. |
   | Release | Read, write & execute | **Only for users who apply changes** (`apply`; DevOps Engineer approval). Leave it out otherwise. |

5. Click **Create** and **copy the token immediately**: Azure DevOps shows it only once.

## Enter the values

- **First time:** when the plugin is enabled, Claude Code shows an options dialog. Keep the defaults unless told otherwise, and paste the PAT into the token field.
- **After rotating the PAT, or to change a value:**
  - in a terminal: `claude plugin configure phr-devops@phr-devops-plugins` (Claude Code v2.1.285 or later), or
  - in a session: `/plugin` → **Installed** → **phr-devops** → **Configure options**.

  Then **restart Claude Code** so the MCP server starts with the new values.
- **Upgrading from 0.4.0 or earlier:** if you set `ADO_ORG`, `ADO_PROJECT`, the template variable or `ADO_PAT` as environment variables, fill in the dialog once. The MCP server no longer reads those variables, but the `phr-devops` CLI still does. The CLI now needs `PHR_RELEASE_TEMPLATE` (the template variable's new name) and `PHR_REPO_TEMPLATE`.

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
