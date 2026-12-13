# PHR-DEVOPS-PLUGINS: instructions for Claude Code

## What this repo is

A private Claude Code plugin marketplace. Its first plugin, `phr-fleet`, bundles skills and a Python MCP server that manage PeoplesHR's Azure DevOps (org `PeoplesHR`, project `Production-Customizations`): client repos, CI pipelines, branch policies, security groups, repo permissions and classic release pipelines.

- Design and phased plan: `docs/PLAN.md` (read it before starting any phase)
- Diagrams (editable in draw.io): `docs/diagrams/*.drawio`
- Architecture decisions: `docs/adr/`. Follow them; for any new architectural decision (or a change to one), add a new ADR and update `docs/adr/README.md`. Never rewrite an accepted ADR.

## Layout

```
.claude-plugin/marketplace.json        marketplace catalog (lists every plugin)
plugins/phr-fleet/
  .claude-plugin/plugin.json           plugin manifest
  .mcp.json                            starts the MCP server: uv run --frozen --no-dev ... phr-fleet-mcp
  skills/                              (Phase 6) one folder per skill, each with SKILL.md
  standards/                           (Phase 4b) what a correct client looks like
  server/                              Python project (uv)
    phr_fleet/                         package: core/ (no MCP code), toolsets/<area>/ (service.py + tools.py), server.py, mcp_support.py, cli.py
    tests/                             pytest; fixtures hold no real secrets
pipelines/                             (Phase 7) phr-onboarding.yml
docs/                                  PLAN.md, adr/, diagrams/
```

## How to work

- Work one phase at a time from `docs/PLAN.md`. Start in plan mode and show the plan before editing files.
- One branch per phase (e.g. `phase-0-foundations`), small commits, PR to `main`. Never push to `main` directly.
- Run the tests after every change: `cd plugins/phr-fleet/server && uv run --frozen pytest`.
- Tick the phase checklist in `docs/PLAN.md` as items are finished.
- Before committing plugin or marketplace changes, run `claude plugin validate .` from the repo root.

## Hard rules

1. **Every target is PRODUCTION Azure DevOps.** Default to a dry run / plan. Never call a write API unless the user explicitly confirmed an apply.
2. **No secrets anywhere:** not in code, tests, fixtures, logs, plan files or commits. The PAT comes only from the `ADO_PAT` environment variable. Never print tokens or secret variable values; mask them.
3. **Python run with `uv` only.** No Docker, Node, compiled binaries or Azure CLI dependency. Must work on Windows and Linux (use `pathlib`, no shell-specific code).
4. **No top-level `bin/` folder inside a plugin** (org plugin sync rejects it).
5. **Runtime data lives in `~/.phr-fleet/`** (backups, plans, audit log), never inside the plugin folder: the installed plugin cache is replaced on every update.
6. **Every write is an idempotent `ensure_*` step.** Re-running the same plan must change nothing.
7. **Back up a release definition before every PUT.** A 409 revision conflict aborts that item; never force.
8. **Keep `core/` free of MCP code.** The MCP server and the CLI share it; the CLI is also what the `PHR-Onboarding` pipeline runs.
9. **Tool naming:** `<toolset>_<verb>`. Write tools only produce plans (`*_plan_*`); only `apply` changes Azure DevOps. Starting a pipeline run is a change too, so run tools are plans as well (`run_plan_*`) and only `apply` starts a run (ADR-0025); the `run_list`, `run_show`, `run_status` and `run_explain` tools only read.
10. **Templates are never written (templates may be *run*, never *written*, ADR-0025); every apply needs the user to type the plan or batch id and the number of clients it changes** (ADR-0020; a run plan changes one client, so `"<plan id> 1"`). One exception (ADR-0029): an onboarding plan that ends with the Onboarding release and the first CI build is approved once; its second `apply`, after the release passed, goes without `confirm`, accepted by the server for that plan within 24 hours. Claude never re-sends the typed text. Run a new kind of change on 1–2 clients first. Run tools may run any client's pipelines (ADR-0028 lifted the ADR-0026 test phase); `run_plan_initiate` must match the client's own `db_server_name`/`db_name` variables.
11. **In docs, name roles by job title, not by person** (e.g. "DevOps Engineer" approves). The one exception is the creator credit: Iran Udesha, Senior DevOps Engineer, stays as author in `plugin.json`, `marketplace.json`, `pyproject.toml`, `README.md` and `docs/PLAN.md`.

## Current state (2026-12-13)

- Phase 6 merged into local `main` (merge a219951, not pushed; code-complete, live check pending; Phase 4a + 5 are ADR-0018, ADR-0019; write rule ADR-0020). Group members (ADR-0023) are code-complete on branch `group-members` (not merged; live check pending). Pipeline runs (ADR-0025, ADR-0026) are code-complete on branch `pipeline-runs` (not merged; live check pending). Onboarding runs in one plan (ADR-0029) are code-complete on branch `onboard-runs-one-plan` (not merged; live check pending). Plugin version 0.14.0 (0.14.0: `client_plan_onboard` ends with the Onboarding release and the first CI build (`run_first_ci`, status `waiting` until the plan's own Onboarding release passed), approved once; a new client must give its own `db_server_name`, `db_name`, `db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name`, `site_name` and `port`, and `client_name` defaults to the code; no prompts for `srv-*` App Configuration entries, the database or `db_user_pw`; 0.13.0: `run_plan_initiate` also requires and sends `default_schema`, `db_server_ip`, `dab_server_name`, `web_server_name`, `job_server_name` and `port`, which the Onboarding release's first job refuses empty, and checks the Onboarding definition can take each at release time; 0.12.0: run tools may run any client's pipelines and the Onboarding release checks the client's own database variables, ADR-0028; 0.11.2: the database setup release is named `Onboarding`, not `Client-Initiate`, and its DAB stage `DAB`, ADR-0027; 0.11.1: run verdicts accept a release with extra non-primary artifacts, as PHR-ABC has; was 0.10.0, 0.9.1 before; renamed from `phr-devops` to `phr-fleet`, ADR-0021; the marketplace is still `phr-devops-plugins`; runtime data now lives in `~/.phr-fleet/`, old data is not migrated). The MCP server exposes 40 tools:
  - Read-only: `whoami`, `check_connection`, `release_list`, `release_show`, `release_diff`, `repo_show`, `ci_show`, `policy_show`, `group_show`, `client_inspect`, `plan_show`.
  - Client plan tools (one client): `client_plan_onboard` (new client, everything in one plan; optional `members` e-mails add the group members as step 8; with `email` and `default_schema`, unless `skip_runs`, it ends with the Onboarding release and the first CI build, ADR-0029), `client_plan_change` (existing client: sync and/or values, one release step; refuses a sync that drops stage secret variables or release variable groups unless `allow_sync_loss`).
  - Batch plan tools: `batch_sheet_template` (writes a blank local `.xlsx`), `batch_plan_from_sheet`, `batch_show`, `batch_plan_replace`, `batch_plan_sync_all` (every client; `first_batch_size` makes a canary batch), `batch_plan_rollback` (release definitions only; no secret values).
  - Release plan tools: `release_plan_create`, `release_plan_sync` (a list of clients; returns a batch; `all_clients` is gone), `release_plan_update`, `release_plan_rollback`.
  - Provisioning plan tools, copied from the repo template: `repo_plan_create`, `group_plan_create`, `permissions_plan_apply`, `ci_plan_create`, `policy_plan_apply`; and `access_plan_apply`, a fixed read-only standard for client groups on the project, CI and release (ADR-0019). Order: repo → CI → release → groups → permissions → policies → access → members (ADR-0022, ADR-0023: members are step 8 of 8, only when e-mails are given).
  - Group member plan tools (ADR-0023): `group_plan_add_members` (users by e-mail into the client's group; users already in the organization only, never invited; one step per user) and `group_plan_remove_members` (a removal-only plan, called only after the user explicitly approved removing these people by name; the one removal the plugin makes). The sheet gets a `members` column and a `members` action; change plans never take members.
  - `apply` is the only write tool. It takes a plan id or a batch id (`B...`) and needs `confirm` = the id and the number of clients it changes, typed by the user (`"<id> <n>"`, ADR-0020). Any client may be written; neither template ever is. A batch of more than `PHR_MCP_BATCH_MAX` clients is refused over MCP and applied by the user in their own terminal: from the server folder (`plugins/phr-fleet/server`; the refusal names the installed folder), `uv run --frozen phr-fleet apply <batch id>`, typing `<batch id> <count>` at the prompt, with `ADO_ORG`, `ADO_PROJECT`, `PHR_RELEASE_TEMPLATE`, `PHR_REPO_TEMPLATE`, `PHR_FLEET_HOME` (if set) and `ADO_PAT` equal to the plugin options or the batch is refused (server README, "Applying a large batch from your terminal"). Never hand out `--confirm`; Claude never runs it.
  - Run tools (ADR-0025, ADR-0026, ADR-0027, ADR-0028): read-only `run_list`, `run_show`, `run_status`, `run_explain` (`log_tail=True` adds masked log lines; release logs are known to print credentials); plan tools `run_plan_ci`, `run_plan_release`, `run_plan_redeploy`, `run_plan_initiate` (step kinds `run_ci`, `run_release`, `run_redeploy`, `run_initiate`; one client per plan, confirm `"<plan id> 1"`). `apply` starts the run and returns at once; the skill polls `run_status` every 30 to 60 seconds. Records in `~/.phr-fleet/runs/` are written before the start call, so a plan never starts two runs (an unknown outcome refuses a re-apply). Scope: `RUN_SCOPE = "project"` in `core/runguard.py` (a code constant, never a setting; 0.12.0, ADR-0028, after the run tools' live check passed on 2026-12-12) lets any client's CI, release and Onboarding release run. The ADR-0026 test phase (`"template"`) stays in the code so the scope can be narrowed again. The template database lock is replaced by a client-variable check: `run_plan_initiate` refuses a `db_server_name`/`db_name` that differs from the client's own release definition variables (server ignoring case), warns (`attention:`) when one is absent, secret or a macro, and checks again at apply. The Onboarding release always runs with `rotate_password` and `update_location` off. `client_inspect` gains `last_runs`; `check_connection` gains a read-only `runs` probe. Onboarding steps 9 (the Onboarding release) and 10 (client CI and its automatic release) are the last steps of the onboarding plan (ADR-0029); for a client whose onboarding stopped they are separate run plans.
  - Skills: `setup`, `bulk-change`, `client-onboard`, `client-change`, `client-inspect`, `client-members`, `client-runs`.
- Settings (ADR-0014, ADR-0017, ADR-0018, ADR-0020, ADR-0025): `ADO_ORG`, `ADO_PROJECT`, `PHR_RELEASE_TEMPLATE` (release template), `PHR_REPO_TEMPLATE` (repo template), `ADO_PAT` and the batch settings `PHR_BATCH_MAX` (100), `PHR_APPLY_WORKERS` (4, 1–8), `PHR_MCP_BATCH_MAX` (20), `PHR_INITIATE_RELEASE` (Onboarding release definition, default `Onboarding`, run only), from plugin `userConfig` (`phr_release_template`, `phr_repo_template`, both default `PHR-ABC`; `batch_max`, `apply_workers`, `mcp_batch_max`; `phr_initiate_release`) or, for the CLI, environment variables. No code defaults for the org, project and templates (the batch settings have defaults). `PHR_WRITE_TARGETS` is removed and ignored with a notice. Release create plans made before 0.8.0 must be made again. See `plugins/phr-fleet/server/README.md`.
- Live checks pending (user, real PAT; add Variable Groups (Read) to the PAT first, without it `check_connection` reports FAILED): the Phase 6 batch live check (README, "Live check for Phase 6"), the Phase 5 provisioning run and its LIVE CHECK list on `PHR-ZZTEST` (README, "Live check on PHR-ZZTEST"), the group members live check (README, "Group members"; member steps are applied only on `PHR-ZZTEST` until it is done), the Phase 2 release create/sync/rollback, Phase 1's live check and the Phase 0 leftovers (GitHub repo and push; the PAT-scope open questions). The run tools' live check passed on 2026-12-12 (ADR-0028); run the first real-client runs on 1–2 clients first. The revised PAT scopes are not yet re-signed.
- `phr-release-tool/` at the repo root holds the old local files (`.env`, `backups/`, `clients/`, `.venv`). It is git-ignored and will be deleted. **Never read from it or commit it.**

## Domain facts

- Organization `PeoplesHR`, project `Production-Customizations`.
- Release template (`PHR_RELEASE_TEMPLATE`): release definition `PHR-ABC` (definition id 1). Repo template (`PHR_REPO_TEMPLATE`): repo `PHR-ABC` for now, later `PHR-TEMPLATE` (ADR-0018). Client repos are named `PHR-<CLIENTCODE>`; shared scripts live in `PHR-Pipelines`.
- Classic release REST API base: `https://vsrm.dev.azure.com/PeoplesHR/<project>/_apis/release/`. Everything else: `https://dev.azure.com/PeoplesHR/<project>/_apis/`.
- CI build tags `dab` and `customizations` decide which release stages run.
- The database setup release (`PHR_INITIATE_RELEASE`) is the release definition `Onboarding` (definition id 32, folder `\Client-Initiate`), stages `DB User` then `DAB`. It is not named `Client-Initiate` (ADR-0027).
