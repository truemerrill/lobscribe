"""The terminal status line."""

from __future__ import annotations

import io

from lobscribe.progress import StatusLine, describe_tool, format_duration, format_tokens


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
