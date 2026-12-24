"""
Run ty over source written to a temp directory, for tests that prove typing claims.

Shared by the generated-DTO type check and the builder's negative typing tests. Both need
the same thing: a strict configuration that is not Semolina's own (every ty rule on, as an
error), an import of ``semolina`` resolved from the test interpreter's venv, and a harness
that raises rather than reading green when ty produced no report.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Mapping
    from pathlib import Path


def ty_available() -> bool:
    """
    Report whether ty can be invoked in the current environment.

    Mirrors :func:`semolina.codegen.python_renderer.ruff_available` exactly -- same
    ``importlib.util.find_spec`` idiom, same ``sys.executable -m <tool>`` invocation shape
    downstream. The *consequence* of a False answer differs, and the module docstring says
    why: ruff's absence degrades output, ty's absence would degrade a proof.

    Returns:
        True if the ``ty`` package is importable, False otherwise.
    """
    return importlib.util.find_spec("ty") is not None


DEV_GROUP_MARKERS = ("syrupy", "pytest_cov")
"""
Packages that appear in the ``dev`` dependency group and nowhere else.

Neither is needed to *run* the type-check tests, which is the point: they answer "was the dev group
installed?" without being confusable with "is the test suite running at all". ``pytest``
itself cannot serve, since it is present by construction whenever this file executes.
"""

STRICT_REQUIRES_DEV_GROUP = "ty ships in the dev dependency group, which is absent here"

STRICT_CONFIG = """\
[environment]
python-version = "3.11"

[rules]
all = "error"
"""
"""
The configuration every analysis here runs under: every ty rule, each one an error.

Semolina's own ``pyproject.toml`` turns on only some of the rules ty leaves off by default,
so a clean report here is a stronger claim than a clean ``ty check`` of the repository.
"""


@dataclass(frozen=True)
class Diagnostic:
    """One finding from ty."""

    rule: str
    """The ty rule, e.g. ``invalid-argument-type``."""
    line: int
    """The 1-based line it starts on."""
    message: str
    """ty's description, which names the types involved."""


@dataclass(frozen=True)
class Report:
    """What ty found in the analysed file. Every rule is an error, so every finding counts."""

    diagnostics: list[Diagnostic]

    @property
    def error_count(self) -> int:
        """The number of findings."""
        return len(self.diagnostics)

    @property
    def rules(self) -> list[str]:
        """The rule of each finding, in diagnostic order."""
        return [d.rule for d in self.diagnostics]

    @property
    def lines(self) -> set[int]:
        """The 1-based lines carrying at least one finding."""
        return {d.line for d in self.diagnostics}


def type_check(workdir: Path, files: Mapping[str, str], target: str) -> Report:
    """
    Type-check one file under the dedicated strict configuration.

    Writes every entry of ``files`` into ``workdir``, writes a ``ty.toml`` beside them
    (:data:`STRICT_CONFIG`), and analyses ``target``. ``--project`` makes ``workdir`` the
    project root, so the repository's own configuration is not picked up and a snippet can
    import the files beside it; ``--python`` points at the interpreter running the tests,
    which is what lets an import of ``semolina`` resolve from the venv.

    There is deliberately no ``FileNotFoundError`` guard and no broad ``except``, unlike
    :func:`semolina.codegen.python_renderer.format_with_ruff`. That function degrades to
    unformatted source because unformatted source is still correct; this one has nothing
    safe to degrade to. Anything other than a JSON report on stdout raises, because the one
    outcome this harness must never produce is a green result it did not measure.

    Args:
        workdir: A directory to write the sources and the config into.
        files: Filename -> source text, all written into ``workdir``.
        target: The key of ``files`` to analyse. Only this file is analysed; the others are
            there to be imported.

    Returns:
        ty's findings in ``target``.

    Raises:
        AssertionError: If ty produced no parseable JSON report, or if its exit code
            disagrees with the diagnostics it reported. The message carries ty's output.
    """
    for name, text in files.items():
        (workdir / name).write_text(text, encoding="utf-8")

    config = workdir / "ty.toml"
    config.write_text(STRICT_CONFIG, encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "ty",
            "check",
            "--output-format",
            "gitlab",
            "--no-progress",
            "--color",
            "never",
            "--project",
            str(workdir),
            "--config-file",
            str(config),
            "--python",
            sys.prefix,
            str(workdir / target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    try:
        raw: list[dict[str, Any]] = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        msg = (
            "ty produced no JSON report, so nothing was measured.\n"
            f"returncode: {result.returncode}\nstdout:\n{result.stdout}\n"
            f"stderr:\n{result.stderr}"
        )
        raise AssertionError(msg) from exc
    # ty exits 1 when it reports diagnostics and 0 when it reports none. Anything else (an
    # internal error, say) means the JSON, even a valid ``[]``, is not a measurement.
    expected_returncode = 1 if raw else 0
    if result.returncode != expected_returncode:
        msg = (
            f"ty exited {result.returncode} after reporting {len(raw)} diagnostics "
            f"(expected {expected_returncode}).\nstderr:\n{result.stderr}"
        )
        raise AssertionError(msg)
    return Report(
        [
            Diagnostic(
                rule=str(d["check_name"]),
                line=int(d["location"]["positions"]["begin"]["line"]),
                message=str(d["description"]),
            )
            for d in raw
        ]
    )
