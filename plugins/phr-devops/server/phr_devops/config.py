"""Tool settings and per-client YAML configuration."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Union

import yaml


class ConfigError(Exception):
    pass


# Variable names that look like credentials. They must be declared under `secrets:`,
# never given a plain-text value in YAML.
SECRET_NAME_HINT = re.compile(r"(_pw|pwd|password|passwd|secret|token|api_?key)$", re.I)
CLIENT_NAME_RE = re.compile(r"^PHR-[A-Za-z0-9][A-Za-z0-9-]*$")


@dataclass
class Settings:
    org: str = "PeoplesHR"
    project: str = "Production-Customizations"
    template: str = "PHR-ABC"
    clients_dir: Path = Path("clients")
    backup_dir: Path = Path("backups")
    pat_env: str = "ADO_PAT"

    @classmethod
    def load(cls, path: Optional[Path] = None) -> "Settings":
        p = Path(path) if path else Path("phr-release.yaml")
        data = {}
        if p.exists():
            data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        unknown = set(data) - set(cls.__dataclass_fields__)
        if unknown:
            raise ConfigError(f"{p}: unknown settings {sorted(unknown)}")
        s = cls(**data)
        s.clients_dir = Path(s.clients_dir)
        s.backup_dir = Path(s.backup_dir)
        return s

    def pat(self) -> str:
        value = os.environ.get(self.pat_env)
        if not value:
            raise ConfigError(f"Environment variable {self.pat_env} is not set (Azure DevOps PAT).")
        return value


@dataclass
class StageApprovals:
    pre: Optional[List[str]] = None   # None = not managed by config; [] = automated
    post: Optional[List[str]] = None
    mode: str = "all"                 # all | any


@dataclass
class ClientConfig:
    name: str
    source: Path
    ci_definition: str = ""
    path: Optional[str] = None
    deployment_group: Optional[Union[int, str]] = None
    trigger_branch: Optional[str] = None
    variables: Dict[str, str] = field(default_factory=dict)
    secrets: List[str] = field(default_factory=list)
    approvals: Dict[str, StageApprovals] = field(default_factory=dict)
    variable_groups: Dict[str, List[int]] = field(default_factory=dict)

    @property
    def env_prefix(self) -> str:
        code = self.name[4:] if self.name.upper().startswith("PHR-") else self.name
        return "PHR_" + re.sub(r"[^A-Za-z0-9]", "_", code).upper()

    def secret_env_name(self, var: str) -> str:
        """PHR-HNBA-UAT + db_user_pw -> PHR_HNBA_UAT_DB_USER_PW"""
        return f"{self.env_prefix}_{re.sub(r'[^A-Za-z0-9]', '_', var).upper()}"

    def secret_value(self, var: str) -> Optional[str]:
        return os.environ.get(self.secret_env_name(var))


_ALLOWED_KEYS = {
    "name", "ci_definition", "path", "deployment_group", "trigger",
    "variables", "secrets", "approvals", "variable_groups",
}


def load_client(path: Union[str, Path]) -> ClientConfig:
    p = Path(path)
    raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{p}: top level must be a mapping")
    unknown = set(raw) - _ALLOWED_KEYS
    if unknown:
        raise ConfigError(f"{p}: unknown keys {sorted(unknown)} (typo?)")

    name = str(raw.get("name") or "").strip()
    if not CLIENT_NAME_RE.match(name):
        raise ConfigError(f"{p}: 'name' must look like PHR-<CLIENTCODE>, got {name!r}")

    variables = {str(k): "" if v is None else str(v) for k, v in (raw.get("variables") or {}).items()}
    secrets = [str(s) for s in (raw.get("secrets") or [])]

    both = set(variables) & set(secrets)
    if both:
        raise ConfigError(f"{p}: {sorted(both)} listed in both variables and secrets; "
                          "secret values come only from environment variables")
    looks_secret = [k for k in variables if SECRET_NAME_HINT.search(k)]
    if looks_secret:
        raise ConfigError(f"{p}: {looks_secret} look like credentials. Move them to 'secrets:' "
                          "and supply the value through environment variables.")

    trigger = raw.get("trigger") or {}
    approvals: Dict[str, StageApprovals] = {}
    for stage, a in (raw.get("approvals") or {}).items():
        a = a or {}
        mode = str(a.get("mode", "all")).lower()
        if mode not in ("all", "any"):
            raise ConfigError(f"{p}: approvals.{stage}.mode must be 'all' or 'any'")
        approvals[str(stage)] = StageApprovals(
            pre=None if "pre" not in a else [str(x) for x in (a.get("pre") or [])],
            post=None if "post" not in a else [str(x) for x in (a.get("post") or [])],
            mode=mode,
        )

    vgroups = {str(k): [int(x) for x in (v or [])] for k, v in (raw.get("variable_groups") or {}).items()}

    dg = raw.get("deployment_group")
    return ClientConfig(
        name=name,
        source=p,
        ci_definition=str(raw.get("ci_definition") or name),
        path=raw.get("path"),
        deployment_group=dg,
        trigger_branch=trigger.get("branch"),
        variables=variables,
        secrets=secrets,
        approvals=approvals,
        variable_groups=vgroups,
    )


def client_files(settings: Settings) -> List[Path]:
    """All client YAMLs, skipping files that start with '_' (examples/disabled)."""
    if not settings.clients_dir.exists():
        return []
    return sorted(p for p in settings.clients_dir.glob("*.y*ml") if not p.name.startswith("_"))
