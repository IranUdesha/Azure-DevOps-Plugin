"""Tool settings, read from environment variables.

| Variable             | Required | Meaning                                    |
|----------------------|----------|--------------------------------------------|
| ADO_ORG              | yes      | Azure DevOps organization: a name or URL   |
| ADO_PROJECT          | yes      | Azure DevOps project                       |
| PHR_RELEASE_TEMPLATE | yes      | Template release definition (e.g. PHR-ABC) |
| PHR_REPO_TEMPLATE    | yes      | Template repo for repo, CI, policies, groups and permissions (e.g. PHR-ABC) |
| PHR_FLEET_HOME      | no       | Runtime data folder (default ~/.phr-fleet) |
| ADO_PAT              | for Azure DevOps calls | Personal access token        |
| PHR_BATCH_MAX        | no       | Most clients one batch may hold (default 100)  |
| PHR_APPLY_WORKERS    | no       | Clients a batch applies at once, 1-8 (default 4) |
| PHR_MCP_BATCH_MAX    | no       | Most clients a batch run from the MCP server may hold (default 20) |
| PHR_INITIATE_RELEASE | no       | Client-Initiate release definition, run only (default Client-Initiate) |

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

Write rule (ADR-0020): ``can_write(name)`` is True for any client name that is neither the
release template nor the repo template. There is no allowlist: every apply instead needs
the user to type the plan (or batch) id and the number of clients it changes
(``core.guard.check_confirm``). The old PHR_WRITE_TARGETS variable is ignored; when it is
set, ``Settings.notices`` says so. An empty batch setting (or an empty
PHR_INITIATE_RELEASE) means its default (the plugin's userConfig may pass an empty string).
PHR_INITIATE_RELEASE names the Client-Initiate release definition; the plugin only runs it,
never writes it (``core.runguard``). It may not name a client's or a template's definition
(``initiate_release_problem``): a value like ``PHR-RIL`` (or ``ril`` naming a template) would
let a ``run_initiate`` step start that client's release, so Settings refuses it (ConfigError)
and ``core.runguard.guard_run`` refuses it again at apply.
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
WRITE_TARGETS_ENV = "PHR_WRITE_TARGETS"   # retired (ADR-0020): only used to detect a stale setting
WRITE_TARGETS_NOTICE = ("PHR_WRITE_TARGETS is no longer used (ADR-0020): every apply asks for "
                        "the plan id and the number of clients")
# Old name -> new name. The old variable is never read; when only the old one is
# set, the missing-variable error says it was renamed (ADR-0018).
RENAMED_ENV = {"PHR_TEMPLATE": "PHR_RELEASE_TEMPLATE"}
DEFAULT_BATCH_MAX = 100
DEFAULT_APPLY_WORKERS = 4
MAX_APPLY_WORKERS = 8
DEFAULT_MCP_BATCH_MAX = 20
DEFAULT_INITIATE_RELEASE = "Client-Initiate"

# Azure DevOps organization names: letters, digits and hyphens, starting and ending
# with a letter or digit, at most 50 characters.
ORG_NAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,48}[A-Za-z0-9])?$")
ORG_ERROR = ("ADO_ORG is not a valid Azure DevOps organization: give the organization "
             "name or its URL, https://dev.azure.com/<org> or https://<org>.visualstudio.com.")


class ConfigError(Exception):
    pass


def _default_home() -> Path:
    return Path.home() / ".phr-fleet"


@dataclass
class Settings:
    org: str
    project: str
    release_template: str
    repo_template: str
    home: Path = field(default_factory=_default_home)
    batch_max: int = DEFAULT_BATCH_MAX
    apply_workers: int = DEFAULT_APPLY_WORKERS
    mcp_batch_max: int = DEFAULT_MCP_BATCH_MAX
    initiate_release: str = DEFAULT_INITIATE_RELEASE
    notices: Tuple[str, ...] = ()

    def __post_init__(self) -> None:
        problem = initiate_release_problem(self)
        if problem:
            raise ConfigError(problem)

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
                "In Claude Code, fill in the plugin options (see /phr-fleet:setup) and "
                "restart Claude Code; for the CLI, set them as environment variables.")
        raw_home = _value(env, "PHR_FLEET_HOME")
        kwargs = {}
        if raw_home:
            kwargs["home"] = Path(raw_home).expanduser().resolve()
        kwargs["batch_max"] = _positive_int(env, "PHR_BATCH_MAX", DEFAULT_BATCH_MAX)
        kwargs["apply_workers"] = _positive_int(env, "PHR_APPLY_WORKERS", DEFAULT_APPLY_WORKERS,
                                                maximum=MAX_APPLY_WORKERS)
        kwargs["mcp_batch_max"] = _positive_int(env, "PHR_MCP_BATCH_MAX", DEFAULT_MCP_BATCH_MAX)
        kwargs["initiate_release"] = _value(env, "PHR_INITIATE_RELEASE") or DEFAULT_INITIATE_RELEASE
        if _value(env, WRITE_TARGETS_ENV) is not None:
            kwargs["notices"] = (WRITE_TARGETS_NOTICE,)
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

    @property
    def batches_dir(self) -> Path:
        return self.home / "batches"

    def can_write(self, name: Any) -> bool:
        """True when apply may write client ``name``: any client name that is neither the
        release template nor the repo template (ADR-0020). Names are compared in canonical
        form (``abc``, ``PHR-abc`` and ``PHR-ABC`` are the same client)."""
        return _canon(name) is not None and not self.is_template(name)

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


def initiate_release_problem(settings: "Settings") -> Optional[str]:
    """Why ``settings.initiate_release`` may not be used, or None when it may. Refused: a
    client name in the ``PHR-<CODE>`` form (any case: a client's own release definition) and
    either template (compared in canonical form, so ``abc`` names ``PHR-ABC`` too). A bare
    name such as ``Client-Initiate`` is accepted, although ``client_name`` would also read it
    as a code: only the ``PHR-`` form names a client's definition."""
    value = settings.initiate_release
    if not isinstance(value, str) or not value.strip():
        return "PHR_INITIATE_RELEASE is empty: give the Client-Initiate release definition's name"
    raw = value.strip()
    names_client = False
    if raw.upper().startswith("PHR-"):
        try:
            client_name(raw)
            names_client = True
        except ValueError:
            pass
    if names_client or settings.is_template(raw):
        return (f"PHR_INITIATE_RELEASE {raw!r} names a client's or a template's release definition, "
                "not Client-Initiate: set it to the Client-Initiate release definition's name")
    return None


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


def _positive_int(env: Mapping[str, str], name: str, default: int, maximum: Optional[int] = None) -> int:
    """``name`` as an integer from 1 (to ``maximum``); unset or blank gives ``default``.
    Anything else raises ValueError naming the variable (never the value)."""
    raw = _value(env, name)
    if raw is None:
        return default
    limit = f"a whole number from 1 to {maximum}" if maximum else "a positive whole number"
    try:
        number = int(raw)
    except ValueError:
        raise ValueError(f"{name} must be {limit}") from None
    if number < 1 or (maximum is not None and number > maximum):
        raise ValueError(f"{name} must be {limit}")
    return number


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
