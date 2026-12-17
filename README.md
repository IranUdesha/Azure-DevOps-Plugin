# PHR-DEVOPS-PLUGINS

A private **Claude Code plugin marketplace** for PeoplesHR DevOps automation.

A *plugin* adds new abilities to Claude Code. A *marketplace* is a place Claude Code installs plugins from. This repository is that marketplace, and it currently holds one plugin:

| Plugin | What it does |
| --- | --- |
| `phr-fleet` | Creates and maintains PHR client repos, CI pipelines, branch policies, security groups, permissions and classic release pipelines in Azure DevOps (organization `PeoplesHR`, project `Production-Customizations`) |

With `phr-fleet` installed, you ask Claude Code in plain words, for example *"onboard the new client PHR-RIL"*, and it does the Azure DevOps work for you, safely and step by step.

**Contents**

- [Read this first: it changes PRODUCTION](#read-this-first-it-changes-production)
- [Part 1: For users (install and use the plugin)](#part-1-for-users-install-and-use-the-plugin)
- [Part 2: For developers (run, test and change the plugin)](#part-2-for-developers-run-test-and-change-the-plugin)
- [More documentation](#more-documentation)

---

## Read this first: it changes PRODUCTION

Every change this plugin makes goes to the **real, production Azure DevOps**. To keep that safe:

1. **Nothing changes until you approve it.** Claude first makes a *plan*: a saved list of the exact changes. Making a plan changes nothing.
2. **You read the plan, then approve it yourself.** To apply a plan you type its id and the number of clients it changes, for example `20261208-101500-a1b2c3 1`. Claude must never type this for you. One plan is approved once but applied twice: a new client's onboarding plan, which ends by running the Onboarding release and the client's first CI build (see [Step 8](#step-8-use-the-plugin)).
3. **Never auto-approve the `apply` tool.** When Claude Code asks permission to run `apply`, answer the prompt yourself, after reading the plan. Do not add `apply` (or a wildcard such as `mcp__plugin_phr-fleet_phr-fleet__*`) to any "always allow" list, and do not work with this plugin in auto-accept or "bypass permissions" mode.
4. **The templates are never changed.** The template release pipeline and template repository (`PHR-ABC`) are only copied from, never written.
5. **Try a new kind of change on 1 or 2 clients first**, before running it on many.

---

## Part 1: For users (install and use the plugin)

Do these steps once, in order. Commands are given for **Windows (PowerShell)** and **Linux (bash)**.

### Step 1: Get access to the GitHub repository

The marketplace lives in a **private** GitHub repository. Before you can install the plugin:

1. Ask the **DevOps Engineer** to give your GitHub account **read access** to the repository.
2. Install **Git** if you don't have it: <https://git-scm.com/downloads>. Claude Code uses Git to download the marketplace.
3. Make sure Git can sign in to GitHub. Run this once, and sign in if it asks:

   ```
   git ls-remote https://github.com/<github-owner>/PHR-DEVOPS-PLUGINS.git
   ```

   If it prints a list of lines with `refs/heads/...`, you have access. If it says "Repository not found", you don't have access yet (go back to item 1).

> **Note:** the repository's final address is not decided yet. Wherever this guide says `<github-owner>/PHR-DEVOPS-PLUGINS`, the DevOps Engineer will give you the real name. This guide will be updated when it is fixed.

### Step 2: Install Claude Code

Follow Anthropic's official install guide: <https://code.claude.com/docs/en/setup>

Then open a terminal, run `claude`, and sign in with your company account. Type `/exit` to leave.

### Step 3: Install uv

`uv` is a small tool that downloads the right Python version and runs the plugin's server. You don't need to install Python yourself.

Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

Linux (bash):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**Close and reopen your terminal**, then check it worked:

```
uv --version
```

It should print `uv` and a version number. (More install options: <https://docs.astral.sh/uv/getting-started/installation/>)

### Step 4: Create an Azure DevOps personal access token (PAT)

A PAT is a password that lets the plugin talk to Azure DevOps **as you**. Treat it like a password.

1. Open Azure DevOps: <https://dev.azure.com/PeoplesHR>
2. Top right: **User settings** (the person icon) → **Personal access tokens** → **New Token**.
3. Fill in:
   - **Name:** `phr-fleet`
   - **Organization:** `PeoplesHR` (not "All accessible organizations")
   - **Expiration:** as short as is practical for you
   - **Scopes:** choose **Custom defined**, click **Show all scopes**, and tick exactly these:

     | Scope | Access |
     | --- | --- |
     | Code | Read |
     | Build | Read |
     | Release | Read |
     | Graph | Read |
     | Identity | Read |
     | Project and Team | Read |
     | Deployment Group | Read & manage |
     | Variable Groups | Read |

   These scopes let you look at clients and runs and make plans. Deployment Group has no read-only option in Azure DevOps; the plugin only reads deployment groups (to find the client's group and, before the Onboarding release, an agent tagged with the DB server's name).

   **Admin-only scopes: only for users who apply changes or start runs** (the DevOps Engineer). Leave these out of a developer's PAT:

     | Scope | Access | Needed to apply |
     | --- | --- | --- |
     | Code | Read, write & manage | creating a client repo and its first commit; branch policies |
     | Build | Read & execute | creating the client CI pipeline; starting a CI build (`run_plan_ci`, the first CI build of an onboarding) |
     | Pipeline Resources | Use & manage | letting the client CI check out `PHR-Pipelines` |
     | Graph | Read & manage | creating client groups; adding and removing group members |
     | Security | Manage | repo, project, CI and release permissions; the read-only access standard |
     | Release | Read, write & execute | creating, syncing, updating and rolling back release pipelines; creating a release, redeploying a stage and running the Onboarding release |

4. Click **Create** and **copy the token right away**. Azure DevOps shows it only once.

What each scope is used for, tool by tool, is in the `/phr-fleet:setup` guide ([plugins/phr-fleet/skills/setup/SKILL.md](plugins/phr-fleet/skills/setup/SKILL.md)) and the server README ([PAT scopes](plugins/phr-fleet/server/README.md#pat-scopes)).

**Never** paste the PAT into the Claude Code chat, a file, an e-mail or a commit. It goes only into the plugin options box in Step 6.

### Step 5: Add the marketplace and install the plugin

In a terminal (Windows and Linux are the same):

```
claude plugin marketplace add <github-owner>/PHR-DEVOPS-PLUGINS
claude plugin install phr-fleet@phr-devops-plugins --scope user
```

- The first command tells Claude Code where the marketplace is. The marketplace's name is `phr-devops-plugins`.
- The second command installs the `phr-fleet` plugin from it. `--scope user` means it is installed for you, in every project.

You can also do the same inside Claude Code: type `/plugin marketplace add <github-owner>/PHR-DEVOPS-PLUGINS`, then `/plugin install phr-fleet@phr-devops-plugins`.

### Step 6: Fill in the plugin options

When the plugin is enabled, Claude Code shows an **options** box. If it does not appear, open it yourself:

- in a terminal: `claude plugin configure phr-fleet@phr-devops-plugins`, or
- inside Claude Code: `/plugin` → **Installed** → **phr-fleet** → **Configure options**.

Fill it in like this. **Keep every default** unless the DevOps Engineer tells you otherwise:

| Option | What to enter |
| --- | --- |
| Azure DevOps organization | keep `https://dev.azure.com/PeoplesHR` |
| Azure DevOps project | keep `Production-Customizations` |
| Template release pipeline | keep `PHR-ABC` |
| Template repository | keep `PHR-ABC` |
| Most clients in one batch | keep `100` |
| Clients applied at once | keep `4` |
| Most clients in one batch run from Claude Code | keep `20` |
| Azure DevOps personal access token (PAT) | paste the token from Step 4 |

Claude Code stores the PAT as a secret value.

### Step 7: Restart Claude Code and check the connection

1. Close Claude Code completely, then start it again (`claude`). The plugin only reads its options when it starts.
2. Type:

   ```
   /phr-fleet:setup
   ```

3. Claude checks the connection and reports **OK** or **FAILED**. If it fails, it tells you what is wrong and how to fix it (most often a missing PAT scope).

The **first start can be slow**: `uv` downloads Python and the libraries the plugin needs. Later starts are fast. If the plugin shows as "failed" in `/mcp` on the first start, wait a moment and restart Claude Code.

You are ready.

### Step 8: Use the plugin

Just ask Claude Code in plain words. The plugin has seven guided tasks (called *skills*). Claude picks the right one from your words, or you can type its name:

| Task | Type this, or ask in your own words | What happens |
| --- | --- | --- |
| Check the connection | `/phr-fleet:setup` | Explains the PAT and tests the connection. Changes nothing. |
| Look at a client | `/phr-fleet:client-inspect` or *"show me what PHR-RIL has"* | Shows the client's repo, CI, policies, groups, release pipeline and how it differs from the template. **Read-only.** |
| Onboard one new client | `/phr-fleet:client-onboard` or *"onboard the new client PHR-RIL"* | Plans everything a new client needs in one plan: repo, CI, release pipeline, groups, permissions, branch policies, read access and group members, then the Onboarding release (database users and DAB setup) and the client's first CI build, which deploys to the client's servers. You approve it once. Claude asks for the client's own server, database and site values; a new client never copies the template's. |
| Change one client | `/phr-fleet:client-change` or *"sync PHR-RIL with the template"* | Plans a change to one client's release pipeline: template sync, variables, secrets, approvals, deployment group, trigger branch or variable groups. |
| Add or remove group members | `/phr-fleet:client-members` or *"add jane@example.com to PHR-RIL"* | Plans adding users to (or, only after your explicit approval, removing users from) one client's group, by e-mail. |
| Look at or start a run | `/phr-fleet:client-runs` or *"why did the last PHR-ABC release fail?"* | Lists builds and releases, shows why one failed, and plans queuing a CI build, creating a release, redeploying a stage or running the Onboarding release. Starting a run needs your typed approval. Any client's pipelines may run, one client per plan (ADR-0028). |
| Change many clients | `/phr-fleet:bulk-change` or *"onboard the clients in this sheet"* | Plans changes for many clients at once from a spreadsheet (`.xlsx` or `.csv`), or a template sync for many or all clients. |

**How every change works** (plan, review, apply):

1. **You ask.** For example: *"onboard the new client PHR-RIL"*. Claude asks for anything it needs (servers, deployment group, approvers and so on).
2. **Claude makes a plan.** It shows you a plan id and exactly what will change. **Nothing has changed yet.**
3. **You read the plan carefully.** If something is wrong, tell Claude and it makes a new plan.
4. **You approve.** When you are sure, tell Claude to apply it. Claude Code asks permission to run `apply`: **answer that prompt yourself**. Then type the plan id and the number of clients it changes, for example `20261208-101500-a1b2c3 1`.
5. **Claude applies it and reports** each step as changed, unchanged, failed or waiting. Running the same plan again changes nothing.

**Onboarding a new client** goes the same way, with one difference at the end. You type the approval once. The first `apply` creates everything and starts the Onboarding release; the first CI build comes back as *waiting*. Claude checks the release every 30 to 60 seconds. When it has passed, Claude applies the same plan again without asking you to type again (the plugin allows that only for this plan, for 24 hours). That starts the first CI build. If the Onboarding release fails, the build is never started and Claude explains why. Claude Code may still ask permission for each `apply`: answer it yourself.

**Big batches:** Claude Code applies at most 20 clients at a time (the default). For a bigger batch, Claude tells you to apply it from your own terminal. The exact steps are in the server README: [Applying a large batch from your terminal](plugins/phr-fleet/server/README.md#applying-a-large-batch-from-your-terminal).

**Backups and plans** are saved on your computer in the `.phr-fleet` folder in your home folder (Windows: `C:\Users\<you>\.phr-fleet`, Linux: `~/.phr-fleet`). Don't delete it: it holds the backups that rollbacks use.

### Keeping the plugin up to date

When a new version is released:

```
claude plugin marketplace update phr-devops-plugins
claude plugin update phr-fleet@phr-devops-plugins
```

Then restart Claude Code.

### Changing your PAT (for example when it expires)

1. Create a new PAT (Step 4).
2. Run `claude plugin configure phr-fleet@phr-devops-plugins` (or `/plugin` → **Installed** → **phr-fleet** → **Configure options**) and paste the new token.
3. Restart Claude Code and run `/phr-fleet:setup` to check.

### Removing the plugin

```
claude plugin uninstall phr-fleet@phr-devops-plugins
claude plugin marketplace remove phr-devops-plugins
```

### When something goes wrong

Run `/phr-fleet:setup` first: it names the problem and the fix. Common problems:

| What you see | What it means | What to do |
| --- | --- | --- |
| "PAT not configured" | No token was entered | Enter the PAT (Step 6), then restart Claude Code |
| "PAT invalid or expired" | The token is wrong, expired or for another organization | Create a new PAT and enter it (see "Changing your PAT") |
| "PAT is missing a required scope" | The token lacks a permission | Create a new PAT with the scope it names. If the scope is already there, ask the DevOps Engineer for the project permission |
| "template changed" or "client changed: create a new plan" | Something changed in Azure DevOps after the plan was made | Ask Claude to make a new plan, and read it again |
| The plugin shows as "failed" in `/mcp` | The first start took too long | Restart Claude Code. If it keeps failing, ask the DevOps Engineer |

More cases: [server README, Troubleshooting](plugins/phr-fleet/server/README.md#troubleshooting).

---

## Part 2: For developers (run, test and change the plugin)

### What is in this repository

```
.claude-plugin/marketplace.json     the marketplace: lists every plugin
plugins/phr-fleet/                  the phr-fleet plugin
  .claude-plugin/plugin.json        plugin name, version and the options box
  .mcp.json                         tells Claude Code how to start the server
  skills/                           the seven guided tasks (one SKILL.md each)
  standards/                        what a correctly set-up client looks like
  server/                           the Python server and command line tool (uv project)
    phr_fleet/                      the code
    tests/                          the tests (no real secrets, no network)
docs/                               PLAN.md, architecture decisions (adr/), diagrams
```

The **server** is a Python program. Claude Code starts it in the background and calls its tools. The same code also has a **command line tool**, `phr-fleet`, that you can run yourself.

### Step 1: Install the tools

You need:

- **Git**: <https://git-scm.com/downloads>
- **uv**: see [Part 1, Step 3](#step-3-install-uv)
- **Claude Code**: see [Part 1, Step 2](#step-2-install-claude-code)
- **Read access** to the GitHub repository: see [Part 1, Step 1](#step-1-get-access-to-the-github-repository)

You don't need to install Python: `uv` downloads Python 3.12 for you.

### Step 2: Get the code

```
git clone https://github.com/<github-owner>/PHR-DEVOPS-PLUGINS.git
cd PHR-DEVOPS-PLUGINS
```

> **Tip:** avoid keeping the code in a OneDrive (or other synced) folder. Sync can lock files in the `.venv` folder and give "Access is denied" errors from uv. If that happens, delete `plugins/phr-fleet/server/.venv` and run `uv sync` again.

### Step 3: Set up the Python environment

```
cd plugins/phr-fleet/server
uv sync
```

This creates a `.venv` folder with Python and every library the project needs. You don't need to "activate" it: `uv run` uses it by itself.

### Step 4: Run the tests

From `plugins/phr-fleet/server`:

```
uv run --frozen pytest
```

- `--frozen` means "use the exact library versions in `uv.lock`, and don't change that file".
- The tests use only made-up data. They need **no PAT and no network**, and they never touch Azure DevOps.
- At the end you should see a line like `1971 passed`. Any `failed` or `error` means something is broken.

Useful variations:

```
uv run --frozen pytest tests/test_naming.py      # run one test file
uv run --frozen pytest -k release                # run tests whose name contains "release"
uv run --frozen pytest -x                        # stop at the first failure
```

### Step 5: Check the plugin files

From the **repository root**, check that the marketplace and plugin files are valid:

```
claude plugin validate .
```

Run this before every commit that changes anything under `plugins/` or `.claude-plugin/`.

### Step 6: Install the plugin from your local folder

This lets you try your own copy of the plugin in Claude Code, instead of the one on GitHub.

1. If you installed the plugin from GitHub before, remove it first. Both use the same marketplace name, `phr-devops-plugins`, and you want to be sure which copy you are running:

   ```
   claude plugin uninstall phr-fleet@phr-devops-plugins
   claude plugin marketplace remove phr-devops-plugins
   ```

2. Add your local folder as the marketplace, and install. Use the full path to the folder you cloned in Step 2:

   Windows (PowerShell):

   ```powershell
   claude plugin marketplace add "C:\path\to\PHR-DEVOPS-PLUGINS"
   claude plugin install phr-fleet@phr-devops-plugins --scope user
   ```

   Linux (bash):

   ```bash
   claude plugin marketplace add "$HOME/path/to/PHR-DEVOPS-PLUGINS"
   claude plugin install phr-fleet@phr-devops-plugins --scope user
   ```

3. Fill in the options, restart Claude Code and run `/phr-fleet:setup`: the same as [Part 1, Steps 6 and 7](#step-6-fill-in-the-plugin-options).

**After you change the code:** Claude Code runs a *copy* of the plugin, made at install time. To try your changes, install again:

```
claude plugin uninstall phr-fleet@phr-devops-plugins
claude plugin install phr-fleet@phr-devops-plugins --scope user
```

Then restart Claude Code. To check that the server started, type `/mcp` inside Claude Code: `phr-fleet` should be listed as connected.

**To go back to the GitHub version:** remove the local marketplace (`claude plugin marketplace remove phr-devops-plugins`) and follow [Part 1, Step 5](#step-5-add-the-marketplace-and-install-the-plugin).

### Step 7 (optional): Run the command line tool yourself

The `phr-fleet` command line tool reads its settings from **environment variables** (the plugin options box is only for Claude Code). Run it from `plugins/phr-fleet/server`.

1. Set the settings for your user, once:

   Windows (PowerShell):

   ```powershell
   [Environment]::SetEnvironmentVariable('ADO_ORG', 'PeoplesHR', 'User')
   [Environment]::SetEnvironmentVariable('ADO_PROJECT', 'Production-Customizations', 'User')
   [Environment]::SetEnvironmentVariable('PHR_RELEASE_TEMPLATE', 'PHR-ABC', 'User')
   [Environment]::SetEnvironmentVariable('PHR_REPO_TEMPLATE', 'PHR-ABC', 'User')
   ```

   Then close and reopen the terminal.

   Linux (bash): add this line to `~/.bashrc`, then open a new terminal:

   ```bash
   export ADO_ORG=PeoplesHR ADO_PROJECT=Production-Customizations PHR_RELEASE_TEMPLATE=PHR-ABC PHR_REPO_TEMPLATE=PHR-ABC
   ```

2. Give it your PAT **for this terminal only**. The PAT is typed hidden and not saved anywhere:

   Windows (PowerShell):

   ```powershell
   $s = Read-Host 'ADO PAT' -AsSecureString
   $env:ADO_PAT = [Net.NetworkCredential]::new('', $s).Password
   ```

   Linux (bash):

   ```bash
   read -rs ADO_PAT && export ADO_PAT
   ```

3. Try a read-only command:

   ```
   uv run --frozen phr-fleet list
   uv run --frozen phr-fleet --help
   ```

   `list` shows the release pipelines. It changes nothing.

Every command, and what it does, is listed in the server README: [CLI commands](plugins/phr-fleet/server/README.md#cli-commands). Only `apply` changes Azure DevOps, and it asks you to type the plan id and client count first.

### Step 8: Make a change the right way

1. **Read the plan first.** The design and phase checklist are in [docs/PLAN.md](docs/PLAN.md). The working rules (for people and for Claude Code) are in [CLAUDE.md](CLAUDE.md).
2. **Make a branch.** Never commit straight to `main`:

   ```
   git checkout main
   git pull
   git checkout -b my-change-name
   ```

3. **Change the code**, and add or update tests for it.
4. **Run the tests** after every change: `uv run --frozen pytest` (from `plugins/phr-fleet/server`).
5. **Check the plugin files** if you changed anything under `plugins/` or `.claude-plugin/`: `claude plugin validate .` (from the repository root).
6. **Try it in Claude Code** using the local install (Step 6). Remember: real changes go to PRODUCTION, so make plans and read them, and only apply on a test client.
7. **Commit in small steps, push your branch, and open a pull request to `main`.**

Rules you must always follow:

- **No secrets anywhere.** The PAT comes only from the plugin options or the `ADO_PAT` environment variable. Never put tokens in code, tests, logs, plans or commits.
- **Only `uv`.** No Docker, Node or Azure CLI. The code must work on Windows and Linux.
- **Runtime data goes in `~/.phr-fleet/`**, never inside the plugin folder (the installed plugin folder is replaced on every update).
- **For a new architecture decision, add a new ADR** in [docs/adr/](docs/adr/README.md). Never rewrite an accepted one.
- **When you change the version,** change it in both `plugins/phr-fleet/.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`.

---

## What's new

**0.14.0** (ADR-0029):

- **One plan for onboarding, approved once.** The Onboarding release and the client's first CI build are now the last two steps of the onboarding plan, not two separate plans each needing its own approval.
- **A new client gives its own values.** Onboarding (single, batch and `release_plan_create`) is refused unless the client's own `db_server_name`, `db_name`, `db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name`, `site_name` and `port` are given. The template's values (for example `az-qa-db02`) are never copied. `client_name` is set from the client code.
- **Fewer questions.** Claude no longer asks you to confirm App Configuration `srv-*` entries or that the database exists. It no longer tells you to set `db_user_pw`, which the Onboarding release creates and the client's release reads from App Configuration.
- Release plans made with 0.13.0 and not yet applied must be made again.

Full history: [CLAUDE.md](CLAUDE.md) ("Current state") and the [ADRs](docs/adr/README.md).

---

## More documentation

- Server details (tools, settings, CLI, PAT scopes, safety rules, live checks): [plugins/phr-fleet/server/README.md](plugins/phr-fleet/server/README.md)
- PAT and connection setup guide: [plugins/phr-fleet/skills/setup/SKILL.md](plugins/phr-fleet/skills/setup/SKILL.md)
- Design and phased plan: [docs/PLAN.md](docs/PLAN.md)
- Architecture decisions: [docs/adr/](docs/adr/README.md)
- Diagrams (open in draw.io): [docs/diagrams/](docs/diagrams/)
- Working rules for Claude Code: [CLAUDE.md](CLAUDE.md)

## Author

Designed and built by **Iran Udesha**, Senior DevOps Engineer ([iran.u@hsenidbiz.com](mailto:iran.u@hsenidbiz.com)).
