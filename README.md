# lobscribe

Adversarial author/editor drafting for Markdown, LaTeX, and Outline documents.

Two roles alternate on one document. The **reviewer** reads and criticises but
cannot change it. The **writer** revises but cannot review its own work. A
document spec, declared once, tells both roles what shape the output must take —
and is checked mechanically between rounds, so approval requires *both* a
satisfied reviewer and a document that actually validates.

```
lobscribe init --template academic-paper
lobscribe run
lobscribe publish latex
```

## Why the linter matters

An LLM reviewer is good at judgement and bad at bookkeeping. Asking it to confirm
that citation `[7]` has a References entry burns tokens on something a regex
settles, and it fails silently when the reviewer's attention is elsewhere.

So lobscribe splits the work. Structure, ordering, figure references, captions,
citation numbering, equation numbering, and length limits are checked
deterministically. The results are handed to the reviewer as established fact, and
the reviewer spends its budget on argument, focus, and register instead.

The gate matters as much as the check: with `gate_approval_on_lint = true`, a
reviewer that says `APPROVED` while errors remain does **not** end the run. The
outstanding errors become the writer's next instructions.

In practice the reviewer opens with something like *"the mechanical checks all
pass, and they are the only thing that passes"* — and then spends its whole budget
on the things that actually need a reader.

## The spec

One block in `lobscribe.toml` describes the document. It compiles into the
structural instructions appended to both role prompts (`lobscribe spec` shows
them) and into the checks that run after every revision.

```toml
[spec]
citation_style = "numeric"
require_figure_references = true

[[spec.sections]]
role = "abstract"
title_hint = "Abstract"
allow_rename = false        # this heading is fixed
max_words = 250

[[spec.sections]]
role = "methods"
allow_rename = true         # may become "Sample Preparation and Measurement"
```

Sections are identified by an HTML comment above each heading:

```markdown
<!-- section: methods -->
## Sample Preparation and Measurement
```

The marker fixes the section's *role*; the heading text stays free. That is what
lets a writer rename headings for specificity without breaking validation. Markers
are stripped at publish time and never reach the reader.

### Notation is configurable, not assumed

Real documents don't number things the way a hardcoded tool expects. Figures might
be labelled `A1`, `B2`; equations might be tagged manually and referenced as
`Eq. (4)`. Every convention is a regex with a documented default:

```toml
[spec.conventions]
figure_reference   = 'Figure (?P<label>[A-Z]?[0-9]+)'
equation_reference = 'Eq\.\s*\((?P<n>[0-9]+)\)'
```

Each pattern must keep its named capture group — an override that dropped it would
silently disable the check, so that is rejected at load time.

Matching is done on flattened prose, so a reference or phrase broken across a line
break is still found. Hard-wrapped drafts would otherwise hide half of them.

## Write scoping

Each role declares what it may write. Everything another role or agent owns is
denied for that phase, along with the config, the prompts, and the human guidance
files — a role that could edit its own instructions could edit its way out of any
constraint they impose.

```toml
[roles.editor]
tools = ["Read", "Edit"]
writable = ["scratch.md"]              # may take notes, may not touch the draft

[roles.author]
tools = ["Agent", "Read", "Edit"]
writable = ["draft.md", "scratch.md"]
```

This is enforced two ways. Generated `permissions.deny` rules stop the write before
the tool call happens, which works identically on Windows and leaves no filesystem
residue. Because permission rules cannot see a shell redirect, a content guard also
hashes every out-of-scope file before each phase and restores anything that
changed, reporting the violation rather than accepting it.

Delegated agents own their own files. A role with a delegation tool inherits its
agents' scope for that phase, because the agent writes on its behalf:

```toml
[[agents]]
name = "plotter"
definition = "agents/plotter.md"
writable = ["src/**", "output/**"]     # neither role may touch these directly
```

## Publish targets

| Target | Output |
| --- | --- |
| `markdown` | Markers stripped, optional YAML front matter |
| `latex` | Converted, templated, built to PDF via latexmk or pdflatex |
| `outline` | Created once, then updated in place on republish |

`publish` refuses to run while the document fails its spec checks, unless you pass
`--allow-lint-errors`.

The LaTeX converter is built in, so nothing outside TeX needs installing (set
`converter = "pandoc"` to use pandoc where you prefer it). Being spec-aware lets it
do things a general Markdown converter cannot:

- **Author figure labels survive.** LaTeX would renumber `A1` to `1` and silently
  break every in-text reference, so each figure locally redefines `\thefigure`.
- **Author equation numbers survive**, for the same reason: `\tag{n}` is passed
  through rather than surrendered to automatic numbering.
- **Section roles are known**, so `abstract` becomes an `abstract` environment and
  `references` becomes a `thebibliography` — no guessing from heading text.

For Outline, the document id is cached in the project state file, so republishing
edits the same page instead of littering the collection. Instances behind
Cloudflare Access need a `CF_Authorization` cookie alongside the API token; an HTML
login page in response is reported as an auth problem rather than a parse error.

```sh
export OUTLINE_API_TOKEN=...
export OUTLINE_CF_AUTHORIZATION=...   # Cloudflare Access instances only
lobscribe publish outline
```

## Commands

| Command | Purpose |
| --- | --- |
| `lobscribe init` | Scaffold a project (`academic-paper` or `technical-note`) |
| `lobscribe run` | Drive the loop until approval or the round limit |
| `lobscribe lint` | Run the spec checks alone |
| `lobscribe spec` | Show what the spec compiles to — read this when a role keeps getting structure wrong |
| `lobscribe publish` | Render to a target |
| `lobscribe status` | Configuration, write scoping, tool availability, last run |

`run` supports `--rounds N` to override the limit, `--resume` to continue from the
last completed round, and `--no-assets` to skip the configured asset build.

## Steering the reviewer

`guidance/editor.md` is human-owned. Its content is injected at the top of the
reviewer's message every round, marked as taking precedence over the reviewer's own
preferences. Use it to redirect what gets pushed on between runs — "cut Experiment
B to one figure", "stop asking for more citations".

The file's own usage instructions live in HTML comments, which are stripped before
injection, so an untouched template injects nothing.

## Requirements

- Python 3.11+
- [Claude Code](https://claude.com/claude-code) on `PATH`
- TeX Live, for the `latex` target's PDF build (optional; `engine = "none"` stops
  at the `.tex`)
- bubblewrap and socat, for the optional OS sandbox on Linux. `enabled = "auto"`
  degrades to a warning where unavailable rather than failing.

## Install

```sh
uv venv && uv pip install -e '.[dev]'
pytest
```

## How a round works

1. Lint the draft.
2. Reviewer reads the draft, the lint results, and any standing guidance. It either
   opens with the approval token or returns critique.
3. If it approved *and* the lint is clean, the run ends.
4. If it approved but errors remain, the errors become the critique.
5. Writer revises. Its reply is expected to be the whole document; any preamble
   before the first marker or heading is dropped. A reply containing no document at
   all leaves the draft untouched, since the writer may have edited it in place —
   overwriting it with commentary would destroy the document.
6. Re-lint, record the round, repeat.

Every round is recorded twice: `log.md` for reading, and
`.lobscribe/rounds/NNN-role.json` for diffing exactly what a role was told and what
it produced. The generated per-phase settings are kept too, so you can see what
scoping a phase actually ran under.
