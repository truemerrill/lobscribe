"""Section markers: the machine-readable spine of a draft.

A draft carries one HTML comment per section, immediately above its heading:

    <!-- section: methods max_words: 900
         steering: Formal procedure, not a narrated walkthrough. -->
    ## Sample Preparation and Measurement

The marker names the section's *role* — fixed and checkable — while the heading
text stays free, so a writer can rename "Methods" to something more informative
without breaking validation.

**The marker carries the section's constraints, not a config file.** A section's
word limits and its steering are properties of *this* document, meaningless
without the surrounding text; keeping them in `lobscribe.toml` meant maintaining
a second copy of the structure that drifted from the draft and could not be read
without the draft open. What stays in config is the document *class* — citation
style, notation conventions, filler phrases — which is reusable and readable on
its own.

Because the constraints live here, markers are human-owned: the writer may not
add, delete, reorder, or edit one. That is enforced by diffing the marker set
across the writer's phase, the same way human comments are protected.

Everything here is fence-aware: a marker or heading inside a ``` code block is
literal text, not structure.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

# Attribute keys a section marker understands. Only these terminate a value, so
# `steering:` prose may contain "Note:" or "e.g.:" without being shredded.
ATTRIBUTE_KEYS = ("max_words", "min_words", "steering")

SECTION_TAG_RE = re.compile(r"<!--\s*section\s*:\s*(?P<body>.*?)-->", re.S | re.I)
ATTRIBUTE_SPLIT_RE = re.compile(
    r"\s+(" + "|".join(ATTRIBUTE_KEYS) + r")\s*:\s*", re.I
)
ROLE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
SUSPECT_KEY_RE = re.compile(r"\b([A-Za-z][A-Za-z_]{2,})\s*:")

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
FENCE_RE = re.compile(r"^\s*(```+|~~~+)")
DISPLAY_MATH_RE = re.compile(r"^\s*\$\$\s*$")

# Kept for callers that only need to know "is this line part of a marker".
MARKER_RE = re.compile(r"^\s*<!--\s*section\s*:", re.I)


@dataclass(frozen=True)
class Section:
    """One marked section of a draft, with the constraints its marker declares.

    Line numbers are 1-based and inclusive, matching what an editor shows.
    """

    role: str
    marker_line: int
    marker_end_line: int
    heading_line: int | None
    heading_level: int | None
    heading_text: str
    body: str
    start_line: int
    end_line: int
    max_words: int | None = None
    min_words: int | None = None
    steering: str = ""
    problems: tuple[str, ...] = field(default_factory=tuple)

    @property
    def has_heading(self) -> bool:
        return self.heading_line is not None

    @property
    def role_is_valid(self) -> bool:
        return bool(ROLE_RE.match(self.role))

    @property
    def display_title(self) -> str:
        if self.heading_text:
            return self.heading_text
        return self.role.replace("-", " ").replace("_", " ").title()

    def constraint_text(self) -> str:
        bits = []
        if self.min_words is not None:
            bits.append(f"≥{self.min_words} words")
        if self.max_words is not None:
            bits.append(f"≤{self.max_words} words")
        return "; ".join(bits) if bits else "—"

    def identity(self) -> tuple:
        """What must not change across a writer phase."""
        return (self.role, self.max_words, self.min_words, self.steering)


def _fence_mask(lines: list[str]) -> list[bool]:
    """Return a per-line mask that is True inside fenced code or display math.

    The delimiter lines themselves are marked True so they are never mistaken for
    structure.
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


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


INLINE_CODE_RE = re.compile(r"`[^`\n]*`")


def literal_spans(text: str) -> list[tuple[int, int]]:
    """Character ranges where a tag is documentation rather than machinery.

    A document that explains lobscribe's own syntax necessarily contains tags it
    does not mean — inside a fenced block, or as `<!-- resolved: ... -->` in a
    sentence. Treating those as real would make the tool unable to document
    itself, so both fenced regions and inline code spans are excluded from every
    tag scan and from stripping.
    """
    spans: list[tuple[int, int]] = []
    mask = _fence_mask(text.splitlines())
    offset = 0
    for index, line in enumerate(text.splitlines(keepends=True)):
        if index < len(mask) and mask[index]:
            spans.append((offset, offset + len(line)))
        offset += len(line)
    spans.extend((m.start(), m.end()) for m in INLINE_CODE_RE.finditer(text))
    return spans


def is_literal(offset: int, spans: list[tuple[int, int]]) -> bool:
    return any(start <= offset < end for start, end in spans)


def _collapse(value: str) -> str:
    return " ".join(value.split())


def parse_attributes(body: str) -> tuple[str, dict[str, object], list[str]]:
    """Split a marker body into its role, its attributes, and any problems.

    Splitting on a fixed key vocabulary is what lets `steering:` hold arbitrary
    prose: an unrecognised `Note:` inside it is just more text.
    """
    problems: list[str] = []
    parts = ATTRIBUTE_SPLIT_RE.split(body)
    role = _collapse(parts[0]).lower()

    attributes: dict[str, object] = {}
    for index in range(1, len(parts) - 1, 2):
        key = parts[index].lower()
        raw = _collapse(parts[index + 1])
        if key in ("max_words", "min_words"):
            try:
                attributes[key] = int(raw)
            except ValueError:
                problems.append(f"{key} must be a whole number, got {raw!r}")
        else:
            attributes[key] = raw

    # A misspelt key does not terminate a value, so it silently becomes prose.
    # Catch the near-misses rather than let a constraint vanish unnoticed.
    for value in [role] + [v for v in attributes.values() if isinstance(v, str)]:
        for candidate in SUSPECT_KEY_RE.findall(value):
            lowered = candidate.lower()
            if lowered in ATTRIBUTE_KEYS or lowered == "section":
                continue
            close = difflib.get_close_matches(lowered, ATTRIBUTE_KEYS, n=1, cutoff=0.8)
            if close:
                problems.append(
                    f"{candidate!r} looks like a misspelling of {close[0]!r}; "
                    "it was read as text, not as an attribute"
                )
    return role, attributes, problems


def parse_sections(text: str) -> list[Section]:
    """Extract marked sections in document order.

    A marker claims everything up to the next marker. The heading is the first
    heading after it with only blank lines between; if the writer forgot one,
    heading_line is None and the linter reports it.
    """
    lines = text.splitlines()
    mask = _fence_mask(lines)
    literal = literal_spans(text)

    hits: list[tuple[int, int, str]] = []
    for match in SECTION_TAG_RE.finditer(text):
        if is_literal(match.start(), literal):
            continue  # documentation about the syntax, not structure
        hits.append(
            (_line_of(text, match.start()), _line_of(text, match.end()), match.group("body"))
        )

    sections: list[Section] = []
    for index, (start_line, marker_end_line, body) in enumerate(hits):
        end_line = hits[index + 1][0] - 1 if index + 1 < len(hits) else len(lines)
        role, attributes, problems = parse_attributes(body)

        heading_line = None
        heading_level = None
        heading_text = ""
        for j in range(marker_end_line, min(end_line, len(lines))):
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

        body_start = heading_line if heading_line is not None else marker_end_line
        sections.append(
            Section(
                role=role,
                marker_line=start_line,
                marker_end_line=marker_end_line,
                heading_line=heading_line,
                heading_level=heading_level,
                heading_text=heading_text,
                body="\n".join(lines[body_start:end_line]),
                start_line=start_line,
                end_line=end_line,
                max_words=attributes.get("max_words"),  # type: ignore[arg-type]
                min_words=attributes.get("min_words"),  # type: ignore[arg-type]
                steering=str(attributes.get("steering", "")),
                problems=tuple(problems),
            )
        )
    return sections


def signature(sections: list[Section]) -> tuple:
    """The structure a writer must leave alone: roles, order, and constraints."""
    return tuple(section.identity() for section in sections)


def strip_markers(text: str) -> str:
    """Remove section markers, collapsing the blank lines they leave behind.

    Fence-aware: a marker shown inside a code block is documentation about the
    syntax, not structure, and must survive into the published document.
    """
    literal = literal_spans(text)

    def replace(match: re.Match[str]) -> str:
        if is_literal(match.start(), literal):
            return match.group(0)
        return ""

    without = SECTION_TAG_RE.sub(replace, text)
    collapsed: list[str] = []
    for line in without.splitlines():
        if not line.strip():
            if collapsed and not collapsed[-1].strip():
                continue
            collapsed.append("")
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
    entirely: neither a marker's steering text nor a human comment is published,
    so neither may eat into the document's word budget.
    """
    from .comments import mask as _mask_comments

    text = _mask_comments(text)
    lines = text.splitlines()
    mask = _fence_mask(lines)
    kept = [
        line
        for i, line in enumerate(lines)
        if not mask[i] and not HEADING_RE.match(line)
    ]
    prose = "\n".join(kept)
    prose = _IMAGE_RE.sub(" ", prose)
    prose = _INLINE_MATH_RE.sub(" x ", prose)
    return len([w for w in prose.split() if any(c.isalnum() for c in w)])
