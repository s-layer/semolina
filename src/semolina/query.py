"""
Immutable query builder for semantic views.

Provides fluent method chaining for constructing queries with metrics,
dimensions, filters, ordering, and limits. Each method returns a new
frozen Query instance, guaranteeing immutability.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from .dialect import Dialect
from .exceptions import SemolinaEngineNotRegisteredError
from .fields import Dimension, Fact, Field, Metric, OrderTerm
from .filters import Predicate

if TYPE_CHECKING:
    from collections.abc import Callable

    from .acursor import AsyncSemolinaCursor
    from .cursor import SemolinaCursor
    from .engines.base import _EngineBase
    from .engines.sql import SQLDialect

__all__ = [
    "Query",
]


def _term_key(term: Field[Any] | OrderTerm) -> object:
    """
    Return a hashable key identifying a selected field or order term.

    A bare :class:`Field` is keyed by identity, because ``Field.__eq__`` is the filter DSL's
    operator rather than a comparison. An :class:`OrderTerm` hashes itself correctly and is
    used as-is.

    Args:
        term: A Field or OrderTerm from one of the query's tuples.

    Returns:
        A key usable in a hash.
    """
    return term if isinstance(term, OrderTerm) else id(term)


def _refuse_repeats(selected: tuple[Field[Any], ...], adding: tuple[Field[Any], ...]) -> None:
    """
    Refuse a field that is already selected, or that appears twice in one call.

    Both copies would come back under one column name, and a :class:`~semolina.results.Row`
    keyed by column name can hold only one of them. Compared by identity, for the reason
    :func:`_same_terms` gives.

    Args:
        selected: The fields the query already selects.
        adding: The fields being added.

    Raises:
        ValueError: If a field in ``adding`` is in ``selected`` or earlier in ``adding``.
    """
    seen = {id(f) for f in selected}
    for f in adding:
        if id(f) in seen:
            raise ValueError(
                f"{f.name!r} is selected twice. Each field can appear once in a query, "
                f"because its values come back under a single column name."
            )
        seen.add(id(f))


def _same_terms(
    left: tuple[Field[Any] | OrderTerm, ...],
    right: tuple[Field[Any] | OrderTerm, ...],
) -> bool:
    """
    Compare two tuples of selected fields or order terms.

    Fields are compared with ``is`` rather than ``==``: tuple comparison falls through to
    ``Field.__eq__`` for any pair that is not already the same object, and that returns a
    truthy predicate, which would report every such tuple as equal.

    Args:
        left: One query's tuple.
        right: The other query's tuple.

    Returns:
        True when the tuples hold the same terms in the same order.
    """
    if len(left) != len(right):
        return False
    return all(
        a == b if isinstance(a, OrderTerm) and isinstance(b, OrderTerm) else a is b
        for a, b in zip(left, right, strict=True)
    )


@dataclass(frozen=True, repr=False, eq=False)
class Query:
    """
    Immutable query builder for semantic views.

    Each method returns a new Query instance, preserving immutability.
    Build queries using fluent method chaining. Typically created via
    Model.query(), not directly via Query().

    Use .where() for filtering with natural Python comparison operators:
        Users.country == 'US', Users.revenue > 1000, etc.

    Execution:
        .execute() returns SemolinaCursor (primary public API)

    Read a query's state through :attr:`selected_metrics`, :attr:`selected_dimensions`,
    :attr:`filters`, :attr:`ordering`, :attr:`limit_value`, :attr:`engine_name` and
    :attr:`model`. The underscore attributes below are private and can change in any
    release. ``to_sql()`` shows the SQL a query compiles to.

    Example:
        .. code-block:: pycon

            >>> (Sales.query()
            ...     .metrics(Sales.revenue)
            ...     .dimensions(Sales.country)
            ...     .limit(100))
            <Query model=Sales metrics=['revenue'] dimensions=['country'] limit=100>

    Attributes:
        _metrics: Tuple of Metric fields for aggregation
        _dimensions: Tuple of Dimension/Fact fields for grouping
        _filters: Predicate tree with filter conditions (ANDed together)
        _order_by_fields: Tuple of Field objects for ordering
        _limit_value: Maximum number of rows to return
        _using: Pool name for lazy resolution (None = 'default')
        _model: Model class this query is bound to (set by Model.query())
    """

    _metrics: tuple[Metric[Any], ...] = field(default_factory=tuple)
    _dimensions: tuple[Dimension[Any] | Fact[Any], ...] = field(default_factory=tuple)
    _filters: Predicate | None = None
    _order_by_fields: tuple[Field[Any] | OrderTerm, ...] = field(default_factory=tuple)
    _limit_value: int | None = None
    _using: str | None = None
    _model: type | None = field(default=None, init=False, repr=False)

    @property
    def selected_metrics(self) -> tuple[Metric[Any], ...]:
        """The metrics ``.metrics()`` selected, in the order they were added."""
        return self._metrics

    @property
    def selected_dimensions(self) -> tuple[Dimension[Any] | Fact[Any], ...]:
        """The dimensions and facts ``.dimensions()`` selected, in the order they were added."""
        return self._dimensions

    @property
    def filters(self) -> Predicate | None:
        """The predicate the ``.where()`` calls built, ANDed together, or ``None``."""
        return self._filters

    @property
    def ordering(self) -> tuple[Field[Any] | OrderTerm, ...]:
        """The ``.order_by()`` terms: a bare field sorts ascending."""
        return self._order_by_fields

    @property
    def limit_value(self) -> int | None:
        """The row limit ``.limit()`` set, or ``None``."""
        return self._limit_value

    @property
    def engine_name(self) -> str | None:
        """The engine name ``.using()`` set, or ``None`` for the ``"default"`` engine."""
        return self._using

    @property
    def model(self) -> type | None:
        """The model class ``Model.query()`` bound this query to, or ``None``."""
        return self._model

    def __repr__(self) -> str:
        """
        Return informative repr showing query state.

        Shows model name, selected metrics/dimensions, filters, ordering,
        limit, and pool binding.
        """
        model_name = self._model.__name__ if self._model else "unbound"
        parts: list[str] = [f"model={model_name}"]
        if self._metrics:
            names = [f.name for f in self._metrics]
            parts.append(f"metrics={names}")
        if self._dimensions:
            names = [f.name for f in self._dimensions]
            parts.append(f"dimensions={names}")
        if self._filters is not None:
            parts.append(f"where={self._filters!r}")
        if self._order_by_fields:
            order_parts: list[str] = []
            for f in self._order_by_fields:
                if isinstance(f, OrderTerm):
                    order_parts.append(repr(f))
                else:
                    order_parts.append(f.name or "?")
            parts.append(f"order_by=[{', '.join(order_parts)}]")
        if self._limit_value is not None:
            parts.append(f"limit={self._limit_value}")
        if self._using is not None:
            parts.append(f"using='{self._using}'")
        return f"<Query {' '.join(parts)}>"

    def __eq__(self, other: object) -> bool:
        """
        Compare structurally, matching selected fields by identity.

        Declared ``eq=False`` on the dataclass and written out here for the reason
        :meth:`semolina.fields.OrderTerm.__eq__` gives: the generated version compared the
        field tuples with ``==``, which falls through to :meth:`Field.__eq__` for any pair
        that is not the same object, gets a truthy ``Exact`` predicate back, and calls two
        queries selecting different metrics equal.

        Filters are compared by value rather than identity: a ``Lookup`` holds the field
        *name* as a string, never a Field, so its dataclass equality is already correct.

        Args:
            other: Object to compare.

        Returns:
            True when both queries would build the same SQL against the same engine.
        """
        if not isinstance(other, Query):
            return NotImplemented
        return (
            _same_terms(self._metrics, other._metrics)
            and _same_terms(self._dimensions, other._dimensions)
            and _same_terms(self._order_by_fields, other._order_by_fields)
            and self._filters == other._filters
            and self._limit_value == other._limit_value
            and self._using == other._using
            and self._model is other._model
        )

    def __hash__(self) -> int:
        """
        Hash the same parts :meth:`__eq__` compares, fields by identity.

        The dataclass was ``frozen=True`` and so hashable before; defining ``__eq__`` would
        otherwise set ``__hash__`` to None and silently make a query unusable as a dict key.

        Returns:
            The hash of this query.

        Raises:
            TypeError: If a filter holds an unhashable value, such as ``in_([[1]])``.
        """
        return hash(
            (
                tuple(_term_key(f) for f in self._metrics),
                tuple(_term_key(f) for f in self._dimensions),
                tuple(_term_key(f) for f in self._order_by_fields),
                self._filters,
                self._limit_value,
                self._using,
                id(self._model),
            )
        )

    def _replace(self, **changes: Any) -> Query:
        """
        Replace fields on a frozen dataclass, preserving _model.

        The _model field has init=False so dataclasses.replace() does not
        carry it forward. This helper propagates it to the new instance.
        """
        new = replace(self, **changes)
        if self._model is not None:
            object.__setattr__(new, "_model", self._model)
        return new

    def metrics(self, *fields: Metric[Any]) -> Query:
        """
        Select metrics for aggregation.

        Args:
            *fields: One or more Metric field references

        Returns:
            New Query instance with metrics added

        Raises:
            TypeError: If any field is not a Metric
            ValueError: If no fields provided
            ValueError: If a field is already selected, or given twice
            TypeError: If field is from a different model

        Example:
            .. code-block:: python

                >>> Sales.query().metrics(Sales.revenue, Sales.cost)
                <Query model=Sales metrics=['revenue', 'cost']>
        """
        if not fields:
            raise ValueError("At least one metric must be provided")

        for f in fields:
            if not isinstance(f, Metric):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise TypeError(
                    f"metrics() requires Metric fields, got {type(f).__name__}. "
                    f"Did you mean .dimensions()?"
                )

            # Validate field ownership if model is set
            if self._model is not None and f.owner != self._model:
                model_name = self._model.__name__
                other_model = f.owner.__name__ if f.owner else "unknown"
                raise TypeError(
                    f"Cannot mix fields from different models in one query. "
                    f"Expected fields from {model_name}, "
                    f"got field '{f.name}' from {other_model}"
                )

        _refuse_repeats(self._metrics, fields)
        return self._replace(_metrics=self._metrics + fields)

    def dimensions(self, *fields: Dimension[Any] | Fact[Any]) -> Query:
        """
        Select dimensions/facts for grouping.

        Accepts both Dimension fields (categorical attributes) and Fact fields
        (raw numeric values that can be used in calculations or grouping).

        Args:
            *fields: One or more Dimension or Fact field references

        Returns:
            New Query instance with dimensions added

        Raises:
            TypeError: If any field is not a Dimension or Fact
            ValueError: If no fields provided
            ValueError: If a field is already selected, or given twice
            TypeError: If field is from a different model

        Example:
            .. code-block:: python

                >>> Sales.query().dimensions(Sales.country, Sales.unit_price)
                <Query model=Sales dimensions=['country', 'unit_price']>
        """
        if not fields:
            raise ValueError("At least one dimension must be provided")

        for f in fields:
            if not isinstance(f, Dimension | Fact):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise TypeError(
                    f"dimensions() requires Dimension or Fact fields, "
                    f"got {type(f).__name__}. "
                    f"Did you mean .metrics()?"
                )

            # Validate field ownership if model is set
            if self._model is not None and f.owner != self._model:
                model_name = self._model.__name__
                other_model = f.owner.__name__ if f.owner else "unknown"
                raise TypeError(
                    f"Cannot mix fields from different models in one query. "
                    f"Expected fields from {model_name}, "
                    f"got field '{f.name}' from {other_model}"
                )

        _refuse_repeats(self._dimensions, fields)
        return self._replace(_dimensions=self._dimensions + fields)

    def where(self, *conditions: Predicate | None) -> Query:
        """
        Add WHERE filter conditions to query.

        Accepts one or more Predicate objects (from field operators like
        ``Sales.country == 'US'``) or None values. Multiple conditions
        are ANDed together. None values are silently ignored, enabling
        the pattern ``query.where(pred if cond else None)``.

        Multiple ``.where()`` calls also AND together:
        ``query.where(a).where(b)`` is equivalent to ``query.where(a, b)``.

        Args:
            *conditions: Predicate objects or None (None values are no-ops)

        Returns:
            New Query with conditions added (or same instance if all None/empty)

        Raises:
            TypeError: If a condition is neither a predicate nor ``None``: a SQL string, a bare
                field, or a ``bool``.

        Example:
            .. code-block:: python

                >>> Sales.query().where(Sales.country == 'US')
                <Query model=Sales where=Exact(field_name='country', value='US')>
        """
        # Filter out None values
        non_none = [c for c in conditions if c is not None]
        for condition in non_none:
            if not isinstance(condition, Predicate):  # pyright: ignore[reportUnnecessaryIsInstance]
                msg = (
                    f"where() takes predicates such as Sales.country == 'US', "
                    f"got {type(condition).__name__}: {condition!r}."
                )
                raise TypeError(msg)

        if not non_none:
            return self

        # Combine all non-None conditions with AND
        combined = non_none[0]
        for cond in non_none[1:]:
            combined = combined & cond

        # Combine with existing filters using AND
        new_filter = combined if self._filters is None else self._filters & combined
        return self._replace(_filters=new_filter)

    def order_by(self, *fields: Field[Any] | OrderTerm) -> Query:
        """
        Order results by fields.

        Accepts both bare Field instances (default ascending) and OrderTerm instances
        (created via field.asc() or field.desc()) for explicit direction and NULL handling.

        Args:
            *fields: One or more Field or OrderTerm objects for ordering

        Returns:
            New Query instance with order_by fields added

        Raises:
            TypeError: If any field is not a Field or OrderTerm
            ValueError: If no fields provided

        Example:
            .. code-block:: python

                >>> Sales.query().metrics(Sales.revenue).order_by(Sales.revenue)
                <Query model=Sales metrics=['revenue'] order_by=[revenue]>
        """
        if not fields:
            raise ValueError("At least one field must be provided")

        for f in fields:
            if not isinstance(f, Field | OrderTerm):  # pyright: ignore[reportUnnecessaryIsInstance]
                raise TypeError(
                    f"order_by() requires Field or OrderTerm, got {type(f).__name__}. "
                    f"Use field.asc() or field.desc() for direction."
                )

        return self._replace(_order_by_fields=self._order_by_fields + fields)

    def limit(self, n: int) -> Query:
        """
        Limit results to n rows.

        Args:
            n: Maximum number of rows (must be positive)

        Returns:
            New Query instance with limit set

        Raises:
            TypeError: If n is not an int
            ValueError: If n is not a positive integer

        Example:
            .. code-block:: python

                >>> Sales.query().limit(100)
                <Query model=Sales limit=100>
        """
        # bool is a subclass of int, to the type checker too, but `LIMIT True` is not SQL.
        if not isinstance(n, int) or isinstance(n, bool):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(f"limit() requires int, got {type(n).__name__}")

        if n <= 0:
            raise ValueError(f"limit() requires positive integer, got {n}")

        return self._replace(_limit_value=n)

    def using(self, pool_name: str) -> Query:
        """
        Select pool for this query by name.

        Pool is resolved lazily at .execute() time, not during query
        construction. This allows queries to be defined before pools
        are registered.

        Args:
            pool_name: Registered pool name (e.g., 'default', 'warehouse')

        Returns:
            New Query instance with engine name set

        Raises:
            TypeError: If pool_name is not a string

        Example:
            .. code-block:: python

                >>> Sales.query().metrics(Sales.revenue).using('warehouse')
                <Query model=Sales metrics=['revenue'] using='warehouse'>
        """
        if not isinstance(pool_name, str):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise TypeError(
                f"using() requires engine name string, got {type(pool_name).__name__}. "
                f"Register an engine first: semolina.register('name', create_engine(config))"
            )
        return self._replace(_using=pool_name)

    def _validate_for_execution(self) -> None:
        """
        Validate query is ready for execution.

        Called by .execute() and .to_sql(), NOT during construction.
        Allows building queries incrementally without errors.

        Raises:
            ValueError: If query has no metrics or dimensions
        """
        if not self._metrics and not self._dimensions:
            raise ValueError(
                "Query must select at least one metric or dimension. "
                "Use .metrics() or .dimensions() to add fields."
            )

    def to_sql(self, dialect: str | Dialect | SQLDialect | None = None) -> str:
        """
        Generate SQL for this query, for inspection and debugging.

        Renders SQL without connecting to a warehouse. With no ``dialect``, it renders for
        the engine :meth:`using` names, when an engine (sync or async) is registered under
        that name, so the preview matches what :meth:`execute` would send. The synchronous
        engine is checked first, so when one name holds both kinds and their dialects differ,
        the preview shows the synchronous engine's SQL, not what :meth:`aexecute` sends; pass
        ``dialect`` to preview the async one. Otherwise it
        renders for Snowflake (double quotes for identifiers, ``AGG()`` for metrics,
        identifiers folded to upper case), so a preview never fails because the engine is
        not set up yet. Pass a ``dialect`` to preview another backend's SQL, or pass a
        :class:`~semolina.engines.sql.SQLDialect` instance, such as a custom dialect of your
        own, to preview its SQL without registering an engine for it.

        Args:
            dialect: Dialect string, :class:`~semolina.dialect.Dialect` enum value, or
                :class:`~semolina.engines.sql.SQLDialect` instance. When omitted, the
                dialect of the engine :meth:`using` names, or Snowflake.

        Returns:
            SQL string for the selected dialect.

        Raises:
            ValueError: If query is not valid for execution, or a filter value is one the
                dialect writes no literal for (a time with a time zone, say).
            NotImplementedError: If a filter value's type has no literal in the dialect,
                such as ``bytes`` or a ``timedelta`` on Snowflake. Execution binds those
                values, so the query can still run; only the preview fails.

        Example:
            .. code-block:: python

                >>> sql = Query().metrics(Sales.revenue).dimensions(Sales.country).to_sql()
                >>> "SALES_VIEW" in sql  # Snowflake folds identifiers to upper case
                True
        """
        self._validate_for_execution()
        from .dialect import resolve_dialect
        from .engines.sql import SQLDialect

        if isinstance(dialect, SQLDialect):
            sql_dialect = dialect
        elif dialect is not None:
            sql_dialect = resolve_dialect(dialect)
        else:
            sql_dialect = self._using_engines_dialect() or resolve_dialect(Dialect.SNOWFLAKE)
        return sql_dialect.create_builder().build_select(self)

    def _using_engines_dialect(self) -> SQLDialect | None:
        """
        Return the dialect of the engine :meth:`using` names, if one is registered.

        Looks in the synchronous registry, then the async one. Without :meth:`using` there is
        nothing to look up: the ``default`` engine is deliberately not consulted.

        Returns:
            The registered engine's own dialect instance, or None.
        """
        if self._using is None:
            return None
        from .registry import get_async_engine, get_engine

        # Both engine kinds carry ``dialect`` on their shared base, so one loop serves both.
        lookups: tuple[Callable[[str], _EngineBase], ...] = (get_engine, get_async_engine)
        for lookup in lookups:
            try:
                return lookup(self._using).dialect
            except SemolinaEngineNotRegisteredError:
                continue
        return None

    def execute(self) -> SemolinaCursor:
        """
        Execute query and return a cursor for result access.

        Looks up the registered Engine (see :func:`semolina.registry.register`) and runs
        the query through its owned ADBC pool via ``Engine.execute``.

        Returns:
            SemolinaCursor wrapping the underlying DBAPI cursor. Use
            ``cursor.fetchall_rows()`` for Row objects or ``cursor.fetchall()``
            for raw tuples.

        Raises:
            ValueError: If query has no metrics or dimensions
            ValueError: If no engine is registered with the requested name
            Exception: If query execution fails (warehouse connection, SQL error, etc.)

        Example:
            .. code-block:: python

                with (
                    Sales.query()
                    .metrics(Sales.revenue)
                    .dimensions(Sales.country)
                    .execute()
                ) as cursor:
                    rows = cursor.fetchall_rows()
        """
        from .registry import get_engine

        self._validate_for_execution()

        engine = get_engine(self._using)
        return engine.execute(self)

    async def aexecute(self) -> AsyncSemolinaCursor:
        """
        Execute query on an async engine and return an open cursor.

        The async twin of :meth:`execute`. Looks up the registered AsyncEngine
        (see :func:`semolina.registry.register_async_engine`) and runs the query through
        its owned async ADBC pool via ``AsyncEngine.aexecute``, awaiting rather
        than blocking the event loop.

        Because the synchronous and async registries are separate stores,
        :meth:`using` resolves against the async registry here and against the
        synchronous one in :meth:`execute`. The same name may therefore
        legitimately hold an engine of each kind, and neither lookup falls back
        to the other's store.

        The returned cursor is already open, so the call site reads
        ``async with await (...).aexecute() as cursor:``. Closing it is what
        returns the connection to the pool.

        Returns:
            AsyncSemolinaCursor wrapping the underlying async ADBC cursor. Use
            ``await cursor.fetchall_rows()`` for Row objects, ``async for row in
            cursor`` to stream them, or ``await cursor.fetchall()`` for raw
            tuples.

        Raises:
            ValueError: If query has no metrics or dimensions. Raised before any
                connection is checked out, so an invalid query never consumes a
                pool slot.
            ValueError: If no async engine is registered with the requested name
            Exception: If query execution fails (warehouse connection, SQL error, etc.)

        Example:
            .. code-block:: python

                async with await (
                    Sales.query()
                    .metrics(Sales.revenue)
                    .dimensions(Sales.country)
                    .aexecute()
                ) as cursor:
                    rows = await cursor.fetchall_rows()
        """
        from .registry import get_async_engine

        self._validate_for_execution()

        engine = get_async_engine(self._using)
        return await engine.aexecute(self)


_Query = Query
"""The name ``Query`` had before 0.7.0, kept for one release."""
