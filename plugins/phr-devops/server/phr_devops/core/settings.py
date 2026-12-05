"""Tool settings, read from environment variables.

| Variable             | Required | Meaning                                    |
|----------------------|----------|--------------------------------------------|
| ADO_ORG              | yes      | Azure DevOps organization: a name or URL   |
| ADO_PROJECT          | yes      | Azure DevOps project                       |
| PHR_RELEASE_TEMPLATE | yes      | Template release definition (e.g. PHR-ABC) |
| PHR_REPO_TEMPLATE    | yes      | Template repo for repo, CI, policies, groups and permissions (e.g. PHR-ABC) |
| PHR_DEVOPS_HOME      | no       | Runtime data folder (default ~/.phr-devops) |
| ADO_PAT              | for Azure DevOps calls | Personal access token        |
| PHR_WRITE_TARGETS    | no       | Comma-separated client names apply may write (default PHR-ZZTEST) |

``Settings.release_template`` holds PHR_RELEASE_TEMPLATE; ``Settings.repo_template`` holds
PHR_REPO_TEMPLATE. The release setting's old name is never read (see RENAMED_ENV).

There are no built-in defaults for the organization, project or templates: every
user sets them. A value that is empty, blank or starts with "${" counts as unset
(Claude Code passes an unexpanded "${VAR}" through literally when VAR is not
defined). The PAT is never stored on Settings.

ADO_ORG may be an organization name (``PeoplesHR``) or URL
(``https://dev.azure.com/PeoplesHR[/...]`` or ``https://PeoplesHR.visualstudio.com[/...]``);
``Settings.org`` always holds the bare name. In Claude Code the plugin's userConfig
supplies these values through ``.mcp.json`` (ADR-0017); the CLI reads them from the
environment.

Write guard: ``can_write(name)`` is True only for a name in ``write_targets``
(case-insensitive) that is neither the release template nor the repo template.
Every apply checks it (``core.guard``).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple
from urllib.parse import unquote, urlsplit

from .naming import client_name

PAT_ENV = "ADO_PAT"
REQUIRED_ENV = ("ADO_ORG", "ADO_PROJECT", "PHR_RELEASE_TEMPLATE", "PHR_REPO_TEMPLATE")
WRITE_TARGETS_ENV = "PHR_WRITE_TARGETS"
# Old name -> new name. The old variable is never read; when only the old one is
# set, the missing-variable error says it was renamed (ADR-0018).
RENAMED_ENV = {"PHR_TEMPLATE": "PHR_RELEASE_TEMPLATE"}
DEFAULT_WRITE_TARGETS: Tuple[str, ...] = ("PHR-ZZTEST",)

# Azure DevOps organization names: letters, digits and hyphens, starting and ending
# with a letter or digit, at most 50 characters.
ORG_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,48}[A-Za-z0-9])?$")
ORG_ERROR = ("ADO_ORG is not a valid Azure DevOps organization: give the organization "
             "name or its URL, https://dev.azure.com/<org> or https://<org>.visualstudio.com.")


class ConfigError(Exception):
    pass


def _default_home() -> Path:
    return Path.home() / ".phr-devops"


@dataclass
class Settings:
    org: str
    project: str
    release_template: str
    repo_template: str
    home: Path = field(default_factory=_default_home)
    write_targets: Tuple[str, ...] = DEFAULT_WRITE_TARGETS

    @classmethod
    def from_env(cls, env: Optional[Mapping[str, str]] = None) -> "Settings":
        """Read the settings; raise ConfigError naming every missing required variable."""
        env = os.environ if env is None else env
        values = {name: _value(env, name) for name in REQUIRED_ENV}
        missing = [name for name, value in values.items() if value is None]
        if missing:
            renamed = "".join(f"{old} was renamed to {new}. " for old, new in RENAMED_ENV.items()
                              if new in missing and _value(env, old) is not None)
            raise ConfigError(
                f"Missing required environment variable(s): {', '.join(missing)}. {renamed}"
                "In Claude Code, fill in the plugin options (see /phr-devops:setup) and "
                "restart Claude Code; for the CLI, set them as environment variables.")
        raw_home = _value(env, "PHR_DEVOPS_HOME")
        kwargs = {}
        if raw_home:
            kwargs["home"] = Path(raw_home).expanduser().resolve()
        kwargs["write_targets"] = _write_targets(_value(env, WRITE_TARGETS_ENV))
        return cls(
            org=parse_org(values["ADO_ORG"]),
            project=values["ADO_PROJECT"],
            release_template=values["PHR_RELEASE_TEMPLATE"],
            repo_template=values["PHR_REPO_TEMPLATE"],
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
        """True when apply may write client ``name``: it is listed in ``write_targets``
        and is neither the release template nor the repo template. Names are compared
        in canonical form (``abc``, ``PHR-abc`` and ``PHR-ABC`` are the same client)."""
        key = _canon(name)
        if key is None or self.is_template(name):
            return False
        return key in {_canon(t) for t in self.write_targets}

    def is_template(self, name: Any) -> bool:
        """True when ``name`` is the release template or the repo template, compared in
        canonical form so a template set as a code (``ABC``) still protects ``PHR-ABC``."""
        key = _canon(name)
        if key is None:
            return False
        return key in {_canon(self.release_template), _canon(self.repo_template)} - {None}

    def pat(self, env: Optional[Mapping[str, str]] = None) -> str:
        env = os.environ if env is None else env
        value = _value(env, PAT_ENV)
        if value is None:
            raise ConfigError(f"Environment variable {PAT_ENV} is not set (Azure DevOps PAT).")
        return value


def parse_org(value: str) -> str:
    """The organization name from a name or an Azure DevOps organization URL.

    Accepts ``PeoplesHR``, ``https://dev.azure.com/PeoplesHR[/...]`` and
    ``https://PeoplesHR.visualstudio.com[/...]`` (scheme and host in any case,
    trailing slashes allowed). Anything else raises ConfigError naming ADO_ORG;
    the message never repeats the input.
    """
    value = (value or "").strip()
    if ORG_NAME_RE.match(value):
        return value
    if len(value) > 300 or "://" not in value:
        raise ConfigError(ORG_ERROR)
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ConfigError(ORG_ERROR) from None
    host = (parts.hostname or "").lower()
    if (parts.scheme.lower() != "https" or port is not None or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment):
        raise ConfigError(ORG_ERROR)
    name = ""
    if host == "dev.azure.com":
        segments = [p for p in parts.path.split("/") if p]
        name = unquote(segments[0]) if segments else ""
    elif host.endswith(".visualstudio.com") and host.count(".") == 2:
        # urlsplit lower-cases hostname; keep the org's case from netloc.
        name = parts.netloc.split(".", 1)[0]
    if not ORG_NAME_RE.match(name):
        raise ConfigError(ORG_ERROR)
    return name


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


def _canon(name: Any) -> Optional[str]:
    """Canonical client name (``PHR-RIL``) for comparisons, or the stripped upper-case
    value when it is not a valid client name; None for empty or non-string values."""
    if not isinstance(name, str) or not name.strip():
        return None
    try:
        return client_name(name)
    except ValueError:
        return name.strip().upper()
