from __future__ import annotations

import hashlib
from dataclasses import dataclass

from semigrate.models import (
    EntityMap,
    MigrationPlan,
    NullPolicy,
    RiskLevel,
    ValidationSpec,
    WritePolicy,
)
from semigrate.sqlsafe import (
    qualified_name,
    quote_identifier,
    sql_literal,
    validate_scalar_expression,
)


@dataclass(frozen=True)
class CompiledMigration:
    preflight_sql: str
    staging_sql: str
    load_template_psql: str
    migration_sql: str
    validation_sql: str
    rollback_sql: str | None
    rollback_markdown: str | None
    execution_markdown: str


def _table_part(value: str) -> str:
    return value.rpartition(".")[2] or value


def _column(source: str, alias: str = "s") -> str:
    return f"{quote_identifier(alias)}.{quote_identifier(source)}"


def _round_expression(value: str, factor: str, scale: int, rounding: str) -> str:
    scaled = f"(({value}) * ({factor})::numeric)"
    if rounding == "HALF_UP":
        return f"round({scaled}, {scale})"
    if rounding == "DOWN":
        return f"trunc({scaled}, {scale})"
    power = f"power(10::numeric, {scale})"
    shifted = f"({scaled} * {power})"
    truncated = f"trunc({shifted})"
    half_even = (
        "(CASE "
        f"WHEN abs({shifted} - {truncated}) = 0.5 "
        f"THEN (CASE WHEN mod(abs({truncated})::numeric, 2) = 0 "
        f"THEN {truncated} ELSE {truncated} + sign({shifted}) END) "
        f"ELSE round({shifted}) END / {power})"
    )
    return half_even


def _transform_expression(entity: EntityMap, mapping_index: int) -> str | None:
    mapping = entity.mappings[mapping_index]
    transform = mapping.transform
    kind = transform.kind
    if kind == "ignore":
        return None
    if kind == "copy":
        expression = _column(transform.source)
    elif kind == "cast":
        expression = f"CAST({_column(transform.source)} AS {transform.target_type})"
    elif kind == "constant":
        expression = sql_literal(transform.value)
        if transform.target_type:
            expression = f"CAST({expression} AS {transform.target_type})"
    elif kind == "scale_round":
        expression = _round_expression(
            _column(transform.source), transform.factor, transform.scale, transform.rounding
        )
    elif kind == "concat":
        sources = [_column(source) for source in transform.sources]
        separator = sql_literal(transform.separator)
        if transform.null_behavior == "skip":
            expression = f"concat_ws({separator}, {', '.join(sources)})"
        elif transform.null_behavior == "empty":
            values = [f"coalesce({source}, '')" for source in sources]
            expression = f"concat_ws({separator}, {', '.join(values)})"
        else:
            expression = f" {(' || ' + separator + ' || ').join(sources)} "
    elif kind == "split_regex":
        expression = (
            f"(regexp_match({_column(transform.source)}, "
            f"{sql_literal(transform.pattern)}))[{transform.group}]"
        )
    elif kind == "enum_map":
        cases = " ".join(
            f"WHEN {_column(transform.source)} = {sql_literal(source)} "
            f"THEN {sql_literal(target)}"
            for source, target in sorted(transform.values.items())
        )
        expression = f"(CASE {cases} ELSE NULL END)"
    elif kind == "case_when":
        allowed_columns = {
            source
            for candidate in entity.mappings
            for source in _transform_sources(candidate.transform)
        }
        branches = " ".join(
            f"WHEN {validate_scalar_expression(branch.when, allowed_columns=allowed_columns)} "
            f"THEN {sql_literal(branch.then)}"
            for branch in transform.branches
        )
        expression = f"(CASE {branches} ELSE {sql_literal(transform.else_value)} END)"
    elif kind == "parse_datetime_timezone":
        expression = (
            f"(to_timestamp({_column(transform.source)}, {sql_literal(transform.source_format)}) "
            f"AT TIME ZONE {sql_literal(transform.source_timezone)})"
        )
        if transform.target_timezone != "UTC":
            expression = (
                f"({expression} AT TIME ZONE {sql_literal(transform.target_timezone)})"
            )
    elif kind == "lookup":
        expression = (
            f"{quote_identifier('l_' + transform.lookup_name)}."
            f"{quote_identifier(transform.lookup_value)}"
        )
    elif kind in {"rekey_uuidv5", "fk_remap"}:
        name = " || ':' || ".join(
            f"coalesce({_column(source)}::text, '<null>')" for source in transform.sources
        )
        expression = (
            f"uuid_generate_v5({sql_literal(transform.namespace)}::uuid, {name})"
        )
    elif kind == "custom_expression":
        allowed_columns = {
            source
            for candidate in entity.mappings
            for source in _transform_sources(candidate.transform)
        }
        expression = validate_scalar_expression(
            transform.expression, allowed_columns=allowed_columns
        )
    else:  # pragma: no cover
        raise ValueError(f"Unsupported transform {kind}")

    if mapping.null_policy is NullPolicy.DEFAULT and expression != "NULL":
        expression = f"coalesce({expression}, DEFAULT)"
    return expression


def _transform_sources(transform: object) -> list[str]:
    if hasattr(transform, "source"):
        return [str(getattr(transform, "source"))]
    if hasattr(transform, "sources"):
        return list(getattr(transform, "sources"))
    return []


def _lookup_joins(entity: EntityMap) -> str:
    joins: list[str] = []
    lookup_by_name = {lookup.name: lookup for lookup in entity.lookups}
    for mapping in entity.mappings:
        transform = mapping.transform
        if transform.kind != "lookup":
            continue
        lookup = lookup_by_name.get(transform.lookup_name)
        if lookup is None:
            raise ValueError(f"Missing lookup declaration {transform.lookup_name}")
        lookup_table = _table_part(lookup.location)
        joins.append(
            "LEFT JOIN "
            f"{qualified_name('semigrate_lookup', lookup_table)} "
            f"AS {quote_identifier('l_' + transform.lookup_name)} ON "
            f"{_column(transform.source)} = "
            f"{quote_identifier('l_' + transform.lookup_name)}."
            f"{quote_identifier(transform.lookup_key)}"
        )
    return "\n".join(dict.fromkeys(joins))


def _compile_preflight(plan: MigrationPlan) -> str:
    statements = [
        "-- Generated by semigrate. Run with ON_ERROR_STOP=1.",
        "BEGIN;",
        "SET LOCAL statement_timeout = '30min';",
        "SET LOCAL lock_timeout = '5s';",
        "SET LOCAL idle_in_transaction_session_timeout = '30min';",
        "DO $semigrate$",
        "BEGIN",
        "  IF current_setting('server_version_num')::int / 10000 "
        f"<> {plan.target_postgres_major} THEN",
        f"    RAISE EXCEPTION 'Expected PostgreSQL {plan.target_postgres_major}';",
        "  END IF;",
        "END",
        "$semigrate$;",
        f"SELECT pg_advisory_xact_lock(hashtextextended({sql_literal(plan.fingerprint)}, 0));",
    ]
    needs_uuid = any(
        mapping.transform.kind in {"rekey_uuidv5", "fk_remap"}
        for entity in plan.entity_maps
        for mapping in entity.mappings
    )
    if needs_uuid:
        statements.extend(
            [
                "DO $semigrate$",
                "BEGIN",
                "  IF to_regprocedure('uuid_generate_v5(uuid,text)') IS NULL THEN",
                "    RAISE EXCEPTION 'uuid-ossp must already be installed for UUIDv5 mappings';",
                "  END IF;",
                "END",
                "$semigrate$;",
            ]
        )
    for entity in plan.entity_maps:
        target_table = qualified_name(plan.target_schema, _table_part(entity.target_table))
        if entity.write_policy is WritePolicy.INSERT_ONLY:
            statements.extend(
                [
                    "DO $semigrate$",
                    "BEGIN",
                    f"  IF EXISTS (SELECT 1 FROM {target_table} LIMIT 1) THEN",
                    f"    RAISE EXCEPTION 'insert_only target {target_table} is not empty';",
                    "  END IF;",
                    "END",
                    "$semigrate$;",
                ]
            )
        for mapping in entity.mappings:
            transform = mapping.transform
            source_table = qualified_name(plan.source_schema, _table_part(entity.source_table))
            if transform.kind == "enum_map" and transform.else_behavior == "error":
                allowed = ", ".join(sql_literal(value) for value in sorted(transform.values))
                statements.extend(
                    [
                        "DO $semigrate$",
                        "BEGIN",
                        f"  IF EXISTS (SELECT 1 FROM {source_table} "
                        f"WHERE {_column(transform.source)} IS NOT NULL "
                        f"AND {_column(transform.source)} NOT IN ({allowed})) THEN",
                        f"    RAISE EXCEPTION 'Unmapped enum values for {mapping.id}';",
                        "  END IF;",
                        "END",
                        "$semigrate$;",
                    ]
                )
            if transform.kind == "split_regex" and transform.no_match == "error":
                statements.extend(
                    [
                        "DO $semigrate$",
                        "BEGIN",
                        f"  IF EXISTS (SELECT 1 FROM {source_table} "
                        f"WHERE {_column(transform.source)} IS NOT NULL "
                        f"AND NOT ({_column(transform.source)} ~ "
                        f"{sql_literal(transform.pattern)})) THEN",
                        f"    RAISE EXCEPTION 'Regex did not match for {mapping.id}';",
                        "  END IF;",
                        "END",
                        "$semigrate$;",
                    ]
                )
    return "\n".join(statements) + "\n"


def _compile_staging(plan: MigrationPlan) -> tuple[str, str]:
    if plan.source_kind != "csv":
        return "-- No staging objects required for PostgreSQL source mode.\n", "-- No CSV load.\n"
    lines = [
        f"CREATE SCHEMA IF NOT EXISTS {quote_identifier(plan.source_schema)};",
    ]
    load_lines = [
        r"\set ON_ERROR_STOP on",
        r"\if :{?csv_path}",
        r"\else",
        r"\echo 'Provide -v csv_path=/absolute/path/to/input.csv'",
        r"\quit 7",
        r"\endif",
    ]
    for entity in plan.entity_maps:
        source_columns = sorted(
            {
                source
                for mapping in entity.mappings
                for source in _transform_sources(mapping.transform)
            }
        )
        table_name = _table_part(entity.source_table)
        definitions = [
            f"{quote_identifier('_semigrate_row_number')} bigint GENERATED ALWAYS AS IDENTITY"
        ]
        definitions.extend(f"{quote_identifier(column)} text" for column in source_columns)
        table = qualified_name(plan.source_schema, table_name)
        lines.append(f"CREATE TABLE {table} (\n  " + ",\n  ".join(definitions) + "\n);")
        copy_columns = ", ".join(quote_identifier(column) for column in source_columns)
        load_lines.append(
            f"\\copy {table} ({copy_columns}) FROM :'csv_path' "
            "WITH (FORMAT csv, HEADER true, ENCODING 'UTF8')"
        )
    return "\n".join(lines) + "\n", "\n".join(load_lines) + "\n"


def _compile_migration(plan: MigrationPlan) -> str:
    statements = ["-- Semantic data migration."]
    for entity in plan.entity_maps:
        target_columns: list[str] = []
        expressions: list[str] = []
        for index, mapping in enumerate(entity.mappings):
            expression = _transform_expression(entity, index)
            if expression is None:
                continue
            target_columns.append(quote_identifier(mapping.target))
            expressions.append(f"{expression} AS {quote_identifier(mapping.target)}")
        source_table = qualified_name(plan.source_schema, _table_part(entity.source_table))
        target_table = qualified_name(plan.target_schema, _table_part(entity.target_table))
        statement = [
            f"INSERT INTO {target_table} ({', '.join(target_columns)})",
            "SELECT",
            "  " + ",\n  ".join(expressions),
            f"FROM {source_table} AS {quote_identifier('s')}",
        ]
        joins = _lookup_joins(entity)
        if joins:
            statement.append(joins)
        if entity.write_policy is WritePolicy.UPSERT:
            conflicts = ", ".join(quote_identifier(column) for column in entity.conflict_columns)
            updates = [
                f"{column} = EXCLUDED.{column}"
                for column in target_columns
                if column.strip('"') not in entity.conflict_columns
            ]
            statement.append(
                f"ON CONFLICT ({conflicts}) DO UPDATE SET " + ", ".join(updates)
            )
        statements.append("\n".join(statement) + ";")
    return "\n\n".join(statements) + "\n"


def _validation_query(
    plan: MigrationPlan, entity: EntityMap, validation: ValidationSpec
) -> str:
    source_table = qualified_name(plan.source_schema, _table_part(entity.source_table))
    target_table = qualified_name(plan.target_schema, _table_part(entity.target_table))
    label = sql_literal(validation.id)
    if validation.kind == "row_count":
        return (
            f"SELECT {label} AS validation_id, "
            f"abs((SELECT count(*) FROM {source_table}) - "
            f"(SELECT count(*) FROM {target_table}))::bigint AS violations"
        )
    if validation.kind == "not_null":
        predicate = " OR ".join(
            f"{quote_identifier(column)} IS NULL" for column in validation.columns
        )
        return (
            f"SELECT {label} AS validation_id, count(*)::bigint AS violations "
            f"FROM {target_table} WHERE {predicate}"
        )
    if validation.kind == "unique":
        columns = ", ".join(quote_identifier(column) for column in validation.columns)
        return (
            f"SELECT {label} AS validation_id, coalesce(sum(n - 1), 0)::bigint AS violations "
            f"FROM (SELECT count(*) n FROM {target_table} GROUP BY {columns} "
            "HAVING count(*) > 1) duplicates"
        )
    if validation.kind == "aggregate_compare":
        target_column = quote_identifier(validation.columns[0])
        aggregate = validation.aggregate or "sum"
        source_expression = validation.source_expression or validation.columns[0]
        source_expression = validate_scalar_expression(
            source_expression,
            allowed_columns={
                source
                for mapping in entity.mappings
                for source in _transform_sources(mapping.transform)
            },
        )
        tolerance = max(validation.absolute_tolerance, validation.relative_tolerance)
        return (
            f"WITH metrics AS (SELECT "
            f"(SELECT {aggregate}({source_expression}) FROM {source_table} AS s) source_value, "
            f"(SELECT {aggregate}({target_column}) FROM {target_table}) target_value) "
            f"SELECT {label} AS validation_id, "
            f"CASE WHEN abs(coalesce(source_value,0) - coalesce(target_value,0)) <= {tolerance} "
            "THEN 0 ELSE 1 END::bigint AS violations FROM metrics"
        )
    if validation.kind in {"predicate", "row_compare"}:
        if not validation.expression:
            raise ValueError(f"{validation.id} requires expression")
        expression = validate_scalar_expression(
            validation.expression,
            allowed_columns=set(validation.columns),
        )
        return (
            f"SELECT {label} AS validation_id, count(*)::bigint AS violations "
            f"FROM {target_table} WHERE NOT ({expression})"
        )
    if validation.kind == "enum_coverage":
        if not validation.expression:
            raise ValueError(f"{validation.id} requires enum predicate expression")
        expression = validate_scalar_expression(
            validation.expression,
            allowed_columns=set(validation.columns),
        )
        return (
            f"SELECT {label} AS validation_id, count(*)::bigint AS violations "
            f"FROM {target_table} WHERE NOT ({expression})"
        )
    return f"SELECT {label} AS validation_id, 0::bigint AS violations"


def _compile_validation(plan: MigrationPlan) -> str:
    statements = ["-- Every query must return zero violations."]
    for entity in plan.entity_maps:
        for validation in entity.validations:
            statements.append(_validation_query(plan, entity, validation) + ";")
    statements.append("COMMIT;")
    return "\n\n".join(statements) + "\n"


def _compile_rollback(plan: MigrationPlan) -> tuple[str | None, str | None]:
    if any(
        entity.write_policy is not WritePolicy.INSERT_ONLY or not entity.target_owned
        for entity in plan.entity_maps
    ):
        return (
            None,
            "# Rollback prerequisites\n\n"
            "This plan modifies pre-existing target data or uses upsert. Automated rollback "
            "is intentionally unavailable. Restore the target from a DBA-managed backup and "
            "re-run the validation bundle before reopening writes.\n",
        )
    statements = ["BEGIN;", "-- Delete only rows derived by this bundle."]
    for entity in reversed(plan.entity_maps):
        target_table = qualified_name(plan.target_schema, _table_part(entity.target_table))
        source_table = qualified_name(plan.source_schema, _table_part(entity.source_table))
        identity_mappings = [
            mapping
            for mapping in entity.mappings
            if mapping.target in entity.row_identity and mapping.transform.kind != "ignore"
        ]
        if not identity_mappings:
            return (
                None,
                "# Rollback prerequisites\n\n"
                "No deterministic target identity mapping is available. Restore from an "
                "external backup; semigrate will not generate a broad DELETE statement.\n",
            )
        predicates = []
        for mapping in identity_mappings:
            index = entity.mappings.index(mapping)
            predicates.append(
                f"t.{quote_identifier(mapping.target)} = {_transform_expression(entity, index)}"
            )
        statements.append(
            f"DELETE FROM {target_table} AS t WHERE EXISTS "
            f"(SELECT 1 FROM {source_table} AS s WHERE {' AND '.join(predicates)});"
        )
    statements.append("COMMIT;")
    return "\n".join(statements) + "\n", None


def compile_plan(plan: MigrationPlan) -> CompiledMigration:
    if any(risk.level is RiskLevel.BLOCKED for risk in plan.risks):
        codes = [risk.code for risk in plan.risks if risk.level is RiskLevel.BLOCKED]
        raise ValueError(f"Plan contains BLOCKED risks: {codes}")
    staging_sql, load_template = _compile_staging(plan)
    rollback_sql, rollback_markdown = _compile_rollback(plan)
    execution = (
        "# External execution\n\n"
        "This bundle has no production apply command. A DBA must verify the input checksums, "
        "review the SQL, and run the files in one psql session with `ON_ERROR_STOP=1`.\n\n"
        "```text\npreflight.sql\nstaging.sql\nload-template.psql (CSV only)\n"
        "migration.sql\nvalidation.sql\n```\n\n"
        f"Plan fingerprint: `{plan.fingerprint}`\n"
    )
    return CompiledMigration(
        preflight_sql=_compile_preflight(plan),
        staging_sql=staging_sql,
        load_template_psql=load_template,
        migration_sql=_compile_migration(plan),
        validation_sql=_compile_validation(plan),
        rollback_sql=rollback_sql,
        rollback_markdown=rollback_markdown,
        execution_markdown=execution,
    )


def advisory_lock_key(plan: MigrationPlan) -> int:
    return int.from_bytes(hashlib.sha256(plan.fingerprint.encode()).digest()[:8], "big")

