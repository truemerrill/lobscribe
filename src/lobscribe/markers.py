"""Section markers: the machine-readable spine of a draft.

A draft carries one HTML comment per section, immediately above its heading:

    <!-- section: methods -->
    ## Sample Preparation and Measurement

The marker names the section's *role* (fixed, checkable); the heading text stays
free, so an author can rename "Methods" to anything more informative without
breaking structural validation. Markers are stripped at publish time and never
appear in the final artifact.

Everything here is fence-aware: a marker or heading inside a ``` code block is
literal text, not structure.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

MARKER_RE = re.compile(r"^<!--\s*section:\s*([A-Za-z0-9][A-Za-z0-9_-]*)\s*-->\s*$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
DISPLAY_MATH_RE = re.compile(r"^\s*\$\$\s*$")


@dataclass(frozen=True)
class Section:
    """One marked section of a draft.

    Line numbers are 1-based and inclusive, matching what an editor shows.
    """

    role: str
    marker_line: int
    heading_line: int | None
    heading_level: int | None
    heading_text: str
    body: str
    start_line: int
    end_line: int

    @property
    def has_heading(self) -> bool:
        return self.heading_line is not None


def _fence_mask(lines: list[str]) -> list[bool]:
    """Return a per-line mask that is True inside fenced code blocks.

    The fence lines themselves are marked True so they are never mistaken for
    structure. Display-math delimiters ($$) are tracked separately because they
    legitimately contain LaTeX that can look like markup.
    """
    mask = [False] * len(lines)
    fence: str | None = None
    in_math = False
    for i, line in enumerate(lines):
        if fence is None and not in_math:
            m = FENCE_RE.match(line)
            if m:
                fence = m.group(1)[:3]
                mask[i] = True
                continue
            if DISPLAY_MATH_RE.match(line):
                in_math = True
                mask[i] = True
                continue
        elif fence is not None:
            mask[i] = True
            if FENCE_RE.match(line) and line.strip().startswith(fence):
                fence = None
            continue
        else:  # in_math
            mask[i] = True
            if DISPLAY_MATH_RE.match(line):
                in_math = False
            continue
    return mask


def code_mask(text: str) -> list[bool]:
    """Public wrapper: True for lines that are code or display math."""
    return _fence_mask(text.splitlines())


def parse_sections(text: str) -> list[Section]:
    """Extract marked sections in document order.

    A marker claims everything up to the next marker. The heading is whichever
    heading appears first after the marker with only blank lines between; if the
    author forgot the heading, heading_line is None and the linter reports it.
    """
    lines = text.splitlines()
    mask = _fence_mask(lines)

    hits: list[tuple[int, str]] = []
    for i, line in enumerate(lines):
        if mask[i]:
            continue
        m = MARKER_RE.match(line)
        if m:
            hits.append((i, m.group(1).lower()))

    sections: list[Section] = []
    for idx, (line_idx, role) in enumerate(hits):
        end_idx = hits[idx + 1][0] - 1 if idx + 1 < len(hits) else len(lines) - 1

        heading_line = None
        heading_level = None
        heading_text = ""
        for j in range(line_idx + 1, min(end_idx, len(lines) - 1) + 1):
            if mask[j]:
                continue
            if not lines[j].strip():
                continue
            m = HEADING_RE.match(lines[j])
            if m:
                heading_line = j + 1
                heading_level = len(m.group(1))
                heading_text = m.group(2)
            break

        body_start = heading_line if heading_line is not None else line_idx + 2
        body = "\n".join(lines[body_start : end_idx + 1])
        sections.append(
            Section(
                role=role,
                marker_line=line_idx + 1,
                heading_line=heading_line,
                heading_level=heading_level,
                heading_text=heading_text,
                body=body,
                start_line=line_idx + 1,
                end_line=end_idx + 1,
            )
        )
    return sections


def strip_markers(text: str) -> str:
    """Remove marker lines, collapsing the blank line they leave behind."""
    lines = text.splitlines()
    mask = _fence_mask(lines)
    out: list[str] = []
    for i, line in enumerate(lines):
        if not mask[i] and MARKER_RE.match(line):
            continue
        out.append(line)
    # A marker directly above a heading leaves a doubled blank line; collapse runs.
    collapsed: list[str] = []
    for line in out:
        if not line.strip() and collapsed and not collapsed[-1].strip():
            continue
        collapsed.append(line)
    result = "\n".join(collapsed).strip("\n")
    return result + "\n" if result else ""


def display_math_blocks(text: str) -> list[tuple[int, str]]:
    """Return display-math regions as (opening_line_number, inner_content).

    The linter needs to look *inside* math to find equation tags, which the
    code mask deliberately hides from prose-level checks.
    """
    lines = text.splitlines()
    blocks: list[tuple[int, str]] = []
    fence: str | None = None
    open_at: int | None = None
    buf: list[str] = []
    for i, line in enumerate(lines):
        if fence is not None:
            if FENCE_RE.match(line) and line.strip().startswith(fence):
                fence = None
            continue
        if open_at is None:
            m = FENCE_RE.match(line)
            if m:
                fence = m.group(1)[:3]
                continue
            if DISPLAY_MATH_RE.match(line):
                open_at = i + 1
                buf = []
            continue
        if DISPLAY_MATH_RE.match(line):
            blocks.append((open_at, "\n".join(buf)))
            open_at = None
            buf = []
        else:
            buf.append(line)
    return blocks


def headings(text: str) -> list[tuple[int, int, str]]:
    """All headings outside code as (line_number, level, text)."""
    lines = text.splitlines()
    mask = _fence_mask(lines)
    found = []
    for i, line in enumerate(lines):
        if mask[i]:
            continue
        m = HEADING_RE.match(line)
        if m:
            found.append((i + 1, len(m.group(1)), m.group(2)))
    return found


_INLINE_MATH_RE = re.compile(r"\$[^$\n]+\$")
_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def word_count(text: str) -> int:
    """Count prose words, excluding code, math, images, and HTML comments.

    Inline math counts as a single word so an equation-dense paragraph is not
    penalised out of proportion to its prose content. HTML comments are excluded
    entirely: they are never published, so a human comment must not eat into the
    document's word budget.
    """
    from .comments import mask as _mask_comments

    text = _mask_comments(text)
    lines = text.splitlines()
    mask = _fence_mask(lines)
    kept = [
        line
        for i, line in enumerate(lines)
        if not mask[i] and not MARKER_RE.match(line) and not HEADING_RE.match(line)
    ]
    prose = "\n".join(kept)
    prose = _IMAGE_RE.sub(" ", prose)
    prose = _INLINE_MATH_RE.sub(" x ", prose)
    return len([w for w in prose.split() if any(c.isalnum() for c in w)])
