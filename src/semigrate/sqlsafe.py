from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

import sqlglot
from sqlglot import exp

ALLOWED_FUNCTIONS = {
    "abs",
    "btrim",
    "ceil",
    "coalesce",
    "concat",
    "concat_ws",
    "date_trunc",
    "floor",
    "lower",
    "ltrim",
    "nullif",
    "regexp_match",
    "regexp_replace",
    "replace",
    "round",
    "rtrim",
    "substring",
    "to_date",
    "to_timestamp",
    "trim",
    "trunc",
    "upper",
    "uuid_generate_v5",
}
VOLATILE_FUNCTIONS = {
    "clock_timestamp",
    "gen_random_uuid",
    "nextval",
    "now",
    "random",
    "statement_timestamp",
    "timeofday",
    "transaction_timestamp",
    "uuid_generate_v1",
    "uuid_generate_v4",
}


def quote_identifier(value: str) -> str:
    if "\x00" in value:
        raise ValueError("NUL is not allowed in PostgreSQL identifiers")
    return '"' + value.replace('"', '""') + '"'


def qualified_name(schema_name: str, table_name: str) -> str:
    return f"{quote_identifier(schema_name)}.{quote_identifier(table_name)}"


def sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int | float | Decimal):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def validate_scalar_expression(expression: str, *, allowed_columns: set[str]) -> str:
    if ";" in expression or "--" in expression or "/*" in expression:
        raise ValueError("Comments and statement separators are forbidden")
    parsed = sqlglot.parse_one(expression, read="postgres")
    forbidden_nodes = (
        exp.Select,
        exp.Subquery,
        exp.Insert,
        exp.Update,
        exp.Delete,
        exp.Create,
        exp.Drop,
        exp.Command,
    )
    if any(parsed.find(node) is not None for node in forbidden_nodes):
        raise ValueError("Only a scalar PostgreSQL expression is allowed")
    for column in parsed.find_all(exp.Column):
        if column.name not in allowed_columns:
            raise ValueError(f"Expression references undeclared column {column.name}")
    for function in parsed.find_all(exp.Func):
        name = function.sql_name().lower()
        if name in VOLATILE_FUNCTIONS or name not in ALLOWED_FUNCTIONS:
            raise ValueError(f"Function {name} is not in the deterministic allowlist")
    rendered = parsed.sql(dialect="postgres", identify=True)
    if re.search(r"\b(select|insert|update|delete|create|drop|alter)\b", rendered, re.I):
        raise ValueError("Statement-level SQL is forbidden")
    return rendered

