"""The round loop, driven by an injected fake runner instead of real Claude calls."""

from __future__ import annotations

from pathlib import Path

import pytest

from lobscribe import state
from lobscribe.claude import RoleResult
from lobscribe.errors import BudgetExceeded
from lobscribe.engine import (
    Engine,
    compose_reviewer_prompt,
    compose_writer_prompt,
    draft_skeleton,
    extract_document,
    looks_like_document,
    read_steering,
)
from lobscribe.lint import lint

from .conftest import CLEAN_DRAFT

REVISED = CLEAN_DRAFT.replace("A short statement of the result.", "A revised statement.")


class FakeRunner:
    """Returns a scripted reply per role and records every call."""

    def __init__(self, replies: dict[str, list[str]], cost: float = 0.1) -> None:
        self.replies = {role: list(texts) for role, texts in replies.items()}
        self.cost = cost
        self.calls: list[dict] = []

    def __call__(self, *, config, role, prompt, system_prompt, settings, agents=(), **_kw):
        self.calls.append(
            {
                "role": role.name,
                "prompt": prompt,
                "system_prompt": system_prompt,
                "settings": settings,
            }
        )
        queue = self.replies.get(role.name, [])
        text = queue.pop(0) if queue else "(nothing to say)"
        return RoleResult(text=text, cost_usd=self.cost, subtype="success")

    def prompts_for(self, role: str) -> list[str]:
        return [call["prompt"] for call in self.calls if call["role"] == role]


# --------------------------------------------------------------- text utilities


def test_looks_like_document_accepts_marker_or_heading():
    assert looks_like_document("<!-- section: abstract -->\n## Abstract\n")
    assert looks_like_document("## Heading\n")
    assert not looks_like_document("Here is a summary of my changes.")


def test_extract_document_strips_a_preamble():
    text = "I revised the draft as requested.\n\n## Abstract\n\nBody.\n"
    assert extract_document(text).startswith("## Abstract")


def test_extract_document_prefers_the_marker():
    text = "Notes first.\n\n<!-- section: abstract -->\n## Abstract\n"
    assert extract_document(text).startswith("<!-- section: abstract")


def test_read_steering_ignores_a_comments_only_file(project: Path):
    assert read_steering(project / "steering.md") == ""


def test_read_steering_returns_real_directives(project: Path):
    path = project / "steering.md"
    path.write_text(
        "<!-- usage notes -->\n\n## Guidance\n\n- Cut the conclusion in half.\n",
        encoding="utf-8",
    )
    steering = read_steering(path)
    assert "Cut the conclusion in half." in steering
    assert "usage notes" not in steering


def test_read_steering_on_a_missing_file_is_empty():
    assert read_steering(Path("/nonexistent/guidance.md")) == ""


def test_draft_skeleton_is_a_marked_stub(config):
    """No spec section list to build from any more; init ships the real skeleton."""
    skeleton = draft_skeleton(config)
    assert "<!-- section: body -->" in skeleton
    assert lint(skeleton, config.spec, root=config.root) is not None


# ------------------------------------------------------------------- the prompts


def test_reviewer_prompt_carries_the_lint_results(config):
    report = lint(CLEAN_DRAFT, config.spec, root=config.root)
    prompt = compose_reviewer_prompt(config, CLEAN_DRAFT, report, "")
    assert "Automated checks" in prompt
    assert "APPROVED" in prompt


def test_reviewer_prompt_states_that_errors_block_approval(config, project):
    draft = CLEAN_DRAFT.replace("norm-based one [2]", "norm-based one [9]")
    report = lint(draft, config.spec, root=project)
    prompt = compose_reviewer_prompt(config, draft, report, "")
    assert "cannot be approved" in prompt


def test_reviewer_prompt_prepends_guidance_with_precedence(config):
    report = lint(CLEAN_DRAFT, config.spec, root=config.root)
    prompt = compose_reviewer_prompt(config, CLEAN_DRAFT, report, "Cut section three.")
    assert prompt.index("Cut section three.") < prompt.index("Here is the current draft")
    assert "take precedence" in prompt


def test_writer_prompt_asks_for_the_whole_document(config):
    report = lint(CLEAN_DRAFT, config.spec, root=config.root)
    prompt = compose_writer_prompt(config, CLEAN_DRAFT, "Fix the abstract.", report)
    assert "Fix the abstract." in prompt
    assert "full revised document text" in prompt
    assert "scratch.md" in prompt


# ------------------------------------------------------------------------- loop


def test_approval_on_a_clean_draft_ends_the_run(config):
    runner = FakeRunner({"editor": ["APPROVED — ready to publish."]})
    result = Engine(config, runner=runner).run()
    assert result.approved
    assert result.rounds == 1
    assert runner.prompts_for("author") == []  # writer never ran


def test_approval_is_withheld_while_lint_errors_remain(config, project):
    """The whole point: a satisfied reviewer cannot wave through a broken document."""
    (project / "draft.md").write_text(
        CLEAN_DRAFT.replace("norm-based one [2]", "norm-based one [9]"), encoding="utf-8"
    )
    runner = FakeRunner({"editor": ["APPROVED — looks good."], "author": [REVISED]})
    result = Engine(config, runner=runner).run(max_rounds=1)
    assert not result.approved
    critique = runner.prompts_for("author")[0]
    assert "citations/undefined" in critique


def test_ungated_approval_is_honoured_when_configured(project):
    path = project / "lobscribe.toml"
    path.write_text(
        path.read_text(encoding="utf-8").replace(
            'writer = "author"', 'writer = "author"\ngate_approval_on_lint = false'
        ),
        encoding="utf-8",
    )
    from lobscribe.config import load_config

    config = load_config(path)
    (project / "draft.md").write_text(
        CLEAN_DRAFT.replace("norm-based one [2]", "norm-based one [9]"), encoding="utf-8"
    )
    runner = FakeRunner({"editor": ["APPROVED anyway."]})
    assert Engine(config, runner=runner).run(max_rounds=1).approved


def test_revision_is_written_to_the_draft(config, project):
    runner = FakeRunner({"editor": ["Needs work on the abstract."], "author": [REVISED]})
    Engine(config, runner=runner).run(max_rounds=1)
    assert "A revised statement." in (project / "draft.md").read_text(encoding="utf-8")


def test_revision_preamble_is_stripped(config, project):
    reply = "Here is my revision, addressing every point.\n\n" + REVISED
    runner = FakeRunner({"editor": ["Fix it."], "author": [reply]})
    Engine(config, runner=runner).run(max_rounds=1)
    draft = (project / "draft.md").read_text(encoding="utf-8")
    assert draft.startswith("<!-- section: abstract")
    assert "Here is my revision" not in draft


def test_commentary_only_reply_leaves_the_draft_alone(config, project):
    """Overwriting the draft with a chat reply would destroy the document."""
    original = (project / "draft.md").read_text(encoding="utf-8")
    runner = FakeRunner({"editor": ["Fix it."], "author": ["I edited the file directly."]})
    Engine(config, runner=runner).run(max_rounds=1)
    assert (project / "draft.md").read_text(encoding="utf-8") == original


def test_loop_stops_at_the_round_limit(config):
    runner = FakeRunner(
        {"editor": ["No."] * 5, "author": [REVISED] * 5},
    )
    result = Engine(config, runner=runner).run(max_rounds=2)
    assert not result.approved
    assert result.rounds == 2
    assert len(runner.prompts_for("editor")) == 2
    assert "round limit" in result.stopped_reason


def test_cost_accumulates_across_roles_and_rounds(config):
    runner = FakeRunner({"editor": ["No.", "No."], "author": [REVISED, REVISED]}, cost=0.5)
    result = Engine(config, runner=runner).run(max_rounds=2)
    assert result.total_cost == 2.0  # 2 rounds x 2 roles x 0.5


def test_each_role_gets_its_own_scoped_settings(config):
    runner = FakeRunner({"editor": ["No."], "author": [REVISED]})
    Engine(config, runner=runner).run(max_rounds=1)
    by_role = {call["role"]: call["settings"] for call in runner.calls}
    assert "Edit(./draft.md)" in by_role["editor"]["permissions"]["deny"]
    assert "Edit(./draft.md)" not in by_role["author"]["permissions"]["deny"]


def test_system_prompt_includes_the_compiled_spec(config):
    runner = FakeRunner({"editor": ["APPROVED."]})
    Engine(config, runner=runner).run(max_rounds=1)
    system = runner.calls[0]["system_prompt"]
    assert "You are the editor." in system
    assert "Document structure" in system


def test_transcript_and_round_records_are_written(config, project):
    runner = FakeRunner({"editor": ["Needs work."], "author": [REVISED]})
    Engine(config, runner=runner).run(max_rounds=1)
    assert (project / "log.md").is_file()
    assert (project / ".lobscribe/rounds/001-editor.json").is_file()
    assert (project / ".lobscribe/rounds/001-author.json").is_file()


def test_state_records_progress_for_resume(config, project):
    runner = FakeRunner({"editor": ["No."], "author": [REVISED]})
    Engine(config, runner=runner).run(max_rounds=1)
    saved = state.load(project / ".lobscribe/state.json")
    assert saved["round"] == 1
    assert saved["approved"] is False


def test_resume_continues_from_the_saved_round(config, project):
    state.update(project / ".lobscribe/state.json", round=4, approved=False, total_cost=1.0)
    runner = FakeRunner({"editor": ["APPROVED."]})
    result = Engine(config, runner=runner).run(max_rounds=1, resume=True)
    assert result.approved
    assert result.total_cost == 1.0 + 0.1  # carried forward, plus this round
    assert (project / ".lobscribe/rounds/005-editor.json").is_file()


def test_budget_failure_records_state_so_resume_works(config, project):
    """A capped writer may already have edited in place; the round must be resumable."""

    def runner(*, config, role, prompt, system_prompt, settings, agents=(), **_kw):
        if role.name == "editor":
            return RoleResult(text="Needs work.", cost_usd=0.5)
        raise BudgetExceeded("role 'author' hit its cost cap", cost_usd=3.2)

    result = Engine(config, runner=runner).run(max_rounds=1)

    assert not result.approved
    assert "cost cap" in result.stopped_reason
    saved = state.load(project / ".lobscribe/state.json")
    assert saved["round"] == 1


def test_budget_failure_counts_the_partial_spend(config):
    """A capped call still costs money; the run total must include it."""

    def runner(*, config, role, prompt, system_prompt, settings, agents=(), **_kw):
        if role.name == "editor":
            return RoleResult(text="Needs work.", cost_usd=0.5)
        raise BudgetExceeded("capped", cost_usd=3.2)

    result = Engine(config, runner=runner).run(max_rounds=1)
    assert result.total_cost == pytest.approx(3.7)


def test_empty_draft_is_bootstrapped_from_the_spec(config, project):
    (project / "draft.md").write_text("", encoding="utf-8")
    runner = FakeRunner({"editor": ["Start over."], "author": [REVISED]})
    Engine(config, runner=runner).run(max_rounds=1)
    reviewed = runner.prompts_for("editor")[0]
    assert "<!-- section: body -->" in reviewed


# --------------------------------------------------------- human comments


COMMENTED = CLEAN_DRAFT.replace(
    "## Body", "## Body\n\n<!-- comment: Move this to an appendix -->"
)
RESOLVED = CLEAN_DRAFT.replace(
    "## Body",
    "## Body\n\n<!-- comment: Move this to an appendix -->\n"
    "<!-- resolved: Moved it. -->",
)


def test_both_roles_receive_the_comment(config, project):
    (project / "draft.md").write_text(COMMENTED, encoding="utf-8")
    runner = FakeRunner({"editor": ["Needs work."], "author": [RESOLVED]})
    Engine(config, runner=runner).run(max_rounds=1)
    assert "Move this to an appendix" in runner.prompts_for("editor")[0]
    assert "Move this to an appendix" in runner.prompts_for("author")[0]


def test_each_role_gets_its_own_comment_instructions(config, project):
    (project / "draft.md").write_text(COMMENTED, encoding="utf-8")
    runner = FakeRunner({"editor": ["Needs work."], "author": [RESOLVED]})
    Engine(config, runner=runner).run(max_rounds=1)
    assert "Never delete or reword a comment" in runner.prompts_for("author")[0]
    assert "a claim, not evidence" in runner.prompts_for("editor")[0]


def test_open_comment_withholds_approval(config, project):
    """Even a reviewer that approves cannot close a run over an open comment."""
    (project / "draft.md").write_text(COMMENTED, encoding="utf-8")
    runner = FakeRunner({"editor": ["APPROVED — reads well."], "author": [RESOLVED]})
    result = Engine(config, runner=runner).run(max_rounds=1)
    assert not result.approved
    assert "comment/unresolved" in runner.prompts_for("author")[0]


def test_resolving_a_comment_clears_the_block(config, project):
    (project / "draft.md").write_text(COMMENTED, encoding="utf-8")
    runner = FakeRunner(
        {"editor": ["Fix the comment.", "APPROVED."], "author": [RESOLVED]}
    )
    result = Engine(config, runner=runner).run(max_rounds=2)
    assert result.approved


def test_resolution_is_logged(config, project):
    (project / "draft.md").write_text(COMMENTED, encoding="utf-8")
    runner = FakeRunner({"editor": ["Fix it."], "author": [RESOLVED]})
    Engine(config, runner=runner).run(max_rounds=1)
    log = (project / "log.md").read_text(encoding="utf-8")
    assert "human comments: 1 open" in log
    assert "resolved @" in log
    assert "Moved it." in log


def test_writer_deleting_a_comment_is_logged(config, project):
    """Deletion is the human's alone; a writer doing it must be visible."""
    (project / "draft.md").write_text(COMMENTED, encoding="utf-8")
    runner = FakeRunner({"editor": ["Fix it."], "author": [CLEAN_DRAFT]})
    Engine(config, runner=runner).run(max_rounds=1)
    log = (project / "log.md").read_text(encoding="utf-8")
    assert "comment deleted by author" in log


def test_comment_state_is_recorded_per_round(config, project):
    (project / "draft.md").write_text(COMMENTED, encoding="utf-8")
    runner = FakeRunner({"editor": ["Fix it."], "author": [RESOLVED]})
    Engine(config, runner=runner).run(max_rounds=1)
    import json

    record = json.loads(
        (project / ".lobscribe/rounds/001-author.json").read_text(encoding="utf-8")
    )
    assert record["comments_before"][0]["resolution"] is None
    assert record["comments_after"][0]["resolution"] == "Moved it."


def test_steering_is_injected_from_the_project_file(config, project):
    (project / "steering.md").write_text(
        "<!-- notes -->\n\n## Steering\n\n- Cut the body in half.\n", encoding="utf-8"
    )
    runner = FakeRunner({"editor": ["APPROVED."]})
    Engine(config, runner=runner).run(max_rounds=1)
    prompt = runner.prompts_for("editor")[0]
    assert "Cut the body in half." in prompt
    assert "STANDING INSTRUCTIONS" in prompt


def test_steering_is_not_sent_to_the_writer(config, project):
    """Steering says how to review; the writer acts on critique, not on it."""
    (project / "steering.md").write_text(
        "<!-- notes -->\n\n## Steering\n\n- Cut the body in half.\n", encoding="utf-8"
    )
    runner = FakeRunner({"editor": ["Needs work."], "author": [REVISED]})
    Engine(config, runner=runner).run(max_rounds=1)
    assert "Cut the body in half." not in runner.prompts_for("author")[0]


# --------------------------------------------------------------- interrupts


def test_first_interrupt_stops_after_the_current_round(config, project):
    """Ctrl-C keeps the work already paid for rather than discarding it."""
    engine = Engine(config, runner=None)
    runner = FakeRunner({"editor": ["No.", "No."], "author": [REVISED, REVISED]})

    def interrupting(**kwargs):
        result = runner(**kwargs)
        if kwargs["role"].name == "author":
            engine.request_stop()
        return result

    engine._run_role = interrupting
    result = engine.run(max_rounds=5)

    assert result.rounds == 1  # stopped after round 1, not run to the limit
    assert not result.approved
    assert "interrupted after round 1" in result.stopped_reason
    assert "--resume" in result.stopped_reason


def test_interrupted_round_is_recorded_for_resume(config, project):
    engine = Engine(config, runner=None)
    runner = FakeRunner({"editor": ["No."], "author": [REVISED]})

    def interrupting(**kwargs):
        result = runner(**kwargs)
        if kwargs["role"].name == "author":
            engine.request_stop()
        return result

    engine._run_role = interrupting
    engine.run(max_rounds=5)
    assert state.load(project / ".lobscribe/state.json")["round"] == 1


def test_second_interrupt_escalates_to_abort(config):
    engine = Engine(config, runner=FakeRunner({}))
    first = engine.request_stop()
    second = engine.request_stop()
    assert engine.stop_requested and not_abort(first)
    assert engine.abort_requested
    assert "abort" in second


def not_abort(message: str) -> bool:
    return "again" in message


def test_abort_during_a_phase_ends_the_run_cleanly(config, project):
    """An aborted phase is a stop, not a crash, and points at --resume."""
    from lobscribe.claude import Aborted

    def runner(*, config, role, prompt, system_prompt, settings, agents=(), **_kw):
        raise Aborted(f"role {role.name!r} was interrupted")

    result = Engine(config, runner=runner).run(max_rounds=2)
    assert not result.approved
    assert "aborted during editor" in result.stopped_reason
    assert "--resume" in result.stopped_reason


def test_phase_duration_and_tool_use_are_logged(config, project):
    from lobscribe.claude import RoleResult

    def runner(*, config, role, prompt, system_prompt, settings, agents=(), **_kw):
        return RoleResult(
            text="APPROVED." if role.name == "editor" else REVISED,
            cost_usd=0.1,
            tool_uses={"Read": 4, "Grep": 1},
        )

    Engine(config, runner=runner).run(max_rounds=1)
    log = (project / "log.md").read_text(encoding="utf-8")
    assert "editor finished in" in log
    assert "Read x4, Grep x1" in log
