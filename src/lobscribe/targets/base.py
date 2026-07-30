"""Publish-target protocol.

A target turns the validated draft into a final artifact. Targets receive the raw
draft — markers included — because what to do with the markers differs: Markdown
strips them, LaTeX reads the roles to decide which section becomes an `abstract`
environment and which becomes a bibliography.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import Config
from ..errors import PublishError

HEADING_RE = re.compile(r"^#{1,6}\s+(?P<title>.+?)\s*$", re.M)


@dataclass
class PublishResult:
    target: str
    artifact: str
    detail: str = ""
    steps: list[str] = field(default_factory=list)

    def render(self) -> str:
        lines = [f"  {step}" for step in self.steps]
        lines.append(f"  → {self.artifact}")
        if self.detail:
            lines.append(f"  {self.detail}")
        return "\n".join(lines)


class Target(ABC):
    name = "target"

    def __init__(self, config: Config, options: dict[str, Any]) -> None:
        self.config = config
        self.options = options

    # ------------------------------------------------------------------ helpers

    def option(self, key: str, default: Any = None) -> Any:
        return self.options.get(key, default)

    def required(self, key: str) -> Any:
        if key not in self.options:
            raise PublishError(
                f"[targets.{self.name}] is missing required key `{key}` "
                f"in {self.config.path.name}"
            )
        return self.options[key]

    def resolve(self, value: str) -> Path:
        """Resolve a configured path, expanding {name} to the project name."""
        expanded = value.format(name=self.config.project.name)
        path = Path(expanded)
        return path if path.is_absolute() else self.config.root / path

    def document_title(self, draft: str) -> str:
        configured = self.option("title")
        if configured:
            return str(configured)
        match = HEADING_RE.search(draft)
        if match:
            return match.group("title")
        return self.config.project.name

    # -------------------------------------------------------------------- hooks

    @abstractmethod
    def publish(self, draft: str, *, dry_run: bool = False) -> PublishResult:
        """Produce the artifact. With dry_run, do everything except the side effect."""
