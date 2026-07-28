from __future__ import annotations

import re
from pathlib import Path
from typing import Literal, cast

from semigrate.canonical import sha256_file
from semigrate.models import (
    BlockedObject,
    ColumnIR,
    ConstraintIR,
    EnumIR,
    ForeignKeyIR,
    SchemaIR,
    TableIR,
)

IDENTIFIER = r'(?:"(?:[^"]|"")*"|[A-Za-z_][A-Za-z0-9_$]*)'
QUALIFIED = rf"({IDENTIFIER})(?:\s*\.\s*({IDENTIFIER}))?"
TYPE_TERMINATORS = (
    r"\s+(?:NOT\s+NULL|NULL|DEFAULT|PRIMARY\s+KEY|UNIQUE|REFERENCES|CHECK|"
    r"GENERATED|CONSTRAINT|COLLATE)\b"
)


def _unquote(value: str) -> str:
    value = value.strip()
    if value.startswith('"') and value.endswith('"'):
        return value[1:-1].replace('""', '"')
    return value.lower()


def _split_qualified(first: str, second: str | None) -> tuple[str, str]:
    if second is None:
        return "public", _unquote(first)
    return _unquote(first), _unquote(second)


def _split_top_level(body: str) -> list[str]:
    parts: list[str] = []
    start = 0
    depth = 0
    quote: str | None = None
    index = 0
    while index < len(body):
        char = body[index]
        if quote:
            if char == quote:
                if index + 1 < len(body) and body[index + 1] == quote:
                    index += 1
                else:
                    quote = None
        elif char in {"'", '"'}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(body[start:index].strip())
            start = index + 1
        index += 1
    tail = body[start:].strip()
    if tail:
        parts.append(tail)
    return parts


def _extract_balanced_parentheses(text: str, open_index: int) -> tuple[str, int]:
    depth = 0
    quote: str | None = None
    index = open_index
    while index < len(text):
        char = text[index]
        if quote:
            if char == quote:
                if index + 1 < len(text) and text[index + 1] == quote:
                    index += 1
                else:
                    quote = None
        elif char in {"'", '"'}:
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[open_index + 1 : index], index
        index += 1
    raise ValueError("Unbalanced parentheses in CREATE TABLE")


def _column_names(raw: str) -> list[str]:
    return [_unquote(item.strip()) for item in _split_top_level(raw)]


def _parse_table_constraint(raw: str) -> tuple[ConstraintIR | None, ForeignKeyIR | None]:
    text = raw.strip()
    constraint_name: str | None = None
    named = re.match(rf"CONSTRAINT\s+({IDENTIFIER})\s+(.*)$", text, re.I | re.S)
    if named:
        constraint_name = _unquote(named.group(1))
        text = named.group(2).strip()

    primary = re.match(r"PRIMARY\s+KEY\s*\((.*)\)", text, re.I | re.S)
    if primary:
        return (
            ConstraintIR(
                name=constraint_name,
                kind="primary_key",
                columns=_column_names(primary.group(1)),
            ),
            None,
        )
    unique = re.match(r"UNIQUE\s*\((.*)\)", text, re.I | re.S)
    if unique:
        return (
            ConstraintIR(
                name=constraint_name, kind="unique", columns=_column_names(unique.group(1))
            ),
            None,
        )
    check = re.match(r"CHECK\s*\((.*)\)", text, re.I | re.S)
    if check:
        return (
            ConstraintIR(name=constraint_name, kind="check", expression=check.group(1).strip()),
            None,
        )
    foreign = re.match(
        rf"FOREIGN\s+KEY\s*\((.*?)\)\s+REFERENCES\s+{QUALIFIED}\s*\((.*?)\)"
        r"(?:\s+ON\s+DELETE\s+(\w+))?(?:\s+ON\s+UPDATE\s+(\w+))?",
        text,
        re.I | re.S,
    )
    if foreign:
        referred_schema, referred_table = _split_qualified(foreign.group(2), foreign.group(3))
        return (
            None,
            ForeignKeyIR(
                name=constraint_name,
                columns=_column_names(foreign.group(1)),
                referred_schema=referred_schema,
                referred_table=referred_table,
                referred_columns=_column_names(foreign.group(4)),
                on_delete=foreign.group(5).upper() if foreign.group(5) else None,
                on_update=foreign.group(6).upper() if foreign.group(6) else None,
                deferrable="DEFERRABLE" in text.upper(),
            ),
        )
    return None, None


def _parse_column(
    raw: str, ordinal: int
) -> tuple[ColumnIR, list[ConstraintIR], ForeignKeyIR | None]:
    match = re.match(rf"({IDENTIFIER})\s+(.+)$", raw.strip(), re.S)
    if not match:
        raise ValueError(f"Cannot parse column definition: {raw}")
    name = _unquote(match.group(1))
    remainder = match.group(2).strip()
    terminator = re.search(TYPE_TERMINATORS, remainder, re.I)
    type_end = terminator.start() if terminator else len(remainder)
    data_type = re.sub(r"\s+", " ", remainder[:type_end].strip()).lower()
    clauses = remainder[type_end:]
    nullable = not bool(re.search(r"\bNOT\s+NULL\b", clauses, re.I))
    identity = bool(re.search(r"\bGENERATED\s+.+?\s+AS\s+IDENTITY\b", clauses, re.I))
    generated = bool(re.search(r"\bGENERATED\s+ALWAYS\s+AS\s*\(", clauses, re.I))
    default_match = re.search(
        r"\bDEFAULT\s+(.+?)(?=\s+(?:NOT\s+NULL|NULL|PRIMARY\s+KEY|UNIQUE|REFERENCES|"
        r"CHECK|GENERATED|CONSTRAINT|COLLATE)\b|$)",
        clauses,
        re.I | re.S,
    )
    default = default_match.group(1).strip() if default_match else None
    constraints: list[ConstraintIR] = []
    if re.search(r"\bPRIMARY\s+KEY\b", clauses, re.I):
        constraints.append(ConstraintIR(kind="primary_key", columns=[name]))
        nullable = False
    if re.search(r"\bUNIQUE\b", clauses, re.I):
        constraints.append(ConstraintIR(kind="unique", columns=[name]))
    foreign_key: ForeignKeyIR | None = None
    reference = re.search(
        rf"\bREFERENCES\s+{QUALIFIED}\s*\((.*?)\)"
        r"(?:\s+ON\s+DELETE\s+(\w+))?(?:\s+ON\s+UPDATE\s+(\w+))?",
        clauses,
        re.I | re.S,
    )
    if reference:
        referred_schema, referred_table = _split_qualified(
            reference.group(1), reference.group(2)
        )
        foreign_key = ForeignKeyIR(
            columns=[name],
            referred_schema=referred_schema,
            referred_table=referred_table,
            referred_columns=_column_names(reference.group(3)),
            on_delete=reference.group(4).upper() if reference.group(4) else None,
            on_update=reference.group(5).upper() if reference.group(5) else None,
            deferrable="DEFERRABLE" in clauses.upper(),
        )
    return (
        ColumnIR(
            name=name,
            data_type=data_type,
            nullable=nullable,
            default=default,
            generated=generated,
            identity=identity,
            ordinal=ordinal,
        ),
        constraints,
        foreign_key,
    )


def inspect_ddl(path: Path, *, postgres_major: int) -> SchemaIR:
    if postgres_major not in {16, 17, 18}:
        raise ValueError("PostgreSQL major must be 16, 17, or 18")
    text = path.read_text(encoding="utf-8-sig")
    tables: list[TableIR] = []
    enums: list[EnumIR] = []
    blocked: list[BlockedObject] = []

    enum_pattern = re.compile(
        rf"CREATE\s+TYPE\s+{QUALIFIED}\s+AS\s+ENUM\s*\((.*?)\)\s*;",
        re.I | re.S,
    )
    for match in enum_pattern.finditer(text):
        schema_name, enum_name = _split_qualified(match.group(1), match.group(2))
        values = [
            item.strip()[1:-1].replace("''", "'")
            for item in _split_top_level(match.group(3))
            if item.strip().startswith("'")
        ]
        enums.append(EnumIR(schema_name=schema_name, name=enum_name, values=values))

    table_pattern = re.compile(rf"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?{QUALIFIED}\s*\(", re.I)
    for match in table_pattern.finditer(text):
        schema_name, table_name = _split_qualified(match.group(1), match.group(2))
        open_index = match.end() - 1
        body, close_index = _extract_balanced_parentheses(text, open_index)
        semicolon = text.find(";", close_index)
        suffix = text[close_index + 1 : semicolon if semicolon >= 0 else len(text)]
        if re.search(r"\bPARTITION\s+BY\b", suffix, re.I):
            blocked.append(
                BlockedObject(
                    object_type="partitioned_table",
                    object_name=f"{schema_name}.{table_name}",
                    reason_code="DDL_PARTITION_UNSUPPORTED",
                    detail="Partitioned tables are outside the v1 support matrix.",
                )
            )
            continue
        columns: list[ColumnIR] = []
        constraints: list[ConstraintIR] = []
        foreign_keys: list[ForeignKeyIR] = []
        for item in _split_top_level(body):
            upper = item.lstrip().upper()
            if upper.startswith(("CONSTRAINT ", "PRIMARY KEY", "UNIQUE", "CHECK", "FOREIGN KEY")):
                constraint, foreign_key = _parse_table_constraint(item)
                if constraint:
                    constraints.append(constraint)
                if foreign_key:
                    foreign_keys.append(foreign_key)
                if not constraint and not foreign_key:
                    blocked.append(
                        BlockedObject(
                            object_type="table_constraint",
                            object_name=f"{schema_name}.{table_name}",
                            reason_code="DDL_CONSTRAINT_UNSUPPORTED",
                            detail=item[:200],
                        )
                    )
                continue
            column, inline_constraints, inline_foreign_key = _parse_column(
                item, len(columns)
            )
            columns.append(column)
            constraints.extend(inline_constraints)
            if inline_foreign_key:
                foreign_keys.append(inline_foreign_key)
        tables.append(
            TableIR(
                schema_name=schema_name,
                name=table_name,
                columns=columns,
                constraints=constraints,
                foreign_keys=foreign_keys,
            )
        )

    table_by_name = {
        (table.schema_name, table.name): table for table in tables
    }
    index_pattern = re.compile(
        rf"CREATE\s+(UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?"
        rf"({IDENTIFIER})\s+ON\s+{QUALIFIED}"
        r"(?:\s+USING\s+\w+)?\s*\((.*?)\)\s*;",
        re.I | re.S,
    )
    for match in index_pattern.finditer(text):
        schema_name, table_name = _split_qualified(match.group(3), match.group(4))
        table = table_by_name.get((schema_name, table_name))
        if table is None:
            blocked.append(
                BlockedObject(
                    object_type="index",
                    object_name=_unquote(match.group(2)),
                    reason_code="DDL_INDEX_TARGET_UNKNOWN",
                    detail=f"Index target {schema_name}.{table_name} was not parsed.",
                )
            )
            continue
        body = match.group(5).strip()
        raw_items = _split_top_level(body)
        simple_columns = all(re.fullmatch(IDENTIFIER, item.strip()) for item in raw_items)
        table.constraints.append(
            ConstraintIR(
                name=_unquote(match.group(2)),
                kind="unique" if match.group(1) else "index",
                columns=_column_names(body) if simple_columns else [],
                expression=None if simple_columns else body,
            )
        )

    unsupported = {
        "view": r"CREATE\s+(?:OR\s+REPLACE\s+)?VIEW\s+([^\s(]+)",
        "materialized_view": r"CREATE\s+MATERIALIZED\s+VIEW\s+([^\s(]+)",
        "function": r"CREATE\s+(?:OR\s+REPLACE\s+)?FUNCTION\s+([^\s(]+)",
        "procedure": r"CREATE\s+(?:OR\s+REPLACE\s+)?PROCEDURE\s+([^\s(]+)",
        "trigger": r"CREATE\s+TRIGGER\s+([^\s(]+)",
        "extension": r"CREATE\s+EXTENSION\s+(?:IF\s+NOT\s+EXISTS\s+)?([^\s;]+)",
        "domain": r"CREATE\s+DOMAIN\s+([^\s]+)",
        "composite_type": r"CREATE\s+TYPE\s+([^\s]+)\s+AS\s*\(",
        "range_type": r"CREATE\s+TYPE\s+([^\s]+)\s+AS\s+RANGE\b",
        "collation": r"CREATE\s+COLLATION\s+([^\s;]+)",
        "alter_table": r"ALTER\s+TABLE\s+(?:ONLY\s+)?([^\s;]+)",
    }
    for object_type, pattern in unsupported.items():
        for match in re.finditer(pattern, text, re.I):
            blocked.append(
                BlockedObject(
                    object_type=object_type,
                    object_name=match.group(1),
                    reason_code=f"DDL_{object_type.upper()}_UNSUPPORTED",
                    detail=f"{object_type.replace('_', ' ').title()} is outside v1 scope.",
                )
            )

    if not tables:
        raise ValueError(f"No supported CREATE TABLE statements found in {path}")
    return SchemaIR(
        source_kind="ddl",
        postgres_major=cast(Literal[16, 17, 18], postgres_major),
        tables=tables,
        enums=enums,
        blocked_objects=blocked,
        input_fingerprint=sha256_file(path),
    )
