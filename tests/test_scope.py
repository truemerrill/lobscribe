"""Write scoping — the mechanism that replaces `chmod` in the shell prototype."""

from __future__ import annotations

from pathlib import Path

from lobscribe import scope
from lobscribe.config import load_config

from .conftest import MINIMAL_CONFIG

AGENT_BLOCK = """
[[agents]]
name = "plotter"
definition = "agents/plotter.md"
writable = ["src/**", "output/**"]
"""


def with_agent(project: Path):
    (project / "agents").mkdir(exist_ok=True)
    (project / "agents/plotter.md").write_text(
        "---\nname: plotter\ndescription: figures\ntools: Read, Edit, Bash\n---\nBody.\n",
        encoding="utf-8",
    )
    path = project / "lobscribe.toml"
    path.write_text(MINIMAL_CONFIG + AGENT_BLOCK, encoding="utf-8")
    return load_config(path)


# ------------------------------------------------------------------- deny rules


def test_reviewer_cannot_write_the_draft(config):
    settings = scope.build_settings(config, config.reviewer)
    deny = settings["permissions"]["deny"]
    assert "Edit(./draft.md)" in deny
    assert "Write(./draft.md)" in deny


def test_reviewer_can_write_its_own_scratch(config):
    settings = scope.build_settings(config, config.reviewer)
    assert "Edit(./scratch.md)" in settings["permissions"]["allow"]
    assert "Edit(./scratch.md)" not in settings["permissions"]["deny"]


def test_writer_can_write_the_draft(config):
    settings = scope.build_settings(config, config.writer)
    assert "Edit(./draft.md)" not in settings["permissions"]["deny"]
    assert "Edit(./draft.md)" in settings["permissions"]["allow"]


def test_no_role_may_edit_the_config_or_prompts(config):
    for role in config.roles.values():
        deny = scope.build_settings(config, role)["permissions"]["deny"]
        assert "Edit(./lobscribe.toml)" in deny
        assert "Edit(./prompts/editor.md)" in deny
        assert "Edit(./prompts/author.md)" in deny


def test_no_role_may_edit_the_steering_file(config):
    """A role that could rewrite its own instructions could escape them."""
    for role in config.roles.values():
        deny = scope.build_settings(config, role)["permissions"]["deny"]
        assert "Edit(./steering.md)" in deny


def test_denied_tools_and_bash_patterns_are_included(config):
    deny = scope.build_settings(config, config.reviewer)["permissions"]["deny"]
    assert "WebFetch" in deny
    assert "Bash(curl:*)" in deny


# ------------------------------------------------------------------- delegation


def test_writer_inherits_its_agents_write_scope(project):
    """The writer delegates, so the agent's files must be writable in its phase."""
    config = with_agent(project)
    writable = scope.phase_writable(config, config.writer)
    assert "src/**" in writable
    assert "output/**" in writable


def test_reviewer_does_not_inherit_agent_scope(project):
    """The reviewer has no delegation tool, so agent files stay denied to it."""
    config = with_agent(project)
    assert "src/**" not in scope.phase_writable(config, config.reviewer)
    deny = scope.build_settings(config, config.reviewer)["permissions"]["deny"]
    assert "Edit(./src/**)" in deny


def test_agent_definitions_are_never_writable(project):
    config = with_agent(project)
    for role in config.roles.values():
        deny = scope.build_settings(config, role)["permissions"]["deny"]
        assert "Edit(./agents/plotter.md)" in deny


# ------------------------------------------------------------------------ sandbox


def test_sandbox_omitted_when_disabled(config):
    assert "sandbox" not in scope.build_settings(config, config.reviewer)


def test_sandbox_block_is_generated_when_forced(project):
    path = project / "lobscribe.toml"
    path.write_text(
        MINIMAL_CONFIG.replace('enabled = "never"', 'enabled = "always"'), encoding="utf-8"
    )
    config = load_config(path)
    settings = scope.build_settings(config, config.reviewer)
    assert settings["sandbox"]["enabled"] is True
    assert settings["sandbox"]["network"] == {"allowedDomains": []}
    assert settings["sandbox"]["allowUnsandboxedCommands"] is False


# -------------------------------------------------------------------- file globs


def test_expand_files_resolves_globs(project):
    (project / "src").mkdir()
    (project / "src/a.py").write_text("a\n", encoding="utf-8")
    (project / "src/nested").mkdir()
    (project / "src/nested/b.py").write_text("b\n", encoding="utf-8")
    found = scope.expand_files(project, ("src/**",))
    names = {p.name for p in found}
    assert names == {"a.py", "b.py"}


def test_expand_files_ignores_missing_patterns(project):
    assert scope.expand_files(project, ("does/not/exist/**",)) == set()


# ----------------------------------------------------------------- write guard


def test_guard_restores_a_file_written_out_of_scope(config, project):
    """Permission rules cannot see a shell redirect; the guard catches it."""
    guard = scope.WriteGuard.for_phase(config, config.reviewer)
    draft = project / "draft.md"
    original = draft.read_text(encoding="utf-8")

    with guard:
        draft.write_text("clobbered by a rogue phase\n", encoding="utf-8")

    assert draft.read_text(encoding="utf-8") == original
    assert [v.path for v in guard.violations] == [draft.resolve()]
    assert guard.violations[0].restored is True
    assert "wrote out of scope" in guard.report()


def test_guard_permits_in_scope_writes(config, project):
    guard = scope.WriteGuard.for_phase(config, config.writer)
    draft = project / "draft.md"
    with guard:
        draft.write_text("a legitimate revision\n", encoding="utf-8")
    assert draft.read_text(encoding="utf-8") == "a legitimate revision\n"
    assert guard.violations == []


def test_guard_is_quiet_when_nothing_changes(config):
    guard = scope.WriteGuard.for_phase(config, config.reviewer)
    with guard:
        pass
    assert guard.violations == []
    assert guard.report() == ""


# ------------------------------------------------------- protected reference material


def protected_config(project: Path):
    (project / "reference").mkdir(exist_ok=True)
    (project / "reference/source.py").write_text("# ground truth\n", encoding="utf-8")
    path = project / "lobscribe.toml"
    path.write_text(
        MINIMAL_CONFIG.replace(
            'transcript = "log.md"', 'transcript = "log.md"\nprotected = ["reference/**"]'
        ),
        encoding="utf-8",
    )
    return load_config(path)


def test_protected_material_is_denied_to_every_role(project: Path):
    """Reference material must be readable but never editable."""
    config = protected_config(project)
    for role in config.roles.values():
        deny = scope.build_settings(config, role)["permissions"]["deny"]
        assert "Edit(./reference/**)" in deny
        assert "Write(./reference/**)" in deny


def test_protected_material_is_not_granted_by_delegation(project: Path):
    config = protected_config(project)
    assert "reference/**" not in scope.phase_writable(config, config.writer)


def test_guard_reverts_edits_to_protected_material(project: Path):
    config = protected_config(project)
    source = project / "reference/source.py"
    guard = scope.WriteGuard.for_phase(config, config.writer)
    with guard:
        source.write_text("# quietly corrected to match the draft\n", encoding="utf-8")
    assert source.read_text(encoding="utf-8") == "# ground truth\n"
    assert guard.violations


# ------------------------------------------------------------- sandbox posture


def test_macos_needs_no_bubblewrap(monkeypatch):
    """seatbelt ships with the OS; requiring bwrap there refused a working sandbox."""
    monkeypatch.setattr(scope.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(scope.shutil, "which", lambda n: "/usr/bin/sandbox-exec")
    available, reason = scope.sandbox_available()
    assert available and "seatbelt" in reason


def test_linux_still_requires_its_dependencies(monkeypatch):
    monkeypatch.setattr(scope.platform, "system", lambda: "Linux")
    monkeypatch.setattr(scope.shutil, "which", lambda n: None if n == "socat" else "/x")
    available, reason = scope.sandbox_available()
    assert not available and "socat" in reason


def test_windows_is_unsupported(monkeypatch):
    monkeypatch.setattr(scope.platform, "system", lambda: "Windows")
    available, reason = scope.sandbox_available()
    assert not available and "WSL2" in reason


def unavailable(monkeypatch):
    monkeypatch.setattr(scope, "sandbox_available", lambda: (False, "no sandbox here"))


def test_no_sandbox_only_warns_without_a_shell(project, monkeypatch):
    """Read+Edit roles are adequately covered by permission rules alone."""
    path = project / "lobscribe.toml"
    path.write_text(MINIMAL_CONFIG.replace('enabled = "never"', 'enabled = "auto"'), "utf-8")
    config = load_config(path)
    unavailable(monkeypatch)
    level, note = scope.sandbox_status(config)
    assert level == "warn"
    assert "network access are not blocked" in note


def test_no_sandbox_is_an_error_when_a_role_has_bash(project, monkeypatch):
    path = project / "lobscribe.toml"
    path.write_text(
        MINIMAL_CONFIG.replace('enabled = "never"', 'enabled = "auto"').replace(
            '"Agent", "Read", "Edit"', '"Read", "Edit", "Bash"'
        ),
        "utf-8",
    )
    config = load_config(path)
    unavailable(monkeypatch)
    level, note = scope.sandbox_status(config)
    assert level == "error"
    assert "role 'author'" in note
    assert 'sandbox.enabled = "never"' in note  # the deliberate opt-out is offered


def test_bash_in_an_agent_definition_counts(project, monkeypatch):
    """The plotter declares Bash in its frontmatter, not in config."""
    config = with_agent(project)
    assert "agent 'plotter'" in scope.shell_capable(config)


def test_an_unreadable_agent_is_assumed_shell_capable(project):
    """A containment check must fail closed when it cannot tell."""
    config = with_agent(project)
    (project / "agents/plotter.md").unlink()
    assert any("tools unknown" in name for name in scope.shell_capable(config))


def test_never_opts_out_entirely(config, monkeypatch):
    unavailable(monkeypatch)
    assert scope.sandbox_status(config) == ("ok", None)
