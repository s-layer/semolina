"""
Async warehouse query replay tests: sync-path cassettes replayed through the async path.

This module proves, by execution rather than by inference, that an existing
cassette recorded through the *sync* path replays end to end through the *async*
path, for both warehouse dialects. Two claims ride on a match:

- the async path sends byte-identical SQL, because it reuses
  ``build_select_with_params`` unchanged — the plugin matches on the SQL
  the driver received, so a match *is* that assertion;
- cassette interception reaches inside adbc-poolhouse's offload worker thread,
  because the plugin patches ``driver_mod.connect``, a process-global module
  attribute upstream of the whole async stack.

**Nothing here is recorded.** The four cassettes were copied byte for byte from
the sync tests' recordings (see ``tests/integration/cassettes/async_*``). A miss
is a phase-stopping finding, not a flaky test: it would mean either the async
path generates different SQL or replay cannot intercept the async stack. Do not
re-record, do not add a record mode, do not loosen an assertion to make it pass.

Each test carries a **positional** ``@pytest.mark.adbc_cassette("<name>")``. The
name replaces node-id derivation entirely, which is what lets one cassette serve
both loop backends — without it the ``[asyncio]`` and ``[trio]`` parametrizations
would derive two different cassette paths and each demand its own recording. The
dialect therefore comes from which engine fixture the test requests, not from a
parametrized fixture.
"""

from __future__ import annotations

from typing import Any

import pytest
from support import norm_number

from semolina import Dimension, Metric, SemanticView

pytestmark = pytest.mark.anyio


class Sales(SemanticView, view="sales_view"):
    """
    Synthetic SemanticView for async integration query tests.

    View name and field set match ``test_queries.py``'s ``Sales`` exactly. That
    is load-bearing: the generated SQL has to be byte-identical to what was
    recorded or the copied cassette misses.
    """

    revenue = Metric()
    cost = Metric()
    country = Dimension()
    region = Dimension()


def _rows(raw: Any) -> list[tuple[Any, ...]]:
    """Normalize an iterable of row tuples for backend-agnostic comparison."""
    return [tuple(norm_number(v) for v in row) for row in raw]


def _single_metric_query() -> Any:
    """Build the query ``test_queries.test_single_metric`` builds."""
    return Sales.query().metrics(Sales.revenue).order_by(Sales.revenue)


def _streaming_query() -> Any:
    """Build the query ``test_queries.test_streaming_iteration`` builds."""
    return Sales.query().metrics(Sales.revenue).dimensions(Sales.country).order_by(Sales.country)


async def _revenue_by_country(cursor: Any) -> dict[str, Any]:
    """
    Stream rows and build ``{country: revenue}``.

    Read by field name, as the sync streaming test does: the aliases make the
    ``Row`` keys the same on both backends (ALIAS-01).
    """
    result: dict[str, Any] = {}
    async for row in cursor:
        assert set(row.keys()) == {"revenue", "country"}
        result[row.country] = norm_number(row.revenue)
    return result


@pytest.mark.adbc_cassette("async_single_metric_snowflake_copied")
async def test_async_single_metric_snowflake_copied_cassette(snowflake_async_engine: Any) -> None:
    """SUM(revenue) over the async path replays the Snowflake cassette."""
    async with await snowflake_async_engine.aexecute(_single_metric_query()) as cur:
        rows = _rows(await cur.fetchall())
    assert rows == [(5800,)]


@pytest.mark.adbc_cassette("async_single_metric_databricks_copied")
async def test_async_single_metric_databricks_copied_cassette(databricks_async_engine: Any) -> None:
    """SUM(revenue) over the async path replays the Databricks cassette."""
    async with await databricks_async_engine.aexecute(_single_metric_query()) as cur:
        rows = _rows(await cur.fetchall())
    assert rows == [(5800,)]


@pytest.mark.adbc_cassette("async_streaming_iteration_snowflake_copied")
async def test_async_streaming_iteration_snowflake_copied_cassette(
    snowflake_async_engine: Any,
) -> None:
    """``async for row in cursor`` yields the same Row mapping the sync test asserts."""
    async with await snowflake_async_engine.aexecute(_streaming_query()) as cur:
        result = await _revenue_by_country(cur)
    assert result == {"CA": 2800, "MX": 1500, "US": 1500}


@pytest.mark.adbc_cassette("async_streaming_iteration_databricks_copied")
async def test_async_streaming_iteration_databricks_copied_cassette(
    databricks_async_engine: Any,
) -> None:
    """``async for row in cursor`` yields the same Row mapping the sync test asserts."""
    async with await databricks_async_engine.aexecute(_streaming_query()) as cur:
        result = await _revenue_by_country(cur)
    assert result == {"CA": 2800, "MX": 1500, "US": 1500}
