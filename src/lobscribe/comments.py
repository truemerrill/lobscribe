"""Human comments written directly into the draft.

The steering file carries standing policy for the review. This carries the other
half: pointed, positional feedback about a specific passage.

    <!-- comment: What is this doing here? Please move this figure to the appendix -->

Positional feedback is exactly what a separate steering file cannot express. To
say "move this figure" there, you have to re-identify the target in prose, which
is awkward to write and goes stale the moment the draft moves around. A comment
sitting next to the thing has the anchor for free.

Ownership is strict, because the whole value depends on a comment surviving until
the human is satisfied:

* ``comment:`` belongs to the human. No role writes one; no role deletes one.
* ``resolved:`` belongs to the writer, appended directly beneath the comment it
  answers. It is the only comment-shaped thing a role may add.
* Deleting either is the human's alone.

The writer appends rather than replaces so the original question survives next to
the answer — otherwise the human is left reading "Moved to Appendix A" with no
record of what was asked, and no way to judge whether it was understood.

An open comment blocks approval. A resolved pair does not, so a finished run is
never held up waiting for the human to tidy.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import markers

COMMENT_RE = re.compile(r"<!--\s*comment\s*:\s*(?P<body>.*?)-->", re.S | re.I)
RESOLVED_RE = re.compile(r"<!--\s*resolved\s*:\s*(?P<body>.*?)-->", re.S | re.I)
ANY_TAG_RE = re.compile(
    r"<!--\s*(?P<kind>comment|resolved)\s*:\s*(?P<body>.*?)-->", re.S | re.I
)

# How much surrounding prose to quote as the anchor.
ANCHOR_CHARS = 160


@dataclass(frozen=True)
class Comment:
    """One human comment, with whatever the writer said in reply."""

    text: str
    line: int
    end_line: int
    section: str = ""
    before: str = ""
    after: str = ""
    resolution: str | None = None
    resolution_line: int | None = None

    @property
    def resolved(self) -> bool:
        return self.resolution is not None

    @property
    def key(self) -> str:
        """Identity across rounds: the comment's text, whitespace-normalised."""
        return " ".join(self.text.split()).lower()

    def render(self) -> str:
        """One comment as it appears in a role's prompt."""
        where = f"line {self.line}"
        if self.section:
            where += f", in the `{self.section}` section"
        lines = [f"- {where}:", f'    "{self.text}"']
        if self.before:
            lines.append(f"    text above: …{self.before}")
        if self.after:
            lines.append(f"    text below: {self.after}…")
        if self.resolved:
            lines.append(f'    already resolved (line {self.resolution_line}): "{self.resolution}"')
        return "\n".join(lines)


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _clean(body: str) -> str:
    return " ".join(body.split())


def _anchor_lines(text: str, start_line: int, end_line: int) -> tuple[str, str]:
    """Nearest prose line above and below the comment, for context."""
    masked = mask(text)
    lines = masked.splitlines()
    code = markers.code_mask(text)

    def usable(index: int) -> bool:
        if index < 0 or index >= len(lines):
            return False
        if index < len(code) and code[index]:
            return False
        stripped = lines[index].strip()
        return bool(stripped) and not markers.MARKER_RE.match(stripped)

    before = ""
    for index in range(start_line - 2, -1, -1):
        if usable(index):
            before = lines[index].strip()[-ANCHOR_CHARS:]
            break
    after = ""
    for index in range(end_line, len(lines)):
        if usable(index):
            after = lines[index].strip()[:ANCHOR_CHARS]
            break
    return before, after


def _section_at(sections: list[markers.Section], line: int) -> str:
    for section in sections:
        if section.start_line <= line <= section.end_line:
            return section.role
    return ""


def parse(text: str) -> list[Comment]:
    """Extract every human comment in document order, paired with its resolution.

    A ``resolved:`` tag pairs with the ``comment:`` immediately above it, ignoring
    blank lines between. Adjacency rather than explicit ids: nothing to type by
    hand, and the pair travels together if the writer moves the surrounding text.
    """
    sections = markers.parse_sections(text)
    tags = _tags(text)

    comments: list[Comment] = []
    for index, (start, end, kind, body) in enumerate(tags):
        if kind != "comment":
            continue
        start_line = _line_of(text, start)
        end_line = _line_of(text, end)

        resolution = None
        resolution_line = None
        if index + 1 < len(tags):
            nxt_start, nxt_end, nxt_kind, nxt_body = tags[index + 1]
            if nxt_kind == "resolved" and not text[end:nxt_start].strip():
                resolution = nxt_body
                resolution_line = _line_of(text, nxt_start)
                end_line = _line_of(text, nxt_end)

        before, after = _anchor_lines(text, start_line, end_line)
        comments.append(
            Comment(
                text=body,
                line=start_line,
                end_line=end_line,
                section=_section_at(sections, start_line),
                before=before,
                after=after,
                resolution=resolution,
                resolution_line=resolution_line,
            )
        )
    return comments


def _tags(text: str) -> list[tuple[int, int, str, str]]:
    """Every real comment/resolution tag as (start, end, kind, body).

    Tags inside fenced blocks or inline code are documentation about the syntax —
    a README explaining lobscribe necessarily contains them — so they are skipped.
    """
    literal = markers.literal_spans(text)
    return [
        (m.start(), m.end(), m.group("kind").lower(), _clean(m.group("body")))
        for m in ANY_TAG_RE.finditer(text)
        if not markers.is_literal(m.start(), literal)
    ]


def orphan_resolutions(text: str) -> list[tuple[int, str]]:
    """`resolved:` tags with no comment directly above them."""
    tags = _tags(text)
    orphans: list[tuple[int, str]] = []
    for index, (start, _end, kind, body) in enumerate(tags):
        if kind != "resolved":
            continue
        paired = False
        if index > 0:
            prev_start, prev_end, prev_kind, _prev_body = tags[index - 1]
            if prev_kind == "comment" and not text[prev_end:start].strip():
                paired = True
        if not paired:
            orphans.append((_line_of(text, start), body))
    return orphans


def open_comments(comments: list[Comment]) -> list[Comment]:
    return [comment for comment in comments if not comment.resolved]


def deleted_between(before: list[Comment], after: list[Comment]) -> list[Comment]:
    """Comments present before a phase and gone after it.

    The human may delete a comment at any time; a role may not. Comparing across a
    single phase keeps legitimate between-run deletions out of the comparison.
    """
    remaining = [comment.key for comment in after]
    missing: list[Comment] = []
    for comment in before:
        if comment.key in remaining:
            remaining.remove(comment.key)
        else:
            missing.append(comment)
    return missing


def newly_resolved(before: list[Comment], after: list[Comment]) -> list[Comment]:
    """Comments that gained a resolution during a phase."""
    was_open = {comment.key for comment in before if not comment.resolved}
    return [c for c in after if c.resolved and c.key in was_open]


HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)


def mask(text: str) -> str:
    """Blank every HTML comment, preserving offsets and line numbering.

    An HTML comment is never published, so no prose check should see one: a human
    comment saying "this is worth noting" must not trip the filler-phrase warning,
    and comment text must not count against the document's word limit.
    """
    return HTML_COMMENT_RE.sub(
        lambda match: re.sub(r"[^\n]", " ", match.group(0)), text
    )


def strip(text: str) -> str:
    """Remove comment and resolution tags for publication."""
    literal = markers.literal_spans(text)

    def replace(match: re.Match[str]) -> str:
        return match.group(0) if markers.is_literal(match.start(), literal) else ""

    without = ANY_TAG_RE.sub(replace, text)
    collapsed: list[str] = []
    for line in without.splitlines():
        if not line.strip() and collapsed and not collapsed[-1].strip():
            continue
        collapsed.append(line.rstrip() if not line.strip() else line)
    result = "\n".join(collapsed).strip("\n")
    return result + "\n" if result else ""


def render_for_prompt(comments: list[Comment], *, for_writer: bool) -> str:
    """The comments block injected into a role's message."""
    outstanding = open_comments(comments)
    if not comments:
        return ""

    lines = [
        f"HUMAN COMMENTS IN THE DRAFT ({len(outstanding)} open, "
        f"{len(comments) - len(outstanding)} already resolved)",
        "",
        "These are written directly into the draft by the human running this loop. "
        "They are instructions, not suggestions: they take precedence over your own "
        "preferences, and over the reviewer's.",
        "",
    ]
    for comment in comments:
        lines.append(comment.render())
    lines.append("")

    if for_writer:
        lines.append(
            "Address every open comment. Record what you did by appending a "
            "resolution tag on the line directly below the comment, leaving the "
            "comment itself exactly as written:"
        )
        lines.append("")
        lines.append("    <!-- comment: Please move this figure to the appendix -->")
        lines.append("    <!-- resolved: Moved to Appendix A; updated the reference in Results. -->")
        lines.append("")
        lines.append(
            "Never delete or reword a comment — the human deletes them, and only "
            "once satisfied. Never write a `comment:` tag yourself. If you disagree "
            "with a comment, still do what it asks and say so in your resolution."
        )
    else:
        lines.append(
            "Check each resolution against the draft and say plainly whether it "
            "actually happened; a resolution note is a claim, not evidence. You "
            "cannot approve the document while any comment is still open."
        )
    return "\n".join(lines)
