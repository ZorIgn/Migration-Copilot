from __future__ import annotations

from typing import Literal, cast

from sqlalchemy import create_engine, inspect, text

from semigrate.models import (
    BlockedObject,
    ColumnIR,
    ConstraintIR,
    EnumIR,
    ForeignKeyIR,
    SchemaIR,
    TableIR,
)


def inspect_postgresql(dsn: str, *, schemas: list[str] | None = None) -> SchemaIR:
    """Inspect PostgreSQL without ever opening a writable transaction."""
    sqlalchemy_dsn = (
        dsn.replace("postgresql://", "postgresql+psycopg://", 1)
        if dsn.startswith("postgresql://")
        else dsn
    )
    engine = create_engine(sqlalchemy_dsn, future=True, pool_pre_ping=True)
    tables: list[TableIR] = []
    enums: list[EnumIR] = []
    blocked: list[BlockedObject] = []
    warnings: list[str] = []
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
                    "pg_encoding_to_char(encoding), datcollate, datctype, "
                    "current_setting('TimeZone') FROM pg_database "
                    "WHERE datname = current_database()"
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
                    for index in inspector.get_indexes(table_name, schema=schema_name):
                        if index.get("duplicates_constraint"):
                            continue
                        constraints.append(
                            ConstraintIR(
                                name=index.get("name"),
                                kind="unique" if index.get("unique") else "index",
                                columns=[
                                    name
                                    for name in (index.get("column_names") or [])
                                    if name is not None
                                ],
                                expression=(
                                    str(index.get("expressions"))
                                    if index.get("expressions")
                                    else None
                                ),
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
                unsupported_rows = connection.execute(
                    text(
                        """
                        SELECT object_type, object_name, reason_code, detail FROM (
                          SELECT 'partitioned_table' object_type,
                            format('%I.%I', n.nspname, c.relname) object_name,
                            'PG_PARTITION_UNSUPPORTED' reason_code,
                            'Partitioned tables are outside the v1 support matrix.' detail
                          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                          WHERE c.relkind='p' AND n.nspname=:schema
                          UNION ALL
                          SELECT CASE c.relkind WHEN 'm' THEN 'materialized_view' ELSE 'view' END,
                            format('%I.%I', n.nspname, c.relname), 'PG_VIEW_UNSUPPORTED',
                            'Views and materialized views are outside v1 scope.'
                          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                          WHERE c.relkind IN ('v','m') AND n.nspname=:schema
                          UNION ALL
                          SELECT CASE p.prokind WHEN 'p' THEN 'procedure' ELSE 'function' END,
                            format('%I.%I', n.nspname, p.proname), 'PG_ROUTINE_UNSUPPORTED',
                            'Functions and procedures are outside v1 scope.'
                          FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
                          WHERE n.nspname=:schema
                          UNION ALL
                          SELECT 'trigger', format('%I.%I', n.nspname, t.tgname),
                            'PG_TRIGGER_UNSUPPORTED', 'User triggers are outside v1 scope.'
                          FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
                          JOIN pg_namespace n ON n.oid=c.relnamespace
                          WHERE n.nspname=:schema AND NOT t.tgisinternal
                          UNION ALL
                          SELECT 'domain', format('%I.%I', n.nspname, t.typname),
                            'PG_DOMAIN_UNSUPPORTED', 'Domains are outside v1 scope.'
                          FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
                          WHERE n.nspname=:schema AND t.typtype='d'
                          UNION ALL
                          SELECT 'composite_type', format('%I.%I', n.nspname, c.relname),
                            'PG_COMPOSITE_UNSUPPORTED', 'Composite types are outside v1 scope.'
                          FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                          WHERE n.nspname=:schema AND c.relkind='c'
                          UNION ALL
                          SELECT 'range_type', format('%I.%I', n.nspname, t.typname),
                            'PG_RANGE_UNSUPPORTED', 'Range types are outside v1 scope.'
                          FROM pg_range r JOIN pg_type t ON t.oid=r.rngtypid
                          JOIN pg_namespace n ON n.oid=t.typnamespace
                          WHERE n.nspname=:schema
                        ) unsupported
                        """
                    ),
                    {"schema": schema_name},
                )
                blocked.extend(
                    BlockedObject(
                        object_type=row[0],
                        object_name=row[1],
                        reason_code=row[2],
                        detail=row[3],
                    )
                    for row in unsupported_rows
                )
                privileges = connection.execute(
                    text(
                        "SELECT has_schema_privilege(current_user, :schema, 'CREATE'), "
                        "coalesce(bool_or(has_table_privilege(current_user, "
                        "format('%I.%I', schemaname, tablename), "
                        "'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')), false) "
                        "FROM pg_tables WHERE schemaname=:schema"
                    ),
                    {"schema": schema_name},
                ).one()
                if privileges[0] or privileges[1]:
                    warnings.append(
                        f"Connection has write-capable privileges in schema {schema_name}; "
                        "inspection still ran in a REPEATABLE READ READ ONLY transaction."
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
        blocked_objects=blocked,
        inspection_warnings=warnings,
    )
