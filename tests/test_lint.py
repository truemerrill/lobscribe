"""Linter behaviour, rule by rule.

Each test plants exactly one defect in an otherwise clean draft and asserts the
matching code fires, so a failure names the rule that broke.
"""

from __future__ import annotations

import pytest

from lobscribe.lint import lint

from .conftest import CLEAN_DRAFT


def codes(report) -> set[str]:
    return {finding.code for finding in report.findings}


def error_codes(report) -> set[str]:
    return {finding.code for finding in report.errors}


def test_clean_draft_passes(config, project):
    report = lint(CLEAN_DRAFT, config.spec, root=project)
    assert report.ok, report.render()
    assert not report.errors


def test_missing_required_section(config, project):
    draft = CLEAN_DRAFT.replace("<!-- section: references -->\n## References\n", "")
    report = lint(draft, config.spec, root=project)
    assert "structure/missing-section" in error_codes(report)


def test_sections_out_of_order(config, project):
    body_start = CLEAN_DRAFT.index("<!-- section: body -->")
    refs_start = CLEAN_DRAFT.index("<!-- section: references -->")
    reordered = (
        CLEAN_DRAFT[:body_start]
        + CLEAN_DRAFT[refs_start:]
        + CLEAN_DRAFT[body_start:refs_start]
    )
    report = lint(reordered, config.spec, root=project)
    assert "structure/out-of-order" in error_codes(report)


def test_no_markers_at_all(config, project):
    draft = "\n".join(
        line for line in CLEAN_DRAFT.splitlines() if not line.startswith("<!-- section:")
    )
    report = lint(draft, config.spec, root=project)
    assert "structure/no-markers" in error_codes(report)


def test_unknown_marker_role(config, project):
    draft = CLEAN_DRAFT.replace("<!-- section: body -->", "<!-- section: middle -->")
    report = lint(draft, config.spec, root=project)
    assert "structure/unknown-role" in error_codes(report)


def test_marker_without_heading(config, project):
    draft = CLEAN_DRAFT.replace("<!-- section: body -->\n## Body\n", "<!-- section: body -->\n")
    report = lint(draft, config.spec, root=project)
    assert "structure/missing-heading" in error_codes(report)


def test_fixed_heading_cannot_be_renamed(config, project):
    draft = CLEAN_DRAFT.replace("## Abstract", "## Overview")
    report = lint(draft, config.spec, root=project)
    assert "structure/heading-renamed" in error_codes(report)


def test_renameable_heading_is_allowed(config, project):
    draft = CLEAN_DRAFT.replace("## Body", "## Measurement and Analysis")
    report = lint(draft, config.spec, root=project)
    assert "structure/heading-renamed" not in error_codes(report)


def test_section_word_limit(config, project):
    padding = " ".join(["word"] * 100)
    draft = CLEAN_DRAFT.replace(
        "A short statement of the result.", f"A short statement. {padding}"
    )
    report = lint(draft, config.spec, root=project)
    assert "structure/section-too-long" in error_codes(report)


def test_working_notes_leak(config, project):
    draft = CLEAN_DRAFT.replace("## Body", "## Scratch notes")
    report = lint(draft, config.spec, root=project)
    assert "hygiene/working-notes-leak" in error_codes(report)


# ------------------------------------------------------------------------ figures


def test_missing_figure_file(config, project):
    (project / "output/scan.png").unlink()
    report = lint(CLEAN_DRAFT, config.spec, root=project)
    assert "figures/missing-file" in error_codes(report)


def test_dangling_figure_reference(config, project):
    draft = CLEAN_DRAFT.replace("Figure A1 shows the scan", "Figure A7 shows the scan")
    report = lint(draft, config.spec, root=project)
    assert "figures/dangling-reference" in error_codes(report)


def test_unreferenced_figure(config, project):
    draft = CLEAN_DRAFT.replace("Figure A1 shows the scan, and the", "The")
    report = lint(draft, config.spec, root=project)
    assert "figures/unreferenced" in error_codes(report)


def test_image_without_caption(config, project):
    draft = CLEAN_DRAFT.replace("*Figure A1. Measured error across the scan.*\n", "")
    report = lint(draft, config.spec, root=project)
    assert "figures/missing-caption" in error_codes(report)


def test_figure_reference_split_across_lines_is_found(config, project):
    """Hard-wrapped prose must not hide a reference from the checker."""
    draft = CLEAN_DRAFT.replace("Figure A1 shows the scan", "Figure\nA1 shows the scan")
    report = lint(draft, config.spec, root=project)
    assert "figures/unreferenced" not in error_codes(report)


# ---------------------------------------------------------------------- citations


def test_undefined_citation(config, project):
    draft = CLEAN_DRAFT.replace("not the norm-based one [2]", "not the norm-based one [9]")
    report = lint(draft, config.spec, root=project)
    assert "citations/undefined" in error_codes(report)


def test_uncited_reference_is_a_warning(config, project):
    draft = CLEAN_DRAFT.replace(", not the norm-based one [2]", "")
    report = lint(draft, config.spec, root=project)
    assert "citations/uncited" in codes(report)
    assert "citations/uncited" not in error_codes(report)


def test_citations_out_of_first_appearance_order(config, project):
    draft = CLEAN_DRAFT.replace(
        "the invariant quantity [1], not the norm-based one [2]",
        "the invariant quantity [2], not the norm-based one [1]",
    )
    report = lint(draft, config.spec, root=project)
    assert "citations/out-of-order" in error_codes(report)


def test_reference_numbering_gap(config, project):
    draft = CLEAN_DRAFT.replace("[2] B. Writer", "[3] B. Writer").replace(
        "norm-based one [2]", "norm-based one [3]"
    )
    report = lint(draft, config.spec, root=project)
    assert "citations/non-contiguous" in error_codes(report)


def test_bracketed_non_citation_is_ignored(config, project):
    """`[Eq. (1)]` is not a citation and must not be treated as one."""
    draft = CLEAN_DRAFT.replace("set out in Eq. (1)", "set out in [Eq. (1)]")
    report = lint(draft, config.spec, root=project)
    assert "citations/undefined" not in error_codes(report)


# ---------------------------------------------------------------------- equations


def test_dangling_equation_reference(config, project):
    draft = CLEAN_DRAFT.replace("set out in Eq. (1)", "set out in Eq. (4)")
    report = lint(draft, config.spec, root=project)
    assert "equations/dangling-reference" in error_codes(report)


def test_unreferenced_equation(config, project):
    draft = CLEAN_DRAFT.replace(", and the relation is set out in Eq. (1)", "")
    report = lint(draft, config.spec, root=project)
    assert "equations/unreferenced" in error_codes(report)


def test_equation_numbering_gap(config, project):
    draft = CLEAN_DRAFT.replace("\\tag{1}", "\\tag{2}").replace("Eq. (1)", "Eq. (2)")
    report = lint(draft, config.spec, root=project)
    assert "equations/non-sequential" in error_codes(report)


# ----------------------------------------------------------------------- document


def test_forbidden_phrase_warns(config, project):
    draft = CLEAN_DRAFT.replace(
        "The measured error tracks", "It is worth noting that the measured error tracks"
    )
    report = lint(draft, config.spec, root=project)
    assert "register/filler-phrase" in codes(report)
    assert report.ok  # a warning must not block approval


def test_forbidden_phrase_split_across_lines_warns(config, project):
    draft = CLEAN_DRAFT.replace(
        "The measured error tracks", "It is worth\nnoting that the measured error tracks"
    )
    report = lint(draft, config.spec, root=project)
    assert "register/filler-phrase" in codes(report)


def test_document_word_limit(config, project):
    draft = CLEAN_DRAFT + "\n" + " ".join(["filler"] * 600)
    report = lint(draft, config.spec, root=project)
    assert "document/too-long" in error_codes(report)


def test_todo_marker_warns(config, project):
    draft = CLEAN_DRAFT.replace("## Body", "## Body\n\nTODO: finish this section.")
    report = lint(draft, config.spec, root=project)
    assert "hygiene/todo" in codes(report)


def test_code_blocks_are_not_scanned(config, project):
    """Markup inside a fenced block is literal text, not structure."""
    draft = CLEAN_DRAFT.replace(
        "## Body\n",
        "## Body\n\n```\n<!-- section: bogus -->\n## Not A Heading\nTODO\n```\n",
    )
    report = lint(draft, config.spec, root=project)
    assert "structure/unknown-role" not in error_codes(report)
    assert "hygiene/todo" not in codes(report)


@pytest.mark.parametrize("severity_gate", [True, False])
def test_warnings_never_block(config, project, severity_gate):
    draft = CLEAN_DRAFT.replace("## Body", "## Body\n\nTODO check this.")
    report = lint(draft, config.spec, root=project)
    assert report.warnings
    assert report.ok


# ------------------------------------------------------- scripts outside of math


def test_bare_superscript_in_prose_warns(config, project):
    """`10^11` in prose is a hard pdflatex failure if passed through raw."""
    draft = CLEAN_DRAFT.replace("the invariant quantity", "a value of 3.5 x 10^11")
    report = lint(draft, config.spec, root=project)
    assert "notation/unmathed-script" in codes(report)
    assert report.ok  # advisory: the converter escapes it so the build survives


def test_script_already_inside_math_does_not_warn(config, project):
    draft = CLEAN_DRAFT.replace("the invariant quantity", "a value of $3.5 \\times 10^{11}$")
    report = lint(draft, config.spec, root=project)
    assert "notation/unmathed-script" not in codes(report)


def test_bare_script_warnings_are_capped(config, project):
    noise = " ".join(f"x_{i} and y^{i}" for i in range(20))
    draft = CLEAN_DRAFT.replace("The measured error tracks", f"{noise} The measured error tracks")
    report = lint(draft, config.spec, root=project)
    script_warnings = [f for f in report.warnings if f.code == "notation/unmathed-script"]
    assert len(script_warnings) <= 6  # capped, plus one summary line
    assert any("more script" in f.message for f in script_warnings)


def test_env_var_name_is_not_a_subscript(config, project):
    """OUTLINE_API_TOKEN is an identifier; flagging it as math would be noise."""
    draft = CLEAN_DRAFT.replace("The measured error", "Set OUTLINE_API_TOKEN first. The measured error")
    report = lint(draft, config.spec, root=project)
    assert "notation/unmathed-script" not in codes(report)


def test_snake_case_config_key_is_not_a_subscript(config, project):
    draft = CLEAN_DRAFT.replace("The measured error", "Set max_rounds and figure_ext. The measured error")
    report = lint(draft, config.spec, root=project)
    assert "notation/unmathed-script" not in codes(report)


def test_script_inside_a_code_span_does_not_warn(config, project):
    draft = CLEAN_DRAFT.replace("The measured error", "Use `x^2` verbatim. The measured error")
    report = lint(draft, config.spec, root=project)
    assert "notation/unmathed-script" not in codes(report)


def test_real_subscript_still_warns(config, project):
    draft = CLEAN_DRAFT.replace("The measured error", "The value A_0 grows. The measured error")
    report = lint(draft, config.spec, root=project)
    assert "notation/unmathed-script" in codes(report)


def test_check_equations_false_disables_equation_checks(project):
    """A README documenting `Eq. (4)` as an example is not referencing equation 4."""
    from lobscribe.config import load_config

    from .conftest import MINIMAL_CONFIG

    path = project / "lobscribe.toml"
    path.write_text(
        MINIMAL_CONFIG.replace('citation_style = "numeric"', 'citation_style = "numeric"\ncheck_equations = false'),
        encoding="utf-8",
    )
    spec = load_config(path).spec
    draft = CLEAN_DRAFT.replace("set out in Eq. (1)", "written as Eq. (4) by convention")
    report = lint(draft, spec, root=project)
    assert "equations/dangling-reference" not in error_codes(report)
