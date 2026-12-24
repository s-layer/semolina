"""Typing helpers that the oldest supported Python lacks."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

if sys.version_info >= (3, 12):
    from typing import override
elif TYPE_CHECKING:
    from typing_extensions import override
else:
    from typing import TypeVar

    _F = TypeVar("_F")

    def override(f: _F, /) -> _F:
        """`typing.override` (3.12+), for the type checker only."""
        return f


__all__ = ["override"]
