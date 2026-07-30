"""Invoke `claude -p` and make sense of what comes back.

Design notes worth keeping:

* **stdin must be closed.** With an open stdin the CLI waits ~3s for piped input
  and prints a warning; passing DEVNULL removes both the stall and the noise.
* **Settings go in a file, not on argv.** `--settings` accepts inline JSON, but a
  deny list grows with the project and Windows caps a command line at ~32k. The
  generated file is also a useful artifact: it shows exactly what scoping a phase
  ran under.
* **stderr is kept separate** from stdout so a warning can never corrupt the JSON.
* **Output is streamed, not captured.** `--output-format stream-json` emits one
  JSON event per line and ends with the same `result` object the plain `json`
  format returns, so nothing is lost by streaming — but the caller can watch tool
  calls arrive instead of staring at a blank terminal for minutes. Streaming also
  means holding the child in a `Popen`, which is what makes an orderly Ctrl-C
  possible: the process can be terminated rather than orphaned.
"""

from __future__ import annotations

import json
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import AgentConfig, Config, RoleConfig
from .errors import BudgetExceeded, ClaudeError

FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.S)


@dataclass
class RoleResult:
    """The outcome of one role's turn."""

    text: str
    cost_usd: float = 0.0
    num_turns: int = 0
    session_id: str | None = None
    subtype: str = ""
    raw: dict[str, Any] = field(default_factory=dict)
    tool_uses: dict[str, int] = field(default_factory=dict)

    def tool_summary(self) -> str:
        """e.g. "Read x12, Grep x3" — what the role actually did."""
        if not self.tool_uses:
            return ""
        ordered = sorted(self.tool_uses.items(), key=lambda kv: (-kv[1], kv[0]))
        return ", ".join(f"{name} x{count}" for name, count in ordered)


class Aborted(ClaudeError):
    """The run was interrupted by the operator."""


@dataclass
class StreamEvent:
    """One decoded event from the role's output stream."""

    kind: str
    tool: str = ""
    tool_input: dict[str, Any] = field(default_factory=dict)
    text: str = ""
    tokens: int = 0


def parse_agent_definition(path: Path) -> dict[str, Any]:
    """Read an agent definition (YAML-ish frontmatter + prompt body).

    Only the flat `key: value` subset of YAML is supported, which is all an agent
    definition needs, so lobscribe stays dependency-free here. `tools` accepts a
    comma-separated list or a JSON array.
    """
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ClaudeError(f"cannot read agent definition {path}: {exc}") from exc

    match = FRONTMATTER_RE.match(raw)
    if match is None:
        return {"prompt": raw.strip()}

    head, body = match.group(1), match.group(2)
    meta: dict[str, Any] = {}
    for line in head.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if ":" not in line:
            continue
        key, _, value = line.partition(":")
        meta[key.strip()] = value.strip()

    definition: dict[str, Any] = {"prompt": body.strip()}
    if "description" in meta:
        definition["description"] = meta["description"]
    if "model" in meta:
        definition["model"] = meta["model"]
    tools = meta.get("tools")
    if tools:
        if tools.startswith("["):
            try:
                definition["tools"] = json.loads(tools)
            except json.JSONDecodeError:
                definition["tools"] = [t.strip() for t in tools.strip("[]").split(",") if t.strip()]
        else:
            definition["tools"] = [t.strip() for t in tools.split(",") if t.strip()]
    return definition


def build_agents_payload(agents: tuple[AgentConfig, ...]) -> dict[str, dict[str, Any]]:
    """Render configured agents into the object `--agents` expects."""
    payload: dict[str, dict[str, Any]] = {}
    for agent in agents:
        definition = parse_agent_definition(agent.definition)
        if agent.description and "description" not in definition:
            definition["description"] = agent.description
        if agent.tools:
            definition["tools"] = list(agent.tools)
        payload[agent.name] = definition
    return payload


def write_settings(config: Config, role: RoleConfig, settings: dict[str, Any]) -> Path:
    """Persist a phase's settings and return the path to hand to --settings."""
    config.project.state_dir.mkdir(parents=True, exist_ok=True)
    path = config.project.state_dir / f"settings-{role.name}.json"
    path.write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")
    return path


def build_argv(
    *,
    role: RoleConfig,
    prompt: str,
    system_prompt: str,
    settings_path: Path,
    agents_json: str | None = None,
    extra_args: tuple[str, ...] = (),
    executable: str = "claude",
) -> list[str]:
    argv: list[str] = [executable, "-p", prompt]
    if system_prompt.strip():
        argv += ["--append-system-prompt", system_prompt]
    argv += ["--settings", str(settings_path)]
    # stream-json ends with the same `result` object plain json would return, so
    # streaming costs nothing and buys live progress plus a killable child.
    argv += ["--output-format", "stream-json", "--verbose"]
    if role.model:
        argv += ["--model", role.model]
    if role.budget_usd is not None:
        argv += ["--max-budget-usd", str(role.budget_usd)]
    if agents_json:
        argv += ["--agents", agents_json]
    argv += list(extra_args)
    # Variadic flags go last so nothing that follows is swallowed as a value.
    if role.tools:
        argv += ["--allowedTools", *role.tools]
    return argv


def decode_event(payload: dict[str, Any]) -> StreamEvent | None:
    """Turn one stream-json line into something a progress display can use."""
    kind = payload.get("type")

    if kind == "assistant":
        for block in payload.get("message", {}).get("content", []) or []:
            block_type = block.get("type")
            if block_type == "tool_use":
                return StreamEvent(
                    kind="tool_use",
                    tool=str(block.get("name") or ""),
                    tool_input=block.get("input") or {},
                )
            if block_type == "thinking":
                return StreamEvent(kind="thinking")
            if block_type == "text" and (block.get("text") or "").strip():
                return StreamEvent(kind="text", text=block["text"].strip())
        return None

    if kind == "user":
        return StreamEvent(kind="tool_result")

    if kind == "system":
        tokens = payload.get("estimated_tokens")
        if isinstance(tokens, int):
            return StreamEvent(kind="tokens", tokens=tokens)
        return None

    if kind == "result":
        return StreamEvent(kind="result")
    return None


def run_role(
    *,
    config: Config,
    role: RoleConfig,
    prompt: str,
    system_prompt: str,
    settings: dict[str, Any],
    agents: tuple[AgentConfig, ...] = (),
    timeout: float | None = None,
    executable: str = "claude",
    env: dict[str, str] | None = None,
    on_event: Callable[[StreamEvent], None] | None = None,
    should_abort: Callable[[], bool] | None = None,
) -> RoleResult:
    """Run one role's turn to completion and return its final text.

    Events are reported to `on_event` as they arrive. `should_abort` is polled
    between events; returning True terminates the child and raises Aborted, so a
    Ctrl-C does not leave an orphaned process still spending money.

    Raises BudgetExceeded when the role hit its cost cap, ClaudeError for any
    other failure. The caller decides whether that ends the run.
    """
    settings_path = write_settings(config, role, settings)
    agents_json = json.dumps(build_agents_payload(agents)) if agents else None
    argv = build_argv(
        role=role,
        prompt=prompt,
        system_prompt=system_prompt,
        settings_path=settings_path,
        agents_json=agents_json,
        executable=executable,
    )

    try:
        process = subprocess.Popen(
            argv,
            cwd=config.root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
            bufsize=1,
        )
    except FileNotFoundError as exc:
        raise ClaudeError(
            f"could not run {executable!r}; is Claude Code installed and on PATH?"
        ) from exc

    deadline = time.monotonic() + timeout if timeout else None
    final: dict[str, Any] | None = None
    tool_uses: dict[str, int] = {}
    aborted = False

    try:
        assert process.stdout is not None
        for line in process.stdout:
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                continue  # a stray non-JSON line is noise, not a failure
            if isinstance(payload, dict) and payload.get("type") == "result":
                final = payload

            event = decode_event(payload) if isinstance(payload, dict) else None
            if event is not None:
                if event.kind == "tool_use" and event.tool:
                    tool_uses[event.tool] = tool_uses.get(event.tool, 0) + 1
                if on_event is not None:
                    on_event(event)

            if should_abort is not None and should_abort():
                aborted = True
                break
            if deadline is not None and time.monotonic() > deadline:
                _terminate(process)
                raise ClaudeError(f"role {role.name!r} timed out after {timeout}s")
    except KeyboardInterrupt:
        _terminate(process)
        raise
    finally:
        if aborted:
            _terminate(process)

    if aborted:
        raise Aborted(f"role {role.name!r} was interrupted before it finished")

    stderr = (process.stderr.read() if process.stderr else "") or ""
    returncode = process.wait()
    stdout = json.dumps(final) if final is not None else ""
    result = interpret(returncode, stdout, stderr, role)
    result.tool_uses = tool_uses
    return result


def _terminate(process: subprocess.Popen) -> None:
    """Stop the child, escalating if it ignores the polite request."""
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def interpret(returncode: int, stdout: str, stderr: str, role: RoleConfig) -> RoleResult:
    """Turn a finished process into a RoleResult, or raise a useful error.

    Split out from run_role so it can be tested without spawning anything.
    """
    stdout = (stdout or "").strip()
    stderr = (stderr or "").strip()

    if not stdout:
        detail = f": {stderr[:500]}" if stderr else ""
        raise ClaudeError(f"role {role.name!r} produced no output (exit {returncode}){detail}")

    try:
        payload = json.loads(stdout)
    except json.JSONDecodeError as exc:
        raise ClaudeError(
            f"role {role.name!r} returned output that is not JSON "
            f"(exit {returncode}): {stdout[:500]!r}"
        ) from exc

    if not isinstance(payload, dict):
        raise ClaudeError(f"role {role.name!r} returned unexpected JSON: {stdout[:300]!r}")

    subtype = str(payload.get("subtype") or "")
    is_error = bool(payload.get("is_error"))
    text = payload.get("result") or ""
    cost = float(payload.get("total_cost_usd") or 0.0)

    if subtype == "error_max_budget_usd":
        cap = role.budget_usd
        raise BudgetExceeded(
            f"role {role.name!r} hit its cost cap"
            + (f" of ${cap:.2f}" if cap is not None else "")
            + f" after ${cost:.4f}. Raise roles.{role.name}.budget_usd and retry.",
            cost_usd=cost,
        )

    if returncode != 0 or is_error or not str(text).strip():
        parts = [f"exit {returncode}"]
        if subtype:
            parts.append(f"subtype={subtype}")
        if is_error:
            parts.append("is_error=true")
        if not str(text).strip():
            parts.append("empty result")
        detail = f"\nstderr: {stderr[:500]}" if stderr else ""
        raise ClaudeError(f"role {role.name!r} failed ({', '.join(parts)}){detail}")

    return RoleResult(
        text=str(text),
        cost_usd=cost,
        num_turns=int(payload.get("num_turns") or 0),
        session_id=payload.get("session_id"),
        subtype=subtype,
        raw=payload,
    )
