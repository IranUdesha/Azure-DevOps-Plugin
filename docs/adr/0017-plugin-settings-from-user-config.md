# ADR-0017: Take the plugin's settings from Claude Code plugin userConfig

- **Status:** Accepted
- **Date:** 2026-12-05
- **Decision owner:** Senior DevOps Engineer
- **Supersedes:** ADR-0014 in part (how the MCP server gets its settings)

## Context

ADR-0014 made `ADO_ORG`, `ADO_PROJECT` and `PHR_TEMPLATE` required, with no built-in defaults, and had every user set them, and `ADO_PAT`, as user environment variables. In practice that is the hardest part of onboarding. Users have to set four variables by hand, restart Claude Code, and the PAT sits in a plain environment variable that every process can read.

Claude Code plugins can declare `userConfig` options in `plugin.json`. Claude Code asks for them in a dialog when the plugin is enabled, shows each option's default there, stores options marked `sensitive` with its own credentials, and substitutes `${user_config.<key>}` into `.mcp.json`.

## Decision

- `plugin.json` declares four required options:

  | Option | Default | Passed to the server as |
  | --- | --- | --- |
  | `ado_org_url` | `https://dev.azure.com/PeoplesHR` | `ADO_ORG` |
  | `ado_project` | `Production-Customizations` | `ADO_PROJECT` |
  | `phr_template` | `PHR-ABC` | `PHR_TEMPLATE` |
  | `ado_pat` | none; `sensitive` | `ADO_PAT` |

- `.mcp.json` passes `${user_config.<key>}` to the server under the same environment variable names. The MCP server no longer reads the user's own `ADO_*` and `PHR_TEMPLATE` environment variables. `PHR_DEVOPS_HOME` and `PHR_WRITE_TARGETS` are still passed as `${VAR:-}`.
- The defaults live only in `plugin.json`, where the user sees and confirms them in the enable dialog. The Python code keeps no built-in defaults: ADR-0014's rule and its tests stay. An empty value, or one left as an unexpanded `${...}` (including `${user_config.<key>}`), still counts as missing.
- `ADO_ORG` accepts either an organization name or URL: `https://dev.azure.com/<org>[/...]` or `https://<org>.visualstudio.com[/...]`. Anything else is a configuration error that names `ADO_ORG` and does not repeat the input.
- The PAT comes only from `ADO_PAT`, as before. There is no other fallback variable.
- The CLI is unchanged: it reads the same environment variables. The `PHR-Onboarding` pipeline (Phase 7) will set them as pipeline variables.
- A `setup` skill (`/phr-devops:setup`) explains the PAT scopes and how to re-enter values. A read-only `check_connection` tool reports what is missing or wrong.

## Alternatives considered

- Keep the user environment variables (ADR-0014): no dialog and no stored secret, but manual setup and a PAT in plain environment variables.
- Use userConfig but fall back to the environment variables when an option is empty: two sources for the same setting make it unclear which one is in use.
- Built-in defaults in the Python code: rejected again for the reasons in ADR-0014. The dialog's defaults are visible and confirmed by the user.

## Consequences

- New users fill in one dialog. After rotating the PAT, they re-enter it with `claude plugin configure phr-devops@phr-devops-plugins` or `/plugin` → Installed → phr-devops → Configure options, then restart Claude Code.
- Users who set `ADO_*` environment variables for an earlier version must fill in the dialog once. Their variables still work for the CLI.
- The PAT is stored by Claude Code: in the macOS Keychain, elsewhere in `~/.claude/.credentials.json`. Anthropic does not document the Windows behaviour; it is likely the file, so the user profile must be protected.
- ADR-0014 stays accepted for the CLI and for the "no built-in defaults" rule. Its file is not edited; this record supersedes only its delivery of settings to the MCP server.
