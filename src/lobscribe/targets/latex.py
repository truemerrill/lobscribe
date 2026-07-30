"""LaTeX target: convert, fill a template, and build a PDF.

Replaces the hand-maintained Makefile the shell prototype used.

Conversion defaults to `builtin`, and deliberately does not sniff for pandoc.
Pandoc knows nothing about the spec, so it renumbers author-assigned figure
labels and drops manual equation tags — silently breaking every `Figure A1` and
`Eq. (4)` in the prose. Choosing that as a side effect of what happens to be
installed would make the output depend on the machine, so `auto` and `pandoc`
are opt-in.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from .. import comments as comments_mod
from ..errors import PublishError
from ..latexconv import ConversionOptions, to_latex
from .base import PublishResult, Target

PLACEHOLDER_RE = re.compile(r"\{\{\s*(?P<key>[a-z_][a-z0-9_]*)\s*\}\}")

# Placeholders are {{ key }}. A LaTeX brace immediately outside a placeholder
# therefore looks like three braces in a row: `{` + `{{key}}` + `}`.
DEFAULT_TEMPLATE = r"""\documentclass[11pt]{article}
\usepackage{amsmath,amssymb,graphicx,hyperref}
\graphicspath{{{graphicspath}}}

\title{{{title}}}
\author{{{author}}}
\date{{{date}}}

\begin{document}
\maketitle

{{body}}

\end{document}
"""


class LatexTarget(Target):
    name = "latex"

    def publish(self, draft: str, *, dry_run: bool = False) -> PublishResult:
        steps: list[str] = []
        draft = comments_mod.strip(draft)
        converter = str(self.option("converter", "builtin"))
        body = self._convert(draft, converter, steps)

        tex_path = self.resolve(str(self.option("tex_output", "build/{name}.tex")))
        template_text = self._template(steps)
        rendered = self._render(template_text, body, draft)

        tex_path.parent.mkdir(parents=True, exist_ok=True)
        tex_path.write_text(rendered, encoding="utf-8")
        steps.append(f"wrote {tex_path.name}")

        engine = str(self.option("engine", "latexmk"))
        if dry_run or engine == "none":
            steps.append("dry run: skipped the PDF build" if dry_run else "engine = none")
            return PublishResult(
                target=self.name, artifact=str(tex_path), steps=steps
            )

        pdf = self._build(tex_path, engine, steps)
        return PublishResult(target=self.name, artifact=str(pdf), steps=steps)

    # ---------------------------------------------------------------- conversion

    def _convert(self, draft: str, converter: str, steps: list[str]) -> str:
        if converter == "auto":
            converter = "pandoc" if shutil.which("pandoc") else "builtin"
        if converter == "pandoc":
            if shutil.which("pandoc") is None:
                raise PublishError(
                    "targets.latex.converter = \"pandoc\" but pandoc is not on PATH"
                )
            steps.append("converted with pandoc")
            return self._convert_pandoc(draft)
        if converter != "builtin":
            raise PublishError(
                f"unknown targets.latex.converter {converter!r} "
                "(expected auto, builtin, or pandoc)"
            )
        steps.append("converted with the built-in converter")
        options = ConversionOptions(
            figure_ext=str(self.option("figure_ext", ".pdf")),
            figure_width=str(self.option("figure_width", r"\linewidth")),
            figure_placement=str(self.option("figure_placement", "tb")),
            bib_prefix=str(self.option("bib_prefix", "ref")),
        )
        return to_latex(draft, self.config.spec, options)

    def _convert_pandoc(self, draft: str) -> str:
        completed = subprocess.run(
            ["pandoc", "--from=markdown", "--to=latex"],
            input=draft,
            capture_output=True,
            text=True,
            cwd=self.config.root,
            check=False,
        )
        if completed.returncode != 0:
            raise PublishError(f"pandoc failed: {completed.stderr.strip()[:500]}")
        return completed.stdout

    # ------------------------------------------------------------------ template

    def _template(self, steps: list[str]) -> str:
        configured = self.option("template")
        if configured:
            path = self.resolve(str(configured))
            if not path.is_file():
                raise PublishError(f"targets.latex.template not found: {path}")
            steps.append(f"template {path.name}")
            return path.read_text(encoding="utf-8")
        steps.append("template: built-in default")
        return DEFAULT_TEMPLATE

    def _render(self, template: str, body: str, draft: str) -> str:
        import datetime as _dt

        values = {
            "body": body,
            "title": self.document_title(draft),
            "author": str(self.option("author", "")),
            "date": str(self.option("date", _dt.date.today().isoformat())),
            "name": self.config.project.name,
            "graphicspath": self._graphicspath(),
        }
        extra = self.option("variables", {}) or {}
        for key, value in extra.items():
            values.setdefault(str(key), str(value))

        present = {match.group("key") for match in PLACEHOLDER_RE.finditer(template)}
        if "body" not in present:
            raise PublishError(
                "the LaTeX template must contain a {{ body }} placeholder, "
                "or the converted document would be discarded"
            )
        unknown = sorted(present - set(values))
        if unknown:
            raise PublishError(
                "the LaTeX template references unknown placeholders: "
                + ", ".join(unknown)
                + ". Define them under [targets.latex.variables]."
            )

        return PLACEHOLDER_RE.sub(lambda m: str(values[m.group("key")]), template)

    def _graphicspath(self) -> str:
        dirs = self.option("graphicspath")
        if dirs is None:
            dirs = ["output/"]
        if isinstance(dirs, str):
            dirs = [dirs]
        return "".join(f"{{{entry}}}" for entry in dirs)

    # --------------------------------------------------------------------- build

    def _build(self, tex_path: Path, engine: str, steps: list[str]) -> Path:
        build_dir = tex_path.parent
        env = dict(os.environ)
        texinputs = self.option("texinputs", [])
        if isinstance(texinputs, str):
            texinputs = [texinputs]
        if texinputs:
            joined = os.pathsep.join(str(self.resolve(str(d))) for d in texinputs)
            env["TEXINPUTS"] = joined + os.pathsep + env.get("TEXINPUTS", "")

        if engine == "latexmk":
            argv = [
                "latexmk",
                "-pdf",
                "-interaction=nonstopmode",
                "-halt-on-error",
                f"-outdir={build_dir}",
                str(tex_path),
            ]
            passes = [argv]
        elif engine == "pdflatex":
            base = [
                "pdflatex",
                "-interaction=nonstopmode",
                "-halt-on-error",
                f"-output-directory={build_dir}",
                str(tex_path),
            ]
            passes = [base, base]
        else:
            raise PublishError(
                f"unknown targets.latex.engine {engine!r} (expected latexmk, pdflatex, or none)"
            )

        if shutil.which(passes[0][0]) is None:
            raise PublishError(
                f"{passes[0][0]} is not on PATH. Install TeX Live, or set "
                'targets.latex.engine = "none" to stop after generating the .tex.'
            )

        for argv in passes:
            completed = subprocess.run(
                argv, cwd=self.config.root, env=env, capture_output=True, text=True, check=False
            )
            if completed.returncode != 0:
                log = build_dir / f"{tex_path.stem}.log"
                hint = f" See {log} for the full log." if log.is_file() else ""
                tail = _error_tail(completed.stdout or completed.stderr)
                raise PublishError(f"{argv[0]} failed.{hint}\n{tail}")
        steps.append(f"built with {engine}")

        pdf = build_dir / f"{tex_path.stem}.pdf"
        if not pdf.is_file():
            raise PublishError(f"{engine} reported success but {pdf} does not exist")
        return pdf


def _error_tail(output: str, lines: int = 20) -> str:
    """The tail of a TeX log, which is where the actual error is."""
    relevant = [line for line in (output or "").splitlines() if line.strip()]
    return "\n".join(relevant[-lines:])
