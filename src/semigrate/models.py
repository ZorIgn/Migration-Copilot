from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from semigrate.canonical import sha256_value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)


class RiskLevel(StrEnum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    BLOCKED = "BLOCKED"

    @property
    def rank(self) -> int:
        return {self.LOW: 0, self.MEDIUM: 1, self.HIGH: 2, self.BLOCKED: 3}[self]


class ApprovalStatus(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    REJECTED = "rejected"
    STALE = "stale"


class NullPolicy(StrEnum):
    PRESERVE = "preserve"
    DEFAULT = "default"
    REJECT_ROW = "reject_row"
    ERROR = "error"


class ErrorPolicy(StrEnum):
    ABORT = "abort"
    QUARANTINE = "quarantine"


class WritePolicy(StrEnum):
    INSERT_ONLY = "insert_only"
    UPSERT = "upsert"


class ConstraintIR(StrictModel):
    name: str | None = None
    kind: Literal["primary_key", "unique", "check", "index"]
    columns: list[str] = Field(default_factory=list)
    expression: str | None = None


class ForeignKeyIR(StrictModel):
    name: str | None = None
    columns: list[str]
    referred_schema: str | None = None
    referred_table: str
    referred_columns: list[str]
    on_delete: str | None = None
    on_update: str | None = None
    deferrable: bool = False


class ColumnIR(StrictModel):
    name: str
    data_type: str
    nullable: bool = True
    default: str | None = None
    generated: bool = False
    identity: bool = False
    comment: str | None = None
    ordinal: int = 0


class TableIR(StrictModel):
    schema_name: str
    name: str
    columns: list[ColumnIR]
    constraints: list[ConstraintIR] = Field(default_factory=list)
    foreign_keys: list[ForeignKeyIR] = Field(default_factory=list)
    comment: str | None = None

    def column(self, name: str) -> ColumnIR:
        for column in self.columns:
            if column.name == name:
                return column
        raise KeyError(f"Unknown column {self.schema_name}.{self.name}.{name}")

    @property
    def identity_columns(self) -> list[str]:
        for constraint in self.constraints:
            if constraint.kind in {"primary_key", "unique"} and constraint.columns:
                columns = [self.column(name) for name in constraint.columns]
                if all(not column.nullable for column in columns):
                    return constraint.columns
        return []


class EnumIR(StrictModel):
    schema_name: str
    name: str
    values: list[str]


class BlockedObject(StrictModel):
    object_type: str
    object_name: str
    reason_code: str
    detail: str


class SchemaIR(StrictModel):
    ir_version: Literal["semigrate.schema/v1"] = "semigrate.schema/v1"
    source_kind: Literal["postgresql", "ddl", "csv"]
    catalog: str | None = None
    postgres_major: Literal[16, 17, 18] | None = None
    encoding: str = "UTF8"
    collation: str = "C.UTF-8"
    ctype: str = "C.UTF-8"
    timezone: str = "UTC"
    tables: list[TableIR] = Field(default_factory=list)
    enums: list[EnumIR] = Field(default_factory=list)
    blocked_objects: list[BlockedObject] = Field(default_factory=list)
    inspection_warnings: list[str] = Field(default_factory=list)
    input_fingerprint: str | None = None
    source_options: dict[str, Any] = Field(default_factory=dict)

    def canonical_payload(self) -> dict[str, Any]:
        payload = self.model_dump(mode="json", exclude_none=True)
        payload.pop("input_fingerprint", None)
        payload.pop("inspection_warnings", None)
        payload["tables"] = sorted(
            payload["tables"], key=lambda item: (item["schema_name"], item["name"])
        )
        for table in payload["tables"]:
            table["columns"] = sorted(table["columns"], key=lambda item: item["ordinal"])
            table["constraints"] = sorted(
                table["constraints"],
                key=lambda item: (item["kind"], item.get("name") or "", item["columns"]),
            )
            table["foreign_keys"] = sorted(
                table["foreign_keys"], key=lambda item: item.get("name") or ""
            )
        payload["enums"] = sorted(
            payload["enums"], key=lambda item: (item["schema_name"], item["name"])
        )
        payload["blocked_objects"] = sorted(
            payload["blocked_objects"],
            key=lambda item: (item["object_type"], item["object_name"], item["reason_code"]),
        )
        return payload

    @property
    def fingerprint(self) -> str:
        return sha256_value(self.canonical_payload())

    def table(self, qualified_name: str) -> TableIR:
        schema_name, _, table_name = qualified_name.rpartition(".")
        schema_name = schema_name or "public"
        for table in self.tables:
            if table.schema_name == schema_name and table.name == table_name:
                return table
        raise KeyError(f"Unknown table {qualified_name}")


class ColumnProfile(StrictModel):
    name: str
    inferred_type: str
    row_count: int
    null_count: int
    distinct_count: int
    min_value: str | None = None
    max_value: str | None = None
    average_length: float | None = None
    patterns: dict[str, int] = Field(default_factory=dict)
    top_values: list[tuple[str, int]] = Field(default_factory=list)
    pii_suspected: bool = False


class DatasetProfile(StrictModel):
    profile_version: Literal["semigrate.profile/v1"] = "semigrate.profile/v1"
    source_fingerprint: str
    coverage: Literal["sample", "full"]
    rows_scanned: int
    total_rows: int | None = None
    columns: list[ColumnProfile]
    warnings: list[str] = Field(default_factory=list)

    @property
    def fingerprint(self) -> str:
        return sha256_value(self)


class CopyTransform(StrictModel):
    kind: Literal["copy"] = "copy"
    source: str


class CastTransform(StrictModel):
    kind: Literal["cast"] = "cast"
    source: str
    target_type: str


class ConstantTransform(StrictModel):
    kind: Literal["constant"] = "constant"
    value: str | int | float | bool | None
    target_type: str | None = None


class ScaleRoundTransform(StrictModel):
    kind: Literal["scale_round"] = "scale_round"
    source: str
    factor: str
    scale: int = 0
    rounding: Literal["HALF_EVEN", "HALF_UP", "DOWN"]


class ConcatTransform(StrictModel):
    kind: Literal["concat"] = "concat"
    sources: list[str]
    separator: str = ""
    null_behavior: Literal["propagate", "skip", "empty"]


class SplitRegexTransform(StrictModel):
    kind: Literal["split_regex"] = "split_regex"
    source: str
    pattern: str
    group: int
    no_match: Literal["error", "quarantine", "null"]


class EnumMapTransform(StrictModel):
    kind: Literal["enum_map"] = "enum_map"
    source: str
    values: dict[str, str]
    else_behavior: Literal["error", "quarantine", "null"]


class CaseBranch(StrictModel):
    when: str
    then: str | int | float | bool | None


class CaseWhenTransform(StrictModel):
    kind: Literal["case_when"] = "case_when"
    branches: list[CaseBranch]
    else_value: str | int | float | bool | None


class DateTimeTransform(StrictModel):
    kind: Literal["parse_datetime_timezone"] = "parse_datetime_timezone"
    source: str
    source_format: str
    source_timezone: str
    target_timezone: str = "UTC"
    dst_behavior: Literal["block"] = "block"


class LookupTransform(StrictModel):
    kind: Literal["lookup"] = "lookup"
    source: str
    lookup_name: str
    lookup_key: str
    lookup_value: str
    lookup_fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    missing: Literal["error", "quarantine", "null"] = "error"


class RekeyUUID5Transform(StrictModel):
    kind: Literal["rekey_uuidv5"] = "rekey_uuidv5"
    sources: list[str]
    namespace: str


class FKRemapTransform(StrictModel):
    kind: Literal["fk_remap"] = "fk_remap"
    sources: list[str]
    namespace: str
    mapping_id: str


class CustomExpressionTransform(StrictModel):
    kind: Literal["custom_expression"] = "custom_expression"
    expression: str
    output_type: str


class IgnoreTransform(StrictModel):
    kind: Literal["ignore"] = "ignore"
    reason: str


TransformSpec = Annotated[
    CopyTransform
    | CastTransform
    | ConstantTransform
    | ScaleRoundTransform
    | ConcatTransform
    | SplitRegexTransform
    | EnumMapTransform
    | CaseWhenTransform
    | DateTimeTransform
    | LookupTransform
    | RekeyUUID5Transform
    | FKRemapTransform
    | CustomExpressionTransform
    | IgnoreTransform,
    Field(discriminator="kind"),
]


class ApprovalRecord(StrictModel):
    status: ApprovalStatus = ApprovalStatus.PROPOSED
    reviewer: str | None = None
    approved_hash: str | None = None
    acknowledged_issue_codes: list[str] = Field(default_factory=list)
    decided_at: datetime | None = None


class MappingSpec(StrictModel):
    id: str = Field(
        min_length=1,
        max_length=120,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    target: str
    target_type: str | None = None
    transform: TransformSpec
    null_policy: NullPolicy = NullPolicy.ERROR
    error_policy: ErrorPolicy = ErrorPolicy.ABORT
    risk: RiskLevel
    evidence: list[str] = Field(default_factory=list)
    issue_codes: list[str] = Field(default_factory=list)
    approval: ApprovalRecord = Field(default_factory=ApprovalRecord)

    @model_validator(mode="after")
    def validate_null_policy(self) -> MappingSpec:
        if self.null_policy is NullPolicy.DEFAULT and self.transform.kind not in {
            "constant",
            "case_when",
        }:
            raise ValueError("null_policy=default requires a constant or case_when transform")
        return self

    def approval_payload(self, context: dict[str, Any]) -> dict[str, Any]:
        payload = self.model_dump(mode="json", exclude={"approval"})
        payload["context"] = context
        return payload


class ValidationSpec(StrictModel):
    id: str
    kind: Literal[
        "row_count",
        "not_null",
        "unique",
        "foreign_key",
        "enum_coverage",
        "aggregate_compare",
        "predicate",
    ]
    target: str
    columns: list[str] = Field(default_factory=list)
    expression: str | None = None
    aggregate: Literal["count", "sum", "min", "max"] | None = None
    source_expression: str | None = None
    referred_table: str | None = None
    referred_columns: list[str] = Field(default_factory=list)
    absolute_tolerance: float = 0
    relative_tolerance: float = 0
    required: bool = True
    mapping_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_shape(self) -> ValidationSpec:
        if self.kind in {"not_null", "unique"} and not self.columns:
            raise ValueError(f"{self.kind} validation requires columns")
        if self.kind == "foreign_key":
            if not self.columns or not self.referred_table or not self.referred_columns:
                raise ValueError(
                    "foreign_key validation requires columns, referred_table, and referred_columns"
                )
            if len(self.columns) != len(self.referred_columns):
                raise ValueError("foreign_key column counts must match")
        if self.kind == "aggregate_compare":
            if len(self.columns) != 1 or self.aggregate is None:
                raise ValueError(
                    "aggregate_compare requires exactly one target column and aggregate"
                )
            if self.absolute_tolerance < 0 or self.relative_tolerance < 0:
                raise ValueError("aggregate tolerances cannot be negative")
        if self.kind in {"predicate", "enum_coverage"} and not self.expression:
            raise ValueError(f"{self.kind} validation requires expression")
        return self


class LookupSource(StrictModel):
    name: str = Field(
        min_length=1,
        max_length=120,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    kind: Literal["source_table", "csv"]
    location: str = Field(min_length=1, max_length=300)
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    key_columns: list[str] = Field(min_length=1)


class EntityMap(StrictModel):
    id: str
    source_table: str
    target_table: str
    row_identity: list[str]
    target_identity: list[str] = Field(default_factory=list)
    source_columns: list[str] = Field(default_factory=list)
    source_column_types: dict[str, str] = Field(default_factory=dict)
    write_policy: WritePolicy = WritePolicy.INSERT_ONLY
    conflict_columns: list[str] = Field(default_factory=list)
    lookups: list[LookupSource] = Field(default_factory=list)
    mappings: list[MappingSpec]
    validations: list[ValidationSpec] = Field(default_factory=list)
    target_owned: bool = True

    @model_validator(mode="after")
    def validate_write_policy(self) -> EntityMap:
        if self.write_policy is WritePolicy.UPSERT and not self.conflict_columns:
            raise ValueError("upsert entity maps require conflict_columns")
        lookup_by_name = {lookup.name: lookup for lookup in self.lookups}
        if len(lookup_by_name) != len(self.lookups):
            raise ValueError("lookup names must be unique within an entity map")
        lookup_join_signatures: dict[str, tuple[str, str]] = {}
        for mapping in self.mappings:
            if mapping.transform.kind != "lookup":
                continue
            transform = mapping.transform
            lookup = lookup_by_name.get(transform.lookup_name)
            if lookup is None:
                raise ValueError(
                    f"{mapping.id}: lookup declaration {transform.lookup_name!r} is missing"
                )
            if transform.lookup_fingerprint != lookup.fingerprint:
                raise ValueError(f"{mapping.id}: lookup fingerprint does not match its declaration")
            if transform.lookup_key not in lookup.key_columns:
                raise ValueError(
                    f"{mapping.id}: lookup key {transform.lookup_key!r} is not declared unique"
                )
            signature = (transform.source, transform.lookup_key)
            previous = lookup_join_signatures.setdefault(transform.lookup_name, signature)
            if previous != signature:
                raise ValueError(
                    f"{mapping.id}: one lookup alias cannot use multiple join conditions"
                )
        return self


class RiskIssue(StrictModel):
    code: str
    level: RiskLevel
    message: str
    mapping_id: str | None = None
    remediation: str | None = None


class PlanMetadata(StrictModel):
    id: str = Field(
        min_length=1,
        max_length=80,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$",
    )
    name: str = Field(min_length=1, max_length=160)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    compiler_version: str = "0.2.0"


class MigrationPlan(StrictModel):
    api_version: Literal["semigrate.io/v1alpha1"] = "semigrate.io/v1alpha1"
    kind: Literal["MigrationPlan"] = "MigrationPlan"
    metadata: PlanMetadata
    source_fingerprint: str
    source_input_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    target_fingerprint: str
    source_kind: Literal["postgresql", "ddl", "csv"]
    target_postgres_major: Literal[16, 17, 18]
    source_schema: str = "legacy"
    target_schema: str = "public"
    profile_fingerprint: str | None = None
    coverage: Literal["sample", "full", "schema_only"] = "schema_only"
    allowed_reject_count: int = 0
    release_acknowledgements: list[str] = Field(default_factory=list)
    source_options: dict[str, Any] = Field(default_factory=dict)
    entity_maps: list[EntityMap]
    risks: list[RiskIssue] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_source_binding(self) -> MigrationPlan:
        if self.source_kind == "csv" and self.source_input_sha256 is None:
            raise ValueError("CSV plans must bind source_input_sha256")
        return self

    @property
    def approval_context(self) -> dict[str, Any]:
        return {
            "source_fingerprint": self.source_fingerprint,
            "source_input_sha256": self.source_input_sha256,
            "target_fingerprint": self.target_fingerprint,
            "profile_fingerprint": self.profile_fingerprint,
            "compiler_version": self.metadata.compiler_version,
            "target_postgres_major": self.target_postgres_major,
            "allowed_reject_count": self.allowed_reject_count,
            "release_acknowledgements": self.release_acknowledgements,
        }

    @property
    def fingerprint(self) -> str:
        payload = self.model_dump(mode="json")
        for entity in payload["entity_maps"]:
            for mapping in entity["mappings"]:
                mapping.pop("approval", None)
        payload["metadata"].pop("created_at", None)
        return sha256_value(payload)

    def mapping(self, mapping_id: str) -> MappingSpec:
        for entity in self.entity_maps:
            for mapping in entity.mappings:
                if mapping.id == mapping_id:
                    return mapping
        raise KeyError(f"Unknown mapping {mapping_id}")


class DataSnapshotManifest(StrictModel):
    source_fingerprint: str
    profile_fingerprint: str | None = None
    coverage: Literal["sample", "full", "schema_only"]
    snapshot_id: str | None = None
    wal_lsn: str | None = None
    rows: dict[str, int] = Field(default_factory=dict)
    selector: str | None = None


class RunManifest(StrictModel):
    run_id: str
    plan_fingerprint: str
    source_input_sha256: str | None = None
    compiler_version: str
    target_postgres_major: int
    status: Literal["created", "compiled", "passed", "failed"]
    sandboxed: bool = False
    database_image: str | None = None
    snapshot: DataSnapshotManifest
    started_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    completed_at: datetime | None = None
    diagnostics: list[str] = Field(default_factory=list)


class BundleFile(StrictModel):
    path: str
    sha256: str
    deterministic: bool = True


class BundleManifest(StrictModel):
    bundle_version: Literal["semigrate.bundle/v1"] = "semigrate.bundle/v1"
    plan_id: str
    plan_fingerprint: str
    source_input_sha256: str | None = None
    compiler_version: str
    target_postgres_major: int
    coverage: Literal["sample", "full", "schema_only"]
    files: list[BundleFile]
