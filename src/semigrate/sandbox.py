from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import sqlglot

from semigrate.canonical import sha256_file
from semigrate.compiler import CompiledMigration
from semigrate.models import MigrationPlan
from semigrate.sqlsafe import qualified_name, quote_identifier, sql_literal


@dataclass
class SandboxResult:
    passed: bool
    rollback_verified: bool = False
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
        from testcontainers.community.postgres import PostgresContainer
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Install semigrate[sandbox] to run Docker validation") from exc

    result = SandboxResult(passed=False)
    if plan is not None and plan.source_kind == "csv":
        if csv_path is None:
            raise ValueError("CSV sandbox runs require csv_path")
        actual = sha256_file(csv_path)
        if plan.source_input_sha256 != actual:
            raise ValueError(
                "CSV input checksum does not match the file bound to the migration plan"
            )
    image = f"postgres:{postgres_major}-alpine"
    with PostgresContainer(image) as container:
        dsn = container.get_connection_url()
        dsn = dsn.replace("postgresql+psycopg2://", "postgresql://")
        dsn = dsn.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(dsn, autocommit=True) as raw_connection:
            connection = cast(Any, raw_connection)
            connection.execute(setup_sql)
            initial_target_counts: dict[str, int] = {}
            if plan is not None:
                for entity in plan.entity_maps:
                    table_name = entity.target_table.rpartition(".")[2]
                    target_table = qualified_name(plan.target_schema, table_name)
                    initial_target_counts[entity.target_table] = int(
                        connection.execute(f"SELECT count(*) FROM {target_table}").fetchone()[0]
                    )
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
            try:
                cursor = connection.execute(compiled.validation_sql)
                while True:
                    if cursor.description:
                        for row in cursor.fetchall():
                            if len(row) >= 2 and isinstance(row[0], str):
                                result.validation_results.append((row[0], int(row[1])))
                    if not cursor.nextset():
                        break
            except Exception as exc:
                connection.execute("ROLLBACK")
                restored = True
                if plan is not None:
                    for entity in plan.entity_maps:
                        table_name = entity.target_table.rpartition(".")[2]
                        target_table = qualified_name(plan.target_schema, table_name)
                        current = int(
                            connection.execute(f"SELECT count(*) FROM {target_table}").fetchone()[0]
                        )
                        restored = (
                            restored and current == initial_target_counts[entity.target_table]
                        )
                result.rollback_verified = restored
                result.diagnostics.append(f"Validation transaction rolled back: {exc}")
                result.diagnostics.append(
                    "Rollback verification passed"
                    if restored
                    else "Rollback verification FAILED: target row counts changed"
                )
                return result
    failed = [item for item in result.validation_results if item[1] != 0]
    result.passed = not failed
    if failed:
        result.diagnostics.append(f"Validation failures: {failed}")
    return result
