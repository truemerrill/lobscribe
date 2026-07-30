"""The document *class*: properties shared by every document of a given kind.

Citation style, notation conventions, filler phrases to avoid, the overall word
budget — these describe "physics manuscript" or "internal note". They are
reusable across projects and readable without any particular draft open, so they
live in `lobscribe.toml`.

What is *not* here is the shape of a particular document. Section roles, their
order, and their individual word limits and steering live in the draft's own
`<!-- section: ... -->` markers, because they are meaningless without the text
they describe and a second copy in config only drifts from it. See `markers.py`.

`prompt_fragment()` renders both halves together — the class rules from here, the
section table from the draft — into prose injected into *both* role prompts, so
writer and reviewer are held to one contract rather than two that diverge.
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
class DocumentSpec:
    kind: str = "document"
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

        return cls(
            kind=raw.get("kind", "document"),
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

    def prompt_fragment(self, sections: list = None) -> str:
        """Render the contract for both roles: class rules plus this draft's shape.

        `sections` comes from the draft's own markers, so the table always
        describes the document in front of the roles rather than a config file
        that may have drifted from it.
        """
        sections = sections or []
        lines: list[str] = []

        if sections:
            lines += ["## Document structure", ""]
            lines.append(
                "Each section is introduced by an HTML comment naming its role. The "
                "marker also carries that section's constraints:"
            )
            lines += ["", "    <!-- section: methods max_words: 900",
                      "         steering: Formal procedure, not a walkthrough. -->",
                      "    ## Sample Preparation and Measurement", ""]
            lines.append(
                "Markers are stripped before publication and never reach a reader. "
                "They belong to the human running this loop: **do not add, remove, "
                "reorder, or edit a marker, including its attributes.** The heading "
                "beside a marker is yours — rename it to something more informative "
                "whenever that helps, since the role is what fixes the section's "
                "identity."
            )
            lines += ["", "This document's sections, in order:", ""]
            lines.append("| role | heading | limits |")
            lines.append("| --- | --- | --- |")
            for section in sections:
                lines.append(
                    f"| `{section.role}` | {section.display_title} | "
                    f"{section.constraint_text()} |"
                )
            lines.append("")

            steered = [s for s in sections if s.steering]
            if steered:
                lines += ["Section-specific requirements:", ""]
                for section in steered:
                    lines.append(f"- **{section.role}** — {section.steering}")
                lines.append("")

        if self.max_words is not None:
            lines.append(
                f"The whole document must stay under {self.max_words} words."
            )
            lines.append("")

        lines += ["## Notation and reference conventions", ""]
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
            if key.startswith("citation") or key.startswith("reference"):
                if self.citation_style == "none":
                    continue
            if key.startswith("equation") and not self.check_equations:
                continue
            conv = self.conventions.get(key)
            if conv is not None:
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
        if self.check_equations and self.require_equation_references:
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
