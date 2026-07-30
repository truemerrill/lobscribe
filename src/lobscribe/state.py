"""Small JSON state file under the project's state directory.

Holds two kinds of thing: where a run got to (so `run --resume` can continue),
and identifiers assigned by publish targets (so republishing updates the same
Outline document instead of creating a duplicate).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def update(path: Path, **values: Any) -> dict[str, Any]:
    data = load(path)
    data.update(values)
    save(path, data)
    return data


def target_state(path: Path, target: str) -> dict[str, Any]:
    data = load(path)
    targets = data.get("targets", {})
    entry = targets.get(target, {}) if isinstance(targets, dict) else {}
    return entry if isinstance(entry, dict) else {}


def save_target_state(path: Path, target: str, values: dict[str, Any]) -> None:
    data = load(path)
    targets = data.get("targets")
    if not isinstance(targets, dict):
        targets = {}
    entry = targets.get(target)
    if not isinstance(entry, dict):
        entry = {}
    entry.update(values)
    targets[target] = entry
    data["targets"] = targets
    save(path, data)
