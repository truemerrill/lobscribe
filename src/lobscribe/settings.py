"""Read and write `lobscribe.toml` by dotted path, without destroying it.

`lobscribe.toml` is heavily commented and those comments are the documentation,
so writes go through tomlkit rather than a load-and-dump round trip that would
silently delete them.

Values are typed by TOML itself: the right-hand side is parsed as a TOML value,
so `6` is an integer, `true` a boolean, `"6"` a string and `["a","b"]` an array,
with no coercion rules of lobscribe's own invention. Anything that is not valid
TOML falls back to a bare string, so `converter builtin` does the obvious thing
without quoting.
"""

from __future__ import annotations

import difflib
import re
import tomllib
from pathlib import Path
from typing import Any

import tomlkit

from .errors import ConfigError

INDEX_RE = re.compile(r"^(?P<name>[^\[\]]+)\[(?P<index>\d+)\]$")

# Settable paths. `*` matches one path segment; these mirror config.py, which is
# the authority on what actually has an effect.
KNOWN_PATHS = (
    "project.name", "project.draft", "project.scratch", "project.transcript",
    "project.state_dir", "project.protected", "project.steering",
    "loop.max_rounds", "loop.approve_token", "loop.gate_approval_on_lint",
    "loop.reviewer", "loop.writer",
    "roles.*.prompt", "roles.*.tools", "roles.*.writable", "roles.*.budget_usd",
    "roles.*.model",
    "agents.*.name", "agents.*.definition", "agents.*.tools", "agents.*.writable",
    "agents.*.description",
    "assets.command", "assets.env.*", "assets.run_before_first_round",
    "sandbox.enabled", "sandbox.network", "sandbox.fail_if_unavailable",
    "deny.tools", "deny.bash",
    "spec.kind", "spec.citation_style", "spec.max_words", "spec.check_equations",
    "spec.require_figure_references", "spec.require_figure_captions",
    "spec.require_figure_files", "spec.require_equation_references",
    "spec.forbidden_phrases", "spec.forbidden_section_titles",
    "spec.conventions.*", "spec.conventions.*.pattern", "spec.conventions.*.example",
    "targets.*.*",
)


def split_path(path: str) -> list[str | int]:
    """`roles.editor.tools` or `agents[0].name` into addressable steps."""
    if not path.strip():
        raise ConfigError("expected a setting name, e.g. loop.max_rounds")
    steps: list[str | int] = []
    for raw in path.split("."):
        match = INDEX_RE.match(raw.strip())
        if match:
            steps.append(match.group("name"))
            steps.append(int(match.group("index")))
        else:
            steps.append(raw.strip())
    return steps


def is_known(path: str) -> bool:
    """Does this path match something config.py actually reads?"""
    parts = [p for p in re.split(r"\.|\[\d+\]", path) if p]
    for pattern in KNOWN_PATHS:
        expected = pattern.split(".")
        if len(expected) != len(parts):
            continue
        if all(e == "*" or e == p for e, p in zip(expected, parts)):
            return True
    return False


def suggest(path: str) -> str | None:
    """The closest known path, for a typo."""
    parts = [p for p in re.split(r"\.|\[\d+\]", path) if p]
    concrete = [p for p in KNOWN_PATHS if "*" not in p]
    close = difflib.get_close_matches(path, concrete, n=1, cutoff=0.7)
    if close:
        return close[0]
    if parts:
        tails = {p.split(".")[-1]: p for p in concrete}
        close = difflib.get_close_matches(parts[-1], list(tails), n=1, cutoff=0.8)
        if close:
            return tails[close[0]]
    return None


def parse_value(raw: str) -> Any:
    """Interpret the right-hand side as TOML, falling back to a bare string."""
    try:
        return tomllib.loads(f"x = {raw}")["x"]
    except (tomllib.TOMLDecodeError, ValueError):
        return raw


def load_document(path: Path) -> tomlkit.TOMLDocument:
    try:
        return tomlkit.parse(path.read_text(encoding="utf-8"))
    except Exception as exc:  # tomlkit raises several parse error types
        raise ConfigError(f"{path.name} is not valid TOML: {exc}") from exc


def get(document: Any, path: str) -> Any:
    node: Any = document
    for step in split_path(path):
        try:
            node = node[step]
        except (KeyError, IndexError, TypeError) as exc:
            raise ConfigError(f"no such setting: {path}") from exc
    return node


def set_value(document: tomlkit.TOMLDocument, path: str, value: Any) -> None:
    steps = split_path(path)
    node: Any = document
    for step in steps[:-1]:
        if isinstance(step, int):
            try:
                node = node[step]
            except (IndexError, TypeError) as exc:
                raise ConfigError(f"no such setting: {path}") from exc
            continue
        if step not in node:
            node[step] = tomlkit.table()
        node = node[step]
    node[steps[-1]] = value


def unset(document: tomlkit.TOMLDocument, path: str) -> None:
    steps = split_path(path)
    node: Any = document
    for step in steps[:-1]:
        try:
            node = node[step]
        except (KeyError, IndexError, TypeError) as exc:
            raise ConfigError(f"no such setting: {path}") from exc
    try:
        del node[steps[-1]]
    except (KeyError, IndexError, TypeError) as exc:
        raise ConfigError(f"no such setting: {path}") from exc


def flatten(node: Any, prefix: str = "") -> list[tuple[str, Any]]:
    """Every leaf as (dotted path, value), in document order."""
    rows: list[tuple[str, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            rows.extend(flatten(value, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(node, list) and node and all(isinstance(v, dict) for v in node):
        for index, value in enumerate(node):
            rows.extend(flatten(value, f"{prefix}[{index}]"))
    else:
        rows.append((prefix, node))
    return rows


def render_value(value: Any) -> str:
    """A scalar as you would type it back in."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(render_value(v) for v in value) + "]"
    if isinstance(value, dict):
        return tomlkit.dumps(value).strip()
    return f'"{value}"'


def write_document(path: Path, document: tomlkit.TOMLDocument) -> None:
    path.write_text(tomlkit.dumps(document), encoding="utf-8")


def completion_candidates(document: Any | None) -> list[str]:
    """Every setting path worth offering at a shell prompt.

    Combines the paths that are actually set in this project (most useful — you
    usually want to change something that exists) with the known schema, its
    wildcards expanded against the project's real role, agent and target names.
    """
    candidates: set[str] = {p for p in KNOWN_PATHS if "*" not in p}

    roles: list[str] = []
    targets: list[str] = []
    agents: list[Any] = []
    if isinstance(document, dict):
        for path, _value in flatten(document):
            candidates.add(path)
        roles = list((document.get("roles") or {}).keys())
        targets = list((document.get("targets") or {}).keys())
        agents = list(document.get("agents") or [])

    for pattern in KNOWN_PATHS:
        if "*" not in pattern:
            continue
        head = pattern.split(".")[0]
        names: list[str] = []
        if head == "roles":
            names = roles
        elif head == "targets":
            names = targets
        elif head == "agents":
            names = [str(i) for i in range(len(agents))]
        for name in names:
            if head == "agents":
                candidates.add(pattern.replace("agents.*", f"agents[{name}]", 1))
            elif head == "targets":
                # targets.*.* — the second wildcard is a free-form option name.
                candidates.add(f"targets.{name}.")
            else:
                candidates.add(pattern.replace("*", name, 1))

    return sorted(candidates)
