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


def mapping_approval_hash(plan: MigrationPlan, mapping_id: str) -> str:
    mapping = plan.mapping(mapping_id)
    return sha256_value(mapping.approval_payload(plan.approval_context))


def approve_mapping(
    plan: MigrationPlan,
    mapping_id: str,
    *,
    reviewer: str,
    acknowledge_issue_codes: list[str] | None = None,
) -> None:
    mapping = plan.mapping(mapping_id)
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
    for entity in plan.entity_maps:
        if not entity.row_identity:
            errors.append(f"{entity.id}: stable row identity is required.")
        high_mapping_ids = {
            mapping.id for mapping in entity.mappings if mapping.risk is RiskLevel.HIGH
        }
        business_validation_count = sum(
            validation.kind in {"aggregate_compare", "row_compare", "predicate"}
            for validation in entity.validations
        )
        if high_mapping_ids and business_validation_count == 0:
            errors.append(
                f"{entity.id}: HIGH mappings require a business invariant validation."
            )
        for mapping in entity.mappings:
            if mapping.risk is RiskLevel.BLOCKED:
                errors.append(f"{mapping.id}: mapping risk is BLOCKED.")
            if mapping.approval.status is not ApprovalStatus.APPROVED:
                errors.append(f"{mapping.id}: mapping is {mapping.approval.status.value}.")
                continue
            expected = mapping_approval_hash(plan, mapping.id)
            if mapping.approval.approved_hash != expected:
                errors.append(f"{mapping.id}: approval hash is stale.")
            if mapping.risk is RiskLevel.HIGH:
                missing = set(mapping.issue_codes) - set(
                    mapping.approval.acknowledged_issue_codes
                )
                if missing:
                    errors.append(
                        f"{mapping.id}: unacknowledged HIGH issues {sorted(missing)}."
                    )
    return GateResult(allowed=not errors, errors=errors, warnings=warnings)

