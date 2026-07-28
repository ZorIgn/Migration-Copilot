from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Literal, cast
from uuid import NAMESPACE_URL, uuid5

try:
    from rapidfuzz.fuzz import ratio as fuzzy_ratio
except ImportError:  # pragma: no cover
    fuzzy_ratio = None

from semigrate.models import (
    ApprovalRecord,
    ApprovalStatus,
    CastTransform,
    CopyTransform,
    EntityMap,
    ErrorPolicy,
    MappingSpec,
    MigrationPlan,
    NullPolicy,
    PlanMetadata,
    RiskIssue,
    RiskLevel,
    ScaleRoundTransform,
    SchemaIR,
    ValidationSpec,
)

TYPE_FAMILIES = {
    "integer": {"smallint", "integer", "bigint", "int", "int2", "int4", "int8"},
    "numeric": {"numeric", "decimal", "real", "double precision", "float"},
    "text": {"text", "varchar", "character varying", "char", "character"},
    "datetime": {"date", "timestamp", "timestamp without time zone", "timestamptz"},
    "boolean": {"boolean", "bool"},
    "uuid": {"uuid"},
    "json": {"json", "jsonb"},
}


def normalize_name(value: str) -> str:
    value = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value).lower()
    tokens = [
        token
        for token in re.split(r"[^a-z0-9]+", value)
        if token not in {"old", "new", "legacy", "tbl", "table"}
    ]
    synonyms = {
        "user": "customer",
        "client": "customer",
        "total": "amount",
        "mobile": "phone",
        "fullname": "name",
    }
    return "_".join(synonyms.get(token, token) for token in tokens)


def name_similarity(source: str, target: str) -> float:
    source_normalized = normalize_name(source)
    target_normalized = normalize_name(target)
    if source_normalized == target_normalized:
        return 1.0
    if fuzzy_ratio:
        return fuzzy_ratio(source_normalized, target_normalized) / 100
    return SequenceMatcher(None, source_normalized, target_normalized).ratio()


def base_type(data_type: str) -> str:
    normalized = re.sub(r"\([^)]*\)", "", data_type.lower()).strip()
    for family, names in TYPE_FAMILIES.items():
        if normalized in names:
            return family
    return normalized


def type_score(source: str, target: str) -> float:
    source_family = base_type(source)
    target_family = base_type(target)
    if source_family == target_family:
        return 1.0
    if {source_family, target_family} <= {"integer", "numeric"}:
        return 0.8
    if target_family == "text":
        return 0.55
    if {source_family, target_family} <= {"json", "text"}:
        return 0.5
    return 0.05


def _mapping_id(entity_id: str, target: str) -> str:
    return f"map_{uuid5(NAMESPACE_URL, f'{entity_id}:{target}').hex[:12]}"


def propose_plan(
    source: SchemaIR,
    target: SchemaIR,
    *,
    plan_id: str,
    name: str | None = None,
    target_postgres_major: int | None = None,
) -> MigrationPlan:
    entity_maps: list[EntityMap] = []
    risks: list[RiskIssue] = []
    target_major = target_postgres_major or target.postgres_major or 17
    if target_major not in {16, 17, 18}:
        raise ValueError("Target PostgreSQL major must be 16, 17, or 18")
    target_major = cast(Literal[16, 17, 18], target_major)

    for blocked in [*source.blocked_objects, *target.blocked_objects]:
        risks.append(
            RiskIssue(
                code=blocked.reason_code,
                level=RiskLevel.BLOCKED,
                message=f"{blocked.object_name}: {blocked.detail}",
            )
        )

    for target_table in target.tables:
        source_table = max(
            source.tables,
            key=lambda table: name_similarity(table.name, target_table.name),
            default=None,
        )
        if source_table is None:
            risks.append(
                RiskIssue(
                    code="TARGET_TABLE_NO_SOURCE",
                    level=RiskLevel.BLOCKED,
                    message=(
                        f"No source table candidate for {target_table.schema_name}."
                        f"{target_table.name}"
                    ),
                )
            )
            continue
        entity_id = f"{source_table.name}_to_{target_table.name}"
        mappings: list[MappingSpec] = []
        validations: list[ValidationSpec] = [
            ValidationSpec(
                id=f"{entity_id}_row_count",
                kind="row_count",
                target=f"{target_table.schema_name}.{target_table.name}",
            )
        ]
        for target_column in target_table.columns:
            if target_column.generated:
                continue
            scored = sorted(
                (
                    (
                        0.7 * name_similarity(column.name, target_column.name)
                        + 0.3 * type_score(column.data_type, target_column.data_type),
                        column,
                    )
                    for column in source_table.columns
                ),
                reverse=True,
                key=lambda item: item[0],
            )
            best_score, source_column = scored[0]
            if best_score < 0.38:
                if not target_column.nullable and target_column.default is None:
                    risks.append(
                        RiskIssue(
                            code="TARGET_REQUIRED_UNMAPPED",
                            level=RiskLevel.BLOCKED,
                            message=(
                                f"Required target column {target_table.name}.{target_column.name} "
                                "has no credible source candidate"
                            ),
                        )
                    )
                continue
            source_ref = source_column.name
            source_family = base_type(source_column.data_type)
            target_family = base_type(target_column.data_type)
            evidence = [
                f"name_similarity={name_similarity(source_column.name, target_column.name):.3f}",
                "type_compatibility="
                f"{type_score(source_column.data_type, target_column.data_type):.3f}",
                f"candidate_score={best_score:.3f}",
            ]
            issue_codes: list[str] = []
            if (
                "cent" in target_column.name.lower()
                and "cent" not in source_column.name.lower()
                and source_family in {"integer", "numeric"}
            ):
                transform = ScaleRoundTransform(
                    source=source_ref,
                    factor="100",
                    scale=0,
                    rounding="HALF_UP",
                )
                risk = RiskLevel.MEDIUM
                issue_codes.append("UNIT_SCALE_REVIEW")
                validations.append(
                    ValidationSpec(
                        id=f"{entity_id}_{target_column.name}_sum",
                        kind="aggregate_compare",
                        target=f"{target_table.schema_name}.{target_table.name}",
                        columns=[target_column.name],
                        aggregate="sum",
                        source_expression=f"{source_ref} * 100",
                    )
                )
            elif (
                source_family == target_family
                and source_column.data_type == target_column.data_type
            ):
                transform = CopyTransform(source=source_ref)
                risk = RiskLevel.LOW
            else:
                transform = CastTransform(source=source_ref, target_type=target_column.data_type)
                risk = RiskLevel.MEDIUM
                issue_codes.append("TYPE_CAST_REVIEW")
            null_policy = NullPolicy.PRESERVE if target_column.nullable else NullPolicy.ERROR
            if not target_column.nullable:
                validations.append(
                    ValidationSpec(
                        id=f"{entity_id}_{target_column.name}_not_null",
                        kind="not_null",
                        target=f"{target_table.schema_name}.{target_table.name}",
                        columns=[target_column.name],
                    )
                )
            mappings.append(
                MappingSpec(
                    id=_mapping_id(entity_id, target_column.name),
                    target=target_column.name,
                    target_type=target_column.data_type,
                    transform=transform,
                    null_policy=null_policy,
                    error_policy=(
                        ErrorPolicy.QUARANTINE if source.source_kind == "csv" else ErrorPolicy.ABORT
                    ),
                    risk=risk,
                    evidence=evidence,
                    issue_codes=issue_codes,
                    approval=ApprovalRecord(status=ApprovalStatus.PROPOSED),
                )
            )
        row_identity = source_table.identity_columns
        if not row_identity:
            risks.append(
                RiskIssue(
                    code="SOURCE_IDENTITY_UNSTABLE",
                    level=RiskLevel.BLOCKED,
                    message=(
                        f"{source_table.schema_name}.{source_table.name} has no non-null "
                        "PK/unique key"
                    ),
                )
            )
        entity_maps.append(
            EntityMap(
                id=entity_id,
                source_table=f"{source_table.schema_name}.{source_table.name}",
                target_table=f"{target_table.schema_name}.{target_table.name}",
                row_identity=row_identity,
                source_columns=[column.name for column in source_table.columns],
                source_column_types={
                    column.name: column.data_type for column in source_table.columns
                },
                mappings=mappings,
                validations=validations,
            )
        )

    return MigrationPlan(
        metadata=PlanMetadata(id=plan_id, name=name or plan_id),
        source_fingerprint=source.fingerprint,
        target_fingerprint=target.fingerprint,
        source_kind=source.source_kind,
        target_postgres_major=target_major,
        source_schema=source.tables[0].schema_name if source.tables else "legacy",
        target_schema=target.tables[0].schema_name if target.tables else "public",
        coverage="schema_only",
        source_options=source.source_options,
        entity_maps=entity_maps,
        risks=risks,
    )
