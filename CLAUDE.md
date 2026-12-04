# PHR-DEVOPS-PLUGINS: instructions for Claude Code

## What this repo is

A private Claude Code plugin marketplace. Its first plugin, `phr-devops`, bundles skills and a Python MCP server that manage PeoplesHR's Azure DevOps (org `PeoplesHR`, project `Production-Customizations`): client repos, CI pipelines, branch policies, security groups, repo permissions and classic release pipelines.

- Design and phased plan: `docs/PLAN.md` (read it before starting any phase)
- Diagrams (editable in draw.io): `docs/diagrams/*.drawio`
- Architecture decisions: `docs/adr/`. Follow them; for any new architectural decision (or a change to one), add a new ADR and update `docs/adr/README.md`. Never rewrite an accepted ADR.

## Layout

```
.claude-plugin/marketplace.json        marketplace catalog (lists every plugin)
plugins/phr-devops/
  .claude-plugin/plugin.json           plugin manifest
  .mcp.json                            (Phase 1) starts the MCP server with uv
  skills/                              (Phase 6) one folder per skill, each with SKILL.md
  standards/                           (Phase 4) what a correct client looks like
  server/                              Python project (uv)
    phr_devops/                        package: core/ (no MCP code), toolsets/release/, cli.py
    tests/                             pytest; fixtures hold no real secrets
pipelines/                             (Phase 7) phr-onboarding.yml
docs/                                  PLAN.md, diagrams/
```

## How to work

- Work one phase at a time from `docs/PLAN.md`. Start in plan mode and show the plan before editing files.
- One branch per phase (e.g. `phase-0-foundations`), small commits, PR to `main`. Never push to `main` directly.
- Run the tests after every change: `cd plugins/phr-devops/server && uv run --frozen pytest`.
- Tick the phase checklist in `docs/PLAN.md` as items are finished.
- Before committing plugin or marketplace changes, run `claude plugin validate .` from the repo root.

## Hard rules

1. **Every target is PRODUCTION Azure DevOps.** Default to a dry run / plan. Never call a write API unless the user explicitly confirmed an apply.
2. **No secrets anywhere:** not in code, tests, fixtures, logs, plan files or commits. The PAT comes only from the `ADO_PAT` environment variable. Never print tokens or secret variable values; mask them.
3. **Python run with `uv` only.** No Docker, Node, compiled binaries or Azure CLI dependency. Must work on Windows and Linux (use `pathlib`, no shell-specific code).
4. **No top-level `bin/` folder inside a plugin** (org plugin sync rejects it).
5. **Runtime data lives in `~/.phr-devops/`** (backups, plans, audit log), never inside the plugin folder: the installed plugin cache is replaced on every update.
6. **Every write is an idempotent `ensure_*` step.** Re-running the same plan must change nothing.
7. **Back up a release definition before every PUT.** A 409 revision conflict aborts that item; never force.
8. **Keep `core/` free of MCP code.** The MCP server and the CLI share it; the CLI is also what the `PHR-Onboarding` pipeline runs.
9. **Tool naming:** `<toolset>_<verb>`. Write tools only produce plans (`*_plan_*`); only `apply` changes Azure DevOps.
10. **Test writes only against `PHR-ZZTEST`** until Phase 8.
11. **In docs, name roles by job title, not by person** (e.g. "DevOps Engineer" approves). The one exception is the creator credit: Iran Udesha, Senior DevOps Engineer, stays as author in `plugin.json`, `marketplace.json`, `pyproject.toml`, `README.md` and `docs/PLAN.md`.

## Current state (2026-12-04)

- Branch `phase-0-foundations`: the server runs with `uv` (Python 3.12, `uv.lock`) and is split into `phr_devops/core/` (ado, backup, diff, settings) and `phr_devops/toolsets/release/` (client_config, transform, service); `cli.py` stays at the top. The CLI is `phr-devops`. 42 tests pass.
- Settings come from environment variables only: `ADO_PAT`, `ADO_ORG`, `ADO_PROJECT`, `PHR_TEMPLATE`, `PHR_DEVOPS_HOME` (default `~/.phr-devops`; backups go to `<home>/backups/`). See `plugins/phr-devops/server/README.md`.
- `tests/fixtures/client_example.yaml` and the CLI's `--clients-dir` keep the old YAML-based flow working until Phase 2 removes client YAML.
- Remaining Phase 0 work: create the GitHub repo and push; the two PAT-scope open questions in the server README are answered by the Phase 1 `whoami` probe; confirm `phr-devops list` with a real PAT.
- `phr-release-tool/` at the repo root holds the old local files (`.env`, `backups/`, `clients/`, `.venv`). It is git-ignored and will be deleted. **Never read from it or commit it.**

## Domain facts

- Organization `PeoplesHR`, project `Production-Customizations`.
- Template release definition: `PHR-ABC` (definition id 1). Client repos are named `PHR-<CLIENTCODE>`; shared scripts live in `PHR-Pipelines`.
- Classic release REST API base: `https://vsrm.dev.azure.com/PeoplesHR/<project>/_apis/release/`. Everything else: `https://dev.azure.com/PeoplesHR/<project>/_apis/`.
- CI build tags `dab` and `customizations` decide which release stages run.
