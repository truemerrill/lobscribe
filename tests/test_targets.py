"""Publish targets."""

from __future__ import annotations

from pathlib import Path

import pytest
import responses

from lobscribe import state, targets
from lobscribe.errors import PublishError
from lobscribe.targets.markdown import render_front_matter
from lobscribe.targets.outline import _drop_leading_heading

from .conftest import CLEAN_DRAFT

BASE_URL = "https://outline.example.com"

DOC_RESPONSE = {
    "data": {
        "id": "doc-uuid-1",
        "title": "fixture",
        "url": "/doc/fixture-abc123",
        "updatedAt": "2026-07-30T12:00:00.000Z",
    }
}


# --------------------------------------------------------------------- registry


def test_unknown_target_lists_alternatives(config):
    with pytest.raises(PublishError, match="available: latex, markdown, outline"):
        targets.get_target("confluence", config)


# --------------------------------------------------------------------- markdown


def test_markdown_strips_markers_and_writes_the_file(config, project):
    result = targets.get_target("markdown", config).publish(CLEAN_DRAFT)
    output = Path(result.artifact)
    assert output == project / "output/fixture.md"
    body = output.read_text(encoding="utf-8")
    assert "<!-- section:" not in body
    assert "## Abstract" in body


def test_markdown_dry_run_writes_nothing(config, project):
    result = targets.get_target("markdown", config).publish(CLEAN_DRAFT, dry_run=True)
    assert not Path(result.artifact).exists()


def test_front_matter_gets_a_title_by_default(config, project):
    config.targets["markdown"]["front_matter"] = {"author": "T. Merrill"}
    result = targets.get_target("markdown", config).publish(CLEAN_DRAFT)
    body = Path(result.artifact).read_text(encoding="utf-8")
    assert body.startswith("---\n")
    assert 'title: "Abstract"' in body
    assert 'author: "T. Merrill"' in body


def test_front_matter_renders_scalars_and_lists():
    rendered = render_front_matter(
        {"title": "A", "draft": True, "weight": 3, "tags": ["x", "y"]}
    )
    assert 'title: "A"' in rendered
    assert "draft: true" in rendered
    assert "weight: 3" in rendered
    assert 'tags: ["x", "y"]' in rendered


# ------------------------------------------------------------------------ latex


def test_latex_writes_a_tex_file_without_building(config, project):
    result = targets.get_target("latex", config).publish(CLEAN_DRAFT)
    tex = Path(result.artifact)
    assert tex == project / "build/fixture.tex"
    body = tex.read_text(encoding="utf-8")
    assert r"\begin{document}" in body
    assert r"\begin{abstract}" in body


def test_latex_template_must_have_a_body_placeholder(config, project):
    template = project / "latex/main.tex"
    template.parent.mkdir(exist_ok=True)
    template.write_text("\\documentclass{article}\n\\begin{document}\n\\end{document}\n")
    config.targets["latex"]["template"] = "latex/main.tex"
    with pytest.raises(PublishError, match="must contain a .. body .. placeholder"):
        targets.get_target("latex", config).publish(CLEAN_DRAFT)


def test_latex_unknown_placeholder_is_reported(config, project):
    template = project / "latex/main.tex"
    template.parent.mkdir(exist_ok=True)
    template.write_text("{{ body }} and {{ mystery }}\n", encoding="utf-8")
    config.targets["latex"]["template"] = "latex/main.tex"
    with pytest.raises(PublishError, match="unknown placeholders: mystery"):
        targets.get_target("latex", config).publish(CLEAN_DRAFT)


def test_latex_custom_variables_are_substituted(config, project):
    template = project / "latex/main.tex"
    template.parent.mkdir(exist_ok=True)
    template.write_text("{{ body }} — {{ affiliation }}\n", encoding="utf-8")
    config.targets["latex"]["template"] = "latex/main.tex"
    config.targets["latex"]["variables"] = {"affiliation": "IonQ"}
    result = targets.get_target("latex", config).publish(CLEAN_DRAFT)
    assert "IonQ" in Path(result.artifact).read_text(encoding="utf-8")


def test_latex_pandoc_converter_errors_when_absent(config, monkeypatch):
    monkeypatch.setattr("lobscribe.targets.latex.shutil.which", lambda _name: None)
    config.targets["latex"]["converter"] = "pandoc"
    with pytest.raises(PublishError, match="pandoc is not on PATH"):
        targets.get_target("latex", config).publish(CLEAN_DRAFT)


def test_latex_unknown_engine_is_rejected(config):
    config.targets["latex"]["engine"] = "xelatex-ish"
    with pytest.raises(PublishError, match="unknown targets.latex.engine"):
        targets.get_target("latex", config).publish(CLEAN_DRAFT)


# ---------------------------------------------------------------------- outline


def outline_config(config, **options):
    config.targets["outline"] = {"base_url": BASE_URL, "api_key": "tok", **options}
    return config


def test_outline_dry_run_makes_no_request(config):
    outline_config(config, collection_id="col-1")
    result = targets.get_target("outline", config).publish(CLEAN_DRAFT, dry_run=True)
    assert "would create" in result.steps[-1]


def test_outline_requires_a_collection_for_a_new_document(config):
    outline_config(config)
    with pytest.raises(PublishError, match="collection_id"):
        targets.get_target("outline", config).publish(CLEAN_DRAFT)


def test_outline_requires_an_api_token(config, monkeypatch):
    monkeypatch.delenv("OUTLINE_API_TOKEN", raising=False)
    config.targets["outline"] = {"base_url": BASE_URL, "collection_id": "col-1"}
    with pytest.raises(PublishError, match="no Outline API token"):
        targets.get_target("outline", config).publish(CLEAN_DRAFT)


@responses.activate
def test_outline_creates_then_caches_the_document_id(config, project):
    outline_config(config, collection_id="col-1")
    responses.add(responses.POST, f"{BASE_URL}/api/documents.create", json=DOC_RESPONSE)

    result = targets.get_target("outline", config).publish(CLEAN_DRAFT)

    assert result.artifact == f"{BASE_URL}/doc/fixture-abc123"
    cached = state.target_state(project / ".lobscribe/state.json", "outline")
    assert cached["document_id"] == "doc-uuid-1"


@responses.activate
def test_outline_updates_when_an_id_is_cached(config, project):
    """Republishing must edit the same page, not create a duplicate."""
    outline_config(config, collection_id="col-1")
    state.save_target_state(
        project / ".lobscribe/state.json", "outline", {"document_id": "doc-uuid-1"}
    )
    responses.add(responses.POST, f"{BASE_URL}/api/documents.update", json=DOC_RESPONSE)

    result = targets.get_target("outline", config).publish(CLEAN_DRAFT)

    assert len(responses.calls) == 1
    assert "documents.update" in responses.calls[0].request.url
    assert "updated document doc-uuid-1" in result.steps


@responses.activate
def test_outline_sends_markers_stripped_markdown(config):
    outline_config(config, collection_id="col-1")
    responses.add(responses.POST, f"{BASE_URL}/api/documents.create", json=DOC_RESPONSE)
    targets.get_target("outline", config).publish(CLEAN_DRAFT)
    body = responses.calls[0].request.body.decode("utf-8")
    assert "section:" not in body
    assert "Abstract" in body


@responses.activate
def test_outline_sets_the_cloudflare_cookie_when_configured(config):
    outline_config(config, collection_id="col-1", cf_authorization="cf-token")
    responses.add(responses.POST, f"{BASE_URL}/api/documents.create", json=DOC_RESPONSE)
    targets.get_target("outline", config).publish(CLEAN_DRAFT)
    assert "CF_Authorization=cf-token" in responses.calls[0].request.headers.get("Cookie", "")


@responses.activate
def test_outline_html_response_is_reported_as_an_auth_problem(config):
    """A Cloudflare Access login page is an auth failure, not a parse error."""
    outline_config(config, collection_id="col-1")
    responses.add(
        responses.POST,
        f"{BASE_URL}/api/documents.create",
        body="<!doctype html><html>login</html>",
        content_type="text/html",
    )
    with pytest.raises(PublishError, match="authentication is required"):
        targets.get_target("outline", config).publish(CLEAN_DRAFT)


@responses.activate
def test_outline_http_error_includes_the_status(config):
    outline_config(config, collection_id="col-1")
    responses.add(
        responses.POST, f"{BASE_URL}/api/documents.create", json={"error": "nope"}, status=403
    )
    with pytest.raises(PublishError, match="HTTP 403"):
        targets.get_target("outline", config).publish(CLEAN_DRAFT)


def test_leading_h1_is_dropped_for_outline():
    """Outline renders the title itself, so a duplicate H1 would show twice."""
    assert _drop_leading_heading("# Title\n\nBody.\n") == "Body.\n"
    assert _drop_leading_heading("## Section\n\nBody.\n").startswith("## Section")


def test_latex_defaults_to_the_builtin_converter(config, project, monkeypatch):
    """Never pick pandoc as a side effect of it being installed: it renumbers
    author figure labels and drops \\tag, breaking references in the prose."""
    monkeypatch.setattr("lobscribe.targets.latex.shutil.which", lambda _n: "/usr/bin/pandoc")
    config.targets["latex"].pop("converter", None)
    result = targets.get_target("latex", config).publish(CLEAN_DRAFT)
    assert "converted with the built-in converter" in result.steps
    body = Path(result.artifact).read_text(encoding="utf-8")
    assert r"\renewcommand{\thefigure}{A1}" in body


def test_latex_auto_still_prefers_pandoc_when_asked(config, monkeypatch):
    monkeypatch.setattr("lobscribe.targets.latex.shutil.which", lambda _n: None)
    config.targets["latex"]["converter"] = "auto"
    result = targets.get_target("latex", config).publish(CLEAN_DRAFT)
    assert "converted with the built-in converter" in result.steps  # no pandoc present
