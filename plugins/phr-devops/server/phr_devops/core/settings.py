"""Tool settings."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

import yaml


class ConfigError(Exception):
    pass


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
