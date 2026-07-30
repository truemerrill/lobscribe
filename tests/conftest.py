from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from lobscribe.config import load_config

MINIMAL_CONFIG = """
[project]
name = "fixture"
draft = "draft.md"
scratch = "scratch.md"
transcript = "log.md"

[loop]
max_rounds = 3
reviewer = "editor"
writer = "author"

[roles.editor]
prompt = "prompts/editor.md"
tools = ["Read", "Edit"]
writable = ["scratch.md"]
budget_usd = 1.0
guidance = "guidance/editor.md"

[roles.author]
prompt = "prompts/author.md"
tools = ["Agent", "Read", "Edit"]
writable = ["draft.md", "scratch.md"]
budget_usd = 2.0

[sandbox]
enabled = "never"

[spec]
citation_style = "numeric"
max_words = 500
forbidden_phrases = ["it is worth noting"]
forbidden_section_titles = ["^scratch"]

[[spec.sections]]
role = "abstract"
title_hint = "Abstract"
allow_rename = false
max_words = 60

[[spec.sections]]
role = "body"
title_hint = "Body"

[[spec.sections]]
role = "references"
title_hint = "References"
allow_rename = false

[targets.markdown]
output = "output/{name}.md"

[targets.latex]
tex_output = "build/{name}.tex"
engine = "none"
converter = "builtin"
figure_ext = ".pdf"
"""

CLEAN_DRAFT = """\
<!-- section: abstract -->
## Abstract

A short statement of the result.

<!-- section: body -->
## Body

The measured error tracks the invariant quantity [1], not the norm-based one [2].
Figure A1 shows the scan, and the relation is set out in Eq. (1).

$$
\\eta = \\frac{a}{b}. \\tag{1}
$$

![Scan](output/scan.png)

*Figure A1. Measured error across the scan.*

<!-- section: references -->
## References

[1] A. Author, *A Book* (Publisher, 2001).

[2] B. Writer, *Another Book* (Publisher, 2002).
"""


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A minimal, valid lobscribe project with a clean draft."""
    (tmp_path / "prompts").mkdir()
    (tmp_path / "guidance").mkdir()
    (tmp_path / "output").mkdir()
    (tmp_path / "lobscribe.toml").write_text(MINIMAL_CONFIG, encoding="utf-8")
    (tmp_path / "prompts/editor.md").write_text("You are the editor.\n", encoding="utf-8")
    (tmp_path / "prompts/author.md").write_text("You are the author.\n", encoding="utf-8")
    (tmp_path / "guidance/editor.md").write_text(
        "<!-- usage notes only -->\n\n## Guidance for the reviewer\n", encoding="utf-8"
    )
    (tmp_path / "scratch.md").write_text("# Working notes\n", encoding="utf-8")
    (tmp_path / "draft.md").write_text(CLEAN_DRAFT, encoding="utf-8")
    (tmp_path / "output/scan.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (tmp_path / "output/scan.pdf").write_bytes(b"%PDF-1.4\n")
    return tmp_path


@pytest.fixture
def config(project: Path):
    return load_config(project / "lobscribe.toml")


def dedent(text: str) -> str:
    return textwrap.dedent(text).lstrip("\n")
