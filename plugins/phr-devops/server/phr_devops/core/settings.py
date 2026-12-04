"""Tool settings, read from environment variables.

| Variable          | Required | Meaning                                    |
|-------------------|----------|--------------------------------------------|
| ADO_ORG           | yes      | Azure DevOps organization                  |
| ADO_PROJECT       | yes      | Azure DevOps project                       |
| PHR_TEMPLATE      | yes      | Template release definition (e.g. PHR-ABC) |
| PHR_DEVOPS_HOME   | no       | Runtime data folder (default ~/.phr-devops) |
| ADO_PAT           | for Azure DevOps calls | Personal access token        |

There are no built-in defaults for the organization, project or template: every
user sets them. A value that is empty, blank or starts with "${" counts as unset
(Claude Code passes an unexpanded "${VAR}" through literally when VAR is not
defined). The PAT is never stored on Settings.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

PAT_ENV = "ADO_PAT"
REQUIRED_ENV = ("ADO_ORG", "ADO_PROJECT", "PHR_TEMPLATE")


class ConfigError(Exception):
    pass


def _default_home() -> Path:
    return Path.home() / ".phr-devops"


@dataclass
class Settings:
    org: str
    project: str
    template: str
    home: Path = field(default_factory=_default_home)

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Settings":
        """Read the settings; raise ConfigError naming every missing required variable."""
        env = os.environ if env is None else env
        values = {name: _value(env, name) for name in REQUIRED_ENV}
        missing = [name for name, value in values.items() if value is None]
        if missing:
            raise ConfigError(
                f"Missing required environment variable(s): {', '.join(missing)}. "
                "Set them as user environment variables, then restart Claude Code "
                "(or open a new terminal for the CLI).")
        raw_home = _value(env, "PHR_DEVOPS_HOME")
        kwargs = {}
        if raw_home:
            kwargs["home"] = Path(raw_home).expanduser().resolve()
        return cls(
            org=values["ADO_ORG"],
            project=values["ADO_PROJECT"],
            template=values["PHR_TEMPLATE"],
            **kwargs,
        )

    @property
    def backup_dir(self) -> Path:
        return self.home / "backups"

    @property
    def plans_dir(self) -> Path:
        return self.home / "plans"

    @property
    def audit_dir(self) -> Path:
        return self.home / "audit"

    def pat(self, env: Optional[Mapping[str, str]] = None) -> str:
        env = os.environ if env is None else env
        value = _value(env, PAT_ENV)
        if value is None:
            raise ConfigError(f"Environment variable {PAT_ENV} is not set (Azure DevOps PAT).")
        return value


def _value(env: Mapping[str, str], name: str) -> Optional[str]:
    """The stripped value of ``name``, or None when unset, blank or an unexpanded ``${...}``."""
    value = (env.get(name) or "").strip()
    if not value or value.startswith("${"):
        return None
    return value
