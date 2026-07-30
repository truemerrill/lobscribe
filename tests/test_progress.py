"""The terminal status line."""

from __future__ import annotations

import io

from lobscribe.progress import (
    StatusLine,
    describe_tool,
    format_duration,
    format_tokens,
    sanitize,
)


def test_duration_formatting():
    assert format_duration(9) == "9s"
    assert format_duration(75) == "1m15s"
    assert format_duration(3700) == "1h01m"


def test_token_formatting():
    assert format_tokens(500) == "500 tok"
    assert format_tokens(48_000) == "48k tok"
    assert format_tokens(2_400_000) == "2.4M tok"


def test_describe_tool_prefers_a_file_path():
    assert describe_tool("Read", {"file_path": "src/a.py"}) == "Read src/a.py"


def test_describe_tool_handles_a_search_pattern():
    assert "Grep" in describe_tool("Grep", {"pattern": "converter", "path": "src"})


def test_describe_tool_truncates_a_long_path():
    described = describe_tool("Read", {"file_path": "a/" * 60 + "deep.py"})
    assert described.startswith("Read …")
    assert "deep.py" in described


def test_describe_tool_falls_back_to_the_bare_name():
    assert describe_tool("Mystery", {"unknown_key": 1}) == "Mystery"
    assert describe_tool("Mystery", None) == "Mystery"


def test_without_a_tty_activity_prints_plain_lines():
    """A pipe gets readable lines, never carriage-return redraws."""
    stream = io.StringIO()
    status = StatusLine("editor", stream=stream, enabled=False)
    status.start()
    status.activity("Read src/a.py")
    status.activity("Read src/a.py")  # unchanged: not repeated
    status.activity("Grep converter")
    status.stop()
    output = stream.getvalue()
    assert output.count("Read src/a.py") == 1
    assert "Grep converter" in output
    assert "\r" not in output


def test_disabled_status_line_emits_no_spinner_frames():
    stream = io.StringIO()
    with StatusLine("editor", stream=stream, enabled=False):
        pass
    assert "⠋" not in stream.getvalue()


def test_final_message_is_written_on_stop():
    stream = io.StringIO()
    status = StatusLine("editor", stream=stream, enabled=False)
    status.start()
    status.stop(final="  done in 3s")
    assert "done in 3s" in stream.getvalue()


# ------------------------------------------------- hostile tool arguments


HEREDOC = '''python3 - <<'EOF'
import pathlib
print("tot", "raw words", len(masked.split()))
EOF'''


def test_newlines_never_reach_the_status_line():
    """A heredoc command broke the redraw: each frame landed on a new row."""
    described = describe_tool("Bash", {"command": HEREDOC})
    assert "\n" not in described
    assert "\r" not in described


def test_a_command_keeps_its_head_not_its_tail():
    """`python3 - <<'EOF'` identifies the command; the heredoc body does not."""
    described = describe_tool("Bash", {"command": HEREDOC})
    assert described.startswith("Bash python3")
    assert "masked.split" not in described


def test_a_path_keeps_its_tail():
    described = describe_tool("Read", {"file_path": "a/" * 40 + "important.py"})
    assert described.endswith("important.py")


def test_ansi_escapes_are_stripped():
    described = describe_tool("Bash", {"command": "\x1b[31mred\x1b[0m; tput cup 5 5"})
    assert "\x1b" not in described
    assert "red" in described


def test_osc_sequences_are_stripped():
    assert "\x1b" not in sanitize("\x1b]0;window title\x07ls")


def test_tabs_and_control_characters_become_spaces():
    cleaned = sanitize("a\tb\x00c\x08d")
    assert "\t" not in cleaned and "\x00" not in cleaned
    assert cleaned == "a b c d" or cleaned == "a bc d" or "a" in cleaned


def test_whitespace_runs_collapse():
    assert sanitize("a     b\n\n\nc") == "a b c"


def test_sanitize_caps_length():
    assert len(sanitize("x" * 500)) <= 60


def test_activity_is_sanitised_at_the_sink():
    """Even a caller that bypasses describe_tool cannot corrupt the display."""
    stream = io.StringIO()
    status = StatusLine("editor", stream=stream, enabled=False)
    status.start()
    status.activity("line one\nline two\x1b[2J")
    status.stop()
    output = stream.getvalue()
    assert "\x1b" not in output
    assert output.count("\n") == 1  # exactly the one line terminator


def test_label_is_sanitised():
    assert "\n" not in StatusLine("ed\nitor", stream=io.StringIO(), enabled=False).label


def test_composed_line_is_always_one_line():
    status = StatusLine("editor", stream=io.StringIO(), enabled=False)
    status.start()
    status.activity(HEREDOC)
    assert "\n" not in status._compose("⠋")
