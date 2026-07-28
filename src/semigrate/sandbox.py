from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot

from semigrate.compiler import CompiledMigration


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
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(setup_sql)
            connection.execute(compiled.preflight_sql)
            if compiled.staging_sql and "No staging" not in compiled.staging_sql:
                connection.execute(compiled.staging_sql)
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
                        result.validation_results.append(
                            (str(validation_id), int(violations))
                        )
            connection.execute("COMMIT")
    failed = [item for item in result.validation_results if item[1] != 0]
    result.passed = not failed
    if failed:
        result.diagnostics.append(f"Validation failures: {failed}")
    return result

