"""Deterministic validation of a draft against its spec.

This exists because an LLM reviewer is good at judgement and bad at bookkeeping.
Asking a reviewer to confirm that citation [7] has a References entry burns
tokens on something a regex settles, and it fails silently when the reviewer's
attention is elsewhere. So the mechanical checks live here, their results are
handed to the reviewer as established fact, and the reviewer spends its budget
on argument, structure, and register instead.

Errors block approval. Warnings are advisory and surface in the report.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import click

from . import comments as comments_mod
from . import markers
from .spec import DocumentSpec

IMAGE_RE = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<path>[^)\s]+)(?:\s+\"[^\"]*\")?\)")
TODO_RE = re.compile(r"\b(TODO|FIXME|XXX|TBD)\b")

INLINE_MATH_RE = re.compile(r"\$[^$\n]*\$")
CODE_SPAN_RE = re.compile(r"`[^`\n]*`")

# A superscript or subscript written in prose rather than inside math, e.g.
# "3.48 × 10^11". The LaTeX target escapes it so the build still succeeds, but it
# then typesets as a literal caret, which is not what the author meant. Checked
# against prose with math and code spans masked out.
BARE_SCRIPT_RE = re.compile(
    r"(?P<base>[0-9A-Za-z.]+)(?P<op>[\^_])(?P<script>\{[^}\n]{0,24}\}|[0-9A-Za-z+-]+)"
)


def _is_identifier(base: str, op: str, script: str) -> bool:
    """Is this a name like OUTLINE_API_TOKEN rather than a subscript like A_0?

    Identifiers join whole words with underscores, so both sides are multi-character.
    Subscripts attach a short index to a short symbol: A_0, t_i, DA_0. A caret is
    never part of an identifier, so it always falls through to the warning.
    """
    return op == "_" and len(base) >= 2 and len(script) >= 2


REFERENCES_HEADING_RE = re.compile(r"^\s*(references|bibliography|works cited)\s*$", re.I)
REFERENCE_ROLES = ("references", "bibliography")

ERROR = "error"
WARNING = "warning"


@dataclass(frozen=True)
class Finding:
    severity: str
    code: str
    message: str
    line: int | None = None

    def render(self, *, color: bool = False) -> str:
        where = f"line {self.line}: " if self.line else ""
        mark = "✗" if self.severity == ERROR else "⚠"
        code = f"[{self.code}]"
        if color:
            mark = click.style(mark, fg="red" if self.severity == ERROR else "yellow", bold=True)
            code = click.style(code, dim=True)
        return f"  {mark} {where}{self.message}  {code}"


@dataclass
class LintReport:
    findings: list[Finding] = field(default_factory=list)
    checked: list[str] = field(default_factory=list)

    def add(self, severity: str, code: str, message: str, line: int | None = None) -> None:
        self.findings.append(Finding(severity, code, message, line))

    def error(self, code: str, message: str, line: int | None = None) -> None:
        self.add(ERROR, code, message, line)

    def warn(self, code: str, message: str, line: int | None = None) -> None:
        self.add(WARNING, code, message, line)

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == ERROR]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == WARNING]

    @property
    def ok(self) -> bool:
        """True when nothing blocks approval. Warnings do not block."""
        return not self.errors

    def render(self, *, show_passed: bool = True, color: bool = False) -> str:
        """Render the report.

        `color` is off by default and must stay that way for the transcript and
        for the text handed to a model — ANSI escapes in either would be noise at
        best. Only terminal output asks for it.
        """
        lines: list[str] = []
        if show_passed and self.checked:
            tick = click.style("✓", fg="green", bold=True) if color else "✓"
            for name in self.checked:
                lines.append(f"  {tick} {name}")
        ordered = sorted(
            self.findings,
            key=lambda f: (f.severity != ERROR, f.line if f.line is not None else 0),
        )
        lines.extend(f.render(color=color) for f in ordered)
        n_err, n_warn = len(self.errors), len(self.warnings)
        if n_err or n_warn:
            summary = (
                f"  {n_err} error{'s' if n_err != 1 else ''}, "
                f"{n_warn} warning{'s' if n_warn != 1 else ''}"
            )
            if color:
                summary = click.style(summary, fg="red" if n_err else "yellow")
            lines.append(summary)
        else:
            lines.append(click.style("  clean", fg="green") if color else "  clean")
        return "\n".join(lines)

    def summary(self) -> str:
        return f"{len(self.errors)} errors, {len(self.warnings)} warnings"


# --------------------------------------------------------------------- helpers


def _prose_lines(text: str) -> list[str]:
    """Lines with code, display math, and HTML comments blanked out.

    Line numbering is preserved throughout so findings still point at the right
    place. Comments are masked because they are never published: a human comment
    reading "it is worth noting this is unclear" must not be reported as filler
    prose in the author's own writing.
    """
    masked = comments_mod.mask(text)
    lines = masked.splitlines()
    code = markers.code_mask(text)
    return ["" if (i < len(code) and code[i]) else line for i, line in enumerate(lines)]


def _finditer_lines(
    pattern: re.Pattern[str], lines: list[str], span: tuple[int, int] | None = None
) -> list[tuple[int, re.Match[str]]]:
    """Run `pattern` per line. For patterns that are genuinely line-anchored.

    `span` is an inclusive 1-based line range to restrict the search to.
    """
    out: list[tuple[int, re.Match[str]]] = []
    for i, line in enumerate(lines):
        lineno = i + 1
        if span is not None and not (span[0] <= lineno <= span[1]):
            continue
        for m in pattern.finditer(line):
            out.append((lineno, m))
    return out


class Flow:
    """Prose flattened to one string, with each offset mapped back to its line.

    Drafts are hard-wrapped, so anything matched per-line is invisible when it
    straddles a line break — "Figure\\nA1", "Eq.\\n(5)", or a filler phrase split
    mid-sentence. Flattening line breaks to single spaces lets a pattern written
    with ordinary literal spaces match regardless of wrapping, and the offset map
    still reports the line the match started on.
    """

    def __init__(
        self,
        lines: list[str],
        *,
        mask_inline_math: bool = False,
        mask_code_spans: bool = False,
    ) -> None:
        chunks: list[str] = []
        linenos: list[int] = []
        for index, line in enumerate(lines):
            lineno = index + 1
            # Blank the span but keep its width, so offsets still map to lines.
            if mask_inline_math:
                line = INLINE_MATH_RE.sub(lambda m: " " * len(m.group(0)), line)
            if mask_code_spans:
                line = CODE_SPAN_RE.sub(lambda m: " " * len(m.group(0)), line)
            chunks.append(line)
            linenos.extend([lineno] * len(line))
            chunks.append(" ")  # the line break itself
            linenos.append(lineno)
        self.text = "".join(chunks)
        self._linenos = linenos

    def lineno(self, offset: int) -> int:
        if not self._linenos:
            return 1
        return self._linenos[min(offset, len(self._linenos) - 1)]

    def finditer(
        self, pattern: re.Pattern[str], span: tuple[int, int] | None = None
    ) -> list[tuple[int, re.Match[str]]]:
        out: list[tuple[int, re.Match[str]]] = []
        for match in pattern.finditer(self.text):
            lineno = self.lineno(match.start())
            if span is not None and not (span[0] <= lineno <= span[1]):
                continue
            out.append((lineno, match))
        return out


def _references_span(text: str, sections: list[markers.Section]) -> tuple[int, int] | None:
    """Inclusive 1-based line range of the references section, if it can be located."""
    total = len(text.splitlines())
    for section in sections:
        if section.role in REFERENCE_ROLES:
            return (section.start_line, section.end_line)
    for lineno, _level, title in markers.headings(text):
        if REFERENCES_HEADING_RE.match(title):
            return (lineno, total)
    return None


def _parse_numbers(raw: str) -> list[int]:
    return [int(part) for part in re.split(r"\s*,\s*", raw.strip()) if part.strip().isdigit()]


def _dedupe_preserving_order(values: list[int]) -> list[int]:
    seen: set[int] = set()
    out: list[int] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


# ---------------------------------------------------------------------- checks


def lint(text: str, spec: DocumentSpec, *, root: Path | None = None) -> LintReport:
    """Validate `text` against `spec`. `root` resolves relative figure paths."""
    report = LintReport()
    sections = markers.parse_sections(text)
    prose = _prose_lines(text)
    flow = Flow(prose)
    math_free = Flow(prose, mask_inline_math=True, mask_code_spans=True)
    ref_span = _references_span(text, sections)

    _check_structure(report, text, spec, sections)
    _check_figures(report, spec, prose, flow, root)
    _check_citations(report, spec, prose, flow, ref_span)
    _check_equations(report, text, spec, flow)
    _check_document(report, text, spec, flow, math_free)
    _check_comments(report, text)
    return report


def _check_structure(
    report: LintReport,
    text: str,
    spec: DocumentSpec,
    sections: list[markers.Section],
) -> None:
    if not spec.sections:
        return

    if not sections:
        report.error(
            "structure/no-markers",
            "no section markers found; every section needs a `<!-- section: role -->` "
            "comment above its heading",
        )
        return

    known = set(spec.roles)
    found_roles = [s.role for s in sections]

    for section in sections:
        if section.role not in known:
            report.error(
                "structure/unknown-role",
                f"marker role {section.role!r} is not in the spec "
                f"(valid roles: {', '.join(sorted(known))})",
                section.marker_line,
            )
        if not section.has_heading:
            report.error(
                "structure/missing-heading",
                f"marker {section.role!r} is not followed by a heading",
                section.marker_line,
            )

    counts: dict[str, int] = {}
    for role in found_roles:
        counts[role] = counts.get(role, 0) + 1

    for rule in spec.sections:
        count = counts.get(rule.role, 0)
        if rule.required and count == 0:
            report.error(
                "structure/missing-section",
                f"required section {rule.role!r} ({rule.display_title}) is absent",
            )
        if count > 1 and not rule.repeatable:
            report.error(
                "structure/duplicate-section",
                f"section {rule.role!r} appears {count} times but is not marked repeatable",
            )

    if spec.ordered:
        expected = [r for r in spec.roles if r in counts]
        actual = _dedupe_preserving_order_str([r for r in found_roles if r in known])
        if actual != expected:
            report.error(
                "structure/out-of-order",
                "sections are out of order; expected "
                f"{' → '.join(expected)} but found {' → '.join(actual)}",
            )

    for section in sections:
        rule = spec.rule(section.role)
        if rule is None:
            continue
        if section.has_heading and section.heading_level != rule.heading_level:
            report.warn(
                "structure/heading-level",
                f"section {section.role!r} uses a level-{section.heading_level} heading; "
                f"the spec expects level {rule.heading_level}",
                section.heading_line,
            )
        if not rule.allow_rename and rule.title_hint and section.heading_text != rule.title_hint:
            report.error(
                "structure/heading-renamed",
                f"section {section.role!r} must be titled {rule.title_hint!r}, "
                f"found {section.heading_text!r}",
                section.heading_line,
            )
        if not rule.allow_subsections:
            for lineno, level, title in markers.headings(section.body):
                if level > rule.heading_level:
                    report.error(
                        "structure/no-subsections",
                        f"section {section.role!r} does not permit subsections "
                        f"(found {title!r})",
                        section.start_line + lineno,
                    )
        words = markers.word_count(section.body)
        if rule.max_words is not None and words > rule.max_words:
            report.error(
                "structure/section-too-long",
                f"section {section.role!r} is {words} words, over its {rule.max_words}-word limit",
                section.start_line,
            )
        if rule.min_words is not None and words < rule.min_words:
            report.error(
                "structure/section-too-short",
                f"section {section.role!r} is {words} words, under its {rule.min_words}-word minimum",
                section.start_line,
            )

    for pattern in spec.forbidden_section_titles:
        compiled = re.compile(pattern, re.I)
        for lineno, _level, title in markers.headings(text):
            if compiled.search(title):
                report.error(
                    "hygiene/working-notes-leak",
                    f"heading {title!r} looks like working notes; that bookkeeping "
                    "belongs in the scratch file, not the document",
                    lineno,
                )
    report.checked.append("section structure")


def _dedupe_preserving_order_str(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _check_figures(
    report: LintReport,
    spec: DocumentSpec,
    prose: list[str],
    flow: Flow,
    root: Path | None,
) -> None:
    caption_conv = spec.convention("figure_caption")
    ref_conv = spec.convention("figure_reference")

    # Captions are line-anchored by convention, so they are matched per line.
    captions: dict[str, int] = {}
    caption_lines: set[int] = set()
    for lineno, match in _finditer_lines(caption_conv.pattern, prose):
        label = match.groupdict().get("label")
        if label is None:
            continue
        caption_lines.add(lineno)
        if label in captions:
            report.error(
                "figures/duplicate-caption",
                f"figure label {label!r} is captioned more than once "
                f"(also line {captions[label]})",
                lineno,
            )
        else:
            captions[label] = lineno

    # In-text references can wrap across a line break, so they are matched in flow.
    references: dict[str, int] = {}
    for lineno, match in flow.finditer(ref_conv.pattern):
        label = match.groupdict().get("label")
        if label is None:
            continue
        if lineno in caption_lines:
            continue  # the caption's own label is not an in-text reference
        references.setdefault(label, lineno)

    images = [
        (lineno, match.group("path"))
        for lineno, match in _finditer_lines(IMAGE_RE, prose)
    ]

    if spec.require_figure_captions:
        for lineno, path in images:
            if not _caption_follows(prose, lineno, caption_conv.pattern):
                report.error(
                    "figures/missing-caption",
                    f"image {path!r} has no caption below it "
                    f"(expected e.g. `{caption_conv.example}`)",
                    lineno,
                )

    if spec.require_figure_files and root is not None:
        for lineno, path in images:
            if path.startswith(("http://", "https://", "data:")):
                continue
            if not (root / path).exists():
                report.error(
                    "figures/missing-file",
                    f"image file {path!r} does not exist",
                    lineno,
                )

    for label, lineno in references.items():
        if label not in captions:
            report.error(
                "figures/dangling-reference",
                f"text references figure {label!r}, which has no caption",
                lineno,
            )

    if spec.require_figure_references:
        for label, lineno in captions.items():
            if label not in references:
                report.error(
                    "figures/unreferenced",
                    f"figure {label!r} is captioned but never referenced in the body text",
                    lineno,
                )

    if images or captions:
        report.checked.append(f"figures ({len(captions)} captioned, {len(references)} referenced)")


def _caption_follows(prose: list[str], image_line: int, pattern: re.Pattern[str], window: int = 4) -> bool:
    """Does a caption appear within `window` non-blank lines after the image?"""
    seen = 0
    for i in range(image_line, min(image_line + window + 2, len(prose))):
        line = prose[i]
        if not line.strip():
            continue
        seen += 1
        if pattern.search(line):
            return True
        if seen >= window:
            break
    return False


def _check_citations(
    report: LintReport,
    spec: DocumentSpec,
    prose: list[str],
    flow: Flow,
    ref_span: tuple[int, int] | None,
) -> None:
    if spec.citation_style == "none":
        return

    entry_conv = spec.convention("reference_entry")
    cite_conv = spec.convention("citation")

    if ref_span is None:
        if spec.citation_style == "numeric":
            report.error(
                "citations/no-references-section",
                "no References section found, so citations cannot be validated",
            )
        return

    defined: dict[int, int] = {}
    for lineno, match in _finditer_lines(entry_conv.pattern, prose, ref_span):
        raw = match.groupdict().get("n")
        if raw is None or not raw.isdigit():
            continue
        number = int(raw)
        if number in defined:
            report.error(
                "citations/duplicate-entry",
                f"reference [{number}] is defined twice (also line {defined[number]})",
                lineno,
            )
        else:
            defined[number] = lineno

    body_span = (1, ref_span[0] - 1)
    cited_order: list[int] = []
    cite_lines: dict[int, int] = {}
    for lineno, match in flow.finditer(cite_conv.pattern, body_span):
        raw = match.groupdict().get("nums")
        if raw is None:
            continue
        for number in _parse_numbers(raw):
            cited_order.append(number)
            cite_lines.setdefault(number, lineno)

    unique_cited = _dedupe_preserving_order(cited_order)

    for number in unique_cited:
        if number not in defined:
            report.error(
                "citations/undefined",
                f"citation [{number}] has no entry in the References section",
                cite_lines[number],
            )

    for number, lineno in sorted(defined.items()):
        if number not in cite_lines:
            report.warn(
                "citations/uncited",
                f"reference [{number}] is listed but never cited in the body text",
                lineno,
            )

    if defined:
        expected = list(range(1, max(defined) + 1))
        missing = [n for n in expected if n not in defined]
        if missing:
            report.error(
                "citations/non-contiguous",
                "reference numbering has gaps: missing "
                + ", ".join(f"[{n}]" for n in missing),
                ref_span[0],
            )

    if spec.citation_style == "numeric" and unique_cited:
        expected_order = sorted(unique_cited)
        if unique_cited != expected_order:
            for position, (got, want) in enumerate(zip(unique_cited, expected_order)):
                if got != want:
                    report.error(
                        "citations/out-of-order",
                        f"numeric citations must be numbered by order of first "
                        f"appearance; [{got}] appears at position {position + 1} "
                        f"where [{want}] was expected",
                        cite_lines[got],
                    )
                    break

    if defined or unique_cited:
        report.checked.append(
            f"citations ({len(unique_cited)} cited, {len(defined)} listed)"
        )


def _check_equations(
    report: LintReport, text: str, spec: DocumentSpec, flow: Flow
) -> None:
    if not spec.check_equations:
        return
    tag_conv = spec.convention("equation_tag")
    ref_conv = spec.convention("equation_reference")

    tags: dict[int, int] = {}
    for open_line, content in markers.display_math_blocks(text):
        for match in tag_conv.pattern.finditer(content):
            raw = match.groupdict().get("n")
            if raw is None or not raw.isdigit():
                continue
            number = int(raw)
            if number in tags:
                report.error(
                    "equations/duplicate-tag",
                    f"equation number ({number}) is used twice (also line {tags[number]})",
                    open_line,
                )
            else:
                tags[number] = open_line

    refs: dict[int, int] = {}
    for lineno, match in flow.finditer(ref_conv.pattern):
        raw = match.groupdict().get("n")
        if raw is None or not raw.isdigit():
            continue
        refs.setdefault(int(raw), lineno)

    for number, lineno in sorted(refs.items()):
        if number not in tags:
            report.error(
                "equations/dangling-reference",
                f"text references equation ({number}), which is not tagged anywhere",
                lineno,
            )

    if tags:
        expected = list(range(1, max(tags) + 1))
        missing = [n for n in expected if n not in tags]
        if missing:
            report.error(
                "equations/non-sequential",
                "equation numbering has gaps: missing "
                + ", ".join(f"({n})" for n in missing),
                min(tags.values()),
            )

    if spec.require_equation_references:
        for number, lineno in sorted(tags.items()):
            if number not in refs:
                report.error(
                    "equations/unreferenced",
                    f"equation ({number}) is numbered but never referenced in the body text",
                    lineno,
                )

    if tags or refs:
        report.checked.append(f"equations ({len(tags)} numbered, {len(refs)} referenced)")


def _check_document(
    report: LintReport, text: str, spec: DocumentSpec, flow: Flow, math_free: Flow
) -> None:
    if spec.max_words is not None:
        total = markers.word_count(text)
        if total > spec.max_words:
            report.error(
                "document/too-long",
                f"document is {total} words, over its {spec.max_words}-word limit",
            )
        else:
            report.checked.append(f"length ({total}/{spec.max_words} words)")

    for phrase in spec.forbidden_phrases:
        # Matched in flow, and with flexible internal whitespace, so a phrase
        # broken across a line break is still caught.
        pattern = re.compile(r"\s+".join(re.escape(word) for word in phrase.split()), re.I)
        for lineno, match in flow.finditer(pattern):
            found = " ".join(match.group(0).split())
            report.warn(
                "register/filler-phrase",
                f"“{found}” reads as generated filler; cut it or state the point directly",
                lineno,
            )

    for lineno, match in flow.finditer(TODO_RE):
        report.warn(
            "hygiene/todo",
            f"{match.group(0)} marker left in the document",
            lineno,
        )

    _check_bare_scripts(report, math_free)


def _check_bare_scripts(report: LintReport, math_free: Flow, cap: int = 5) -> None:
    """Warn about scripts written in prose instead of math, without drowning the report."""
    seen: set[tuple[int, str]] = set()
    hits: list[tuple[int, str]] = []
    for lineno, match in math_free.finditer(BARE_SCRIPT_RE):
        found = match.group(0)
        if _is_identifier(match.group('base'), match.group('op'), match.group('script')):
            continue
        key = (lineno, found)
        if key in seen:
            continue
        seen.add(key)
        hits.append((lineno, found))

    for lineno, found in hits[:cap]:
        report.warn(
            "notation/unmathed-script",
            f"“{found}” writes a script outside math; wrap it as inline math "
            f"(${found}$) so it typesets as a script rather than a literal character",
            lineno,
        )
    if len(hits) > cap:
        report.warn(
            "notation/unmathed-script",
            f"and {len(hits) - cap} more script(s) written outside math",
            hits[cap][0],
        )


def _check_comments(report: LintReport, text: str) -> None:
    """Open human comments block approval; a resolved pair does not.

    The human writes these into the draft and deletes them when satisfied. An
    unresolved one is an outstanding instruction, so it is an error in exactly the
    same sense a dangling citation is — the document is not finished.
    """
    found = comments_mod.parse(text)
    for lineno, body in comments_mod.orphan_resolutions(text):
        report.error(
            "comment/orphan-resolution",
            f"resolution “{body[:80]}” has no comment directly above it; a "
            "resolution must be appended beneath the comment it answers",
            lineno,
        )
    if not found:
        return

    outstanding = comments_mod.open_comments(found)
    for comment in outstanding:
        report.error(
            "comment/unresolved",
            f"human comment is unresolved: “{comment.text[:100]}”",
            comment.line,
        )
    resolved = len(found) - len(outstanding)
    if resolved:
        report.checked.append(
            f"human comments ({resolved} resolved, {len(outstanding)} open)"
        )
    elif not outstanding:
        report.checked.append("human comments (none)")
