from __future__ import annotations

from lobscribe import markers


def test_parse_sections_records_role_heading_and_span():
    text = (
        "<!-- section: abstract -->\n"
        "## Abstract\n"
        "\n"
        "Body text.\n"
        "\n"
        "<!-- section: body -->\n"
        "## A Renamed Heading\n"
        "\n"
        "More text.\n"
    )
    sections = markers.parse_sections(text)
    assert [s.role for s in sections] == ["abstract", "body"]
    assert sections[0].heading_text == "Abstract"
    assert sections[1].heading_text == "A Renamed Heading"
    assert sections[0].heading_level == 2
    assert sections[0].end_line == 5
    assert "More text." in sections[1].body


def test_marker_without_heading_has_none():
    sections = markers.parse_sections("<!-- section: body -->\n\nJust prose.\n")
    assert sections[0].has_heading is False
    assert sections[0].heading_line is None


def test_markers_inside_code_fences_are_ignored():
    text = (
        "<!-- section: body -->\n"
        "## Body\n"
        "\n"
        "```\n"
        "<!-- section: bogus -->\n"
        "## Not a heading\n"
        "```\n"
    )
    sections = markers.parse_sections(text)
    assert [s.role for s in sections] == ["body"]
    assert [h[2] for h in markers.headings(text)] == ["Body"]


def test_markers_inside_display_math_are_ignored():
    text = "<!-- section: body -->\n## Body\n\n$$\n\\text{## not a heading}\n$$\n"
    assert [h[2] for h in markers.headings(text)] == ["Body"]


def test_strip_markers_removes_markers_and_collapses_blanks():
    text = "<!-- section: abstract -->\n## Abstract\n\nText.\n"
    stripped = markers.strip_markers(text)
    assert "<!-- section:" not in stripped
    assert stripped.startswith("## Abstract")


def test_strip_markers_keeps_markers_inside_code():
    text = "## Body\n\n```\n<!-- section: literal -->\n```\n"
    assert "<!-- section: literal -->" in markers.strip_markers(text)


def test_display_math_blocks_expose_content():
    text = "Prose.\n\n$$\na = b \\tag{1}\n$$\n\nMore.\n"
    blocks = markers.display_math_blocks(text)
    assert len(blocks) == 1
    open_line, content = blocks[0]
    assert open_line == 3
    assert "\\tag{1}" in content


def test_display_math_inside_code_fence_is_not_a_block():
    text = "```\n$$\na = b\n$$\n```\n"
    assert markers.display_math_blocks(text) == []


def test_word_count_excludes_code_math_and_structure():
    text = (
        "<!-- section: body -->\n"
        "## Heading Words Here\n"
        "\n"
        "one two three\n"
        "\n"
        "$$\n"
        "\\alpha + \\beta + \\gamma + \\delta\n"
        "$$\n"
        "\n"
        "```\n"
        "ignored ignored ignored\n"
        "```\n"
    )
    assert markers.word_count(text) == 3


def test_word_count_counts_inline_math_as_one_word():
    assert markers.word_count("the value $\\alpha + \\beta$ is small") == 5
