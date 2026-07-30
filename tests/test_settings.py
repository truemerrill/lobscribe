"""Reading and writing lobscribe.toml by dotted path."""

from __future__ import annotations

from pathlib import Path

import pytest

from lobscribe import settings
from lobscribe.errors import ConfigError


def document(project: Path):
    return settings.load_document(project / "lobscribe.toml")


# ------------------------------------------------------------------ value typing


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("6", 6),
        ("2.5", 2.5),
        ("true", True),
        ("false", False),
        ('"6"', "6"),
        ('["a", "b"]', ["a", "b"]),
        ("builtin", "builtin"),          # not valid TOML: taken as a string
        ("some words here", "some words here"),
    ],
)
def test_values_are_typed_as_toml(raw, expected):
    assert settings.parse_value(raw) == expected


# ------------------------------------------------------------------- addressing


def test_read_a_nested_value(project: Path):
    assert settings.get(document(project), "roles.editor.budget_usd") == 1.0


def test_read_an_array(project: Path):
    assert settings.get(document(project), "roles.author.writable") == [
        "draft.md",
        "scratch.md",
    ]


def test_unknown_path_is_an_error(project: Path):
    with pytest.raises(ConfigError, match="no such setting"):
        settings.get(document(project), "loop.nope")


def test_indexed_paths_address_array_tables():
    assert settings.split_path("agents[0].name") == ["agents", 0, "name"]


# ---------------------------------------------------------------------- writing


def test_write_preserves_comments(project: Path):
    path = project / "lobscribe.toml"
    path.write_text("# a comment\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    doc = settings.load_document(path)
    settings.set_value(doc, "loop.max_rounds", 12)
    settings.write_document(path, doc)
    reread = path.read_text(encoding="utf-8")
    assert "# a comment" in reread
    assert "max_rounds = 12" in reread


def test_write_creates_a_missing_table(project: Path):
    doc = document(project)
    settings.set_value(doc, "targets.outline.base_url", "https://example.com")
    assert settings.get(doc, "targets.outline.base_url") == "https://example.com"


def test_unset_removes_a_key(project: Path):
    doc = document(project)
    settings.unset(doc, "loop.max_rounds")
    with pytest.raises(ConfigError):
        settings.get(doc, "loop.max_rounds")


def test_unset_of_a_missing_key_errors(project: Path):
    with pytest.raises(ConfigError, match="no such setting"):
        settings.unset(document(project), "loop.absent")


# ------------------------------------------------------------- known-path guard


@pytest.mark.parametrize(
    "path",
    [
        "loop.max_rounds",
        "roles.editor.budget_usd",
        "project.protected",
        "spec.citation_style",
        "spec.conventions.citation",
        "targets.latex.engine",
        "sandbox.enabled",
    ],
)
def test_real_paths_are_recognised(path):
    assert settings.is_known(path)


@pytest.mark.parametrize("path", ["loop.max_round", "projekt.draft", "spec.citaton_style"])
def test_typos_are_not_recognised(path):
    assert not settings.is_known(path)


def test_a_typo_gets_a_suggestion():
    assert settings.suggest("loop.max_round") == "loop.max_rounds"


# ------------------------------------------------------------------- rendering


def test_flatten_produces_dotted_paths(project: Path):
    rows = dict(settings.flatten(document(project)))
    assert rows["project.name"] == "fixture"
    assert rows["loop.reviewer"] == "editor"


def test_render_round_trips_through_parse():
    for value in (6, 2.5, True, "text", ["a", "b"]):
        assert settings.parse_value(settings.render_value(value)) == value


# ------------------------------------------------------------------ completion


def test_candidates_include_the_schema_without_a_config():
    names = settings.completion_candidates(None)
    assert "loop.max_rounds" in names
    assert not any("*" in n for n in names)  # wildcards are never offered raw


def test_candidates_expand_role_wildcards(project: Path):
    names = settings.completion_candidates(document(project))
    assert "roles.editor.budget_usd" in names
    assert "roles.author.budget_usd" in names


def test_candidates_include_paths_that_are_actually_set(project: Path):
    names = settings.completion_candidates(document(project))
    assert "project.name" in names
    assert "spec.forbidden_phrases" in names


def test_candidates_are_sorted_and_unique():
    names = settings.completion_candidates(None)
    assert names == sorted(set(names))
