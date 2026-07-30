"""Publish-target registry."""

from __future__ import annotations

from ..config import Config
from ..errors import PublishError
from .base import PublishResult, Target
from .latex import LatexTarget
from .markdown import MarkdownTarget
from .outline import OutlineTarget

REGISTRY: dict[str, type[Target]] = {
    MarkdownTarget.name: MarkdownTarget,
    LatexTarget.name: LatexTarget,
    OutlineTarget.name: OutlineTarget,
}

__all__ = [
    "REGISTRY",
    "PublishResult",
    "Target",
    "MarkdownTarget",
    "LatexTarget",
    "OutlineTarget",
    "available",
    "get_target",
]


def available() -> tuple[str, ...]:
    return tuple(sorted(REGISTRY))


def get_target(name: str, config: Config) -> Target:
    """Instantiate a target by name, using its [targets.<name>] options.

    A target with no config section still works on defaults; only Outline needs
    configuration it cannot invent, and it says so when asked to publish.
    """
    if name not in REGISTRY:
        raise PublishError(
            f"unknown publish target {name!r} (available: {', '.join(available())})"
        )
    options = config.targets.get(name, {})
    return REGISTRY[name](config, options)
