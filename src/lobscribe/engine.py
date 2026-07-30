"""The adversarial loop.

One round is: lint the draft, let the reviewer read it, then let the writer revise
it. The reviewer can end the run by opening its reply with the approval token —
but only if the linter agrees, because an LLM approving a document with a dangling
citation is exactly the failure this tool exists to prevent.

The two roles never write the same files. Scoping is enforced per phase by
`scope.py`; the engine's job is to decide what each role is told.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from collections.abc import Callable
from pathlib import Path

from . import claude, comments as comments_mod, lint as lint_mod, markers, progress, scope, state
from .config import Config, RoleConfig
from .errors import ClaudeError, LobscribeError
from .lint import LintReport
from .transcript import Transcript

# A revision must start with either a section marker or a heading. Models
# sometimes prepend a summary before the document; everything before the first
# structural line is preamble and gets dropped.
DOCUMENT_START_RE = re.compile(r"^(?:<!--\s*section:|#{1,6}\s)", re.M)
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)


@dataclass
class RoundOutcome:
    round_no: int
    approved: bool
    lint_before: LintReport
    lint_after: LintReport | None = None
    reviewer_cost: float = 0.0
    writer_cost: float = 0.0
    violations: list[str] = field(default_factory=list)

    @property
    def cost(self) -> float:
        return self.reviewer_cost + self.writer_cost


@dataclass
class RunResult:
    rounds: int
    approved: bool
    total_cost: float
    final_lint: LintReport
    outcomes: list[RoundOutcome] = field(default_factory=list)
    stopped_reason: str = ""


# --------------------------------------------------------------- text utilities


def looks_like_document(text: str) -> bool:
    """Does this text plausibly contain the document, rather than commentary?"""
    return DOCUMENT_START_RE.search(text or "") is not None


def extract_document(text: str) -> str:
    """Drop any preamble before the first marker or heading."""
    match = DOCUMENT_START_RE.search(text or "")
    if match is None:
        return (text or "").strip() + "\n"
    return text[match.start() :].strip() + "\n"


def read_steering(path: Path | None) -> str:
    """Load the human-owned steering file, ignoring its own usage instructions.

    The file ships with HTML-comment instructions explaining what it is for. Those
    must not reach the model, and an untouched template — comments and a heading
    and nothing else — must inject nothing at all.
    """
    if path is None or not path.is_file():
        return ""
    raw = path.read_text(encoding="utf-8")
    stripped = HTML_COMMENT_RE.sub("", raw)
    has_directive = any(
        line.strip() and not line.lstrip().startswith("#") for line in stripped.splitlines()
    )
    return stripped.strip() if has_directive else ""


def draft_skeleton(config: Config) -> str:
    """A bare draft, for a project started without one.

    The structure of a document now lives in its markers, so there is no spec to
    generate a skeleton from. `lobscribe init` ships an annotated draft; this is
    only the fallback when someone deletes it.
    """
    return (
        f"<!-- section: body -->\n"
        f"## {config.project.name}\n\n"
        "TODO — add `<!-- section: role -->` markers for the structure you want.\n"
    )


def lint_block(report: LintReport, *, gated: bool) -> str:
    """The machine-verified findings block handed to both roles."""
    if report.ok and not report.warnings:
        return (
            "Automated checks: all structural, figure, citation, and equation "
            "checks pass. Do not re-verify them."
        )
    lines = [
        "Automated checks have already run on this draft. Treat the results as "
        "established fact: do not re-derive them, and do not spend your review "
        "on checks the linter performs.",
        "",
        report.render(show_passed=False),
    ]
    if report.errors and gated:
        lines.append("")
        lines.append(
            f"{len(report.errors)} mechanical error(s) are outstanding. The document "
            "cannot be approved until every one is fixed."
        )
    return "\n".join(lines)


def delegation_note(config: Config, role: RoleConfig) -> str:
    agents = scope.delegated_agents(config, role)
    if not agents:
        return ""
    lines = []
    for agent in agents:
        owned = ", ".join(agent.writable) or "its own files"
        detail = f" ({agent.description})" if agent.description else ""
        lines.append(
            f"If any feedback concerns work owned by the `{agent.name}` agent{detail}, "
            f"delegate it to that agent. Do not edit {owned} yourself."
        )
    return "\n".join(lines)


def compose_reviewer_prompt(
    config: Config,
    draft: str,
    report: LintReport,
    steering: str,
    comments: list[comments_mod.Comment] | None = None,
) -> str:
    project = config.project
    parts: list[str] = []
    if steering:
        parts.append(
            "STANDING INSTRUCTIONS FROM THE SUPERVISING AUTHOR (the human running "
            "this review). Treat these as high-priority directives for this and "
            "every future round; where they conflict with your own default "
            "preferences, they take precedence:\n\n" + steering + "\n\n---"
        )
    parts.append(f"Here is the current draft of {project.name}:\n\n{draft}")
    block = comments_mod.render_for_prompt(comments or [], for_writer=False)
    if block:
        parts.append(block)
    parts.append(lint_block(report, gated=config.loop.gate_approval_on_lint))
    parts.append(
        f"The shared working notes live in `{project.scratch.name}`. Review the draft "
        "for argument, structure, focus, and register — the things a linter cannot "
        "judge. If it is ready to publish, begin your reply with the single word "
        f"{config.loop.approve_token}. Otherwise give specific, actionable critique, "
        "noting separately anything about the text versus anything about a figure. "
        f"You may keep running review notes in `{project.scratch.name}`."
    )
    return "\n\n".join(parts)


def compose_writer_prompt(
    config: Config,
    draft: str,
    critique: str,
    report: LintReport,
    comments: list[comments_mod.Comment] | None = None,
) -> str:
    project = config.project
    parts = [
        f"Here is your current draft:\n\n{draft}",
        f"Here is the reviewer's feedback:\n\n{critique}",
    ]
    block = comments_mod.render_for_prompt(comments or [], for_writer=True)
    if block:
        parts.append(block)
    if not report.ok:
        parts.append(lint_block(report, gated=config.loop.gate_approval_on_lint))
    instructions = [
        "Revise the draft.",
        f"Keep working notes and any symbol registry in `{project.scratch.name}`, "
        "not in the document itself.",
    ]
    note = delegation_note(config, config.writer)
    if note:
        instructions.append(note)
    instructions.append(
        "Output ONLY the full revised document text at the end of your reply, "
        "with nothing before or after it."
    )
    parts.append(" ".join(instructions))
    return "\n\n".join(parts)


# ---------------------------------------------------------------------- engine


class Engine:
    def __init__(
        self,
        config: Config,
        echo: Callable[[str], None] | None = None,
        *,
        runner: Callable[..., claude.RoleResult] | None = None,
    ) -> None:
        self.config = config
        self.echo = echo or (lambda _msg: None)
        self.transcript = Transcript(config, self.echo)
        # Injectable so the loop can be tested without spawning Claude.
        self._run_role = runner or claude.run_role
        # Ctrl-C is cooperative: the first one asks the loop to stop at the end of
        # the current phase so the work already paid for is kept; the second gives
        # up on that and kills the child.
        self.stop_requested = False
        self.abort_requested = False

    def request_stop(self) -> str:
        """Escalating interrupt. Returns a message for the operator."""
        if self.stop_requested:
            self.abort_requested = True
            return "aborting now; the current phase will be discarded"
        self.stop_requested = True
        return (
            "finishing the current phase, then stopping "
            "(press Ctrl-C again to abort immediately)"
        )

    # ------------------------------------------------------------------ helpers

    def read_draft(self) -> str:
        path = self.config.project.draft
        if not path.is_file() or not path.read_text(encoding="utf-8").strip():
            skeleton = draft_skeleton(self.config)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(skeleton, encoding="utf-8")
            self.transcript.note(
                f"draft was empty; wrote a spec-shaped skeleton to {path.name}"
            )
            return skeleton
        return path.read_text(encoding="utf-8")

    def lint_draft(self) -> LintReport:
        return lint_mod.lint(
            self.read_draft(), self.config.spec, root=self.config.root
        )

    def build_assets(self) -> None:
        assets = self.config.assets
        if not assets.enabled:
            return
        self.transcript.note(f"building assets: {' '.join(assets.command)}")
        import os

        env = {**os.environ, **assets.env}
        try:
            completed = subprocess.run(
                list(assets.command),
                cwd=self.config.root,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError as exc:
            self.transcript.note(f"  asset command not found: {exc}; continuing")
            return
        if completed.returncode != 0:
            self.transcript.note(
                f"  asset build failed (exit {completed.returncode}); continuing anyway"
            )
            self.transcript.quiet_note(
                f"```\n{(completed.stderr or completed.stdout)[-2000:]}\n```"
            )
        else:
            self.transcript.note("  assets built")

    def _run_phase(self, role: RoleConfig, prompt: str) -> tuple[claude.RoleResult, list[str]]:
        settings = scope.build_settings(self.config, role)
        system_prompt = self._system_prompt(role)
        guard = scope.WriteGuard.for_phase(self.config, role)

        status = progress.StatusLine(role.name)

        def on_event(event: claude.StreamEvent) -> None:
            if event.kind == "tool_use":
                status.activity(progress.describe_tool(event.tool, event.tool_input))
            elif event.kind == "thinking":
                status.activity("thinking")
            elif event.kind == "text":
                status.activity("writing")
            elif event.kind == "tokens":
                status.tokens(event.tokens)

        with guard:
            with status:
                result = self._run_role(
                    config=self.config,
                    role=role,
                    prompt=prompt,
                    system_prompt=system_prompt,
                    settings=settings,
                    agents=scope.delegated_agents(self.config, role),
                    on_event=on_event,
                    should_abort=lambda: self.abort_requested,
                )
            summary = result.tool_summary()
            self.transcript.note(
                f"  {role.name} finished in {progress.format_duration(status.elapsed)}"
                + (f" · {summary}" if summary else "")
            )

        violations = [str(v.path) for v in guard.violations]
        if guard.violations:
            self.transcript.note(guard.report())
        return result, violations

    def _report_comments(self, found: list[comments_mod.Comment], round_no: int) -> None:
        """Log which human comments are outstanding going into a round."""
        if not found:
            return
        outstanding = comments_mod.open_comments(found)
        self.transcript.note(
            f"  human comments: {len(outstanding)} open, "
            f"{len(found) - len(outstanding)} resolved"
        )
        for comment in outstanding:
            where = f"line {comment.line}"
            if comment.section:
                where += f" ({comment.section})"
            self.transcript.note(f"    open @ {where}: {comment.text[:100]}")

    def _report_comment_changes(
        self,
        before: list[comments_mod.Comment],
        after: list[comments_mod.Comment],
    ) -> None:
        """Log resolutions, and flag any comment the writer deleted.

        Deletion is the human's prerogative alone. Comparing across the single
        writer phase keeps legitimate between-run deletions out of the comparison.
        """
        for comment in comments_mod.newly_resolved(before, after):
            self.transcript.note(
                f"    resolved @ line {comment.line}: {comment.resolution}"
            )
        for comment in comments_mod.deleted_between(before, after):
            self.transcript.note(
                f"    ! comment deleted by {self.config.writer.name} "
                f"(was line {comment.line}): {comment.text[:100]}"
            )

    def _report_marker_changes(
        self,
        before: list[markers.Section],
        after: list[markers.Section],
    ) -> None:
        """Flag any change to the section markers, which the writer must not touch.

        The markers carry the document's structure and each section's constraints,
        so a writer that could edit them could edit away its own limits. Comparing
        across the single writer phase leaves the human's own edits between runs
        alone.
        """
        if markers.signature(before) == markers.signature(after):
            return

        was = {section.role for section in before}
        now = {section.role for section in after}
        for role in sorted(was - now):
            self.transcript.note(
                f"    ! section marker {role!r} was removed by {self.config.writer.name}"
            )
        for role in sorted(now - was):
            self.transcript.note(
                f"    ! section marker {role!r} was added by {self.config.writer.name}"
            )
        for section in after:
            match = next((s for s in before if s.role == section.role), None)
            if match is not None and match.identity() != section.identity():
                self.transcript.note(
                    f"    ! section marker {section.role!r} was edited by "
                    f"{self.config.writer.name} (constraints changed)"
                )
        if [s.role for s in before if s.role in now] != [s.role for s in after if s.role in was]:
            self.transcript.note(
                f"    ! section markers were reordered by {self.config.writer.name}"
            )

    def _record(self, round_no: int, *, approved: bool, total_cost: float) -> None:
        """Persist run progress so `--resume` can continue from here."""
        if round_no < 1:
            return
        state.update(
            self.config.project.state_file,
            round=round_no,
            approved=approved,
            total_cost=total_cost,
        )

    def _system_prompt(self, role: RoleConfig) -> str:
        try:
            base = role.prompt.read_text(encoding="utf-8")
        except OSError as exc:
            raise LobscribeError(
                f"cannot read prompt for role {role.name!r}: {exc}"
            ) from exc
        sections = markers.parse_sections(self.read_draft())
        fragment = self.config.spec.prompt_fragment(sections)
        if not fragment:
            return base
        return f"{base.rstrip()}\n\n{fragment}"

    # --------------------------------------------------------------------- run

    def run(
        self,
        *,
        max_rounds: int | None = None,
        resume: bool = False,
        build_assets: bool = True,
    ) -> RunResult:
        config = self.config
        limit = max_rounds if max_rounds is not None else config.loop.max_rounds

        level, note = scope.sandbox_status(config)
        if level == "error":
            raise LobscribeError(note or "the OS sandbox is unavailable")
        if note:
            self.echo(f"warning: {note}")

        self.transcript.start(resume=resume)
        if note is not None:
            self.transcript.quiet_note(f"warning: {note}")

        start_round = 1
        total_cost = 0.0
        if resume:
            saved = state.load(config.project.state_file)
            start_round = int(saved.get("round", 0)) + 1
            total_cost = float(saved.get("total_cost", 0.0))
            self.transcript.note(f"resuming at round {start_round}")

        if build_assets and start_round == 1 and config.assets.run_before_first_round:
            self.build_assets()

        outcomes: list[RoundOutcome] = []
        approved = False
        stopped_reason = f"reached the {limit}-round limit without approval"
        report = self.lint_draft()

        for round_no in range(start_round, start_round + limit):
            # ---------------------------------------------------------- review
            self.transcript.heading(f"Round {round_no}: {config.reviewer.name}")
            report = self.lint_draft()
            self.transcript.lint(report, label="automated checks")

            steering = read_steering(config.project.steering)
            if steering:
                self.transcript.quiet_note(
                    f"(injected standing instructions from {config.project.steering})"
                )

            draft = self.read_draft()
            before_sections = markers.parse_sections(draft)
            before_comments = comments_mod.parse(draft)
            self._report_comments(before_comments, round_no)
            prompt = compose_reviewer_prompt(
                config, draft, report, steering, before_comments
            )
            try:
                review, violations = self._run_phase(config.reviewer, prompt)
            except claude.Aborted:
                stopped_reason = (
                    f"aborted during {config.reviewer.name} on round {round_no}; "
                    "`lobscribe run --resume` restarts this round"
                )
                self.transcript.note(stopped_reason)
                self._record(round_no - 1, approved=False, total_cost=total_cost)
                break
            except ClaudeError as exc:
                total_cost += getattr(exc, "cost_usd", 0.0)
                self.transcript.note(f"{config.reviewer.name} failed: {exc}")
                stopped_reason = f"{config.reviewer.name} step failed: {exc}"
                self._record(round_no - 1, approved=False, total_cost=total_cost)
                break

            total_cost += review.cost_usd
            self.transcript.role_output(config.reviewer.name, review.text)
            self.transcript.note(f"  cost ${review.cost_usd:.4f} (run total ${total_cost:.4f})")
            self.transcript.save_round(
                round_no,
                config.reviewer.name,
                {
                    "prompt": prompt,
                    "result": review.text,
                    "cost_usd": review.cost_usd,
                    "lint": [f.__dict__ for f in report.findings],
                    "violations": violations,
                    "comments": [c.__dict__ for c in before_comments],
                },
            )

            outcome = RoundOutcome(
                round_no=round_no,
                approved=False,
                lint_before=report,
                reviewer_cost=review.cost_usd,
                violations=violations,
            )

            said_approved = review.text.strip().startswith(config.loop.approve_token)
            if said_approved and (report.ok or not config.loop.gate_approval_on_lint):
                outcome.approved = True
                outcomes.append(outcome)
                approved = True
                stopped_reason = f"{config.reviewer.name} approved on round {round_no}"
                self.transcript.note(f"{stopped_reason}.")
                self._record(round_no, approved=True, total_cost=total_cost)
                break

            critique = review.text
            if said_approved and not report.ok:
                self.transcript.note(
                    f"  {config.reviewer.name} approved, but {len(report.errors)} "
                    "mechanical error(s) remain; approval withheld"
                )
                critique = (
                    f"{config.reviewer.name} approved the draft, but automated checks "
                    "still fail. Fix every error below before anything else.\n\n"
                    + report.render(show_passed=False)
                )

            # ---------------------------------------------------------- revise
            self.transcript.heading(f"Round {round_no}: {config.writer.name}")
            writer_prompt = compose_writer_prompt(
                config, draft, critique, report, before_comments
            )
            try:
                revision, writer_violations = self._run_phase(config.writer, writer_prompt)
            except claude.Aborted:
                stopped_reason = (
                    f"aborted during {config.writer.name} on round {round_no}; the "
                    "draft may be partially revised — `lobscribe run --resume` continues"
                )
                self.transcript.note(stopped_reason)
                outcomes.append(outcome)
                self._record(round_no, approved=False, total_cost=total_cost)
                break
            except ClaudeError as exc:
                # A writer with Edit access may already have revised the draft in
                # place before the call failed, so the draft is re-checked rather
                # than assumed unchanged, and the round is recorded so --resume
                # picks up from here.
                total_cost += getattr(exc, "cost_usd", 0.0)
                outcome.writer_cost = getattr(exc, "cost_usd", 0.0)
                self.transcript.note(f"{config.writer.name} failed: {exc}")
                report = self.lint_draft()
                outcome.lint_after = report
                self.transcript.lint(report, label="automated checks after the failure")
                self.transcript.note(
                    "  the draft may have been partially revised in place before the "
                    "failure; re-run or `--resume` to continue from here"
                )
                outcomes.append(outcome)
                stopped_reason = f"{config.writer.name} step failed: {exc}"
                self._record(round_no, approved=False, total_cost=total_cost)
                break

            total_cost += revision.cost_usd
            outcome.writer_cost = revision.cost_usd
            outcome.violations.extend(writer_violations)

            if looks_like_document(revision.text):
                config.project.draft.write_text(
                    extract_document(revision.text), encoding="utf-8"
                )
                self.transcript.note(f"  draft updated ({config.project.draft.name})")
            else:
                # The writer may have edited the draft directly instead of
                # returning it. Overwriting with commentary would destroy the
                # document, so leave the file alone and say so.
                self.transcript.note(
                    "  writer returned no document text; leaving the draft as-is "
                    "(it may have been edited in place)"
                )

            self.transcript.note(
                f"  cost ${revision.cost_usd:.4f} (run total ${total_cost:.4f})"
            )
            revised = self.read_draft()
            after_comments = comments_mod.parse(revised)
            self._report_comment_changes(before_comments, after_comments)
            self._report_marker_changes(before_sections, markers.parse_sections(revised))

            report_after = self.lint_draft()
            outcome.lint_after = report_after
            self.transcript.lint(report_after, label="automated checks after revision")
            self.transcript.save_round(
                round_no,
                config.writer.name,
                {
                    "prompt": writer_prompt,
                    "result": revision.text,
                    "cost_usd": revision.cost_usd,
                    "lint_after": [f.__dict__ for f in report_after.findings],
                    "violations": writer_violations,
                    "comments_before": [c.__dict__ for c in before_comments],
                    "comments_after": [c.__dict__ for c in after_comments],
                },
            )
            outcomes.append(outcome)
            report = report_after

            self._record(round_no, approved=False, total_cost=total_cost)

            if self.stop_requested:
                stopped_reason = (
                    f"interrupted after round {round_no}; "
                    "`lobscribe run --resume` continues from here"
                )
                self.transcript.note(stopped_reason)
                break

        self.transcript.note(f"\n{stopped_reason}. Total cost ${total_cost:.4f}.")
        return RunResult(
            rounds=len(outcomes),
            approved=approved,
            total_cost=total_cost,
            final_lint=report,
            outcomes=outcomes,
            stopped_reason=stopped_reason,
        )
