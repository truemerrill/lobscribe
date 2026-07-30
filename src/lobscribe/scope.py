"""Per-phase write scoping, portably.

The shell prototype this tool generalises used `chmod -R a-w` to stop a role
writing files it did not own. That is POSIX-only and it mutates the working tree,
so an interrupted run leaves the project read-only. Two mechanisms replace it:

  1. **Generated permission rules.** Each phase runs with a settings object whose
     `permissions.deny` list names the specific files that phase must not touch.
     The CLI enforces this before the tool call happens, so it works identically
     on Windows and leaves no filesystem residue.

  2. **A content guard.** Permission rules cover Edit/Write/NotebookEdit but not a
     shell redirect, so a `Bash`-capable subagent could still write out of scope.
     `WriteGuard` hashes every out-of-scope file before the phase and restores any
     that changed afterwards, reporting the violation rather than silently
     accepting it.

Layer 1 prevents the common case cleanly; layer 2 catches what it cannot see.
"""

from __future__ import annotations

import glob as _glob
import hashlib
import platform
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import AgentConfig, Config, RoleConfig

# Tools that write file content and therefore accept a path-scoped rule.
WRITE_TOOLS = ("Edit", "Write", "NotebookEdit")

# Tool names that let a role spawn a subagent; a role with one of these inherits
# its agents' write scope for the phase, because the agent writes on its behalf.
DELEGATION_TOOLS = frozenset({"Agent", "Task"})


def expand_files(root: Path, patterns: tuple[str, ...] | list[str]) -> set[Path]:
    """Resolve glob patterns to the set of existing files they cover."""
    found: set[Path] = set()
    for raw in patterns:
        pattern = raw.strip()
        if not pattern:
            continue
        if pattern.startswith("./"):
            pattern = pattern[2:]
        for hit in _glob.glob(str(root / pattern), recursive=True):
            path = Path(hit)
            if path.is_file():
                found.add(path.resolve())
            elif path.is_dir():
                found.update(sub.resolve() for sub in path.rglob("*") if sub.is_file())
    return found


def _rule_path(root: Path, path: Path) -> str:
    """Render a path as a permission-rule argument relative to the project root."""
    try:
        rel = path.resolve().relative_to(root.resolve())
    except ValueError:
        return str(path)
    return f"./{rel.as_posix()}"


def sandbox_available() -> tuple[bool, str]:
    """Can the OS sandbox actually start here?

    On Linux it needs bubblewrap and socat. Elsewhere we report unavailable
    rather than guess, so `enabled = "auto"` degrades to a warning instead of a
    hard failure on a machine that cannot support it.
    """
    if platform.system() != "Linux":
        return False, f"OS sandbox is Linux-only (this is {platform.system()})"
    missing = [tool for tool in ("bwrap", "socat") if shutil.which(tool) is None]
    if missing:
        return False, "missing sandbox dependencies: " + ", ".join(missing)
    return True, "bubblewrap and socat present"


def delegated_agents(config: Config, role: RoleConfig) -> tuple[AgentConfig, ...]:
    """Agents this role may delegate to, and whose write scope it therefore inherits."""
    if not DELEGATION_TOOLS.intersection(role.tools):
        return ()
    return config.agents


def phase_writable(config: Config, role: RoleConfig) -> tuple[str, ...]:
    """Patterns this phase is allowed to write, including its agents' scope."""
    patterns = list(role.writable)
    for agent in delegated_agents(config, role):
        patterns.extend(agent.writable)
    return tuple(dict.fromkeys(patterns))


def protected_patterns(config: Config) -> tuple[str, ...]:
    """Files no role may ever write.

    Two kinds. The config, the prompts, and the human guidance, because a role that
    could edit its own instructions could edit its way out of any constraint they
    impose. And whatever `project.protected` names — reference material the roles
    read but must not be able to reshape into agreeing with the draft.
    """
    root = config.root
    paths: list[Path] = [config.path]
    for role in config.roles.values():
        paths.append(role.prompt)
    if config.project.steering is not None:
        paths.append(config.project.steering)
    for agent in config.agents:
        paths.append(agent.definition)
    patterns = [_rule_path(root, p) for p in paths]
    patterns.extend(config.project.protected)
    return tuple(dict.fromkeys(patterns))


def phase_denied(config: Config, role: RoleConfig) -> tuple[str, ...]:
    """Patterns this phase must not write.

    Everything any *other* role or agent owns, plus the always-protected set.
    Files nobody claims are left alone: the point is to stop roles trampling each
    other's outputs, not to inventory the whole tree.
    """
    allowed = set(phase_writable(config, role))
    owned: list[str] = []
    for other in config.roles.values():
        owned.extend(other.writable)
    for agent in config.agents:
        owned.extend(agent.writable)
    denied = [pattern for pattern in dict.fromkeys(owned) if pattern not in allowed]
    denied.extend(protected_patterns(config))
    return tuple(dict.fromkeys(denied))


def _normalise(pattern: str) -> str:
    pattern = pattern.strip()
    if pattern.startswith("./") or pattern.startswith("/"):
        return pattern
    return f"./{pattern}"


def build_settings(config: Config, role: RoleConfig) -> dict[str, Any]:
    """The settings object passed to `claude --settings` for one phase."""
    deny: list[str] = list(config.deny.tools)
    deny.extend(f"Bash({pattern})" for pattern in config.deny.bash)
    for pattern in phase_denied(config, role):
        target = _normalise(pattern)
        deny.extend(f"{tool}({target})" for tool in WRITE_TOOLS)

    allow: list[str] = []
    for pattern in phase_writable(config, role):
        target = _normalise(pattern)
        allow.extend(f"{tool}({target})" for tool in WRITE_TOOLS)

    settings: dict[str, Any] = {"permissions": {"deny": deny}}
    if allow:
        settings["permissions"]["allow"] = allow

    use_sandbox = config.sandbox.enabled == "always"
    if config.sandbox.enabled == "auto":
        use_sandbox, _reason = sandbox_available()
    if use_sandbox:
        settings["sandbox"] = {
            "enabled": True,
            "network": {"allowedDomains": []} if not config.sandbox.network else {},
            "allowUnsandboxedCommands": False,
            "failIfUnavailable": config.sandbox.fail_if_unavailable,
        }
    return settings


def sandbox_note(config: Config) -> str | None:
    """A warning to show when the sandbox was requested but cannot run."""
    if config.sandbox.enabled == "never":
        return None
    available, reason = sandbox_available()
    if available:
        return None
    if config.sandbox.enabled == "always":
        return f"sandbox.enabled = \"always\" but the sandbox cannot start: {reason}"
    return f"OS sandbox unavailable ({reason}); running with permission rules only"


@dataclass
class Violation:
    path: Path
    restored: bool


@dataclass
class WriteGuard:
    """Detect and undo out-of-scope writes for one phase.

    Enter before the phase, exit after. Any file in the denied set whose content
    changed is rewritten from the snapshot, and recorded as a violation.
    """

    root: Path
    denied: set[Path]
    snapshot: dict[Path, bytes] = field(default_factory=dict)
    violations: list[Violation] = field(default_factory=list)

    @classmethod
    def for_phase(cls, config: Config, role: RoleConfig) -> WriteGuard:
        patterns = phase_denied(config, role)
        return cls(root=config.root, denied=expand_files(config.root, patterns))

    def __enter__(self) -> WriteGuard:
        self.snapshot = {}
        for path in self.denied:
            try:
                self.snapshot[path] = path.read_bytes()
            except OSError:
                continue
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.check()
        return False

    def check(self) -> list[Violation]:
        """Compare against the snapshot, restoring anything that changed."""
        self.violations = []
        for path, original in self.snapshot.items():
            try:
                current = path.read_bytes()
            except OSError:
                current = b""
            if hashlib.sha256(current).digest() == hashlib.sha256(original).digest():
                continue
            restored = True
            try:
                path.write_bytes(original)
            except OSError:
                restored = False
            self.violations.append(Violation(path=path, restored=restored))
        return self.violations

    def report(self) -> str:
        lines = []
        for violation in self.violations:
            rel = _rule_path(self.root, violation.path)
            state = "restored" if violation.restored else "COULD NOT RESTORE"
            lines.append(f"  ! wrote out of scope: {rel} ({state})")
        return "\n".join(lines)
