"""A live status line for the terminal while a role is working.

A phase routinely runs for minutes with nothing on screen, which is
indistinguishable from a hang. This shows what the role is actually doing —
which tool, against which file — rather than a bare spinner, because "still
alive" is much less useful than "reading latex.py".

Two properties matter:

* **It never writes to the transcript.** Everything here is ephemeral terminal
  decoration; the durable record is `log.md` and the per-round JSON.
* **It degrades to nothing on a pipe.** Carriage-return redraws in a log file are
  unreadable, so without a TTY the animation is replaced by a plain line per
  distinct activity — enough to follow a run in CI without the noise.
"""

from __future__ import annotations

import itertools
import re
import shutil
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from typing import TextIO

FRAMES = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
REDRAW_SECONDS = 0.12
MIN_WIDTH = 40
MAX_ACTIVITY = 60

# Escape sequences a tool argument might contain: CSI (colour, cursor moves) and
# OSC (window title), plus bare two-character escapes.
ANSI_RE = re.compile(
    r"\x1b(?:\[[0-9;?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)


def sanitize(text: str, limit: int = MAX_ACTIVITY) -> str:
    """Flatten arbitrary text into something safe for an in-place status line.

    Everything shown here comes from a model's tool call, so it can contain
    anything: a heredoc full of newlines, a `tput` escape, a tab-indented script.
    A newline breaks the redraw outright — the carriage return only returns to the
    start of the *last* line, so each frame lands on a new row and the erase
    clears the wrong one. Escape codes are worse: they can move the cursor or
    leave the terminal in a changed state.

    So this is applied at the sink rather than at each call site: no caller can
    corrupt the display regardless of what it passes.
    """
    if not text:
        return ""
    text = ANSI_RE.sub("", str(text))
    # Anything still in the control category becomes a space, including the
    # newlines, carriage returns and tabs that break an in-place redraw.
    text = "".join(
        " " if (ch in "\r\n\t" or unicodedata.category(ch) in ("Cc", "Cf", "Zl", "Zp"))
        else ch
        for ch in text
    )
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def format_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m{rest:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


def format_tokens(count: int) -> str:
    if count >= 1_000_000:
        return f"{count / 1_000_000:.1f}M tok"
    if count >= 1_000:
        return f"{count // 1000}k tok"
    return f"{count} tok"


@dataclass
class StatusLine:
    """An in-place status line, or plain lines when there is no terminal."""

    label: str
    stream: TextIO = field(default_factory=lambda: sys.stderr)
    enabled: bool | None = None

    _activity: str = ""
    _tokens: int = 0
    _started: float = 0.0
    _thread: threading.Thread | None = None
    _stop: threading.Event = field(default_factory=threading.Event)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _width: int = 0
    _last_plain: str = ""

    def __post_init__(self) -> None:
        self.label = sanitize(self.label, limit=24)
        if self.enabled is None:
            self.enabled = bool(getattr(self.stream, "isatty", lambda: False)())

    # ------------------------------------------------------------------ control

    def __enter__(self) -> StatusLine:
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.stop()
        return False

    def start(self) -> None:
        self._started = time.monotonic()
        self._stop.clear()
        if not self.enabled:
            return
        self._thread = threading.Thread(target=self._spin, daemon=True)
        self._thread.start()

    def stop(self, final: str | None = None) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
            self._thread = None
        if self.enabled:
            self._erase()
        if final:
            self.stream.write(final.rstrip("\n") + "\n")
            self.stream.flush()

    @property
    def elapsed(self) -> float:
        return time.monotonic() - self._started if self._started else 0.0

    # ------------------------------------------------------------------ updates

    def activity(self, text: str) -> None:
        # Sanitised here rather than at the call site: this is the only place that
        # writes an in-place line, so guarding it once covers every caller.
        text = sanitize(text)
        with self._lock:
            self._activity = text
        if not self.enabled and text and text != self._last_plain:
            # No terminal: one plain line per distinct activity, no redraws.
            self._last_plain = text
            self.stream.write(f"    [{format_duration(self.elapsed)}] {text}\n")
            self.stream.flush()

    def tokens(self, count: int) -> None:
        with self._lock:
            self._tokens = max(self._tokens, count)

    # ------------------------------------------------------------------ drawing

    def _compose(self, frame: str) -> str:
        with self._lock:
            activity, tokens = self._activity, self._tokens
        parts = [f"{frame} {self.label}"]
        if activity:
            parts.append(activity)
        parts.append(format_duration(self.elapsed))
        if tokens:
            parts.append(format_tokens(tokens))
        line = "  " + " · ".join(parts)

        width = shutil.get_terminal_size((100, 24)).columns
        if width >= MIN_WIDTH and len(line) > width - 1:
            line = line[: width - 2] + "…"
        return line

    def _erase(self) -> None:
        if self._width:
            self.stream.write("\r" + " " * self._width + "\r")
            self.stream.flush()
            self._width = 0

    def _spin(self) -> None:
        for frame in itertools.cycle(FRAMES):
            if self._stop.is_set():
                return
            line = self._compose(frame)
            padding = max(0, self._width - len(line))
            self.stream.write("\r" + line + " " * padding)
            self.stream.flush()
            self._width = len(line)
            if self._stop.wait(REDRAW_SECONDS):
                return


def _tail(value: object, limit: int = 44) -> str:
    """Keep the end — for paths, where the filename is the informative part."""
    text = sanitize(value if isinstance(value, str) else str(value), limit=10_000)
    return text if len(text) <= limit else "…" + text[-(limit - 1) :]


def _head(value: object, limit: int = 44) -> str:
    """Keep the start — for commands, where the verb is the informative part."""
    text = sanitize(value if isinstance(value, str) else str(value), limit=10_000)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def describe_tool(name: str, tool_input: dict) -> str:
    """A short, human-readable "what is it doing" for a tool call.

    Which end to keep depends on the argument: a path is identified by its tail,
    a command by its head. Falls back to the bare tool name rather than guessing
    at unknown schemas.
    """
    name = sanitize(name, limit=24)
    if not isinstance(tool_input, dict):
        return name

    for key in ("file_path", "path", "notebook_path"):
        if tool_input.get(key):
            return f"{name} {_tail(tool_input[key])}"
    if tool_input.get("pattern"):
        target = tool_input.get("path") or ""
        suffix = f" in {_tail(target, 24)}" if target else ""
        return f"{name} /{_head(tool_input['pattern'], 30)}/{suffix}"
    if tool_input.get("command"):
        return f"{name} {_head(tool_input['command'], 44)}"
    if tool_input.get("description"):
        return f"{name}: {_head(tool_input['description'], 44)}"
    return name
