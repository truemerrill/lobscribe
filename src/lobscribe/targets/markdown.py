"""Markdown target: strip the machinery, keep the document."""

from __future__ import annotations

from typing import Any

from .. import comments as comments_mod
from .. import markers
from .base import PublishResult, Target


def render_front_matter(values: dict[str, Any]) -> str:
    """Emit a minimal YAML front-matter block.

    Only scalars and flat lists are supported; anything more structured belongs in
    the document, not in metadata a static-site generator will read.
    """
    if not values:
        return ""
    lines = ["---"]
    for key, value in values.items():
        if isinstance(value, bool):
            lines.append(f"{key}: {'true' if value else 'false'}")
        elif isinstance(value, (int, float)):
            lines.append(f"{key}: {value}")
        elif isinstance(value, list):
            rendered = ", ".join(f'"{item}"' for item in value)
            lines.append(f"{key}: [{rendered}]")
        else:
            text = str(value).replace('"', '\\"')
            lines.append(f'{key}: "{text}"')
    lines.append("---")
    return "\n".join(lines) + "\n\n"


class MarkdownTarget(Target):
    name = "markdown"

    def publish(self, draft: str, *, dry_run: bool = False) -> PublishResult:
        steps: list[str] = []
        # Human comments never reach a reader, whatever else is configured.
        body = comments_mod.strip(draft)
        if body != draft:
            steps.append("stripped human comments")
        if self.option("strip_markers", True):
            body = markers.strip_markers(body)
            steps.append("stripped section markers")

        front_matter = self.option("front_matter", {}) or {}
        if front_matter:
            if "title" not in front_matter:
                front_matter = {"title": self.document_title(draft), **front_matter}
            steps.append(f"added front matter ({len(front_matter)} keys)")
        body = render_front_matter(front_matter) + body

        output = self.resolve(str(self.option("output", "output/{name}.md")))
        if not dry_run:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(body, encoding="utf-8")
        else:
            steps.append("dry run: nothing written")

        return PublishResult(
            target=self.name,
            artifact=str(output),
            detail=f"{len(body.splitlines())} lines",
            steps=steps,
        )
