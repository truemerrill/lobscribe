"""Command-line interface.

    lobscribe init      scaffold a project
    lobscribe run       drive the author/editor loop
    lobscribe lint      run the spec checks alone
    lobscribe spec      show what the spec compiles to
    lobscribe publish   render the document to a target
    lobscribe status    report configuration and run state
"""

from __future__ import annotations

import shutil
import signal
import sys
from importlib import resources
from pathlib import Path

import click

from . import config as config_mod
from . import lint as lint_mod
from . import scope, state, targets as targets_mod
from .engine import Engine
from .errors import LobscribeError

TEMPLATES = ("academic-paper", "technical-note")


def _echo(message: str) -> None:
    click.echo(message)


def _load(config_path: Path | None) -> config_mod.Config:
    return config_mod.load_config(config_path)


config_option = click.option(
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Path to lobscribe.toml (default: nearest one in this directory or a parent).",
)


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(package_name="lobscribe")
def main() -> None:
    """Adversarial author/editor drafting for Markdown, LaTeX, and Outline."""


# --------------------------------------------------------------------------- init


@main.command()
@click.option(
    "--template",
    type=click.Choice(TEMPLATES),
    default="academic-paper",
    show_default=True,
    help="Which document kind to scaffold.",
)
@click.option(
    "--dir",
    "target_dir",
    type=click.Path(file_okay=False, path_type=Path),
    default=Path("."),
    help="Directory to scaffold into.",
)
@click.option("--force", is_flag=True, help="Overwrite files that already exist.")
def init(template: str, target_dir: Path, force: bool) -> None:
    """Scaffold a lobscribe project."""
    target_dir.mkdir(parents=True, exist_ok=True)
    source = resources.files("lobscribe.templates").joinpath(template)

    written: list[str] = []
    skipped: list[str] = []

    def copy_tree(node, relative: Path) -> None:
        for entry in node.iterdir():
            rel = relative / entry.name
            if entry.is_dir():
                (target_dir / rel).mkdir(parents=True, exist_ok=True)
                copy_tree(entry, rel)
                continue
            destination = target_dir / rel
            if destination.exists() and not force:
                skipped.append(str(rel))
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(entry.read_text(encoding="utf-8"), encoding="utf-8")
            written.append(str(rel))

    copy_tree(source, Path())

    for name in sorted(written):
        click.echo(f"  created {name}")
    for name in sorted(skipped):
        click.echo(f"  kept    {name} (already exists; --force to overwrite)")

    click.echo(
        f"\nScaffolded the {template} template. Next:\n"
        "  1. edit lobscribe.toml — check [spec] describes the document you want\n"
        "  2. put your steering notes in guidance/editor.md (optional)\n"
        "  3. lobscribe run\n"
        "\nAdd .lobscribe/ to .gitignore; it holds run state, not source."
    )


# --------------------------------------------------------------------------- run


@main.command()
@config_option
@click.option("--rounds", type=int, default=None, help="Override loop.max_rounds for this run.")
@click.option("--resume", is_flag=True, help="Continue from the last completed round.")
@click.option("--no-assets", is_flag=True, help="Skip the configured asset build.")
def run(config_path: Path | None, rounds: int | None, resume: bool, no_assets: bool) -> None:
    """Run the author/editor loop until approval or the round limit."""
    config = _load(config_path)
    problems = config_mod.check_paths(config)
    fatal = [p for p in problems if "will be skipped" not in p and "project.draft" not in p]
    if fatal:
        raise LobscribeError(
            "configuration references files that do not exist:\n  "
            + "\n  ".join(fatal)
        )

    engine = Engine(config, _echo)

    def on_interrupt(_signum, _frame):
        message = engine.request_stop()
        click.echo("\n" + click.style(f"interrupt: {message}", fg="yellow"), err=True)

    previous = signal.signal(signal.SIGINT, on_interrupt)
    try:
        result = engine.run(max_rounds=rounds, resume=resume, build_assets=not no_assets)
    finally:
        signal.signal(signal.SIGINT, previous)

    click.echo("")
    if result.approved:
        click.echo(
            click.style("approved", fg="green", bold=True)
            + f" after {result.rounds} round(s)"
        )
    elif engine.stop_requested:
        click.echo(
            click.style("stopped", fg="yellow", bold=True) + f": {result.stopped_reason}"
        )
    else:
        click.echo(
            click.style("not approved", fg="yellow", bold=True)
            + f": {result.stopped_reason}"
        )
    click.echo(f"cost: ${result.total_cost:.4f}")
    click.echo(f"lint: {result.final_lint.summary()}")
    if not result.approved:
        sys.exit(1)


# -------------------------------------------------------------------------- lint


@main.command()
@config_option
@click.option(
    "--file",
    "draft_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Lint this file instead of project.draft.",
)
@click.option("--quiet", is_flag=True, help="Only show problems, not passing checks.")
def lint(config_path: Path | None, draft_path: Path | None, quiet: bool) -> None:
    """Validate the draft against the spec."""
    config = _load(config_path)
    path = draft_path or config.project.draft
    if not path.is_file():
        raise LobscribeError(f"draft not found: {path}")

    report = lint_mod.lint(
        path.read_text(encoding="utf-8"), config.spec, root=config.root
    )
    click.echo(f"{path}:")
    click.echo(report.render(show_passed=not quiet, color=True))
    if report.errors:
        sys.exit(1)


# -------------------------------------------------------------------------- spec


@main.command()
@config_option
def spec(config_path: Path | None) -> None:
    """Print the instructions the spec compiles into.

    This is what both roles are told, appended to their own prompts. Read it when
    a role keeps getting the structure wrong.
    """
    config = _load(config_path)
    fragment = config.spec.prompt_fragment()
    if not fragment.strip():
        click.echo("[spec] defines no sections, so nothing is injected into the prompts.")
        return
    click.echo(fragment)


# ----------------------------------------------------------------------- publish


@main.command()
@click.argument("target", required=False)
@config_option
@click.option("--dry-run", is_flag=True, help="Do everything except write or upload.")
@click.option(
    "--allow-lint-errors",
    is_flag=True,
    help="Publish even though the document fails its spec checks.",
)
def publish(
    target: str | None, config_path: Path | None, dry_run: bool, allow_lint_errors: bool
) -> None:
    """Render the document to TARGET (markdown, latex, or outline)."""
    config = _load(config_path)

    if target is None:
        configured = sorted(config.targets) or list(targets_mod.available())
        raise LobscribeError(
            "specify a target: " + ", ".join(configured)
        )

    draft_path = config.project.draft
    if not draft_path.is_file():
        raise LobscribeError(f"draft not found: {draft_path}")
    draft = draft_path.read_text(encoding="utf-8")

    report = lint_mod.lint(draft, config.spec, root=config.root)
    if report.errors and not allow_lint_errors:
        click.echo(report.render(show_passed=False, color=True))
        raise LobscribeError(
            f"{len(report.errors)} spec error(s); refusing to publish. "
            "Fix them, or pass --allow-lint-errors to publish anyway."
        )
    if report.warnings:
        click.echo(f"{len(report.warnings)} warning(s); publishing anyway")

    handler = targets_mod.get_target(target, config)
    result = handler.publish(draft, dry_run=dry_run)
    click.echo(f"{target}:")
    click.echo(result.render())


# ------------------------------------------------------------------------ status


@main.command()
@config_option
def status(config_path: Path | None) -> None:
    """Report configuration, write scoping, and where the last run got to."""
    config = _load(config_path)
    click.echo(f"config     {config.path}")
    click.echo(f"project    {config.project.name}")
    click.echo(f"draft      {_exists(config.project.draft)}")
    click.echo(f"scratch    {_exists(config.project.scratch)}")
    click.echo(
        f"loop       {config.loop.reviewer} → {config.loop.writer}, "
        f"max {config.loop.max_rounds} rounds, "
        f"approval {'gated on lint' if config.loop.gate_approval_on_lint else 'ungated'}"
    )

    click.echo("roles")
    for name, role in config.roles.items():
        budget = f"${role.budget_usd:.2f}" if role.budget_usd is not None else "no cap"
        click.echo(f"  {name:<10} tools={','.join(role.tools) or 'none'}  budget={budget}")
        click.echo(f"             writes: {', '.join(role.writable) or 'nothing'}")
        denied = scope.phase_denied(config, role)
        click.echo(f"             denied: {', '.join(denied) or 'nothing'}")

    if config.agents:
        click.echo("agents")
        for agent in config.agents:
            click.echo(
                f"  {agent.name:<10} {_exists(agent.definition)}  "
                f"writes: {', '.join(agent.writable) or 'nothing'}"
            )

    note = scope.sandbox_note(config)
    click.echo(f"sandbox    {note if note else 'enabled'}")

    click.echo(f"targets    {', '.join(sorted(config.targets)) or 'none configured'}")
    for tool in ("claude", "latexmk", "pandoc"):
        found = shutil.which(tool)
        click.echo(f"  {tool:<9} {found or 'not found'}")

    saved = state.load(config.project.state_file)
    if saved:
        click.echo(
            f"last run   round {saved.get('round', '?')}, "
            f"approved={saved.get('approved', False)}, "
            f"cost ${float(saved.get('total_cost', 0.0)):.4f}"
        )
    else:
        click.echo("last run   none recorded")

    problems = config_mod.check_paths(config)
    if problems:
        click.echo("\nproblems")
        for problem in problems:
            click.echo(f"  ! {problem}")

    if config.project.draft.is_file():
        report = lint_mod.lint(
            config.project.draft.read_text(encoding="utf-8"),
            config.spec,
            root=config.root,
        )
        click.echo(f"\nlint       {report.summary()}")


def _exists(path: Path) -> str:
    return f"{path} {'' if path.exists() else '(missing)'}".strip()


# ------------------------------------------------------------------------ runner


def cli() -> None:
    """Entry point that renders LobscribeError without a traceback."""
    try:
        main.main(standalone_mode=False)
    except LobscribeError as exc:
        click.echo(click.style("error: ", fg="red", bold=True) + str(exc), err=True)
        sys.exit(1)
    except click.ClickException as exc:
        exc.show()
        sys.exit(exc.exit_code)
    except click.exceptions.Abort:
        click.echo("aborted", err=True)
        sys.exit(130)
    except SystemExit:
        raise


if __name__ == "__main__":  # pragma: no cover
    cli()
