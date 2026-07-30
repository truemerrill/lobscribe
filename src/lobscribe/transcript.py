"""Run logging: a human-readable transcript plus a machine-readable per-round record.

The transcript is what you read after an overnight run; the per-round JSON is what
you diff when you want to know exactly what a role was told and what it produced.
"""

from __future__ import annotations

import datetime as _dt
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .config import Config
from .lint import LintReport


def _timestamp() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class Transcript:
    """Append-only run log, mirrored to the terminal."""

    def __init__(self, config: Config, echo: Callable[[str], None] | None = None) -> None:
        self.config = config
        self.path = config.project.transcript
        self.rounds_dir = config.project.rounds_dir
        self._echo = echo or (lambda _msg: None)

    # ------------------------------------------------------------------ output

    def _write(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(text.rstrip("\n") + "\n")

    def start(self, *, resume: bool = False) -> None:
        self.rounds_dir.mkdir(parents=True, exist_ok=True)
        if not resume:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text("", encoding="utf-8")
        verb = "resumed" if resume else "started"
        self._write(f"\n# lobscribe run {verb} {_timestamp()}\n")
        self.echo(f"transcript: {self._rel(self.path)}")

    def _rel(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.config.root))
        except ValueError:
            return str(path)

    def echo(self, message: str) -> None:
        self._echo(message)

    def heading(self, text: str) -> None:
        self._write(f"\n## {text}\n")
        self.echo(f"\n=== {text} ===")

    def note(self, text: str) -> None:
        self._write(text)
        self.echo(text)

    def quiet_note(self, text: str) -> None:
        """Record in the transcript without printing to the terminal."""
        self._write(text)

    def block(self, title: str, body: str) -> None:
        self._write(f"\n**{title}**\n\n{body}\n")

    def role_output(self, role: str, text: str) -> None:
        self._write(f"\n**{role} said:**\n\n{text}\n")

    def lint(self, report: LintReport, *, label: str = "lint") -> None:
        # The file gets plain text; only the terminal gets escape codes.
        self._write(f"\n**{label}**\n\n```\n{report.render()}\n```\n")
        self.echo(report.render(color=True))

    # ------------------------------------------------------------------ records

    def save_round(self, round_no: int, phase: str, payload: dict[str, Any]) -> Path:
        self.rounds_dir.mkdir(parents=True, exist_ok=True)
        path = self.rounds_dir / f"{round_no:03d}-{phase}.json"
        record = {"round": round_no, "phase": phase, "at": _timestamp(), **payload}
        path.write_text(json.dumps(record, indent=2, default=str) + "\n", encoding="utf-8")
        return path
