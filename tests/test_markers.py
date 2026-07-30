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


# --------------------------------------------------- marker attributes


def test_attributes_are_parsed():
    section = markers.parse_sections(
        "<!-- section: results max_words: 700 min_words: 100 "
        "steering: Report numbers. -->\n## Results\n"
    )[0]
    assert section.role == "results"
    assert section.max_words == 700
    assert section.min_words == 100
    assert section.steering == "Report numbers."


def test_attributes_may_appear_in_any_order():
    section = markers.parse_sections(
        "<!-- section: a steering: Do it. max_words: 5 -->\n## A\n"
    )[0]
    assert section.max_words == 5 and section.steering == "Do it."


def test_a_marker_may_span_lines():
    section = markers.parse_sections(
        "<!-- section: methods max_words: 900\n"
        "     steering: Formal procedure,\n"
        "     not a walkthrough. -->\n## Methods\n"
    )[0]
    assert section.max_words == 900
    assert section.steering == "Formal procedure, not a walkthrough."


def test_steering_may_contain_colons():
    """Only known keys terminate a value, so prose colons are safe."""
    section = markers.parse_sections(
        "<!-- section: a steering: State it. Note: no citations. e.g.: none. -->\n## A\n"
    )[0]
    assert section.steering == "State it. Note: no citations. e.g.: none."
    assert section.role == "a"


def test_a_marker_with_no_attributes_still_works():
    section = markers.parse_sections("<!-- section: body -->\n## Body\n")[0]
    assert section.role == "body"
    assert section.max_words is None and section.steering == ""


def test_a_non_numeric_limit_is_a_problem():
    section = markers.parse_sections("<!-- section: a max_words: lots -->\n## A\n")[0]
    assert any("whole number" in p for p in section.problems)


def test_a_misspelled_key_is_flagged():
    """It cannot terminate a value, so it would silently become prose."""
    section = markers.parse_sections("<!-- section: a max_word: 60 -->\n## A\n")[0]
    assert any("misspelling" in p for p in section.problems)
    assert not section.role_is_valid  # the stray text landed in the role


def test_role_case_is_normalised():
    assert markers.parse_sections("<!-- section: Results -->\n## R\n")[0].role == "results"


def test_signature_captures_order_and_constraints():
    a = markers.parse_sections("<!-- section: x max_words: 5 -->\n## X\n")
    b = markers.parse_sections("<!-- section: x max_words: 6 -->\n## X\n")
    assert markers.signature(a) != markers.signature(b)


def test_signature_ignores_prose_changes():
    a = markers.parse_sections("<!-- section: x -->\n## X\n\nfirst text\n")
    b = markers.parse_sections("<!-- section: x -->\n## X\n\nrewritten text\n")
    assert markers.signature(a) == markers.signature(b)


def test_display_title_prefers_the_heading():
    section = markers.parse_sections("<!-- section: methods -->\n## Sample Prep\n")[0]
    assert section.display_title == "Sample Prep"


def test_strip_removes_a_multiline_marker():
    stripped = markers.strip_markers(
        "<!-- section: a max_words: 5\n     steering: Do it. -->\n## A\n\nText.\n"
    )
    assert "section:" not in stripped
    assert stripped.startswith("## A")


def test_a_marker_inside_a_fence_is_documentation():
    text = "<!-- section: a -->\n## A\n\n```markdown\n<!-- section: example -->\n```\n"
    assert [s.role for s in markers.parse_sections(text)] == ["a"]


def test_a_marker_in_a_code_span_is_documentation():
    text = "<!-- section: a -->\n## A\n\nWrite `<!-- section: role -->` above it.\n"
    assert [s.role for s in markers.parse_sections(text)] == ["a"]


def test_documented_markers_survive_stripping():
    text = "<!-- section: a -->\n## A\n\nUse `<!-- section: role -->` like so.\n"
    stripped = markers.strip_markers(text)
    assert "`<!-- section: role -->`" in stripped
    assert not stripped.startswith("<!-- section: a")
