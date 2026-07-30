"""Markdown → LaTeX conversion."""

from __future__ import annotations

from lobscribe.latexconv import ConversionOptions, convert_inline, to_latex

from .conftest import CLEAN_DRAFT


def convert(config, text: str, **kwargs) -> str:
    return to_latex(text, config.spec, ConversionOptions(**kwargs))


# ------------------------------------------------------------------- structure


def test_abstract_role_becomes_an_abstract_environment(config):
    out = convert(config, CLEAN_DRAFT)
    assert r"\begin{abstract}" in out
    assert r"\end{abstract}" in out
    assert r"\section{Abstract}" not in out


def test_sections_get_role_labels(config):
    out = convert(config, CLEAN_DRAFT)
    assert r"\section{Body}" in out
    assert r"\label{sec:body}" in out


def test_renamed_heading_keeps_its_text(config):
    out = convert(config, CLEAN_DRAFT.replace("## Body", "## Scaling Construction"))
    assert r"\section{Scaling Construction}" in out
    assert r"\label{sec:body}" in out


def test_markers_are_not_emitted(config):
    assert "<!-- section:" not in convert(config, CLEAN_DRAFT)


# --------------------------------------------------------------------- figures


def test_author_figure_label_survives_conversion(config):
    """LaTeX would renumber A1 to 1 and break every in-text reference."""
    out = convert(config, CLEAN_DRAFT)
    assert r"\renewcommand{\thefigure}{A1}" in out
    assert r"\label{fig:A1}" in out
    assert "Figure A1 shows the scan" in out  # in-text reference left alone


def test_figure_extension_is_swapped_for_the_vector_version(config):
    out = convert(config, CLEAN_DRAFT, figure_ext=".pdf")
    assert "{output/scan.pdf}" in out
    assert "scan.png" not in out


def test_figure_extension_can_be_preserved(config):
    out = convert(config, CLEAN_DRAFT, figure_ext="")
    assert "{output/scan.png}" in out


def test_caption_text_excludes_the_label_prefix(config):
    out = convert(config, CLEAN_DRAFT)
    assert r"\caption{Measured error across the scan.}" in out


def test_multiline_caption_is_collected_whole(config):
    """A wrapped caption must not leak its tail into the body."""
    draft = CLEAN_DRAFT.replace(
        "*Figure A1. Measured error across the scan.*",
        "*Figure A1. Measured error across the scan, compared with\n"
        "the predicted bound over the full range.*",
    )
    out = convert(config, draft)
    assert (
        r"\caption{Measured error across the scan, compared with "
        r"the predicted bound over the full range.}" in out
    )
    assert not any(line.strip().endswith("*") for line in out.splitlines())


def test_image_without_caption_still_converts(config):
    draft = CLEAN_DRAFT.replace("*Figure A1. Measured error across the scan.*\n", "")
    out = convert(config, draft)
    assert r"\includegraphics" in out
    assert r"\caption" not in out


# ------------------------------------------------------------------- equations


def test_tagged_equation_keeps_its_author_number(config):
    out = convert(config, CLEAN_DRAFT)
    assert r"\begin{equation}" in out
    assert r"\tag{1}" in out


def test_untagged_display_math_is_unnumbered(config):
    draft = CLEAN_DRAFT.replace(" \\tag{1}", "").replace(
        ", and the relation is set out in Eq. (1)", ""
    )
    out = convert(config, draft)
    assert r"\begin{equation*}" in out


def test_equation_references_are_left_as_written(config):
    assert "Eq. (1)" in convert(config, CLEAN_DRAFT)


# ------------------------------------------------------------------- references


def test_references_become_a_bibliography(config):
    out = convert(config, CLEAN_DRAFT)
    assert r"\begin{thebibliography}" in out
    assert r"\bibitem{ref1}" in out
    assert r"\bibitem{ref2}" in out
    assert r"\section{References}" not in out


def test_citations_become_cite_commands(config):
    out = convert(config, CLEAN_DRAFT)
    assert r"\cite{ref1}" in out
    assert r"\cite{ref2}" in out


def test_multiple_citation_becomes_one_command(config):
    out = convert(config, CLEAN_DRAFT.replace("[1], not", "[1,2], not"))
    assert r"\cite{ref1,ref2}" in out


# ---------------------------------------------------------------- inline markup


def test_bold_and_emphasis(config):
    options = ConversionOptions()
    assert convert_inline("**loud** and *soft*", options) == r"\textbf{loud} and \emph{soft}"


def test_code_span_becomes_texttt(config):
    assert r"\texttt{draft.md}" in convert_inline("see `draft.md`", ConversionOptions())


def test_specials_are_escaped_outside_math():
    out = convert_inline("50% of A&B costs #1", ConversionOptions())
    assert out == r"50\% of A\&B costs \#1"


def test_math_is_never_escaped():
    out = convert_inline(r"the value $a_1 \times 100\%$ holds", ConversionOptions())
    assert r"$a_1 \times 100\%$" in out
    assert r"a\_1" not in out


def test_existing_latex_commands_survive_escaping():
    out = convert_inline(r"see \emph{A\&B} now", ConversionOptions())
    assert r"\emph{A\&B}" in out


def test_underscore_outside_math_is_escaped():
    assert convert_inline("file_name here", ConversionOptions()) == r"file\_name here"


# ------------------------------------------------------------------ block types


def test_bullet_list_becomes_itemize(config):
    draft = CLEAN_DRAFT.replace("## Body\n", "## Body\n\n- first\n- second\n")
    out = convert(config, draft)
    assert r"\begin{itemize}" in out
    assert r"\item first" in out


def test_numbered_list_becomes_enumerate(config):
    draft = CLEAN_DRAFT.replace("## Body\n", "## Body\n\n1. first\n2. second\n")
    out = convert(config, draft)
    assert r"\begin{enumerate}" in out


def test_pipe_table_becomes_tabular(config):
    table = "\n| a | b |\n| --- | ---: |\n| 1 | 2 |\n"
    out = convert(config, CLEAN_DRAFT.replace("## Body\n", "## Body\n" + table))
    assert r"\begin{tabular}{lr}" in out
    assert r"1 & 2 \\" in out


def test_code_fence_becomes_verbatim(config):
    draft = CLEAN_DRAFT.replace("## Body\n", "## Body\n\n```\nraw $text_here\n```\n")
    out = convert(config, draft)
    assert r"\begin{verbatim}" in out
    assert "raw $text_here" in out  # untouched inside verbatim


# --------------------------------------------------- LaTeX-hostile prose survives


def test_bare_caret_is_escaped_not_passed_through():
    """A raw `^` outside math is `Missing $ inserted` — a fatal pdflatex error."""
    out = convert_inline("3.48 x 10^11 total", ConversionOptions())
    assert "^" not in out
    assert r"\textasciicircum{}" in out


def test_bare_tilde_is_escaped():
    assert r"\textasciitilde{}" in convert_inline("approx ~5 items", ConversionOptions())


def test_unicode_times_becomes_math():
    """The T1 font encoding cannot render U+00D7."""
    out = convert_inline("3.48 × 10 items", ConversionOptions())
    assert "×" not in out
    assert r"$\times$" in out


def test_unicode_greek_in_prose_becomes_math():
    out = convert_inline("the ratio ρ grows", ConversionOptions())
    assert "ρ" not in out
    assert r"$\rho$" in out


def test_unicode_inside_math_is_left_alone():
    out = convert_inline(r"$a \times b$ and × outside", ConversionOptions())
    assert out.count(r"$\times$") == 1
    assert r"$a \times b$" in out
