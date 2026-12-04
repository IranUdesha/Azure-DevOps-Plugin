"""Tool settings, read from environment variables.

| Variable          | Default                      |
|-------------------|------------------------------|
| ADO_ORG           | PeoplesHR                    |
| ADO_PROJECT       | Production-Customizations    |
| PHR_TEMPLATE      | PHR-ABC                      |
| PHR_DEVOPS_HOME   | ~/.phr-devops                |
| ADO_PAT           | (none; needed only for Azure DevOps calls) |

An empty variable counts as unset. The PAT is never stored on Settings.
A PAT that starts with "${" also counts as unset: Claude Code passes an unexpanded
"${ADO_PAT}" through literally when the variable is not defined.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping, Optional

PAT_ENV = "ADO_PAT"


class ConfigError(Exception):
    pass


def _default_home() -> Path:
    return Path.home() / ".phr-devops"


@dataclass
class Settings:
    org: str = "PeoplesHR"
    project: str = "Production-Customizations"
    template: str = "PHR-ABC"
    home: Path = field(default_factory=_default_home)

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Settings":
        env = os.environ if env is None else env

        def get(name: str, default: str) -> str:
            return env.get(name) or default

        raw_home = env.get("PHR_DEVOPS_HOME")
        kwargs = {}
        if raw_home:
            kwargs["home"] = Path(raw_home).expanduser().resolve()
        return cls(
            org=get("ADO_ORG", "PeoplesHR"),
            project=get("ADO_PROJECT", "Production-Customizations"),
            template=get("PHR_TEMPLATE", "PHR-ABC"),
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
        value = env.get(PAT_ENV)
        if not value or value.startswith("${"):
            raise ConfigError(f"Environment variable {PAT_ENV} is not set (Azure DevOps PAT).")
        return value
