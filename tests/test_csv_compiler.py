from __future__ import annotations

from pathlib import Path

import pytest

from semigrate.compiler import compile_plan
from semigrate.governance import approve_mapping, evaluate_gate
from semigrate.inspectors.csv import inspect_csv
from semigrate.inspectors.ddl import inspect_ddl
from semigrate.matching import propose_plan

ROOT = Path(__file__).resolve().parents[1]


def csv_plan():
    source = inspect_csv(ROOT / "examples/crm_import/customers.csv")
    target = inspect_ddl(ROOT / "examples/crm_import/target.sql", postgres_major=17)
    plan = propose_plan(source, target, plan_id="crm")
    plan.allowed_reject_count = 1
    plan.release_acknowledgements = ["CSV_NONZERO_REJECT_THRESHOLD"]
    for entity in plan.entity_maps:
        for mapping in entity.mappings:
            approve_mapping(
                plan,
                mapping.id,
                reviewer="reviewer@example.test",
                acknowledge_issue_codes=mapping.issue_codes,
            )
    return plan


def test_csv_compiler_preserves_header_order_and_quarantines() -> None:
    plan = csv_plan()
    assert evaluate_gate(plan).allowed
    compiled = compile_plan(plan)
    assert (
        '"Customer ID", "Full Name", "Mobile", "Customer Tier", "Annual Spend"'
        in compiled.load_template_psql
    )
    assert 'INSERT INTO "staging"."__semigrate_quarantine"' in compiled.migration_sql
    assert "pg_input_is_valid" in compiled.migration_sql
    assert "csv_reject_threshold" in compiled.validation_sql
    assert 'count(*) FROM "staging"."__semigrate_quarantine"' in compiled.validation_sql


def test_nonzero_reject_threshold_requires_release_acknowledgement() -> None:
    plan = csv_plan()
    plan.release_acknowledgements = []
    assert not evaluate_gate(plan).allowed


def test_unsafe_cast_type_is_rejected() -> None:
    plan = csv_plan()
    cast_mapping = next(
        mapping
        for entity in plan.entity_maps
        for mapping in entity.mappings
        if mapping.transform.kind == "cast"
    )
    cast_mapping.transform.target_type = "numeric); DROP TABLE customers; --"
    with pytest.raises(ValueError, match="unsafe PostgreSQL type"):
        compile_plan(plan)
