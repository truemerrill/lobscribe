from __future__ import annotations

from pathlib import Path

import pytest

from lobscribe.config import check_paths, find_config, load_config
from lobscribe.errors import ConfigError, SpecError

from .conftest import MINIMAL_CONFIG


def test_loads_roles_spec_and_targets(config, project):
    assert config.project.name == "fixture"
    assert config.project.draft == project / "draft.md"
    assert set(config.roles) == {"editor", "author"}
    assert config.reviewer.name == "editor"
    assert config.writer.name == "author"
    assert config.writer.budget_usd == 2.0
    assert config.spec.roles == ("abstract", "body", "references")
    assert set(config.targets) == {"markdown", "latex"}


def test_paths_resolve_relative_to_the_config_file(config, project):
    assert config.reviewer.prompt == project / "prompts/editor.md"
    assert config.reviewer.guidance == project / "guidance/editor.md"
    assert config.project.state_dir == project / ".lobscribe"


def test_config_is_discovered_from_a_subdirectory(project):
    nested = project / "deep" / "deeper"
    nested.mkdir(parents=True)
    assert find_config(nested) == project / "lobscribe.toml"
    assert load_config(start=nested).project.name == "fixture"


def test_missing_config_is_a_clear_error(tmp_path: Path):
    with pytest.raises(ConfigError, match="no lobscribe.toml found"):
        load_config(start=tmp_path)


def test_invalid_toml_names_the_file(tmp_path: Path):
    path = tmp_path / "lobscribe.toml"
    path.write_text("this is = = not toml\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid TOML"):
        load_config(path)


def _write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "lobscribe.toml"
    path.write_text(body, encoding="utf-8")
    return path


def test_reviewer_must_name_a_defined_role(tmp_path: Path):
    body = MINIMAL_CONFIG.replace('reviewer = "editor"', 'reviewer = "critic"')
    with pytest.raises(ConfigError, match="no \\[roles.critic\\] section"):
        load_config(_write(tmp_path, body))


def test_reviewer_and_writer_must_differ(tmp_path: Path):
    body = MINIMAL_CONFIG.replace('writer = "author"', 'writer = "editor"')
    with pytest.raises(ConfigError, match="must name different roles"):
        load_config(_write(tmp_path, body))


def test_role_requires_a_prompt(tmp_path: Path):
    body = MINIMAL_CONFIG.replace('prompt = "prompts/editor.md"\n', "")
    with pytest.raises(ConfigError, match="needs a `prompt` path"):
        load_config(_write(tmp_path, body))


def test_max_rounds_must_be_positive(tmp_path: Path):
    body = MINIMAL_CONFIG.replace("max_rounds = 3", "max_rounds = 0")
    with pytest.raises(ConfigError, match="at least 1"):
        load_config(_write(tmp_path, body))


def test_unknown_citation_style_is_rejected(tmp_path: Path):
    body = MINIMAL_CONFIG.replace('citation_style = "numeric"', 'citation_style = "chicago"')
    with pytest.raises(SpecError, match="citation_style must be one of"):
        load_config(_write(tmp_path, body))


def test_duplicate_spec_role_is_rejected(tmp_path: Path):
    body = MINIMAL_CONFIG + '\n[[spec.sections]]\nrole = "body"\n'
    with pytest.raises(SpecError, match="duplicate spec section role"):
        load_config(_write(tmp_path, body))


def test_unknown_convention_key_is_rejected(tmp_path: Path):
    body = MINIMAL_CONFIG + "\n[spec.conventions]\nfigure_refrence = 'Fig (?P<label>x)'\n"
    with pytest.raises(SpecError, match="unknown spec.conventions keys"):
        load_config(_write(tmp_path, body))


def test_convention_override_must_keep_its_named_group(tmp_path: Path):
    """Dropping the capture group would silently disable the check."""
    body = MINIMAL_CONFIG + "\n[spec.conventions]\nfigure_reference = 'Figure [0-9]+'\n"
    with pytest.raises(SpecError, match="named group"):
        load_config(_write(tmp_path, body))


def test_convention_override_is_applied(tmp_path: Path, project: Path):
    body = MINIMAL_CONFIG + "\n[spec.conventions]\nfigure_reference = 'Fig\\. (?P<label>[0-9]+)'\n"
    loaded = load_config(_write(project, body))
    pattern = loaded.spec.convention("figure_reference").pattern
    assert pattern.search("see Fig. 4 here")
    assert not pattern.search("see Figure 4 here")


def test_invalid_regex_is_reported_as_a_spec_error(tmp_path: Path):
    body = MINIMAL_CONFIG + "\n[spec.conventions]\ncitation = '(?P<nums>[0-9'\n"
    with pytest.raises(SpecError, match="not a valid regex"):
        load_config(_write(tmp_path, body))


def test_agent_requires_a_definition(tmp_path: Path):
    body = MINIMAL_CONFIG + '\n[[agents]]\nname = "plotter"\n'
    with pytest.raises(ConfigError, match="needs a `definition` path"):
        load_config(_write(tmp_path, body))


def test_sandbox_boolean_maps_to_always_or_never(tmp_path: Path):
    body = MINIMAL_CONFIG.replace('enabled = "never"', "enabled = true")
    assert load_config(_write(tmp_path, body)).sandbox.enabled == "always"


def test_target_lookup_lists_alternatives(config):
    with pytest.raises(ConfigError, match="configured: latex, markdown"):
        config.target("confluence")


def test_check_paths_reports_missing_files(config, project):
    (project / "prompts/editor.md").unlink()
    problems = check_paths(config)
    assert any("roles.editor.prompt missing" in p for p in problems)
