from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from semigrate.canonical import sha256_value
from semigrate.models import (
    ApprovalRecord,
    ApprovalStatus,
    MigrationPlan,
    RiskLevel,
)


@dataclass(frozen=True)
class GateResult:
    allowed: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _timezone_policy_supported(source_timezone: str, target_timezone: str) -> bool:
    return source_timezone.upper() in {"UTC", "ETC/UTC", "GMT"} and target_timezone.upper() in {
        "UTC",
        "ETC/UTC",
        "GMT",
    }


def minimum_mapping_risk(transform_kind: str) -> RiskLevel:
    if transform_kind == "copy":
        return RiskLevel.LOW
    if transform_kind in {
        "cast",
        "constant",
        "scale_round",
        "parse_datetime_timezone",
    }:
        return RiskLevel.MEDIUM
    return RiskLevel.HIGH


def mapping_approval_hash(plan: MigrationPlan, mapping_id: str) -> str:
    mapping = plan.mapping(mapping_id)
    entity = next(
        entity
        for entity in plan.entity_maps
        if any(candidate.id == mapping_id for candidate in entity.mappings)
    )
    entity_dependencies = entity.model_dump(mode="json", exclude={"mappings"})
    context = {**plan.approval_context, "entity_dependencies": entity_dependencies}
    if mapping.transform.kind == "fk_remap":
        try:
            dependency = plan.mapping(mapping.transform.mapping_id)
        except KeyError:
            context["rekey_dependency"] = {"missing": mapping.transform.mapping_id}
        else:
            context["rekey_dependency"] = dependency.model_dump(mode="json", exclude={"approval"})
    return sha256_value(mapping.approval_payload(context))


def approve_mapping(
    plan: MigrationPlan,
    mapping_id: str,
    *,
    reviewer: str,
    acknowledge_issue_codes: list[str] | None = None,
) -> None:
    mapping = plan.mapping(mapping_id)
    minimum_risk = minimum_mapping_risk(mapping.transform.kind)
    if mapping.risk.rank < minimum_risk.rank:
        raise ValueError(
            f"{mapping_id} declares {mapping.risk.value}, but "
            f"{mapping.transform.kind} requires at least {minimum_risk.value}"
        )
    acknowledgements = sorted(set(acknowledge_issue_codes or []))
    missing = set(mapping.issue_codes) - set(acknowledgements)
    if mapping.risk is RiskLevel.HIGH and missing:
        raise ValueError(
            f"HIGH mapping {mapping_id} requires acknowledgement of: {sorted(missing)}"
        )
    mapping.approval = ApprovalRecord(
        status=ApprovalStatus.APPROVED,
        reviewer=reviewer,
        approved_hash=mapping_approval_hash(plan, mapping_id),
        acknowledged_issue_codes=acknowledgements,
        decided_at=datetime.now(UTC),
    )


def reject_mapping(plan: MigrationPlan, mapping_id: str, *, reviewer: str) -> None:
    mapping = plan.mapping(mapping_id)
    mapping.approval = ApprovalRecord(
        status=ApprovalStatus.REJECTED,
        reviewer=reviewer,
        decided_at=datetime.now(UTC),
    )


def refresh_stale_approvals(plan: MigrationPlan) -> list[str]:
    stale: list[str] = []
    for entity in plan.entity_maps:
        for mapping in entity.mappings:
            if mapping.approval.status is not ApprovalStatus.APPROVED:
                continue
            expected = mapping_approval_hash(plan, mapping.id)
            if mapping.approval.approved_hash != expected:
                mapping.approval.status = ApprovalStatus.STALE
                stale.append(mapping.id)
    return stale


def _target_dependency_cycle(plan: MigrationPlan) -> list[str]:
    graph: dict[str, set[str]] = {entity.target_table: set() for entity in plan.entity_maps}
    for entity in plan.entity_maps:
        for validation in entity.validations:
            if validation.kind == "foreign_key" and validation.referred_table in graph:
                graph[entity.target_table].add(validation.referred_table or "")
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str, trail: list[str]) -> list[str]:
        if node in visiting:
            return trail[trail.index(node) :] + [node]
        if node in visited:
            return []
        visiting.add(node)
        for dependency in graph[node]:
            cycle = visit(dependency, [*trail, dependency])
            if cycle:
                return cycle
        visiting.remove(node)
        visited.add(node)
        return []

    for node in graph:
        cycle = visit(node, [node])
        if cycle:
            return cycle
    return []


def evaluate_gate(plan: MigrationPlan, *, allow_sample_release: bool = False) -> GateResult:
    errors: list[str] = []
    warnings: list[str] = []
    if plan.target_postgres_major not in {16, 17, 18}:
        errors.append("Target PostgreSQL major is unsupported.")
    blocked = [risk for risk in plan.risks if risk.level is RiskLevel.BLOCKED]
    errors.extend(f"{risk.code}: {risk.message}" for risk in blocked)
    if plan.coverage == "sample" and not allow_sample_release:
        errors.append("Sample-only plans require explicit release acknowledgement.")
    if plan.coverage == "sample":
        warnings.append("Validation applies to a sample snapshot, not all production rows.")
    if (
        plan.allowed_reject_count > 0
        and "CSV_NONZERO_REJECT_THRESHOLD" not in plan.release_acknowledgements
    ):
        errors.append(
            "A non-zero reject threshold requires CSV_NONZERO_REJECT_THRESHOLD acknowledgement."
        )
    cycle = _target_dependency_cycle(plan)
    if cycle:
        errors.append(
            "FK_CYCLE_UNSUPPORTED: mandatory target dependency cycle " + " -> ".join(cycle)
        )
    all_rekeys = {
        mapping.id: mapping
        for candidate_entity in plan.entity_maps
        for mapping in candidate_entity.mappings
        if mapping.transform.kind == "rekey_uuidv5"
    }
    for entity in plan.entity_maps:
        if not entity.row_identity:
            errors.append(f"{entity.id}: stable row identity is required.")
        for lookup in entity.lookups:
            if lookup.kind == "csv":
                errors.append(
                    f"{entity.id}: LOOKUP_CSV_UNSUPPORTED ({lookup.name}); "
                    "v1 only supports source-table lookups."
                )
        high_mapping_ids = {
            mapping.id for mapping in entity.mappings if mapping.risk is RiskLevel.HIGH
        }
        covered_high_ids = {
            mapping_id
            for validation in entity.validations
            if validation.kind in {"aggregate_compare", "predicate"}
            for mapping_id in validation.mapping_ids
        }
        for uncovered in sorted(high_mapping_ids - covered_high_ids):
            errors.append(
                f"{uncovered}: HIGH mapping requires a linked business invariant validation."
            )
        for mapping in entity.mappings:
            if mapping.transform.kind == "parse_datetime_timezone" and not (
                _timezone_policy_supported(
                    mapping.transform.source_timezone,
                    mapping.transform.target_timezone,
                )
            ):
                errors.append(
                    f"{mapping.id}: DST_POLICY_UNRESOLVED; v0.2 only compiles UTC/GMT "
                    "timezone transforms because named-zone gap/fold resolution is ambiguous."
                )
            if mapping.transform.kind == "fk_remap":
                referenced = all_rekeys.get(mapping.transform.mapping_id)
                if referenced is None:
                    errors.append(
                        f"{mapping.id}: FK_REMAP_SOURCE_INVALID; referenced mapping must be "
                        "an approved rekey_uuidv5 in this plan."
                    )
                elif (
                    getattr(referenced.transform, "namespace", None) != mapping.transform.namespace
                ):
                    errors.append(f"{mapping.id}: FK_REMAP_NAMESPACE_MISMATCH.")
            minimum_risk = minimum_mapping_risk(mapping.transform.kind)
            if mapping.risk.rank < minimum_risk.rank:
                errors.append(
                    f"{mapping.id}: declared risk {mapping.risk.value} is below "
                    f"the {minimum_risk.value} minimum for {mapping.transform.kind}."
                )
            if mapping.risk is RiskLevel.BLOCKED:
                errors.append(f"{mapping.id}: mapping risk is BLOCKED.")
            if mapping.approval.status is not ApprovalStatus.APPROVED:
                errors.append(f"{mapping.id}: mapping is {mapping.approval.status.value}.")
                continue
            expected = mapping_approval_hash(plan, mapping.id)
            if mapping.approval.approved_hash != expected:
                errors.append(f"{mapping.id}: approval hash is stale.")
            if mapping.risk is RiskLevel.HIGH:
                missing = set(mapping.issue_codes) - set(mapping.approval.acknowledged_issue_codes)
                if missing:
                    errors.append(f"{mapping.id}: unacknowledged HIGH issues {sorted(missing)}.")
    return GateResult(allowed=not errors, errors=errors, warnings=warnings)
