"""Save every definition before it is overwritten so it can be rolled back."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List


def save(backup_dir: Path, definition: Dict[str, Any]) -> Path:
    folder = Path(backup_dir) / definition["name"]
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = folder / f"{stamp}_rev{definition.get('revision', 0)}.json"
    path.write_text(json.dumps(definition, indent=2), encoding="utf-8")
    return path


def list_backups(backup_dir: Path, name: str) -> List[Path]:
    folder = Path(backup_dir) / name
    return sorted(folder.glob("*.json")) if folder.exists() else []


def load(path: Path) -> Dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))
