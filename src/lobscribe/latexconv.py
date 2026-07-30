"""Markdown → LaTeX for spec-shaped documents.

This is deliberately not a general Markdown converter. It targets the constrained
subset a spec-validated document uses, which lets it do things a general converter
cannot:

* **Author figure labels survive.** A draft may label figures `A1`, `B2` and refer
  to them that way in prose. LaTeX would renumber them 1, 2, 3 and silently break
  every reference, so each figure locally redefines `\\thefigure` to the author's
  label. In-text references then need no rewriting at all.
* **Author equation numbers survive**, for the same reason: `\\tag{n}` is passed
  through to amsmath rather than surrendered to automatic numbering, so an
  `Eq. (4)` written in the prose still points at equation 4.
* **Section roles are known**, so `abstract` becomes an `abstract` environment and
  `references` becomes a `thebibliography`, without guessing from heading text.

If pandoc is available it can be used instead (see targets/latex.py), but the
built-in path is the default so the tool has no external dependency.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

from . import markers
from .spec import DocumentSpec

HEADING_LEVELS = {1: "section", 2: "section", 3: "subsection", 4: "subsubsection"}

IMAGE_RE = re.compile(r"^\s*!\[(?P<alt>[^\]]*)\]\((?P<path>[^)\s]+)(?:\s+\"[^\"]*\")?\)\s*$")
BULLET_RE = re.compile(r"^\s*[-*+]\s+(?P<text>.*)$")
ORDERED_RE = re.compile(r"^\s*\d+[.)]\s+(?P<text>.*)$")
TABLE_SEP_RE = re.compile(r"^\s*\|?[\s:|-]+\|[\s:|-]*$")
REF_ENTRY_RE = re.compile(r"^\s*\[(?P<n>\d+)\]\s+(?P<text>.*)$")
CITATION_RE = re.compile(r"\[(?P<nums>\d+(?:\s*,\s*\d+)*)\]")
INLINE_MATH_RE = re.compile(r"\$[^$\n]*\$")
BOLD_RE = re.compile(r"\*\*(?P<text>[^*]+)\*\*")
EMPH_STAR_RE = re.compile(r"(?<!\*)\*(?P<text>[^*\n]+)\*(?!\*)")
EMPH_UNDER_RE = re.compile(r"(?<![A-Za-z0-9\\])_(?P<text>[^_\n]+)_(?![A-Za-z0-9])")
CODE_SPAN_RE = re.compile(r"`(?P<text>[^`\n]+)`")

# Substituted only outside math. Braces and backslashes are left alone: an author
# writing LaTeX in a draft means it.
#
# `^` and `~` matter more than they look: a draft that says "3.48 × 10^11" in prose
# is a hard pdflatex failure ("Missing $ inserted"), so the converter must never
# pass them through raw. The linter separately warns about them, because the real
# fix is for the author to write the expression as math in the source.
ESCAPES = {
    "&": r"\&",
    "%": r"\%",
    "#": r"\#",
    "_": r"\_",
    "^": r"\textasciicircum{}",
    "~": r"\textasciitilde{}",
}

# Characters the T1 font encoding cannot render, mapped to a math equivalent.
# Authors type these directly, and pdflatex would otherwise drop or reject them.
UNICODE_SUBSTITUTIONS = {
    "×": r"$\times$",
    "÷": r"$\div$",
    "±": r"$\pm$",
    "∓": r"$\mp$",
    "≈": r"$\approx$",
    "≃": r"$\simeq$",
    "≠": r"$\neq$",
    "≤": r"$\le$",
    "≥": r"$\ge$",
    "≪": r"$\ll$",
    "≫": r"$\gg$",
    "−": r"$-$",
    "→": r"$\to$",
    "←": r"$\leftarrow$",
    "⇒": r"$\Rightarrow$",
    "∝": r"$\propto$",
    "∞": r"$\infty$",
    "·": r"$\cdot$",
    "∼": r"$\sim$",
    "°": r"$^\circ$",
    "µ": r"$\mu$",
    "μ": r"$\mu$",
    "α": r"$\alpha$",
    "β": r"$\beta$",
    "γ": r"$\gamma$",
    "δ": r"$\delta$",
    "ε": r"$\varepsilon$",
    "η": r"$\eta$",
    "θ": r"$\theta$",
    "κ": r"$\kappa$",
    "λ": r"$\lambda$",
    "ν": r"$\nu$",
    "ρ": r"$\rho$",
    "σ": r"$\sigma$",
    "τ": r"$\tau$",
    "φ": r"$\phi$",
    "χ": r"$\chi$",
    "ω": r"$\omega$",
    "Δ": r"$\Delta$",
    "Σ": r"$\Sigma$",
    "Ω": r"$\Omega$",
    "Λ": r"$\Lambda$",
}

CHAR_MAP = {**ESCAPES, **UNICODE_SUBSTITUTIONS}

ABSTRACT_ROLES = ("abstract", "summary")
REFERENCE_ROLES = ("references", "bibliography")


@dataclass
class ConversionOptions:
    figure_ext: str = ".pdf"
    figure_width: str = r"\linewidth"
    figure_placement: str = "tb"
    bib_prefix: str = "ref"


def _protect_math(text: str) -> tuple[str, list[str]]:
    """Replace inline math with placeholders so it is never escaped or restyled."""
    stash: list[str] = []

    def swap(match: re.Match[str]) -> str:
        stash.append(match.group(0))
        return f"\x00MATH{len(stash) - 1}\x00"

    return INLINE_MATH_RE.sub(swap, text), stash


def _restore_math(text: str, stash: list[str]) -> str:
    for index, original in enumerate(stash):
        text = text.replace(f"\x00MATH{index}\x00", original)
    return text


def convert_inline(text: str, options: ConversionOptions, *, cite: bool = True) -> str:
    """Convert one run of prose: emphasis, code spans, citations, escaping."""
    text, stash = _protect_math(text)

    text = CODE_SPAN_RE.sub(lambda m: f"\\texttt{{{m.group('text')}}}", text)
    text = BOLD_RE.sub(lambda m: f"\\textbf{{{m.group('text')}}}", text)
    text = EMPH_STAR_RE.sub(lambda m: f"\\emph{{{m.group('text')}}}", text)
    text = EMPH_UNDER_RE.sub(lambda m: f"\\emph{{{m.group('text')}}}", text)

    if cite:
        def to_cite(match: re.Match[str]) -> str:
            keys = [
                f"{options.bib_prefix}{n.strip()}"
                for n in match.group("nums").split(",")
                if n.strip()
            ]
            return f"\\cite{{{','.join(keys)}}}"

        text = CITATION_RE.sub(to_cite, text)

    # Escape after markup so the braces we introduced are not mangled.
    protected_commands: list[str] = []

    def stash_command(match: re.Match[str]) -> str:
        protected_commands.append(match.group(0))
        return f"\x01CMD{len(protected_commands) - 1}\x01"

    text = re.sub(r"\\[A-Za-z]+(?:\{[^{}]*\})*", stash_command, text)
    text = "".join(CHAR_MAP.get(ch, ch) for ch in text)
    for index, original in enumerate(protected_commands):
        text = text.replace(f"\x01CMD{index}\x01", original)

    return _restore_math(text, stash)


class _Converter:
    def __init__(self, text: str, spec: DocumentSpec, options: ConversionOptions) -> None:
        self.lines = text.splitlines()
        self.spec = spec
        self.options = options
        self.out: list[str] = []
        self.role_by_line = self._role_map(text)
        self.index = 0

    def _role_map(self, text: str) -> dict[int, str]:
        """Map each 1-based line number to the role of the section containing it."""
        mapping: dict[int, str] = {}
        sections = markers.parse_sections(text)
        if sections:
            for section in sections:
                for lineno in range(section.start_line, section.end_line + 1):
                    mapping[lineno] = section.role
            return mapping
        # No markers: fall back to heading text for the two roles we treat specially.
        current = ""
        heads = {lineno: title for lineno, _level, title in markers.headings(text)}
        for lineno in range(1, len(text.splitlines()) + 1):
            if lineno in heads:
                title = heads[lineno].strip().lower()
                if title in ABSTRACT_ROLES:
                    current = "abstract"
                elif title in REFERENCE_ROLES:
                    current = "references"
                else:
                    current = ""
            mapping[lineno] = current
        return mapping

    def role(self, lineno: int) -> str:
        return self.role_by_line.get(lineno, "")

    # ------------------------------------------------------------------- driver

    def convert(self) -> str:
        while self.index < len(self.lines):
            line = self.lines[self.index]
            lineno = self.index + 1
            stripped = line.strip()

            if markers.MARKER_RE.match(line):
                self.index += 1
                continue

            if not stripped:
                self._blank()
                self.index += 1
                continue

            if markers.FENCE_RE.match(line):
                self._code_block()
                continue

            if markers.DISPLAY_MATH_RE.match(line):
                self._display_math()
                continue

            heading = markers.HEADING_RE.match(line)
            if heading:
                self._heading(len(heading.group(1)), heading.group(2), lineno)
                continue

            if IMAGE_RE.match(line):
                self._figure()
                continue

            if self.role(lineno) in REFERENCE_ROLES and REF_ENTRY_RE.match(line):
                self._bibliography()
                continue

            if self._is_table_start():
                self._table()
                continue

            if BULLET_RE.match(line):
                self._list("itemize", BULLET_RE)
                continue

            if ORDERED_RE.match(line):
                self._list("enumerate", ORDERED_RE)
                continue

            self._paragraph()

        self._close_open_environments()
        return self._render()

    def _render(self) -> str:
        text = "\n".join(self.out)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip() + "\n"

    def _blank(self) -> None:
        if self.out and self.out[-1] != "":
            self.out.append("")

    # ------------------------------------------------------------------ handlers

    def _close_open_environments(self) -> None:
        if getattr(self, "_in_abstract", False):
            self.out.append(r"\end{abstract}")
            self._in_abstract = False
        if getattr(self, "_in_bibliography", False):
            self.out.append(r"\end{thebibliography}")
            self._in_bibliography = False

    def _heading(self, level: int, title: str, lineno: int) -> None:
        role = self.role(lineno)
        self._close_open_environments()

        if role in ABSTRACT_ROLES and level <= 2:
            self.out.append("")
            self.out.append(r"\begin{abstract}")
            self._in_abstract = True
            self.index += 1
            return

        if role in REFERENCE_ROLES and level <= 2:
            self.index += 1
            return  # the bibliography environment supplies its own heading

        command = HEADING_LEVELS.get(level, "paragraph")
        self.out.append("")
        self.out.append(f"\\{command}{{{convert_inline(title, self.options, cite=False)}}}")
        if role:
            self.out.append(f"\\label{{sec:{role}}}")
        self.index += 1

    def _code_block(self) -> None:
        fence = markers.FENCE_RE.match(self.lines[self.index]).group(1)[:3]
        self.index += 1
        body: list[str] = []
        while self.index < len(self.lines):
            line = self.lines[self.index]
            if markers.FENCE_RE.match(line) and line.strip().startswith(fence):
                self.index += 1
                break
            body.append(line)
            self.index += 1
        self.out.append("")
        self.out.append(r"\begin{verbatim}")
        self.out.extend(body)
        self.out.append(r"\end{verbatim}")

    def _display_math(self) -> None:
        self.index += 1
        body: list[str] = []
        while self.index < len(self.lines):
            line = self.lines[self.index]
            if markers.DISPLAY_MATH_RE.match(line):
                self.index += 1
                break
            body.append(line)
            self.index += 1
        content = "\n".join(body).strip()
        # \tag is preserved so the author's numbering — already referenced in the
        # prose as literal "Eq. (n)" — is what appears in the PDF.
        env = "equation" if r"\tag" in content else "equation*"
        self.out.append("")
        self.out.append(f"\\begin{{{env}}}")
        self.out.append(content)
        self.out.append(f"\\end{{{env}}}")

    def _caption_after_image(self) -> tuple[str, str]:
        """Consume the caption paragraph following an image, if there is one.

        Captions are hard-wrapped in practice, so this collects the whole italic
        paragraph rather than just the line the label appears on — otherwise the
        remaining lines leak into the body as stray text.
        """
        conv = self.spec.conventions.get("figure_caption")
        if conv is None:
            return "", ""

        cursor = self.index
        while cursor < len(self.lines) and cursor < self.index + 3:
            if self.lines[cursor].strip():
                break
            cursor += 1
        else:
            return "", ""

        if cursor >= len(self.lines):
            return "", ""
        found = conv.pattern.search(self.lines[cursor])
        if not found:
            return "", ""
        label = found.groupdict().get("label", "") or ""

        collected: list[str] = []
        while cursor < len(self.lines):
            line = self.lines[cursor]
            if not line.strip():
                break
            collected.append(line.strip())
            cursor += 1
            # The italic wrapper closes the caption paragraph.
            if collected[-1].endswith("*") and len("".join(collected)) > 1:
                break
        self.index = cursor

        text = " ".join(collected).strip()
        if text.startswith("*"):
            text = text[1:]
        if text.endswith("*"):
            text = text[:-1]
        text = re.sub(rf"^Figure\s+{re.escape(label)}\.\s*", "", text.strip())
        return text.strip(), label

    def _figure(self) -> None:
        match = IMAGE_RE.match(self.lines[self.index])
        assert match is not None
        path = match.group("path")
        self.index += 1

        caption_text, label = self._caption_after_image()

        graphic = PurePosixPath(path)
        if self.options.figure_ext:
            graphic = graphic.with_suffix(self.options.figure_ext)

        self.out.append("")
        self.out.append(f"\\begin{{figure}}[{self.options.figure_placement}]")
        self.out.append(r"  \centering")
        self.out.append(
            f"  \\includegraphics[width={self.options.figure_width}]{{{graphic}}}"
        )
        if label:
            # Local to the figure environment, so the author's label is what the
            # caption prints and in-text "Figure A1" needs no rewriting.
            self.out.append(f"  \\renewcommand{{\\thefigure}}{{{label}}}")
        if caption_text:
            self.out.append(f"  \\caption{{{convert_inline(caption_text, self.options)}}}")
        if label:
            self.out.append(f"  \\label{{fig:{label}}}")
        self.out.append(r"\end{figure}")

    def _bibliography(self) -> None:
        if not getattr(self, "_in_bibliography", False):
            self.out.append("")
            self.out.append(r"\begin{thebibliography}{99}")
            self._in_bibliography = True

        entry = REF_ENTRY_RE.match(self.lines[self.index])
        assert entry is not None
        number = entry.group("n")
        parts = [entry.group("text").strip()]
        self.index += 1
        while self.index < len(self.lines):
            line = self.lines[self.index]
            if not line.strip() or REF_ENTRY_RE.match(line) or markers.HEADING_RE.match(line):
                break
            parts.append(line.strip())
            self.index += 1
        body = convert_inline(" ".join(parts), self.options, cite=False)
        self.out.append(f"  \\bibitem{{{self.options.bib_prefix}{number}}} {body}")

    def _is_table_start(self) -> bool:
        line = self.lines[self.index]
        if "|" not in line:
            return False
        nxt = self.lines[self.index + 1] if self.index + 1 < len(self.lines) else ""
        return bool(TABLE_SEP_RE.match(nxt))

    @staticmethod
    def _split_row(line: str) -> list[str]:
        cells = line.strip().strip("|").split("|")
        return [cell.strip() for cell in cells]

    def _table(self) -> None:
        header = self._split_row(self.lines[self.index])
        alignment_row = self.lines[self.index + 1]
        self.index += 2

        aligns: list[str] = []
        for cell in self._split_row(alignment_row):
            if cell.startswith(":") and cell.endswith(":"):
                aligns.append("c")
            elif cell.endswith(":"):
                aligns.append("r")
            else:
                aligns.append("l")
        while len(aligns) < len(header):
            aligns.append("l")

        rows: list[list[str]] = []
        while self.index < len(self.lines):
            line = self.lines[self.index]
            if not line.strip() or "|" not in line:
                break
            rows.append(self._split_row(line))
            self.index += 1

        self.out.append("")
        self.out.append(r"\begin{table}[tb]")
        self.out.append(r"  \centering")
        self.out.append(f"  \\begin{{tabular}}{{{''.join(aligns)}}}")
        self.out.append(r"    \hline")
        self.out.append(
            "    "
            + " & ".join(convert_inline(cell, self.options) for cell in header)
            + r" \\"
        )
        self.out.append(r"    \hline")
        for row in rows:
            self.out.append(
                "    "
                + " & ".join(convert_inline(cell, self.options) for cell in row)
                + r" \\"
            )
        self.out.append(r"    \hline")
        self.out.append(r"  \end{tabular}")
        self.out.append(r"\end{table}")

    def _list(self, env: str, pattern: re.Pattern[str]) -> None:
        self.out.append("")
        self.out.append(f"\\begin{{{env}}}")
        while self.index < len(self.lines):
            match = pattern.match(self.lines[self.index])
            if match is None:
                if not self.lines[self.index].strip():
                    # A blank line inside a list is tolerated only if the list
                    # continues on the next line.
                    nxt = (
                        self.lines[self.index + 1]
                        if self.index + 1 < len(self.lines)
                        else ""
                    )
                    if pattern.match(nxt):
                        self.index += 1
                        continue
                break
            self.out.append(f"  \\item {convert_inline(match.group('text'), self.options)}")
            self.index += 1
        self.out.append(f"\\end{{{env}}}")

    def _paragraph(self) -> None:
        parts: list[str] = []
        while self.index < len(self.lines):
            line = self.lines[self.index]
            stripped = line.strip()
            if not stripped:
                break
            if (
                markers.HEADING_RE.match(line)
                or markers.MARKER_RE.match(line)
                or markers.DISPLAY_MATH_RE.match(line)
                or markers.FENCE_RE.match(line)
                or IMAGE_RE.match(line)
                or BULLET_RE.match(line)
                or ORDERED_RE.match(line)
            ):
                break
            parts.append(stripped)
            self.index += 1
        if not parts:
            self.index += 1
            return
        self.out.append("")
        self.out.append(convert_inline(" ".join(parts), self.options))


def to_latex(
    text: str,
    spec: DocumentSpec,
    options: ConversionOptions | None = None,
) -> str:
    """Convert a spec-shaped Markdown document to a LaTeX body."""
    return _Converter(text, spec, options or ConversionOptions()).convert()
