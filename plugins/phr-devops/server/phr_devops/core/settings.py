"""Tool settings, read from environment variables.

| Variable          | Required | Meaning                                    |
|-------------------|----------|--------------------------------------------|
| ADO_ORG           | yes      | Azure DevOps organization                  |
| ADO_PROJECT       | yes      | Azure DevOps project                       |
| PHR_TEMPLATE      | yes      | Template release definition (e.g. PHR-ABC) |
| PHR_DEVOPS_HOME   | no       | Runtime data folder (default ~/.phr-devops) |
| ADO_PAT           | for Azure DevOps calls | Personal access token        |
| PHR_WRITE_TARGETS | no       | Comma-separated release definitions apply may write (default PHR-ZZTEST) |

There are no built-in defaults for the organization, project or template: every
user sets them. A value that is empty, blank or starts with "${" counts as unset
(Claude Code passes an unexpanded "${VAR}" through literally when VAR is not
defined). The PAT is never stored on Settings.

Write guard: ``can_write(name)`` is True only for a name in ``write_targets``
(case-insensitive) that is not the template. Every apply checks it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple

PAT_ENV = "ADO_PAT"
REQUIRED_ENV = ("ADO_ORG", "ADO_PROJECT", "PHR_TEMPLATE")
WRITE_TARGETS_ENV = "PHR_WRITE_TARGETS"
DEFAULT_WRITE_TARGETS: Tuple[str, ...] = ("PHR-ZZTEST",)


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
    write_targets: Tuple[str, ...] = DEFAULT_WRITE_TARGETS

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
        kwargs["write_targets"] = _write_targets(_value(env, WRITE_TARGETS_ENV))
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

    def can_write(self, name: Any) -> bool:
        """True when apply may write release definition ``name``: it is listed in
        ``write_targets`` (case-insensitive) and is not the template."""
        if not isinstance(name, str) or not name.strip():
            return False
        upper = name.strip().upper()
        if upper == (self.template or "").strip().upper():
            return False
        return upper in {t.strip().upper() for t in self.write_targets}

    def pat(self, env: Optional[Mapping[str, str]] = None) -> str:
        env = os.environ if env is None else env
        value = _value(env, PAT_ENV)
        if value is None:
            raise ConfigError(f"Environment variable {PAT_ENV} is not set (Azure DevOps PAT).")
        return value


def _write_targets(raw: Optional[str]) -> Tuple[str, ...]:
    """Upper-case, de-duplicated entries of a comma-separated list; blank and
    unexpanded ``${...}`` entries are ignored. Nothing left means the default."""
    out = []
    for part in (raw or "").split(","):
        item = part.strip().upper()
        if item and not item.startswith("${") and item not in out:
            out.append(item)
    return tuple(out) or DEFAULT_WRITE_TARGETS


def _value(env: Mapping[str, str], name: str) -> Optional[str]:
    """The stripped value of ``name``, or None when unset, blank or an unexpanded ``${...}``."""
    value = (env.get(name) or "").strip()
    if not value or value.startswith("${"):
        return None
    return value
