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
    read_guidance,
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

    def __call__(self, *, config, role, prompt, system_prompt, settings, agents=()):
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
    assert extract_document(text).startswith("<!-- section: abstract -->")


def test_read_guidance_ignores_a_comments_only_file(project: Path):
    assert read_guidance(project / "guidance/editor.md") == ""


def test_read_guidance_returns_real_directives(project: Path):
    path = project / "guidance/editor.md"
    path.write_text(
        "<!-- usage notes -->\n\n## Guidance\n\n- Cut the conclusion in half.\n",
        encoding="utf-8",
    )
    guidance = read_guidance(path)
    assert "Cut the conclusion in half." in guidance
    assert "usage notes" not in guidance


def test_read_guidance_on_a_missing_file_is_empty():
    assert read_guidance(Path("/nonexistent/guidance.md")) == ""


def test_draft_skeleton_follows_the_spec(config):
    skeleton = draft_skeleton(config)
    assert "<!-- section: abstract -->" in skeleton
    assert "<!-- section: references -->" in skeleton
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
    assert draft.startswith("<!-- section: abstract -->")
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
    assert "Required document structure" in system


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

    def runner(*, config, role, prompt, system_prompt, settings, agents=()):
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

    def runner(*, config, role, prompt, system_prompt, settings, agents=()):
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
    assert "<!-- section: abstract -->" in reviewed
