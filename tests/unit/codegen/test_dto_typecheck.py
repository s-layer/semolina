"""
Prove by measurement that the generated DTO type-checks and that ``.into()`` is really typed.

This claim can be faked three ways -- by suppressing
the errors, by running a weaker configuration, or by silently skipping when the tool is
absent. Each of those reads green. So every assertion here is paired with something that
shows the check *can* fail:

* The type check asserts the number of findings in ty's report, never the process exit
  code. A file whose errors are suppressed by a comment still exits 0, which is precisely
  the hole a suppression would walk through.
* "No ignores" is asserted on the rendered string, not on the type checker, for the same
  reason: a suppressed error is invisible to the thing being asked.
* A negative control -- a deliberately broken module -- must report findings. Without it a
  broken invocation would report zero errors forever.
* That same control also proves *which* configuration is in effect. It trips
  ``division-by-zero``, a rule ty leaves off by default and ``pyproject.toml`` does not turn
  on, so the diagnostic could not have come from Semolina's own config.

**The posture here deliberately differs from** ``python_renderer.ruff_available``. That guard
degrades silently in shipped code, which is right for a formatter: unformatted source is
still correct source. ty here is a correctness proof, and a silent pass is the exact failure
this module exists to prevent. So the ``skipif`` below exists only for a contributor who
installed without the dev group, and
:func:`test_the_type_check_cannot_quietly_vanish_from_a_dev_environment` -- which carries no
skip marker -- fails outright if the dev group is present and ty is not. ``prek run
--all-files`` already runs ty over ``src`` and ``tests``, so its presence in the pipeline is
established independently.

**Which claim each half carries.** The first half says the generated file is well typed. It
says nothing about whether a user gets typed results *out* of it, which is what users need
-- so the second half type-checks a snippet that calls
``.into(GeneratedDTO)`` and is made non-vacuous the same way, by a twin snippet claiming the
wrong element type.

**Which configuration both halves run under.** A dedicated ``ty.toml`` is written beside the
files under analysis, turning every ty rule on as an error (``typecheck.STRICT_CONFIG``).
That makes the claim *"passes with every rule on"* rather than *"passes under Semolina's
configuration"*, which turns on only some of the rules ty leaves off by default. That is
only possible while the generated DTO imports nothing but ``pydantic``, ``decimal``,
``datetime`` and ``typing`` --
:meth:`TestTheGeneratedDtoPassesEveryRule.test_the_generated_module_imports_only_the_strict_configs_reach`
turns that condition into a test, so the day it stops holding is a failure and not a
silently weakened claim.

Four ty subprocesses run in total. The reports are built once by module-scoped fixtures and
asserted on by several tests, because the cost is the subprocess and not the assertion.
"""

from __future__ import annotations

import ast
import importlib.util

import pyarrow
import pytest
from typecheck import (
    DEV_GROUP_MARKERS,
    STRICT_REQUIRES_DEV_GROUP,
    Report,
    ty_available,
    type_check,
)

from semolina import Dimension, Fact, Metric, SemanticView
from semolina.codegen.dto_renderer import ProbedQuery, render_and_format_dtos
from semolina.codegen.probe import ROUTE_EXECUTE_SCHEMA

_ALLOWED_GENERATED_IMPORTS = frozenset({"__future__", "datetime", "decimal", "typing", "pydantic"})
"""
The only top-level modules a generated DTO may import.

The dedicated strict config resolves stubs for exactly these; an import outside the set
(``pyarrow``, say, which ships no stubs) would make the config fail for a reason that has
nothing to do with the generated code's quality, and the fallback is to inherit the project
config instead. Asserted rather than assumed,
so the fallback is triggered by a failing test rather than by a reader noticing.
"""


class TypeCheckSales(SemanticView, view="dto_typecheck_sales"):
    """
    A four-field model chosen to exercise the whole import set of a generated DTO.

    ``revenue`` maps to ``decimal.Decimal | None`` (metric nullability), ``country``
    to ``str``, ``ordered_at`` to ``datetime.datetime``, and ``origin`` -- probed as an
    Arrow ``struct``, which has no clean Python equivalent -- to ``Any`` plus a ``TODO``
    comment. So one render covers ``decimal``, ``datetime``, ``typing`` and ``pydantic``:
    every module A3 permits, none it does not.
    """

    revenue = Metric[int]()
    country = Dimension[str]()
    ordered_at = Fact[str]()
    origin = Fact[str]()


def _probed_snowflake_query() -> ProbedQuery:
    """
    Build a ``ProbedQuery`` for :class:`TypeCheckSales` from a hand-written schema.

    Snowflake rather than DuckDB deliberately, with the column spellings it returned before
    phase 53: a metric named ``AGG("REVENUE")`` keeps its ``validation_alias``, and that
    alias contains double quotes. A file that type-checks proves the quoting survived into
    valid Python as well as into a passing string comparison.

    Returns:
        The record ``render_and_format_dtos`` takes, with no warehouse in the loop -- every
        dialect method the renderer calls is pure, so the probed schema was the only input
        that needed a connection.
    """
    from semolina.engines import sql

    query = (
        TypeCheckSales.query()
        .metrics(TypeCheckSales.revenue)
        .dimensions(TypeCheckSales.country, TypeCheckSales.ordered_at, TypeCheckSales.origin)
    )
    schema = pyarrow.schema(
        [
            pyarrow.field('AGG("REVENUE")', pyarrow.decimal128(38, 2)),
            pyarrow.field("COUNTRY", pyarrow.string()),
            pyarrow.field("ORDERED_AT", pyarrow.timestamp("us")),
            pyarrow.field("ORIGIN", pyarrow.struct([pyarrow.field("iso", pyarrow.string())])),
        ]
    )
    return ProbedQuery(
        class_name="RevenueByCountry",
        origin="myapp.queries.revenue_by_country",
        query=query,
        dialect=sql.SnowflakeDialect(),
        schema=schema,
        route=ROUTE_EXECUTE_SCHEMA,
    )


def _imported_modules(source: str) -> set[str]:
    """
    Name the top-level modules a source string imports, by parsing it.

    Args:
        source: Python source.

    Returns:
        Top-level module names, e.g. ``{'decimal', 'pydantic'}`` for
        ``import decimal.x`` and ``from pydantic import BaseModel``.
    """
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            modules.add(node.module.split(".")[0])
    return modules


_NON_STRICT_CONTROL = '''\
"""A module that the strict configuration must reject."""


def label(count: int) -> int:
    """Return a label for a count, declared as the wrong type."""
    return str(count)


def ratio() -> float:
    """Divide by a literal zero."""
    return 1 / 0
'''
"""
The negative control: code that must fail the strict configuration.

Trips ``invalid-explicit-return`` on ``label``, a rule ty reports by default, and
``division-by-zero`` on ``ratio``. The second rule is the discriminator: ty leaves it off by
default and ``pyproject.toml`` does not turn it on, so a report containing it cannot have come
from Semolina's configuration.
"""

_INTO_SNIPPET = '''\
"""Consume the generated DTO through `.into()`, as a user's service would."""

from __future__ import annotations

from typing import TYPE_CHECKING, assert_type

from generated_dto import RevenueByCountry

if TYPE_CHECKING:
    from semolina.cursor import SemolinaCursor


def rows_of(cursor: SemolinaCursor) -> list[{element}]:
    """Return the typed rows."""
    rows = cursor.into(RevenueByCountry)
    assert_type(rows, list[{element}])
    return rows
'''
"""
The ``.into()`` consumer, parametrized by the element type it claims to get back.

``assert_type`` rather than a bare annotated assignment: an assignment reports a generic
failure, while ``assert_type`` reports the type it actually inferred -- so the wrong-element
diagnostic carries ``received "list[RevenueByCountry]"`` and is itself the evidence rather
than merely being consistent with it.

The cursor arrives as a parameter and the function is never called, so no warehouse
connection exists anywhere in this file, and ``SemolinaCursor`` is imported under
``TYPE_CHECKING`` where it costs the analysed module nothing at runtime. That is also the
shape a generated DTO's real consumer has: the DTO is a plain ``pydantic.BaseModel`` and
the Semolina import exists only for the annotation.
"""


@pytest.fixture(scope="module")
def generated_source() -> str:
    """
    Render the DTO under test once, through the renderer's own public entry point.

    Returns:
        Formatted generated source -- ``render_and_format_dtos``, so what is type-checked is
        the file the CLI would write rather than an unformatted intermediate.
    """
    return render_and_format_dtos([_probed_snowflake_query()], backend_label="snowflake")


@pytest.fixture(scope="module")
def strict_report(tmp_path_factory: pytest.TempPathFactory, generated_source: str) -> Report:
    """
    Type-check the generated DTO on its own under the strict config.

    Args:
        tmp_path_factory: pytest's module-scoped temp directory factory.
        generated_source: The rendered DTO source.

    Returns:
        ty's report.
    """
    workdir = tmp_path_factory.mktemp("dto_strict")
    return type_check(workdir, {"generated_dto.py": generated_source}, "generated_dto.py")


@pytest.fixture(scope="module")
def control_report(tmp_path_factory: pytest.TempPathFactory) -> Report:
    """
    Type-check the deliberately non-strict control through the same runner.

    Args:
        tmp_path_factory: pytest's module-scoped temp directory factory.

    Returns:
        ty's report, which must not be clean.
    """
    workdir = tmp_path_factory.mktemp("dto_control")
    return type_check(workdir, {"nonstrict.py": _NON_STRICT_CONTROL}, "nonstrict.py")


@pytest.fixture(scope="module")
def into_report(tmp_path_factory: pytest.TempPathFactory, generated_source: str) -> Report:
    """
    Type-check a snippet asserting ``.into()`` returns ``list[RevenueByCountry]``.

    Args:
        tmp_path_factory: pytest's module-scoped temp directory factory.
        generated_source: The rendered DTO source, imported by the snippet.

    Returns:
        ty's report.
    """
    workdir = tmp_path_factory.mktemp("dto_into")
    files = {
        "generated_dto.py": generated_source,
        "use_into.py": _INTO_SNIPPET.format(element="RevenueByCountry"),
    }
    return type_check(workdir, files, "use_into.py")


@pytest.fixture(scope="module")
def wrong_element_report(tmp_path_factory: pytest.TempPathFactory, generated_source: str) -> Report:
    """
    Type-check the twin snippet that claims the wrong element type.

    Args:
        tmp_path_factory: pytest's module-scoped temp directory factory.
        generated_source: The rendered DTO source, imported by the snippet.

    Returns:
        ty's report, which must not be clean.
    """
    workdir = tmp_path_factory.mktemp("dto_into_wrong")
    files = {
        "generated_dto.py": generated_source,
        "use_into.py": _INTO_SNIPPET.format(element="str"),
    }
    return type_check(workdir, files, "use_into.py")


def test_the_type_check_cannot_quietly_vanish_from_a_dev_environment() -> None:
    """
    Fail loudly if the dev group is installed and ty somehow is not.

    Every other test in this module is guarded by ``skipif``, which is right for a
    contributor who installed without the dev group and catastrophic if the tool ever
    disappears from the environment that is supposed to have it -- the module would report
    all-skipped, which reads as green. This test carries no marker, so that scenario is a
    failure instead of a silence.
    """
    if not all(importlib.util.find_spec(name) is not None for name in DEV_GROUP_MARKERS):
        pytest.skip(f"none of {DEV_GROUP_MARKERS} present, so the dev group is genuinely absent")
    assert ty_available(), (
        f"{DEV_GROUP_MARKERS} are installed, so the dev group is present, but ty "
        "is not importable. The generated-DTO type check would silently skip. Reinstall with "
        "`uv sync` rather than suppressing this."
    )


@pytest.mark.skipif(not ty_available(), reason=STRICT_REQUIRES_DEV_GROUP)
class TestTheGeneratedDtoPassesEveryRule:
    """The renderer's own output, analysed with every ty rule as an error and no suppressions."""

    def test_the_generated_dto_reports_zero_errors(self, strict_report: Report) -> None:
        """The generated file is well typed, measured by error count rather than exit code."""
        assert strict_report.error_count == 0, strict_report.diagnostics

    def test_the_generated_source_carries_no_suppression_comment(
        self, generated_source: str
    ) -> None:
        """
        A suppressed error is invisible to the type checker, so the source is asked instead.

        This is a separate assertion from the error count on purpose. A file whose every
        diagnostic is silenced by a comment reports ``errorCount: 0`` and exits 0, so the
        type check alone cannot distinguish "well typed" from "quiet".
        """
        assert "type: ignore" not in generated_source
        assert "pyright: ignore" not in generated_source
        assert "ty: ignore" not in generated_source

    def test_the_generated_module_imports_only_the_strict_configs_reach(
        self, generated_source: str
    ) -> None:
        """
        The import boundary as a test: an import outside this set invalidates the strict config.

        The dedicated configuration resolves stubs for ``pydantic``, ``decimal``,
        ``datetime`` and ``typing`` and nothing else. Should the renderer ever emit an
        import beyond them -- ``pyarrow``, which ships no stubs, is the realistic one -- the
        documented fallback is to inherit the project config and record the downgrade. This
        assertion is what makes that a decision someone takes rather than a claim that
        quietly weakens.
        """
        assert _imported_modules(generated_source) <= _ALLOWED_GENERATED_IMPORTS

    def test_the_render_covers_every_module_the_strict_config_permits(
        self, generated_source: str
    ) -> None:
        """
        The measured render is the widest one, not a convenient one.

        Zero errors over a DTO that imports only ``pydantic`` would say little about the
        ``decimal``, ``datetime`` and ``Any`` channels. This model exercises all four, so
        the passing report above covers the renderer's whole annotation surface.
        """
        assert _imported_modules(generated_source) == _ALLOWED_GENERATED_IMPORTS


@pytest.mark.skipif(not ty_available(), reason=STRICT_REQUIRES_DEV_GROUP)
class TestTheTypeCheckHarnessCanFail:
    """The negative control: a runner that cannot fail proves nothing when it passes."""

    def test_a_deliberately_mistyped_return_is_caught(self, control_report: Report) -> None:
        """
        A broken invocation would report zero errors forever and read as success.

        The expected rule is a measured value rather than a guessed one.
        """
        assert control_report.error_count > 0
        assert "invalid-explicit-return" in control_report.rules

    def test_the_dedicated_strict_config_is_the_one_in_effect(self, control_report: Report) -> None:
        """
        Prove the analysis ran under the strict config rather than under Semolina's.

        ty leaves ``division-by-zero`` off by default and ``pyproject.toml`` does not turn it
        on. ty resolves configuration from the working directory unless ``--project``
        overrides it, and pytest's working directory *is* the repo root -- so without the
        override this diagnostic would be absent. Its presence is what separates "passes with
        every rule on" from "passes under Semolina's selection of rules".
        """
        assert "division-by-zero" in control_report.rules


@pytest.mark.skipif(not ty_available(), reason=STRICT_REQUIRES_DEV_GROUP)
class TestIntoIsTypedAsAListOfTheGeneratedDto:
    """A user gets typed results out, not merely a typed file."""

    def test_into_returns_a_list_of_the_generated_dto(self, into_report: Report) -> None:
        """``assert_type(cursor.into(RevenueByCountry), list[RevenueByCountry])`` holds."""
        assert into_report.error_count == 0, into_report.diagnostics

    def test_a_wrong_element_type_is_an_error_not_a_silent_pass(
        self, wrong_element_report: Report
    ) -> None:
        """
        The twin snippet must fail, and fail for the right reason.

        An unresolved import would make every claim in the file pass vacuously, so the rules
        are checked as well as the count, and checked exactly rather than by membership.
        Both reported rules are type mismatches reached from different directions --
        ``assert_type`` disagreeing with the inferred type, and the function's declared
        ``list[str]`` return disagreeing with what it returns. ``unresolved-import``
        appearing here instead would mean the harness never saw ``.into()`` at all, and an
        exact comparison is what refuses that substitution.
        """
        assert wrong_element_report.error_count > 0
        assert set(wrong_element_report.rules) == {
            "type-assertion-failure",
            "invalid-explicit-return",
        }

    def test_the_wrong_element_diagnostic_names_the_type_the_checker_inferred(
        self, wrong_element_report: Report
    ) -> None:
        """
        The diagnostic itself states what ``.into()`` was seen to return.

        This is the sharpest form of the claim available: rather than inferring the return
        type from a check that passed, the failing twin prints it. ``assert_type`` was chosen
        over a bare annotated assignment for exactly this.
        """
        messages = [d.message for d in wrong_element_report.diagnostics]
        assert any("list[RevenueByCountry]" in message for message in messages), messages
