"""Argv construction and result interpretation for the `claude -p` wrapper."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from lobscribe import claude
from lobscribe.config import AgentConfig
from lobscribe.errors import BudgetExceeded, ClaudeError


def result_json(**overrides) -> str:
    payload = {
        "is_error": False,
        "subtype": "success",
        "result": "the reply",
        "total_cost_usd": 0.25,
        "num_turns": 4,
        "session_id": "abc123",
    }
    payload.update(overrides)
    return json.dumps(payload)


# ------------------------------------------------------------------ interpret()


def test_successful_result_is_parsed(config):
    outcome = claude.interpret(0, result_json(), "", config.reviewer)
    assert outcome.text == "the reply"
    assert outcome.cost_usd == 0.25
    assert outcome.num_turns == 4
    assert outcome.session_id == "abc123"


def test_budget_cap_raises_a_distinct_error(config):
    with pytest.raises(BudgetExceeded, match="cost cap"):
        claude.interpret(
            1, result_json(subtype="error_max_budget_usd", result=""), "", config.reviewer
        )


def test_budget_error_names_the_role_and_its_setting(config):
    with pytest.raises(BudgetExceeded, match="roles.editor.budget_usd"):
        claude.interpret(
            1, result_json(subtype="error_max_budget_usd"), "", config.reviewer
        )


def test_non_json_output_is_reported_with_a_snippet(config):
    with pytest.raises(ClaudeError, match="not JSON"):
        claude.interpret(0, "Warning: something went sideways", "", config.reviewer)


def test_empty_output_mentions_stderr(config):
    with pytest.raises(ClaudeError, match="boom"):
        claude.interpret(1, "", "boom", config.reviewer)


def test_is_error_flag_fails_even_with_exit_zero(config):
    with pytest.raises(ClaudeError, match="is_error=true"):
        claude.interpret(0, result_json(is_error=True), "", config.reviewer)


def test_empty_result_text_is_a_failure(config):
    with pytest.raises(ClaudeError, match="empty result"):
        claude.interpret(0, result_json(result="   "), "", config.reviewer)


# ------------------------------------------------------------------ build_argv()


def test_argv_contains_the_expected_flags(config, tmp_path: Path):
    settings = tmp_path / "settings.json"
    argv = claude.build_argv(
        role=config.reviewer,
        prompt="review this",
        system_prompt="you are the editor",
        settings_path=settings,
    )
    assert argv[0:3] == ["claude", "-p", "review this"]
    assert "--append-system-prompt" in argv
    assert argv[argv.index("--settings") + 1] == str(settings)
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "--verbose" in argv  # stream-json requires it
    assert argv[argv.index("--max-budget-usd") + 1] == "1.0"


def test_variadic_tool_flag_comes_last(config, tmp_path: Path):
    """A variadic flag mid-argv would swallow whatever follows it."""
    argv = claude.build_argv(
        role=config.reviewer,
        prompt="p",
        system_prompt="s",
        settings_path=tmp_path / "s.json",
    )
    index = argv.index("--allowedTools")
    assert argv[index + 1 :] == list(config.reviewer.tools)


def test_model_is_omitted_when_unset(config, tmp_path: Path):
    argv = claude.build_argv(
        role=config.reviewer,
        prompt="p",
        system_prompt="s",
        settings_path=tmp_path / "s.json",
    )
    assert "--model" not in argv


# ------------------------------------------------------- agent definition parsing


def test_agent_frontmatter_is_parsed(tmp_path: Path):
    path = tmp_path / "plotter.md"
    path.write_text(
        "---\n"
        "name: plotter\n"
        "description: Owns the figures\n"
        "tools: Read, Edit, Bash\n"
        "---\n"
        "You draw the figures.\n",
        encoding="utf-8",
    )
    definition = claude.parse_agent_definition(path)
    assert definition["description"] == "Owns the figures"
    assert definition["tools"] == ["Read", "Edit", "Bash"]
    assert definition["prompt"] == "You draw the figures."


def test_agent_without_frontmatter_is_all_prompt(tmp_path: Path):
    path = tmp_path / "bare.md"
    path.write_text("Just instructions.\n", encoding="utf-8")
    assert claude.parse_agent_definition(path) == {"prompt": "Just instructions."}


def test_agents_payload_is_keyed_by_name(tmp_path: Path):
    path = tmp_path / "plotter.md"
    path.write_text("---\ndescription: figures\n---\nDraw.\n", encoding="utf-8")
    agents = (AgentConfig(name="plotter", definition=path, tools=("Read", "Bash")),)
    payload = claude.build_agents_payload(agents)
    assert set(payload) == {"plotter"}
    assert payload["plotter"]["tools"] == ["Read", "Bash"]


def test_config_tools_override_the_definition(tmp_path: Path):
    path = tmp_path / "plotter.md"
    path.write_text("---\ntools: Read\n---\nDraw.\n", encoding="utf-8")
    agents = (AgentConfig(name="plotter", definition=path, tools=("Read", "Edit", "Bash")),)
    assert claude.build_agents_payload(agents)["plotter"]["tools"] == ["Read", "Edit", "Bash"]


def test_missing_agent_definition_is_a_clear_error(tmp_path: Path):
    with pytest.raises(ClaudeError, match="cannot read agent definition"):
        claude.parse_agent_definition(tmp_path / "absent.md")


# --------------------------------------------------------------- settings output


def test_settings_are_written_where_the_flag_points(config):
    path = claude.write_settings(config, config.reviewer, {"permissions": {"deny": ["X"]}})
    assert path.name == "settings-editor.json"
    assert json.loads(path.read_text(encoding="utf-8"))["permissions"]["deny"] == ["X"]


# ----------------------------------------------------------- stream decoding


def test_tool_use_event_carries_name_and_input():
    event = claude.decode_event({
        "type": "assistant",
        "message": {"content": [
            {"type": "tool_use", "name": "Read", "input": {"file_path": "src/a.py"}}
        ]},
    })
    assert event.kind == "tool_use"
    assert event.tool == "Read"
    assert event.tool_input["file_path"] == "src/a.py"


def test_token_estimate_event_is_decoded():
    event = claude.decode_event({"type": "system", "estimated_tokens": 48000})
    assert event.kind == "tokens"
    assert event.tokens == 48000


def test_thinking_and_text_events_are_distinguished():
    thinking = claude.decode_event(
        {"type": "assistant", "message": {"content": [{"type": "thinking", "thinking": ""}]}}
    )
    text = claude.decode_event(
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "hello"}]}}
    )
    assert thinking.kind == "thinking"
    assert text.kind == "text" and text.text == "hello"


def test_unknown_event_is_ignored():
    assert claude.decode_event({"type": "rate_limit_event", "rate_limit_info": {}}) is None


def test_tool_summary_counts_uses():
    result = claude.RoleResult(text="x", tool_uses={"Read": 12, "Grep": 3})
    assert result.tool_summary() == "Read x12, Grep x3"
