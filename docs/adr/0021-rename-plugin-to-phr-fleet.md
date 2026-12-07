# ADR-0021: Rename the plugin from `phr-devops` to `phr-fleet`

- **Status:** Accepted
- **Date:** 2026-12-07
- **Decision owner:** Senior DevOps Engineer

## Context

The plugin was named `phr-devops` when it was a general toolbox. It now does one job: it creates and maintains a fleet of PeoplesHR client setups (repo, CI, branch policies, groups, permissions and classic release pipeline) from templates, one client or many at a time. The name should say that, and the marketplace may later hold other plugins, so a generic "devops" plugin name would no longer be clear.

## Decision

- The plugin is named `phr-fleet`. Behaviour does not change: same 30 tools, same plan-then-apply rules, same settings and plugin options.
- Everything that carried the old name is renamed, so only one name is in use:

  | Was | Is |
  | --- | --- |
  | `plugins/phr-devops/` | `plugins/phr-fleet/` |
  | Python package `phr_devops` | `phr_fleet` |
  | Commands `phr-devops`, `phr-devops-mcp` | `phr-fleet`, `phr-fleet-mcp` |
  | MCP server name `phr-devops` (tools appear as `mcp__plugin_phr-fleet_phr-fleet__*`) | `phr-fleet` |
  | Skill namespace `/phr-devops:*` | `/phr-fleet:*` |
  | `PHR_DEVOPS_HOME` | `PHR_FLEET_HOME` |
  | Runtime data folder `~/.phr-devops/` | `~/.phr-fleet/` |

- The marketplace keeps its name, `phr-devops-plugins`. It is the catalog for every plugin in this repo, so it is not renamed with the first one. The plugin installs as `phr-fleet@phr-devops-plugins`.
- Plugin version 0.8.0 becomes 0.9.0, because installed users must reinstall.
- No data is migrated. Nothing reads `~/.phr-devops/` or `PHR_DEVOPS_HOME` any more. The audit log and saved plans there are not needed; plans made earlier must be made again, and backups taken before the rename stay in the old folder if anyone needs them.
- Accepted ADRs 0001 to 0020 and the Phase 6 design document are not rewritten. They keep the old name as the record of the time; read `phr-devops` in them as `phr-fleet`.

## Alternatives considered

- Change only the display name and keep the folder, package, commands and data folder: no reinstall and no data change, but two names for one plugin for as long as it lives.
- Migrate `~/.phr-devops/` to `~/.phr-fleet/` on first start: keeps history, but adds migration code to a production tool for data the team does not need.
- Keep `PHR_DEVOPS_HOME` as a fallback: one more setting to explain and test, for a variable nobody is known to set.

## Consequences

- Each installed copy needs one step: uninstall `phr-devops@phr-devops-plugins`, update the marketplace, install `phr-fleet@phr-devops-plugins`, and enter the plugin options again, including the PAT (options are stored per plugin).
- Anyone who set `PHR_DEVOPS_HOME` must set `PHR_FLEET_HOME`, and the `phr-fleet apply` check that compares the CLI's settings to the plugin options uses the new name.
- The `PHR-Onboarding` pipeline (Phase 7) will use `phr-fleet` and `PHR_FLEET_HOME`.
- Hard rule 5 in `CLAUDE.md` now names `~/.phr-fleet/`.
