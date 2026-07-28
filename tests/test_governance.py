from __future__ import annotations

from pathlib import Path

from semigrate.governance import (
    approve_mapping,
    evaluate_gate,
    refresh_stale_approvals,
)
from semigrate.inspectors.ddl import inspect_ddl
from semigrate.matching import propose_plan
from semigrate.models import ApprovalStatus, EnumMapTransform, RiskLevel

ROOT = Path(__file__).resolve().parents[1]


def _plan():
    source = inspect_ddl(ROOT / "examples/ecommerce/source.sql", postgres_major=17)
    target = inspect_ddl(ROOT / "examples/ecommerce/target.sql", postgres_major=17)
    return propose_plan(source, target, plan_id="ecommerce")


def test_all_mappings_require_approval() -> None:
    plan = _plan()
    assert not evaluate_gate(plan).allowed
    for entity in plan.entity_maps:
        for mapping in entity.mappings:
            approve_mapping(
                plan,
                mapping.id,
                reviewer="reviewer@example.test",
                acknowledge_issue_codes=mapping.issue_codes,
            )
    assert evaluate_gate(plan).allowed


def test_approval_goes_stale_after_mapping_change() -> None:
    plan = _plan()
    mapping = plan.entity_maps[0].mappings[0]
    approve_mapping(plan, mapping.id, reviewer="reviewer@example.test")
    mapping.evidence.append("new-evidence")
    assert refresh_stale_approvals(plan) == [mapping.id]
    assert mapping.approval.status is ApprovalStatus.STALE


def test_risk_cannot_be_declared_below_transform_minimum() -> None:
    plan = _plan()
    mapping = plan.entity_maps[0].mappings[0]
    mapping.transform = EnumMapTransform(
        source="id", values={"1": "one"}, else_behavior="error"
    )
    mapping.risk = RiskLevel.LOW
    try:
        approve_mapping(plan, mapping.id, reviewer="reviewer@example.test")
    except ValueError as exc:
        assert "requires at least HIGH" in str(exc)
    else:
        raise AssertionError("risk downgrade was accepted")


def test_entity_validation_change_stales_every_bound_approval() -> None:
    plan = _plan()
    entity = plan.entity_maps[0]
    for mapping in entity.mappings:
        approve_mapping(
            plan,
            mapping.id,
            reviewer="reviewer@example.test",
            acknowledge_issue_codes=mapping.issue_codes,
        )
    entity.validations[0].required = False
    assert set(refresh_stale_approvals(plan)) == {
        mapping.id for mapping in entity.mappings
    }
