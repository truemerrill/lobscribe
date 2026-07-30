"""Load and validate `lobscribe.toml` into typed configuration.

Config is resolved by walking up from the working directory, so subcommands work
from anywhere inside a project. Every path in the config is interpreted relative
to the directory holding the config file — that directory is the project root,
and it is also the write boundary handed to Claude.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ConfigError
from .spec import DocumentSpec

CONFIG_NAME = "lobscribe.toml"

DEFAULT_DENY_TOOLS = ("WebFetch", "WebSearch")
DEFAULT_DENY_BASH = (
    "curl:*",
    "wget:*",
    "pip:*",
    "pip3:*",
    "uv:*",
    "npm:*",
    "npx:*",
    "nc:*",
    "ssh:*",
    "scp:*",
)


@dataclass(frozen=True)
class RoleConfig:
    """One side of the loop: a system prompt, a tool budget, and a write scope."""

    name: str
    prompt: Path
    tools: tuple[str, ...]
    writable: tuple[str, ...]
    budget_usd: float | None = None
    model: str | None = None


@dataclass(frozen=True)
class AgentConfig:
    """A delegated subagent, e.g. one that owns generated figures."""

    name: str
    definition: Path
    tools: tuple[str, ...] = ()
    writable: tuple[str, ...] = ()
    description: str = ""


@dataclass(frozen=True)
class AssetsConfig:
    command: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    run_before_first_round: bool = True

    @property
    def enabled(self) -> bool:
        return bool(self.command)


@dataclass(frozen=True)
class SandboxConfig:
    """OS-level sandboxing. `auto` degrades to a warning where unsupported."""

    enabled: str = "auto"  # auto | always | never
    network: bool = False
    fail_if_unavailable: bool = True


@dataclass(frozen=True)
class DenyConfig:
    tools: tuple[str, ...] = DEFAULT_DENY_TOOLS
    bash: tuple[str, ...] = DEFAULT_DENY_BASH


@dataclass(frozen=True)
class LoopConfig:
    max_rounds: int = 15
    approve_token: str = "APPROVED"
    gate_approval_on_lint: bool = True
    reviewer: str = "editor"
    writer: str = "author"


@dataclass(frozen=True)
class ProjectConfig:
    name: str
    root: Path
    draft: Path
    scratch: Path
    transcript: Path
    state_dir: Path
    # Read-only material: source to document, data to cite, a style guide to follow.
    # Roles must be able to read it and must never be able to edit it, so it cannot
    # be quietly "corrected" into agreeing with the draft.
    protected: tuple[str, ...] = ()
    # Human-owned steering for the review, injected into the reviewer's message
    # every round. Reviewer-only by design: it says how to review, which is not
    # a thing the writer acts on.
    steering: Path | None = None

    @property
    def rounds_dir(self) -> Path:
        return self.state_dir / "rounds"

    @property
    def state_file(self) -> Path:
        return self.state_dir / "state.json"


@dataclass(frozen=True)
class Config:
    path: Path
    project: ProjectConfig
    loop: LoopConfig
    roles: dict[str, RoleConfig]
    spec: DocumentSpec
    agents: tuple[AgentConfig, ...] = ()
    assets: AssetsConfig = field(default_factory=AssetsConfig)
    sandbox: SandboxConfig = field(default_factory=SandboxConfig)
    deny: DenyConfig = field(default_factory=DenyConfig)
    targets: dict[str, dict[str, Any]] = field(default_factory=dict)

    @property
    def root(self) -> Path:
        return self.project.root

    @property
    def reviewer(self) -> RoleConfig:
        return self.roles[self.loop.reviewer]

    @property
    def writer(self) -> RoleConfig:
        return self.roles[self.loop.writer]

    def target(self, name: str) -> dict[str, Any]:
        if name not in self.targets:
            available = ", ".join(sorted(self.targets)) or "none configured"
            raise ConfigError(
                f"no [targets.{name}] section in {self.path.name} (configured: {available})"
            )
        return self.targets[name]


# ------------------------------------------------------------------- discovery


def find_config(start: Path | None = None) -> Path | None:
    """Walk up from `start` looking for lobscribe.toml. Returns None if absent."""
    current = (start or Path.cwd()).resolve()
    while True:
        candidate = current / CONFIG_NAME
        if candidate.is_file():
            return candidate
        if current.parent == current:
            return None
        current = current.parent


# ------------------------------------------------------------------- accessors


def _table(raw: dict[str, Any], key: str) -> dict[str, Any]:
    value = raw.get(key, {})
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"[{key}] must be a table")
    return value


def _str_tuple(value: Any, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return tuple(value)
    raise ConfigError(f"{key} must be a string or a list of strings")


def _rel_path(root: Path, value: Any, key: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key} must be a non-empty path string")
    candidate = Path(value)
    return candidate if candidate.is_absolute() else root / candidate


# ------------------------------------------------------------------ the loader


def load_config(path: Path | None = None, *, start: Path | None = None) -> Config:
    """Load config from `path`, or by discovery from `start` / the cwd."""
    if path is None:
        found = find_config(start)
        if found is None:
            raise ConfigError(
                f"no {CONFIG_NAME} found in this directory or any parent. "
                "Run `lobscribe init` to create one."
            )
        path = found
    path = path.resolve()
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")

    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"{path.name} is not valid TOML: {exc}") from exc

    root = path.parent
    project_raw = _table(raw, "project")
    name = project_raw.get("name") or root.name

    state_dir = _rel_path(root, project_raw.get("state_dir", ".lobscribe"), "project.state_dir")
    project = ProjectConfig(
        name=str(name),
        root=root,
        draft=_rel_path(root, project_raw.get("draft", "draft.md"), "project.draft"),
        scratch=_rel_path(root, project_raw.get("scratch", "scratch.md"), "project.scratch"),
        transcript=_rel_path(root, project_raw.get("transcript", "log.md"), "project.transcript"),
        state_dir=state_dir,
        protected=_str_tuple(project_raw.get("protected"), "project.protected"),
        steering=(
            _rel_path(root, project_raw["steering"], "project.steering")
            if project_raw.get("steering")
            else None
        ),
    )

    loop_raw = _table(raw, "loop")
    loop = LoopConfig(
        max_rounds=int(loop_raw.get("max_rounds", 15)),
        approve_token=str(loop_raw.get("approve_token", "APPROVED")),
        gate_approval_on_lint=bool(loop_raw.get("gate_approval_on_lint", True)),
        reviewer=str(loop_raw.get("reviewer", "editor")),
        writer=str(loop_raw.get("writer", "author")),
    )
    if loop.max_rounds < 1:
        raise ConfigError("loop.max_rounds must be at least 1")
    if not loop.approve_token.strip():
        raise ConfigError("loop.approve_token must be a non-empty string")

    roles_raw = _table(raw, "roles")
    if not roles_raw:
        raise ConfigError("at least one [roles.<name>] section is required")
    roles: dict[str, RoleConfig] = {}
    for role_name, entry in roles_raw.items():
        if not isinstance(entry, dict):
            raise ConfigError(f"[roles.{role_name}] must be a table")
        if "prompt" not in entry:
            raise ConfigError(f"[roles.{role_name}] needs a `prompt` path")
        budget = entry.get("budget_usd")
        if "guidance" in entry:
            raise ConfigError(
                f"[roles.{role_name}].guidance was removed; steering is now a single "
                'project-level file. Use `steering = "steering.md"` under [project].'
            )
        roles[role_name] = RoleConfig(
            name=role_name,
            prompt=_rel_path(root, entry["prompt"], f"roles.{role_name}.prompt"),
            tools=_str_tuple(entry.get("tools", ["Read", "Edit"]), f"roles.{role_name}.tools"),
            writable=_str_tuple(entry.get("writable"), f"roles.{role_name}.writable"),
            budget_usd=float(budget) if budget is not None else None,
            model=entry.get("model"),
        )

    for key, label in ((loop.reviewer, "loop.reviewer"), (loop.writer, "loop.writer")):
        if key not in roles:
            raise ConfigError(
                f"{label} is {key!r} but there is no [roles.{key}] section "
                f"(defined roles: {', '.join(sorted(roles))})"
            )
    if loop.reviewer == loop.writer:
        raise ConfigError("loop.reviewer and loop.writer must name different roles")

    agents: list[AgentConfig] = []
    for entry in raw.get("agents", []) or []:
        if not isinstance(entry, dict) or "name" not in entry:
            raise ConfigError("each [[agents]] entry needs a `name`")
        if "definition" not in entry:
            raise ConfigError(f"[[agents]] {entry['name']!r} needs a `definition` path")
        agents.append(
            AgentConfig(
                name=str(entry["name"]),
                definition=_rel_path(
                    root, entry["definition"], f"agents.{entry['name']}.definition"
                ),
                tools=_str_tuple(entry.get("tools"), f"agents.{entry['name']}.tools"),
                writable=_str_tuple(entry.get("writable"), f"agents.{entry['name']}.writable"),
                description=str(entry.get("description", "")),
            )
        )

    assets_raw = _table(raw, "assets")
    env_raw = assets_raw.get("env", {}) or {}
    if not isinstance(env_raw, dict):
        raise ConfigError("assets.env must be a table of string values")
    assets = AssetsConfig(
        command=_str_tuple(assets_raw.get("command"), "assets.command"),
        env={str(k): str(v) for k, v in env_raw.items()},
        run_before_first_round=bool(assets_raw.get("run_before_first_round", True)),
    )

    sandbox_raw = _table(raw, "sandbox")
    enabled = sandbox_raw.get("enabled", "auto")
    if isinstance(enabled, bool):
        enabled = "always" if enabled else "never"
    if enabled not in ("auto", "always", "never"):
        raise ConfigError("sandbox.enabled must be one of: auto, always, never (or a boolean)")
    sandbox = SandboxConfig(
        enabled=str(enabled),
        network=bool(sandbox_raw.get("network", False)),
        fail_if_unavailable=bool(sandbox_raw.get("fail_if_unavailable", True)),
    )

    deny_raw = _table(raw, "deny")
    deny = DenyConfig(
        tools=_str_tuple(deny_raw.get("tools", list(DEFAULT_DENY_TOOLS)), "deny.tools"),
        bash=_str_tuple(deny_raw.get("bash", list(DEFAULT_DENY_BASH)), "deny.bash"),
    )

    targets_raw = _table(raw, "targets")
    targets: dict[str, dict[str, Any]] = {}
    for target_name, entry in targets_raw.items():
        if not isinstance(entry, dict):
            raise ConfigError(f"[targets.{target_name}] must be a table")
        targets[target_name] = dict(entry)

    spec = DocumentSpec.from_dict(_table(raw, "spec"))

    return Config(
        path=path,
        project=project,
        loop=loop,
        roles=roles,
        spec=spec,
        agents=tuple(agents),
        assets=assets,
        sandbox=sandbox,
        deny=deny,
        targets=targets,
    )


def check_paths(config: Config) -> list[str]:
    """Return human-readable problems with referenced files, without raising.

    Used by `lobscribe status` so a user can see everything wrong at once
    instead of fixing one missing file per run.
    """
    problems: list[str] = []
    for role in config.roles.values():
        if not role.prompt.is_file():
            problems.append(f"roles.{role.name}.prompt missing: {role.prompt}")
    steering = config.project.steering
    if steering is not None and not steering.is_file():
        problems.append(f"project.steering missing: {steering} (it will be skipped)")
    for agent in config.agents:
        if not agent.definition.is_file():
            problems.append(f"agents.{agent.name}.definition missing: {agent.definition}")
    if not config.project.draft.is_file():
        problems.append(f"project.draft missing: {config.project.draft}")
    return problems
