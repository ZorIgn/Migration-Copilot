from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import sqlglot

from semigrate.compiler import CompiledMigration
from semigrate.models import MigrationPlan
from semigrate.sqlsafe import qualified_name, quote_identifier, sql_literal


@dataclass
class SandboxResult:
    passed: bool
    validation_results: list[tuple[str, int]] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)


def syntax_check(compiled: CompiledMigration) -> list[str]:
    errors: list[str] = []
    for name, sql in {
        "migration.sql": compiled.migration_sql,
        "validation.sql": compiled.validation_sql.replace("COMMIT;", ""),
    }.items():
        try:
            sqlglot.parse(sql, read="postgres")
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    return errors


def run_ephemeral_postgres(
    compiled: CompiledMigration,
    *,
    setup_sql: str,
    postgres_major: int,
    plan: MigrationPlan | None = None,
    csv_path: Path | None = None,
) -> SandboxResult:
    """Execute only inside a container created by this function."""
    try:
        import psycopg
        from testcontainers.postgres import PostgresContainer
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Install semigrate[sandbox] to run Docker validation") from exc

    result = SandboxResult(passed=False)
    image = f"postgres:{postgres_major}-alpine"
    with PostgresContainer(image) as container:
        dsn = container.get_connection_url()
        dsn = dsn.replace("postgresql+psycopg2://", "postgresql://")
        dsn = dsn.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(dsn, autocommit=True) as raw_connection:
            connection = cast(Any, raw_connection)
            connection.execute(setup_sql)
            connection.execute(compiled.preflight_sql)
            if compiled.staging_sql and "No staging" not in compiled.staging_sql:
                connection.execute(compiled.staging_sql)
            if plan is not None and plan.source_kind == "csv":
                if csv_path is None:
                    raise ValueError("CSV sandbox runs require csv_path")
                delimiter = sql_literal(str(plan.source_options.get("delimiter", ",")))
                quotechar = sql_literal(str(plan.source_options.get("quotechar", '"')))
                encoding = sql_literal(str(plan.source_options.get("encoding", "utf-8")))
                for entity in plan.entity_maps:
                    columns = [
                        column
                        for column in entity.source_columns
                        if column != "_semigrate_row_number"
                    ]
                    names = ", ".join(quote_identifier(column) for column in columns)
                    table_name = entity.source_table.rpartition(".")[2]
                    table = qualified_name(plan.source_schema, table_name)
                    copy_query = (
                        f"COPY {table} ({names}) FROM STDIN WITH (FORMAT CSV, HEADER TRUE, "
                        f"DELIMITER {delimiter}, QUOTE {quotechar}, ENCODING {encoding})"
                    )
                    with (
                        connection.cursor().copy(copy_query) as copy,
                        csv_path.open("rb") as stream,
                    ):
                        while chunk := stream.read(1024 * 1024):
                            copy.write(chunk)
            connection.execute(compiled.migration_sql)
            validation_sql = compiled.validation_sql.replace("COMMIT;", "")
            statements = [
                statement.strip()
                for statement in sqlglot.transpile(
                    validation_sql, read="postgres", write="postgres", pretty=False
                )
                if statement.strip()
            ]
            for statement in statements:
                cursor = connection.execute(statement)
                if cursor.description:
                    for validation_id, violations in cursor.fetchall():
                        result.validation_results.append((str(validation_id), int(violations)))
            connection.execute("COMMIT")
    failed = [item for item in result.validation_results if item[1] != 0]
    result.passed = not failed
    if failed:
        result.diagnostics.append(f"Validation failures: {failed}")
    return result
