"""
Tests for the engine registry module.

``register("name", engine)`` stores a name→Engine mapping and ``get_engine(name)`` returns
that ``Engine``, which carries its own dialect and pool.

Async engines live in a **second, separate** store, so a lookup can never hand back an engine
of the wrong kind, and the synchronous ``reset()`` has to tear async pools down inline
because it cannot await.

Test classes:
- TestEngineRegistry: the name→Engine registry path
- TestAsyncEngineRegistry: the separate name→AsyncEngine store
- TestResetTearsDownBothStores: reset() across both kinds
- TestRegistryUnderConcurrency: mutations are locked
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from semolina import registry
from semolina._compat import override
from semolina.engines.sql import DuckDBDialect, SnowflakeDialect
from semolina.registry import get_async_engine, get_engine


def _fake_engine(dialect: Any, pool: Any = None) -> Any:
    """
    Build a lightweight stand-in Engine for registry-bookkeeping tests.

    The registry only stores and returns the Engine, so a stand-in carrying
    ``dialect``, ``_pool``, and the real ``Engine.dispose`` teardown is
    sufficient to exercise registration, lookup, duplicate-name guarding,
    reset, and unregister without spinning up a real ADBC pool. ``dispose`` is
    wired to the real implementation (bound to the mock) so reset() teardown
    dispatch (close_pool vs pool.close) stays under test.
    """
    from semolina.engines.base import Engine

    if pool is None:
        # A non-ADBC stub pool (no _adbc_source) so dispose() takes the plain
        # pool.close() branch harmlessly for bookkeeping-only tests.
        pool = SimpleNamespace(close=lambda: None)

    engine = MagicMock(name="Engine")
    engine.dialect = dialect
    engine._pool = pool
    engine.dispose = lambda: Engine.dispose(engine)
    return engine


def _fake_async_engine(dialect: Any, inner_pool: Any = None) -> Any:
    """
    Build a lightweight stand-in AsyncEngine for registry-bookkeeping tests.

    The registry only stores and returns the engine, and tears it down through
    the *inner* synchronous pool that poolhouse's ``AsyncPool`` wraps, so a
    stand-in carrying ``dialect`` and a nested ``_pool._pool`` is enough to
    exercise registration, lookup, duplicate-name guarding, reset, and
    unregister without constructing a real async pool. ``_pool.close`` is a
    mock so tests can assert reset() never calls it — on a real ``AsyncPool``
    that returns an un-awaited coroutine and closes nothing.
    """
    if inner_pool is None:
        inner_pool = MagicMock(name="InnerSyncPool")
    engine = MagicMock(name="AsyncEngine")
    engine.dialect = dialect
    engine._pool = SimpleNamespace(_pool=inner_pool, close=MagicMock(name="AsyncPool.close"))
    return engine


def test_unregister_nonexistent() -> None:
    """Unregistering a nonexistent engine does not raise an error."""
    registry.unregister("nonexistent")  # Should not raise


# ---------------------------------------------------------------------------
# Engine registry tests (name -> Engine path)
# ---------------------------------------------------------------------------


class TestEngineRegistry:
    """Tests for the name→Engine registry path (register(engine) / get_engine)."""

    def test_register_stores_engine(self) -> None:
        """register("name", engine) stores the engine; get_engine retrieves it."""
        engine = _fake_engine(SnowflakeDialect())
        registry.register("default", engine)
        result = get_engine("default")
        assert result is engine
        assert isinstance(result.dialect, SnowflakeDialect)

    def test_register_duckdb_engine(self) -> None:
        """A DuckDB engine round-trips through register/get_engine with its dialect."""
        engine = _fake_engine(DuckDBDialect())
        registry.register("default", engine)
        result = get_engine("default")
        assert result is engine
        assert isinstance(result.dialect, DuckDBDialect)

    def test_get_engine_none_returns_default(self) -> None:
        """get_engine(None) returns the default engine."""
        engine = _fake_engine(SnowflakeDialect())
        registry.register("default", engine)
        result = get_engine(None)
        assert result is engine
        assert isinstance(result.dialect, SnowflakeDialect)

    def test_get_engine_no_arg_returns_default(self) -> None:
        """get_engine() with no argument returns the default engine."""
        engine = _fake_engine(SnowflakeDialect())
        registry.register("default", engine)
        result = get_engine()
        assert result is engine

    def test_get_engine_nonexistent_raises(self) -> None:
        """get_engine for nonexistent name raises ValueError."""
        with pytest.raises(ValueError, match="No engine registered"):
            get_engine("nonexistent")

    def test_get_engine_nonexistent_with_available(self) -> None:
        """get_engine error message lists available engines when some exist."""
        registry.register("prod", _fake_engine(SnowflakeDialect()))
        with pytest.raises(ValueError, match="Available engines"):
            get_engine("nonexistent")

    def test_duplicate_engine_name_raises(self) -> None:
        """Registering a duplicate engine name raises ValueError."""
        registry.register("default", _fake_engine(SnowflakeDialect()))
        with pytest.raises(ValueError, match="already registered"):
            registry.register("default", _fake_engine(DuckDBDialect()))

    def test_reset_clears_engines(self) -> None:
        """reset() clears the engine registry."""
        registry.register("default", _fake_engine(SnowflakeDialect()))
        registry.reset()
        with pytest.raises(ValueError):
            get_engine("default")

    def test_reset_uses_close_pool_for_adbc_pools(self) -> None:
        """reset() calls close_pool() for the engine's pool when it is an ADBC pool."""
        pool = MagicMock()
        pool._adbc_source = MagicMock()  # Mark as ADBC pool
        engine = _fake_engine(SnowflakeDialect(), pool=pool)
        registry.register("default", engine)

        with patch("adbc_poolhouse.close_pool") as mock_close_pool:
            registry.reset()
            mock_close_pool.assert_called_once_with(pool)
            pool.close.assert_not_called()

    def test_unregister_removes_engine(self) -> None:
        """unregister() removes the engine from the registry."""
        registry.register("default", _fake_engine(SnowflakeDialect()))
        registry.unregister("default")
        with pytest.raises(ValueError):
            get_engine("default")

    def test_multiple_engines(self) -> None:
        """Register multiple engines and retrieve them independently."""
        prod = _fake_engine(SnowflakeDialect())
        dev = _fake_engine(DuckDBDialect())
        registry.register("prod", prod)
        registry.register("dev", dev)
        prod_result = get_engine("prod")
        dev_result = get_engine("dev")
        assert prod_result is prod
        assert isinstance(prod_result.dialect, SnowflakeDialect)
        assert dev_result is dev
        assert isinstance(dev_result.dialect, DuckDBDialect)

    def test_register_with_empty_name(self) -> None:
        """Registering an engine with an empty string name works."""
        engine = _fake_engine(SnowflakeDialect())
        registry.register("", engine)
        result = get_engine("")
        assert result is engine
        assert isinstance(result.dialect, SnowflakeDialect)


# ---------------------------------------------------------------------------
# Async engine registry tests (name -> AsyncEngine path, a separate store)
# ---------------------------------------------------------------------------


class TestAsyncEngineRegistry:
    """Tests for the separate name→AsyncEngine store."""

    def test_register_async_stores_engine(self) -> None:
        """register_async_engine("name", engine) stores it; get_async_engine retrieves it."""
        engine = _fake_async_engine(DuckDBDialect())
        registry.register_async_engine("default", engine)
        result = get_async_engine("default")
        assert result is engine
        assert isinstance(result.dialect, DuckDBDialect)

    def test_get_async_engine_none_returns_default(self) -> None:
        """get_async_engine(None) returns the default async engine."""
        engine = _fake_async_engine(SnowflakeDialect())
        registry.register_async_engine("default", engine)
        assert get_async_engine(None) is engine

    def test_get_async_engine_no_arg_returns_default(self) -> None:
        """get_async_engine() with no argument returns the default async engine."""
        engine = _fake_async_engine(SnowflakeDialect())
        registry.register_async_engine("default", engine)
        assert get_async_engine() is engine

    def test_duplicate_async_engine_name_raises(self) -> None:
        """Registering a duplicate async engine name raises ValueError naming the name."""
        registry.register_async_engine("reports", _fake_async_engine(SnowflakeDialect()))
        with pytest.raises(ValueError, match="'reports' is already registered"):
            registry.register_async_engine("reports", _fake_async_engine(DuckDBDialect()))

    def test_same_name_may_hold_both_kinds(self) -> None:
        """One name may hold a sync and an async engine; each lookup returns its own kind."""
        sync_engine = _fake_engine(SnowflakeDialect())
        async_engine = _fake_async_engine(DuckDBDialect())
        registry.register("reports", sync_engine)
        registry.register_async_engine("reports", async_engine)

        assert get_engine("reports") is sync_engine
        assert get_async_engine("reports") is async_engine

    def test_get_async_engine_never_falls_back_to_sync_store(self) -> None:
        """A name registered only as a sync engine is not visible to get_async_engine."""
        registry.register("reports", _fake_engine(SnowflakeDialect()))
        with pytest.raises(ValueError, match="No async engine registered"):
            get_async_engine("reports")

    def test_get_async_engine_nonexistent_lists_available_sorted(self) -> None:
        """The miss message lists the registered async engine names, sorted."""
        registry.register_async_engine("prod", _fake_async_engine(SnowflakeDialect()))
        registry.register_async_engine("dev", _fake_async_engine(DuckDBDialect()))
        with pytest.raises(ValueError) as excinfo:
            get_async_engine("nonexistent")
        assert "Available async engines: 'dev', 'prod'" in str(excinfo.value)

    def test_get_async_engine_empty_registry_hint_names_async_register(self) -> None:
        """With no async engines registered the hint points at register_async_engine."""
        with pytest.raises(ValueError) as excinfo:
            get_async_engine("nonexistent")
        message = str(excinfo.value)
        assert "register_async_engine" in message
        assert "create_async_engine" in message

    def test_unregister_async_nonexistent_is_silent(self) -> None:
        """Unregistering an absent async engine is a silent no-op."""
        registry.unregister_async_engine("nonexistent")  # Should not raise

    def test_unregister_async_removes_engine(self) -> None:
        """unregister_async_engine() removes the engine from the async store."""
        registry.register_async_engine("default", _fake_async_engine(DuckDBDialect()))
        registry.unregister_async_engine("default")
        with pytest.raises(ValueError):
            get_async_engine("default")

    def test_unregister_async_leaves_sync_registration(self) -> None:
        """Unregistering the async engine under a name leaves the sync one registered."""
        sync_engine = _fake_engine(SnowflakeDialect())
        registry.register("reports", sync_engine)
        registry.register_async_engine("reports", _fake_async_engine(DuckDBDialect()))

        registry.unregister_async_engine("reports")

        assert get_engine("reports") is sync_engine
        with pytest.raises(ValueError):
            get_async_engine("reports")

    def test_registration_functions_are_not_coroutines(self) -> None:
        """All three async-registry functions are plain defs, not coroutines."""
        import inspect

        for func in (
            registry.register_async_engine,
            registry.get_async_engine,
            registry.unregister_async_engine,
            registry.reset,
        ):
            assert not inspect.iscoroutinefunction(func), func


class TestResetTearsDownBothStores:
    """Tests for the synchronous reset() across both engine kinds."""

    def test_reset_clears_both_registries(self) -> None:
        """reset() empties the sync store and the async store."""
        registry.register("default", _fake_engine(SnowflakeDialect()))
        registry.register_async_engine("default", _fake_async_engine(DuckDBDialect()))

        registry.reset()

        with pytest.raises(ValueError):
            get_engine("default")
        with pytest.raises(ValueError):
            get_async_engine("default")

    def test_reset_closes_inner_sync_pool_not_the_async_pool(self) -> None:
        """reset() disposes an async engine via close_pool on the inner sync pool."""
        engine = _fake_async_engine(DuckDBDialect())
        registry.register_async_engine("default", engine)

        with patch("adbc_poolhouse.close_pool") as mock_close_pool:
            registry.reset()

        mock_close_pool.assert_called_once_with(engine._pool._pool)
        # AsyncPool.close() is a coroutine: calling it here would return an
        # un-awaited coroutine object and close nothing.
        engine._pool.close.assert_not_called()

    def test_reset_clears_both_stores_when_async_teardown_raises(self) -> None:
        """A failing async teardown does not stop reset() from clearing either store."""
        engine = _fake_async_engine(DuckDBDialect())
        registry.register("default", _fake_engine(SnowflakeDialect()))
        registry.register_async_engine("default", engine)

        with patch("adbc_poolhouse.close_pool", side_effect=OSError("driver shutdown")):
            registry.reset()

        assert registry._async_engines == {}
        assert registry._engines == {}

    def test_reset_reports_a_missing_inner_pool(self) -> None:
        """
        A poolhouse release without ``AsyncPool._pool`` raises a message naming the cause.

        The inner sync pool is how a synchronous ``reset()`` tears an async pool
        down without awaiting, and it is reached through an attribute
        ``AsyncPool`` does not publish. The guard is deliberately placed
        *outside* the narrow ``(OSError, RuntimeError)`` suppression: a package
        contract break is not the flaky driver shutdown that suppression exists
        to tolerate, and swallowing it would leave every async pool in the
        process unclosed and unmentioned.
        """
        engine = MagicMock(name="AsyncEngine")
        engine.dialect = DuckDBDialect()
        # Only connect() and close(): the 1.6.2 public AsyncPool surface, minus
        # the private attribute reset() currently depends on.
        engine._pool = SimpleNamespace(connect=lambda: None, close=lambda: None)
        registry.register_async_engine("default", engine)

        with pytest.raises(RuntimeError, match="adbc-poolhouse"):
            registry.reset()

    def test_reset_clears_both_stores_when_the_inner_pool_guard_raises(self) -> None:
        """
        A propagating contract break still leaves both registries empty.

        The guard propagates on purpose (see
        :meth:`test_reset_reports_a_missing_inner_pool`), but propagating must
        not also strand the stores. ``reset()`` is autouse after every test, so
        a surviving entry turns one actionable error into a cascade of
        unrelated failures in every test that follows it.
        """
        engine = MagicMock(name="AsyncEngine")
        engine.dialect = DuckDBDialect()
        engine._pool = SimpleNamespace(connect=lambda: None, close=lambda: None)
        registry.register("default", _fake_engine(SnowflakeDialect()))
        registry.register_async_engine("default", engine)

        with pytest.raises(RuntimeError, match="adbc-poolhouse"):
            registry.reset()

        assert registry._engines == {}
        assert registry._async_engines == {}

    def test_reset_clears_both_stores_when_sync_dispose_raises_unexpectedly(self) -> None:
        """
        An unexpected ``dispose()`` error propagates and still empties both stores.

        ``(OSError, RuntimeError)`` is suppressed as flaky-teardown noise;
        anything else is a programming error and must surface. Surfacing it
        must not leave the next test looking at a half-cleared registry.
        """
        engine = _fake_engine(SnowflakeDialect())
        engine.dispose = MagicMock(side_effect=AttributeError("engine contract break"))
        registry.register("default", engine)
        registry.register_async_engine("default", _fake_async_engine(DuckDBDialect()))

        with pytest.raises(AttributeError, match="engine contract break"):
            registry.reset()

        assert registry._engines == {}
        assert registry._async_engines == {}

    def test_reset_actually_tears_down_a_real_async_pool(self, async_duckdb_engine: Any) -> None:
        """reset() empties a real async engine's pooled connections, not just the dict."""
        inner_pool = async_duckdb_engine._pool._pool
        # Prime the pool so there is observable state to tear down: check a
        # connection out through the inner sync pool and return it.
        conn = inner_pool.connect()
        conn.close()
        assert inner_pool.checkedin() == 1

        registry.register_async_engine("default", async_duckdb_engine)
        registry.reset()

        assert inner_pool.checkedin() == 0


class _SlowDict(dict[str, Any]):
    """
    A registry store that yields the GIL between a membership check and the write after it.

    Without a pause, CPython rarely switches threads inside ``if name in store: ...;
    store[name] = engine``, so an unlocked registry would pass a concurrency test by luck.
    Sleeping in ``__contains__`` and while iterating values opens the window every time, which
    is what makes these tests fail against an unlocked registry rather than only sometimes.
    """

    @override
    def __contains__(self, key: object) -> bool:
        found = super().__contains__(key)
        time.sleep(0.001)
        return found

    @override
    def values(self) -> Any:
        for value in super().values():
            time.sleep(0.001)
            yield value


class TestRegistryUnderConcurrency:
    """Registry mutations are serialised, so threads cannot interleave a check and a write."""

    def test_one_of_many_concurrent_registrations_of_a_name_wins(self) -> None:
        """Every thread but one gets ``already registered``; none is silently overwritten."""
        with patch.object(registry, "_engines", _SlowDict()):
            engines = [_fake_engine(SnowflakeDialect()) for _ in range(8)]
            errors: list[BaseException] = []
            barrier = threading.Barrier(len(engines))

            def attempt(engine: Any) -> None:
                barrier.wait()
                try:
                    registry.register("shared", engine)
                except ValueError as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=attempt, args=(e,)) for e in engines]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            assert len(errors) == len(engines) - 1
            assert registry.get_engine("shared") in engines

    def test_reset_while_registering_raises_nothing(self) -> None:
        """``reset()`` iterating the store while another thread registers does not crash."""
        with patch.object(registry, "_engines", _SlowDict()):
            for i in range(20):
                registry.register(f"seed{i}", _fake_engine(SnowflakeDialect()))
            failures: list[BaseException] = []
            stop = threading.Event()

            def keep_registering() -> None:
                n = 0
                while not stop.is_set():
                    registry.register(f"late{n}", _fake_engine(SnowflakeDialect()))
                    n += 1

            def run_reset() -> None:
                try:
                    registry.reset()
                except BaseException as exc:  # noqa: BLE001 - the failure under test
                    failures.append(exc)

            writer = threading.Thread(target=keep_registering)
            writer.start()
            resetter = threading.Thread(target=run_reset)
            resetter.start()
            resetter.join()
            stop.set()
            writer.join()

            assert failures == []


class _VanishingDict(dict[str, Any]):
    """
    A store whose every name is removed between the membership check and the read.

    Stands in for another thread unregistering the name, or calling ``reset()``, at exactly
    the wrong moment: ``in`` says yes, and indexing then finds nothing.
    """

    @override
    def __contains__(self, key: object) -> bool:
        return True

    @override
    def __getitem__(self, key: str) -> Any:
        raise KeyError(key)


@pytest.mark.parametrize(
    ("store", "lookup"), [("_engines", get_engine), ("_async_engines", get_async_engine)]
)
def test_a_name_removed_mid_lookup_raises_the_documented_error(store: str, lookup: Any) -> None:
    """A lookup racing an unregister raises ``SemolinaEngineNotRegisteredError``, not KeyError."""
    from semolina.exceptions import SemolinaEngineNotRegisteredError

    with (
        patch.object(registry, store, _VanishingDict()),
        pytest.raises(SemolinaEngineNotRegisteredError),
    ):
        lookup("wh")
