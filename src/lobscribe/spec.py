"""The document spec: one declaration that drives both prompts and validation.

A spec is written once in `lobscribe.toml` and compiles into two artifacts:

  1. `prompt_fragment()` — prose injected into *both* role prompts, so the writer
     and the reviewer are held to the same structural contract instead of two
     hand-maintained descriptions that drift apart.
  2. the rule set consumed by `lint.py` — deterministic checks that run after
     every writer round.

Keeping one source for both is the point: a section you add to the spec is
simultaneously demanded of the writer, expected by the reviewer, and verified
mechanically.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .errors import SpecError

# Each convention is (regex pattern, example for the prompt, human description).
# Patterns use named groups the linter reads: `label`, `nums`, or `n`.
DEFAULT_CONVENTIONS: dict[str, tuple[str, str, str]] = {
    "figure_reference": (
        r"Figure (?P<label>[A-Z]?[0-9]+)",
        "Figure A1",
        "in-text reference to a figure",
    ),
    "figure_caption": (
        r"^\*Figure (?P<label>[A-Z]?[0-9]+)\.\s",
        "*Figure A1. Measured error versus unit ratio.*",
        "figure caption, as an italic paragraph below the image",
    ),
    "citation": (
        r"\[(?P<nums>[0-9]+(?:\s*,\s*[0-9]+)*)\]",
        "[3] or [4,5]",
        "in-text citation",
    ),
    "reference_entry": (
        r"^\[(?P<n>[0-9]+)\]\s",
        "[3] R. D. Skeel, ...",
        "entry in the References section",
    ),
    "equation_tag": (
        r"\\tag\{(?P<n>[0-9]+)\}",
        r"\tag{1}",
        "number attached to a display equation",
    ),
    "equation_reference": (
        r"Eq\.\s*\((?P<n>[0-9]+)\)",
        "Eq. (1)",
        "in-text reference to a numbered equation",
    ),
}

# The named group the linter reads out of each convention. An override that
# drops the group would silently disable a check, so it is validated at load.
REQUIRED_GROUPS: dict[str, str] = {
    "figure_reference": "label",
    "figure_caption": "label",
    "citation": "nums",
    "reference_entry": "n",
    "equation_tag": "n",
    "equation_reference": "n",
}

CITATION_STYLES = ("numeric", "author-year", "none")


@dataclass(frozen=True)
class Convention:
    key: str
    pattern: re.Pattern[str]
    example: str
    description: str


@dataclass(frozen=True)
class SectionRule:
    role: str
    title_hint: str = ""
    required: bool = True
    allow_rename: bool = True
    allow_subsections: bool = True
    repeatable: bool = False
    heading_level: int = 2
    min_words: int | None = None
    max_words: int | None = None
    guidance: str = ""

    @property
    def display_title(self) -> str:
        return self.title_hint or self.role.replace("-", " ").replace("_", " ").title()

    def limit_text(self) -> str:
        bits = []
        if self.min_words is not None:
            bits.append(f"\u2265{self.min_words} words")
        if self.max_words is not None:
            bits.append(f"\u2264{self.max_words} words")
        if not self.allow_rename:
            bits.append("heading text fixed")
        if not self.allow_subsections:
            bits.append("no subsections")
        if self.repeatable:
            bits.append("may repeat")
        return "; ".join(bits) if bits else "\u2014"


@dataclass(frozen=True)
class DocumentSpec:
    kind: str = "document"
    sections: tuple[SectionRule, ...] = ()
    ordered: bool = True
    citation_style: str = "numeric"
    require_figure_references: bool = True
    require_figure_captions: bool = True
    require_figure_files: bool = True
    require_equation_references: bool = True
    # Set false for documents with no equations at all. Without it, a document
    # that merely *documents* a reference form (a README showing `Eq. (4)` as an
    # example) is read as referencing a fourth equation that does not exist.
    check_equations: bool = True
    max_words: int | None = None
    forbidden_phrases: tuple[str, ...] = ()
    forbidden_section_titles: tuple[str, ...] = ()
    conventions: dict[str, Convention] = field(default_factory=dict)

    # ---------------------------------------------------------------- lookups

    def rule(self, role: str) -> SectionRule | None:
        for rule in self.sections:
            if rule.role == role:
                return rule
        return None

    @property
    def roles(self) -> tuple[str, ...]:
        return tuple(rule.role for rule in self.sections)

    @property
    def required_roles(self) -> tuple[str, ...]:
        return tuple(rule.role for rule in self.sections if rule.required)

    def convention(self, key: str) -> Convention:
        try:
            return self.conventions[key]
        except KeyError as exc:  # pragma: no cover - guarded by from_dict
            raise SpecError(f"unknown convention {key!r}") from exc

    # ----------------------------------------------------------- construction

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> DocumentSpec:
        raw = raw or {}
        if not isinstance(raw, dict):
            raise SpecError("[spec] must be a table")

        style = raw.get("citation_style", "numeric")
        if style not in CITATION_STYLES:
            raise SpecError(
                f"spec.citation_style must be one of {', '.join(CITATION_STYLES)}, got {style!r}"
            )

        conventions: dict[str, Convention] = {}
        overrides = raw.get("conventions", {}) or {}
        if not isinstance(overrides, dict):
            raise SpecError("[spec.conventions] must be a table of pattern strings")
        unknown = set(overrides) - set(DEFAULT_CONVENTIONS)
        if unknown:
            raise SpecError(
                "unknown spec.conventions keys: "
                + ", ".join(sorted(unknown))
                + f" (valid: {', '.join(sorted(DEFAULT_CONVENTIONS))})"
            )
        for key, (pattern, example, description) in DEFAULT_CONVENTIONS.items():
            override = overrides.get(key)
            if isinstance(override, dict):
                pattern = override.get("pattern", pattern)
                example = override.get("example", example)
            elif isinstance(override, str):
                pattern = override
            elif override is not None:
                raise SpecError(
                    f"spec.conventions.{key} must be a pattern string or a table "
                    "with `pattern` and optional `example`"
                )
            try:
                compiled = re.compile(pattern, re.MULTILINE)
            except re.error as exc:
                raise SpecError(f"spec.conventions.{key} is not a valid regex: {exc}") from exc
            group = REQUIRED_GROUPS[key]
            if group not in compiled.groupindex:
                raise SpecError(
                    f"spec.conventions.{key} must capture a named group "
                    f"`(?P<{group}>...)`; without it the corresponding check "
                    "would silently pass"
                )
            conventions[key] = Convention(key, compiled, example, description)

        sections: list[SectionRule] = []
        seen: set[str] = set()
        for entry in raw.get("sections", []) or []:
            if not isinstance(entry, dict) or "role" not in entry:
                raise SpecError("each [[spec.sections]] entry needs a `role` key")
            role = str(entry["role"]).lower()
            if role in seen:
                raise SpecError(f"duplicate spec section role {role!r}")
            seen.add(role)
            sections.append(
                SectionRule(
                    role=role,
                    title_hint=entry.get("title_hint", ""),
                    required=bool(entry.get("required", True)),
                    allow_rename=bool(entry.get("allow_rename", True)),
                    allow_subsections=bool(entry.get("allow_subsections", True)),
                    repeatable=bool(entry.get("repeatable", False)),
                    heading_level=int(entry.get("heading_level", 2)),
                    min_words=entry.get("min_words"),
                    max_words=entry.get("max_words"),
                    guidance=entry.get("guidance", ""),
                )
            )

        return cls(
            kind=raw.get("kind", "document"),
            sections=tuple(sections),
            ordered=bool(raw.get("ordered", True)),
            citation_style=style,
            require_figure_references=bool(raw.get("require_figure_references", True)),
            require_figure_captions=bool(raw.get("require_figure_captions", True)),
            require_figure_files=bool(raw.get("require_figure_files", True)),
            require_equation_references=bool(raw.get("require_equation_references", True)),
            check_equations=bool(raw.get("check_equations", True)),
            max_words=raw.get("max_words"),
            forbidden_phrases=tuple(raw.get("forbidden_phrases", []) or []),
            forbidden_section_titles=tuple(raw.get("forbidden_section_titles", []) or []),
            conventions=conventions,
        )

    # --------------------------------------------------------- prompt rendering

    def prompt_fragment(self) -> str:
        """Render the spec as instructions for both the writer and the reviewer."""
        if not self.sections:
            return ""

        lines: list[str] = ["## Required document structure", ""]
        lines.append(
            "Every section is introduced by an HTML comment naming its role, on its "
            "own line immediately above that section's heading:"
        )
        lines.append("")
        first = self.sections[0]
        lines.append(f"    <!-- section: {first.role} -->")
        lines.append(f"    {'#' * first.heading_level} {first.display_title}")
        lines.append("")
        lines.append(
            "The marker is bookkeeping: it is stripped before the document is "
            "published, and it never appears in the reader-facing output. The "
            "heading text beside it is what the reader sees."
        )
        lines.append("")

        order_word = "in this order" if self.ordered else "in any order"
        lines.append(f"The document must contain the following sections, {order_word}:")
        lines.append("")
        lines.append("| marker role | suggested heading | required | constraints |")
        lines.append("| --- | --- | --- | --- |")
        for rule in self.sections:
            lines.append(
                f"| `{rule.role}` | {rule.display_title} | "
                f"{'yes' if rule.required else 'optional'} | {rule.limit_text()} |"
            )
        lines.append("")

        guidance = [(r.role, r.guidance) for r in self.sections if r.guidance]
        if guidance:
            lines.append("Section-specific requirements:")
            lines.append("")
            for role, text in guidance:
                lines.append(f"- **{role}** \u2014 {text}")
            lines.append("")

        renameable = [r.display_title for r in self.sections if r.allow_rename]
        if renameable:
            lines.append(
                "Where the table permits it, you may rename a heading to something "
                "more specific and informative; the marker role is what fixes the "
                "section's identity, so renaming never breaks validation. What must "
                "stay recognisable is the role each section plays."
            )
            lines.append("")

        if self.max_words is not None:
            lines.append(f"The whole document must stay under {self.max_words} words.")
            lines.append("")

        lines.append("## Notation and reference conventions")
        lines.append("")
        lines.append(
            "These are checked mechanically after every revision. A violation is an "
            "error, not a stylistic preference."
        )
        lines.append("")
        for key in (
            "citation",
            "reference_entry",
            "figure_reference",
            "figure_caption",
            "equation_tag",
            "equation_reference",
        ):
            conv = self.conventions.get(key)
            if conv is None:
                continue
            lines.append(f"- {conv.description.capitalize()}: `{conv.example}`")

        extras: list[str] = []
        if self.citation_style == "numeric":
            extras.append(
                "Citations are numbered in order of first appearance, and every "
                "number must have a matching entry in the References section."
            )
        if self.require_figure_references:
            extras.append(
                "Every figure must be referenced by label in the body text; never "
                "leave a figure orphaned, and never reference a label that does not exist."
            )
        if self.require_figure_captions:
            extras.append("Every figure must carry a caption in the form shown above.")
        if self.require_equation_references:
            extras.append(
                "Every numbered equation must be referenced at least once in the body text."
            )
        if extras:
            lines.append("")
            for item in extras:
                lines.append(f"- {item}")

        if self.forbidden_phrases:
            lines.append("")
            lines.append(
                "Avoid these phrasings, which read as generated filler: "
                + ", ".join(f"\u201c{p}\u201d" for p in self.forbidden_phrases)
                + "."
            )

        return "\n".join(lines).rstrip() + "\n"
