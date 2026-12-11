"""
SQL type to Python annotation mapping for Snowflake, Databricks, and DuckDB.

Converts the type metadata returned by warehouse introspection APIs into
Python annotation strings suitable for use in generated SemanticView code.
Types without clean Python equivalents (GEOGRAPHY, ARRAY, STRUCT, etc.)
return None, which signals the renderer to emit a TODO comment instead.
"""

from __future__ import annotations

__all__ = [
    "snowflake_json_type_to_python",
    "databricks_type_to_python",
    "duckdb_type_to_python",
]


# Snowflake SQL type names → Python annotation strings.
# Keys are uppercase as returned by the Snowflake metadata API.
_SNOWFLAKE_TYPE_MAP: dict[str, str] = {
    # The whole FIXED family annotates decimal.Decimal,
    # scale 0 included. The Snowflake driver returns Decimal128 for every FIXED column
    # while use_high_precision is enabled — its default, which adbc-poolhouse never
    # changes — so a NUMBER(38,0) arrives as a decimal.Decimal, not an int. The scale
    # key is therefore never read.
    "FIXED": "decimal.Decimal",
    # A semi-structured column annotates the semolina.JsonValue union rather than
    # an opaque Any. The renderer adds JsonValue to the generated module's
    # `from semolina import ...` line when any field resolves to it.
    "VARIANT": "JsonValue",
    "TEXT": "str",
    "REAL": "float",
    "BOOLEAN": "bool",
    "DATE": "datetime.date",
    "TIMESTAMP_LTZ": "datetime.datetime",
    "TIMESTAMP_NTZ": "datetime.datetime",
    "TIMESTAMP_TZ": "datetime.datetime",
    "TIME": "datetime.time",
    "BINARY": "bytes",
}

# Databricks type names → Python annotation strings.
# Keys are lowercase as returned by the Databricks metadata API.
_DATABRICKS_TYPE_MAP: dict[str, str] = {
    "string": "str",
    "bigint": "int",
    "int": "int",
    "smallint": "int",
    "tinyint": "int",
    "long": "int",
    "double": "float",
    "float": "float",
    # A warehouse decimal annotates decimal.Decimal on all three backends. Databricks was carved out
    # while the Foundry ADBC driver returned every decimal as an Arrow string (measured 2026-08-16
    # on v0.1.2 and v0.1.3). The carve-out ended with driver v0.2.0: adbc-drivers/databricks#686
    # sets useArrowNativeDecimal=true by default, so a decimal arrives as decimal128 and pyarrow
    # converts it to decimal.Decimal. Drivers <= 0.1.3 still return strings, which makes 0.2.0 the
    # minimum supported version. A caller who sets useArrowNativeDecimal=false gets strings again,
    # and this annotation will then be wrong for that connection.
    "decimal": "decimal.Decimal",
    "boolean": "bool",
    "date": "datetime.date",
    "timestamp": "datetime.datetime",
    "timestamp_ntz": "datetime.datetime",
    "binary": "bytes",
    # See the VARIANT entry in _SNOWFLAKE_TYPE_MAP above. Kept as JsonValue rather
    # than narrowed to str, because the measured value is a *member* of the union rather than
    # a contradiction of it: a VARIANT arrived as the string '{"k":1,...}', and JsonValue
    # admits str. It is wider than what this driver delivers, deliberately, since the union
    # holds whether a VARIANT arrives as raw JSON text or parsed.
    "variant": "JsonValue",
    # Both of Databricks' interval families arrive as strings, measured 2026-08-16 on a live
    # workspace: INTERVAL DAY TO SECOND as '3 04:05:06.789000000', INTERVAL YEAR TO MONTH as
    # '2-6'.
    #
    # The year-month family maps too. A month has no fixed length, so no stdlib duration type
    # could describe one, but that is not what the question depends on: no duration ever
    # arrives to be described.
    #
    # Interval-as-string is the wire format, not this driver's choice: TSparkArrowTypes carries
    # timestampAsArrow, decimalAsArrow, complexTypesAsArrow and nullTypeAsArrow and has no
    # interval member at all, and databricks-sql-connector returns the same string.
    #
    # `start_unit` and `end_unit` are never read — the lookup is on `name` alone, so no
    # catalogue-supplied unit string can reach a generated annotation.
    "interval": "str",
}


def snowflake_json_type_to_python(type_json: dict[str, object]) -> str | None:
    """
    Map a Snowflake JSON type descriptor to a Python annotation string.

    Snowflake's metadata API returns type information as JSON objects with at
    minimum a ``type`` key. FIXED (integer/decimal) types also carry a ``scale``
    key, which this function ignores: every FIXED column arrives as a
    ``decimal.Decimal``, so the declared scale does not change the annotation.

    Args:
        type_json: Type descriptor dict from the Snowflake metadata API.
            Must contain a ``type`` key. Any other key it carries — including
            ``scale`` — is not read.

    Returns:
        Python annotation string (e.g., ``'int'``, ``'str'``,
        ``'datetime.datetime'``), or ``None`` if the type has no clean
        Python equivalent (ARRAY, OBJECT, GEOGRAPHY, GEOMETRY, or any
        unknown type name). ``None`` signals the renderer to emit a
        TODO comment in the generated output.

    Example:
        .. code-block:: python

            from semolina.codegen.type_map import (
                snowflake_json_type_to_python,
            )

            snowflake_json_type_to_python({"type": "TEXT"})
            # 'str'
            snowflake_json_type_to_python({"type": "FIXED", "scale": 0})
            # 'decimal.Decimal'
            snowflake_json_type_to_python({"type": "FIXED", "scale": 2})
            # 'decimal.Decimal'
            snowflake_json_type_to_python({"type": "ARRAY"})
            # None
    """
    raw_type = type_json.get("type")
    if not isinstance(raw_type, str):
        return None

    type_name = raw_type.upper()
    return _SNOWFLAKE_TYPE_MAP.get(type_name)


def databricks_type_to_python(type_obj: dict[str, object]) -> str | None:
    """
    Map a Databricks type descriptor to a Python annotation string.

    Databricks' metadata API returns type information as objects with a ``name``
    key containing the type name in lowercase. Only ``name`` is read: no type this
    function maps needs the descriptor's other keys, so no catalogue-supplied string
    beyond the closed set of names in :data:`_DATABRICKS_TYPE_MAP` can influence the
    answer. That holds for an ``interval``'s ``start_unit``/``end_unit`` and for a
    ``decimal``'s ``precision``/``scale`` alike — both are ignored, and both types
    resolve on ``name`` alone.

    One entry is Databricks-specific and is annotated from what the Foundry ADBC driver
    actually returns rather than from what the column declares: ``interval`` arrives as an
    Arrow string, measured against a live workspace on 2026-08-16. ``decimal`` maps to
    ``decimal.Decimal`` as on the other backends, which assumes driver v0.2.0 or later with
    native Arrow decimals left on. The reasoning and its limits are documented at the map
    itself.

    Args:
        type_obj: Type descriptor dict from the Databricks metadata API.
            Must contain a ``name`` key with the lowercase type name.

    Returns:
        Python annotation string (e.g., ``'int'``, ``'str'``,
        ``'datetime.datetime'``), or ``None`` if the type has no clean
        Python equivalent (array, map, struct, or any unknown type name).
        ``None`` signals the renderer to emit a TODO comment in the
        generated output.

    Example:
        .. code-block:: python

            from semolina.codegen.type_map import (
                databricks_type_to_python,
            )

            databricks_type_to_python({"name": "string"})
            # 'str'
            databricks_type_to_python({"name": "bigint"})
            # 'int'
            databricks_type_to_python({"name": "decimal", "precision": 38, "scale": 2})
            # 'decimal.Decimal'
            databricks_type_to_python({"name": "array"})
            # None
    """
    raw_name = type_obj.get("name")
    if not isinstance(raw_name, str):
        return None

    type_name = raw_name.lower()
    return _DATABRICKS_TYPE_MAP.get(type_name)


# DuckDB SQL type names → Python annotation strings.
# Keys are uppercase. DuckDB returns uppercase type names from DESCRIBE SELECT.
_DUCKDB_TYPE_MAP: dict[str, str] = {
    "VARCHAR": "str",
    "INTEGER": "int",
    "BIGINT": "int",
    "SMALLINT": "int",
    "TINYINT": "int",
    # A HUGEINT arrives over Arrow as decimal128(38, 0), so the value is a decimal.Decimal,
    # by the same Decimal policy as every other decimal.
    "HUGEINT": "decimal.Decimal",
    "UBIGINT": "int",
    "UINTEGER": "int",
    "USMALLINT": "int",
    "UTINYINT": "int",
    "DOUBLE": "float",
    "FLOAT": "float",
    "BOOLEAN": "bool",
    "DATE": "datetime.date",
    "TIMESTAMP": "datetime.datetime",
    "TIMESTAMP WITH TIME ZONE": "datetime.datetime",
    "TIMESTAMP_S": "datetime.datetime",
    "TIMESTAMP_MS": "datetime.datetime",
    # This row is environment-dependent, and saying so is the point. A TIMESTAMP_NS
    # value arrives as a pandas.Timestamp when pandas is importable, as a
    # microsecond-truncated datetime.datetime when it is not, and pyarrow raises
    # ValueError when pandas is absent AND the value carries sub-microsecond precision
    # (pyarrow 24.0.0, scalar.pxi:706-725). pandas.Timestamp is a datetime.datetime
    # subclass, so datetime.datetime is a sound over-approximation rather than a clean
    # answer.
    "TIMESTAMP_NS": "datetime.datetime",
    "TIME": "datetime.time",
    "TIME WITH TIME ZONE": "datetime.time",
    "BLOB": "bytes",
    # Known wrong and deliberately left alone. The value is a pyarrow.MonthDayNano, which no
    # stdlib type describes, so replacing this annotation is an open design question rather
    # than something to widen silently.
    "INTERVAL": "datetime.timedelta",
    # These three annotate the measured VALUE, not the semantic type. A DuckDB UUID
    # arrives as a str, a JSON column as its raw unparsed text, and an ENUM as a str from
    # a dictionary-encoded column. Annotating uuid.UUID or a parsed JSON type would
    # recreate the annotation-vs-value defect the Decimal policy exists to end. The warehouse's
    # own spelling survives into generated source as a comment (python_renderer.py's
    # _RAW_TYPE_COMMENT_BASE_TYPES), so no information is lost.
    "UUID": "str",
    "JSON": "str",
    "ENUM": "str",
    # Warehouse decimals annotate as decimal.Decimal on all three backends. The key is the bare base
    # name because the lookup below strips parenthesized parameters, so DECIMAL(10,2) and
    # DECIMAL(38,2) both arrive here as
    # "DECIMAL". This is an annotation change only: pyarrow already converts decimal128
    # to decimal.Decimal, and no value on the read path is coerced.
    "DECIMAL": "decimal.Decimal",
}


def duckdb_type_to_python(type_name: str) -> str | None:
    """
    Map a DuckDB SQL type name to a Python annotation string.

    DuckDB's ``DESCRIBE SELECT`` output returns type names as plain strings
    (e.g., ``'VARCHAR'``, ``'BIGINT'``, ``'TIMESTAMP WITH TIME ZONE'``).
    Parameterized types like ``'DECIMAL(10,2)'`` or ``'VARCHAR(255)'`` have
    their parenthesized suffix stripped before lookup, so ``'VARCHAR(255)'``
    correctly maps to ``'str'``.

    Args:
        type_name: Raw SQL type name from DuckDB ``DESCRIBE SELECT`` output.

    Returns:
        Python annotation string (e.g., ``'int'``, ``'str'``,
        ``'datetime.datetime'``, ``'decimal.Decimal'``), or ``None`` if the
        type has no clean Python equivalent (STRUCT, MAP, LIST, UNION, ARRAY,
        or any unknown type name). ``None`` signals the renderer to emit a
        TODO comment in the generated output.

    Example:
        .. code-block:: python

            from semolina.codegen.type_map import duckdb_type_to_python

            duckdb_type_to_python("VARCHAR")
            # 'str'
            duckdb_type_to_python("BIGINT")
            # 'int'
            duckdb_type_to_python("DECIMAL(10,2)")
            # 'decimal.Decimal'
            duckdb_type_to_python("STRUCT(a INTEGER)")
            # None
    """
    normalized = type_name.strip().upper()

    # DuckDB spells a list type by suffixing its element type with "[]", so a
    # `list(o.order_total)` metric describes as "DECIMAL(10,2)[]". Refuse container
    # types before the parameter strip below: stripping first would leave "DECIMAL"
    # and annotate a list of decimals as a scalar decimal.Decimal, which is exactly
    # the annotation-vs-value defect the Decimal policy exists to end.
    if normalized.endswith("]"):
        return None

    # Strip parenthesized type parameters: "DECIMAL(10,2)" -> "DECIMAL",
    # "VARCHAR(255)" -> "VARCHAR". Space-separated qualifiers like
    # "TIMESTAMP WITH TIME ZONE" are preserved since they contain no parens.
    base = normalized.split("(")[0].strip()
    return _DUCKDB_TYPE_MAP.get(base)
