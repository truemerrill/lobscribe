"""Human comments in the draft."""

from __future__ import annotations

from lobscribe import comments, markers
from lobscribe.lint import lint

from .conftest import CLEAN_DRAFT

PAIRED = (
    "<!-- comment: Please move this to the appendix -->\n"
    "<!-- resolved: Moved to Appendix A. -->\n"
)


# ------------------------------------------------------------------- parsing


def test_parses_an_open_comment_with_its_line():
    found = comments.parse("Prose.\n\n<!-- comment: fix this -->\n\nMore.\n")
    assert len(found) == 1
    assert found[0].text == "fix this"
    assert found[0].line == 3
    assert not found[0].resolved


def test_resolution_pairs_by_adjacency():
    found = comments.parse(f"Prose.\n\n{PAIRED}\nMore.\n")
    assert len(found) == 1
    assert found[0].resolved
    assert found[0].resolution == "Moved to Appendix A."


def test_blank_lines_between_a_pair_still_count():
    found = comments.parse(
        "<!-- comment: do it -->\n\n<!-- resolved: done -->\n"
    )
    assert found[0].resolved


def test_intervening_prose_breaks_the_pair():
    """A resolution must sit directly beneath its comment, not merely after it."""
    found = comments.parse(
        "<!-- comment: do it -->\n\nSome prose.\n\n<!-- resolved: done -->\n"
    )
    assert not found[0].resolved


def test_multiline_comment_is_read_whole():
    found = comments.parse(
        "<!-- comment: this spans\ntwo lines of text -->\n"
    )
    assert found[0].text == "this spans two lines of text"


def test_comment_records_its_enclosing_section():
    draft = CLEAN_DRAFT.replace(
        "The measured error tracks", "<!-- comment: check this -->\nThe measured error tracks"
    )
    found = comments.parse(draft)
    assert found[0].section == "body"


def test_comment_captures_surrounding_prose_as_an_anchor():
    draft = "Above the comment.\n\n<!-- comment: what is this -->\n\nBelow the comment.\n"
    found = comments.parse(draft)
    assert "Above the comment." in found[0].before
    assert "Below the comment." in found[0].after


def test_orphan_resolution_is_detected():
    orphans = comments.orphan_resolutions("Prose.\n\n<!-- resolved: I did a thing -->\n")
    assert orphans == [(3, "I did a thing")]


def test_paired_resolution_is_not_an_orphan():
    assert comments.orphan_resolutions(PAIRED) == []


# ------------------------------------------------------------- diffing phases


def test_deleted_comment_is_detected():
    before = comments.parse("<!-- comment: keep me -->\n")
    after = comments.parse("nothing here\n")
    missing = comments.deleted_between(before, after)
    assert [c.text for c in missing] == ["keep me"]


def test_resolving_a_comment_is_not_a_deletion():
    before = comments.parse("<!-- comment: Please move this to the appendix -->\n")
    after = comments.parse(PAIRED)
    assert comments.deleted_between(before, after) == []


def test_newly_resolved_is_reported():
    before = comments.parse("<!-- comment: Please move this to the appendix -->\n")
    after = comments.parse(PAIRED)
    assert [c.resolution for c in comments.newly_resolved(before, after)] == [
        "Moved to Appendix A."
    ]


def test_already_resolved_is_not_reported_again():
    before = comments.parse(PAIRED)
    assert comments.newly_resolved(before, comments.parse(PAIRED)) == []


# ------------------------------------------------------------------ masking


def test_mask_preserves_line_numbering():
    text = "a\n<!-- comment: spans\ntwo lines -->\nb\n"
    assert len(comments.mask(text).splitlines()) == len(text.splitlines())


def test_comment_text_does_not_count_toward_words():
    plain = "one two three\n"
    with_comment = "one two three\n\n<!-- comment: four five six seven eight -->\n"
    assert markers.word_count(plain) == markers.word_count(with_comment)


def test_comment_text_does_not_trip_the_filler_check(config, project):
    """A human writing "it is worth noting" in a comment is not the author's prose."""
    draft = CLEAN_DRAFT.replace(
        "## Body", "## Body\n\n<!-- comment: it is worth noting this is unclear -->"
    )
    report = lint(draft, config.spec, root=project)
    assert "register/filler-phrase" not in {f.code for f in report.findings}


# -------------------------------------------------------------------- gating


def test_open_comment_blocks_approval(config, project):
    draft = CLEAN_DRAFT.replace("## Body", "## Body\n\n<!-- comment: rewrite this -->")
    report = lint(draft, config.spec, root=project)
    assert not report.ok
    assert "comment/unresolved" in {f.code for f in report.errors}


def test_resolved_comment_does_not_block(config, project):
    draft = CLEAN_DRAFT.replace("## Body", f"## Body\n\n{PAIRED}")
    report = lint(draft, config.spec, root=project)
    assert report.ok, report.render()


def test_orphan_resolution_is_an_error(config, project):
    draft = CLEAN_DRAFT.replace("## Body", "## Body\n\n<!-- resolved: nothing asked -->")
    report = lint(draft, config.spec, root=project)
    assert "comment/orphan-resolution" in {f.code for f in report.errors}


# ------------------------------------------------------------------ stripping


def test_strip_removes_both_tags():
    stripped = comments.strip(f"# Head\n\n{PAIRED}\nProse.\n")
    assert "comment:" not in stripped
    assert "resolved:" not in stripped
    assert "Prose." in stripped


def test_strip_leaves_other_html_comments_alone():
    """Only lobscribe's own tags are removed; the author's markup is theirs."""
    assert "<!-- keep me -->" in comments.strip("<!-- keep me -->\n\nProse.\n")


# ---------------------------------------------------------------- prompt text


def test_writer_prompt_forbids_deleting_and_shows_the_form():
    found = comments.parse("<!-- comment: move this -->\n")
    block = comments.render_for_prompt(found, for_writer=True)
    assert "Never delete or reword a comment" in block
    assert "<!-- resolved:" in block
    assert "move this" in block


def test_reviewer_prompt_asks_for_verification_not_relay():
    found = comments.parse(PAIRED)
    block = comments.render_for_prompt(found, for_writer=False)
    assert "cannot approve" in block
    assert "a claim, not evidence" in block


def test_no_comments_means_no_block():
    assert comments.render_for_prompt([], for_writer=True) == ""


# ------------------------------------- tags that are documentation, not machinery


DOCUMENTING = """\
<!-- section: docs -->
## Using comments

Write a note like this:

```markdown
<!-- comment: this claim needs a citation -->
```

The writer answers by appending a `<!-- resolved: ... -->` tag beneath it.
"""


def test_a_tag_inside_a_fence_is_not_a_real_comment():
    """A document explaining this syntax must not be read as using it."""
    assert comments.parse(DOCUMENTING) == []


def test_a_tag_inside_a_code_span_is_not_an_orphan_resolution():
    assert comments.orphan_resolutions(DOCUMENTING) == []


def test_documenting_the_syntax_does_not_block_approval(config, project):
    report = lint(DOCUMENTING, config.spec, root=project)
    assert "comment/unresolved" not in {f.code for f in report.errors}
    assert "comment/orphan-resolution" not in {f.code for f in report.errors}


def test_documented_tags_survive_publication():
    """Stripping must not gut a document that explains the syntax."""
    stripped = comments.strip(DOCUMENTING)
    assert "<!-- comment: this claim needs a citation -->" in stripped
    assert "`<!-- resolved: ... -->`" in stripped


def test_a_real_comment_beside_documented_ones_still_counts():
    draft = DOCUMENTING + "\n<!-- comment: but fix this bit -->\n"
    found = comments.parse(draft)
    assert [c.text for c in found] == ["but fix this bit"]
