from __future__ import annotations

from typing import Literal, cast

from sqlalchemy import create_engine, inspect, text

from semigrate.models import (
    ColumnIR,
    ConstraintIR,
    EnumIR,
    ForeignKeyIR,
    SchemaIR,
    TableIR,
)


def inspect_postgresql(dsn: str, *, schemas: list[str] | None = None) -> SchemaIR:
    """Inspect PostgreSQL without ever opening a writable transaction."""
    engine = create_engine(dsn, future=True, pool_pre_ping=True)
    tables: list[TableIR] = []
    enums: list[EnumIR] = []
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            connection.execute(text("SET LOCAL statement_timeout = '30s'"))
            connection.execute(text("SET LOCAL lock_timeout = '2s'"))
            connection.execute(text("SET LOCAL idle_in_transaction_session_timeout = '30s'"))
            settings = connection.execute(
                text(
                    "SELECT current_database(), current_setting('server_version_num'), "
                    "current_setting('server_encoding'), current_setting('lc_collate'), "
                    "current_setting('lc_ctype'), current_setting('TimeZone')"
                )
            ).one()
            inspector = inspect(connection)
            selected_schemas = schemas or [
                schema
                for schema in inspector.get_schema_names()
                if schema not in {"pg_catalog", "information_schema"}
                and not schema.startswith("pg_toast")
            ]
            for schema_name in selected_schemas:
                enum_rows = connection.execute(
                    text(
                        "SELECT t.typname, e.enumlabel FROM pg_type t "
                        "JOIN pg_enum e ON e.enumtypid=t.oid "
                        "JOIN pg_namespace n ON n.oid=t.typnamespace "
                        "WHERE n.nspname=:schema ORDER BY t.typname, e.enumsortorder"
                    ),
                    {"schema": schema_name},
                )
                enum_values: dict[str, list[str]] = {}
                for enum_name, enum_value in enum_rows:
                    enum_values.setdefault(enum_name, []).append(enum_value)
                enums.extend(
                    EnumIR(schema_name=schema_name, name=name, values=values)
                    for name, values in enum_values.items()
                )
                for table_name in inspector.get_table_names(schema=schema_name):
                    raw_columns = inspector.get_columns(table_name, schema=schema_name)
                    columns = [
                        ColumnIR(
                            name=column["name"],
                            data_type=str(column["type"]).lower(),
                            nullable=bool(column.get("nullable", True)),
                            default=column.get("default"),
                            generated=bool(column.get("computed")),
                            identity=bool(column.get("identity")),
                            comment=column.get("comment"),
                            ordinal=index,
                        )
                        for index, column in enumerate(raw_columns)
                    ]
                    constraints: list[ConstraintIR] = []
                    primary = inspector.get_pk_constraint(table_name, schema=schema_name)
                    if primary.get("constrained_columns"):
                        constraints.append(
                            ConstraintIR(
                                name=primary.get("name"),
                                kind="primary_key",
                                columns=primary["constrained_columns"],
                            )
                        )
                    for unique in inspector.get_unique_constraints(table_name, schema=schema_name):
                        constraints.append(
                            ConstraintIR(
                                name=unique.get("name"),
                                kind="unique",
                                columns=unique.get("column_names") or [],
                            )
                        )
                    for check in inspector.get_check_constraints(table_name, schema=schema_name):
                        constraints.append(
                            ConstraintIR(
                                name=check.get("name"),
                                kind="check",
                                expression=check.get("sqltext"),
                            )
                        )
                    foreign_keys = [
                        ForeignKeyIR(
                            name=fk.get("name"),
                            columns=fk.get("constrained_columns") or [],
                            referred_schema=fk.get("referred_schema"),
                            referred_table=fk["referred_table"],
                            referred_columns=fk.get("referred_columns") or [],
                            on_delete=(fk.get("options") or {}).get("ondelete"),
                            on_update=(fk.get("options") or {}).get("onupdate"),
                            deferrable=bool((fk.get("options") or {}).get("deferrable")),
                        )
                        for fk in inspector.get_foreign_keys(table_name, schema=schema_name)
                    ]
                    tables.append(
                        TableIR(
                            schema_name=schema_name,
                            name=table_name,
                            columns=columns,
                            constraints=constraints,
                            foreign_keys=foreign_keys,
                            comment=inspector.get_table_comment(table_name, schema=schema_name).get(
                                "text"
                            ),
                        )
                    )
            transaction.rollback()
        except Exception:
            transaction.rollback()
            raise
    engine.dispose()
    return SchemaIR(
        source_kind="postgresql",
        catalog=settings[0],
        postgres_major=cast(Literal[16, 17, 18], int(str(settings[1])[:2])),
        encoding=settings[2],
        collation=settings[3],
        ctype=settings[4],
        timezone=settings[5],
        tables=tables,
        enums=enums,
    )
