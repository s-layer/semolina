"""
Helpers several test modules share.

Fixtures live in ``conftest.py``; plain functions the tests call live here, so a helper has
one copy rather than one per module that needs it.
"""

from __future__ import annotations

import importlib.util
from decimal import Decimal
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable

    from typer.testing import Result


def find_spec_without(missing: str) -> Callable[..., Any]:
    """
    Build a ``find_spec`` replacement that reports exactly one package absent.

    A blanket ``return_value=None`` would make the *pyarrow* guard fire first, so a test
    written that way would assert the wrong error's message and still pass.

    Args:
        missing: The importable name to report as absent.

    Returns:
        A drop-in for ``importlib.util.find_spec`` that defers to the real one for every other
        name.
    """
    real = importlib.util.find_spec

    def fake(name: str, package: str | None = None) -> Any:
        if name == missing:
            return None
        return real(name, package)

    return fake


def norm_number(value: Any) -> Any:
    """
    Normalize a numeric cell so it compares across backends.

    Snowflake returns ``Decimal`` where Databricks returns ``int``/``float``. Integral values
    collapse to ``int`` so both backends match; non-integral values collapse to ``float``
    (never truncated). Non-numerics pass through.

    Args:
        value: One result cell.

    Returns:
        The cell, normalized.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, float):
        return int(value) if value.is_integer() else value
    return value


def stderr_line(result: Result) -> str:
    """
    Read a CLI run's stderr back as one unwrapped line.

    Rich hard-wraps to the console width, so a phrase an error message states as a sentence
    arrives with a newline somewhere inside it. Collapsing the whitespace lets a test assert
    what the message *says* rather than how wide the terminal was when it said it.

    Args:
        result: The ``CliRunner`` result.

    Returns:
        Stderr with every run of whitespace collapsed to a single space.
    """
    return " ".join(result.stderr.split())
