from __future__ import annotations

import os
from pathlib import Path

import pytest

from semigrate.compiler import compile_plan
from semigrate.governance import approve_mapping
from semigrate.inspectors.ddl import inspect_ddl
from semigrate.inspectors.postgres import inspect_postgresql
from semigrate.matching import propose_plan
from semigrate.models import ValidationSpec
from semigrate.sandbox import run_ephemeral_postgres

ROOT = Path(__file__).resolve().parents[1]
DOCKER_ENABLED = os.environ.get("SEMIGRATE_DOCKER_TESTS") == "1"
pytestmark = pytest.mark.skipif(not DOCKER_ENABLED, reason="requires Docker")


def _major() -> int:
    return int(os.environ.get("SEMIGRATE_POSTGRES_MAJOR", "17"))


def test_live_inspector_and_failed_validation_rollback() -> None:
    import psycopg
    from testcontainers.community.postgres import PostgresContainer

    major = _major()
    with PostgresContainer(f"postgres:{major}-alpine") as container:
        dsn = container.get_connection_url().replace("postgresql+psycopg2://", "postgresql://")
        with psycopg.connect(dsn, autocommit=True) as connection:
            connection.execute(
                "CREATE TABLE public.inspector_subject ("
                "id bigint PRIMARY KEY, label text NOT NULL);"
                "CREATE INDEX inspector_subject_label_idx "
                "ON public.inspector_subject(label);"
                "CREATE VIEW public.inspector_subject_view AS "
                "SELECT id, label FROM public.inspector_subject;"
            )
        schema = inspect_postgresql(dsn, schemas=["public"])
        subject = schema.table("public.inspector_subject")
        assert any(
            constraint.name == "inspector_subject_label_idx" and constraint.kind == "index"
            for constraint in subject.constraints
        )
        assert any(item.reason_code == "PG_VIEW_UNSUPPORTED" for item in schema.blocked_objects)
        assert schema.inspection_warnings

    source = inspect_ddl(ROOT / "examples/ecommerce/source.sql", postgres_major=major)
    target = inspect_ddl(ROOT / "examples/ecommerce/target.sql", postgres_major=major)
    plan = propose_plan(
        source,
        target,
        plan_id=f"rollback-pg{major}",
        target_postgres_major=major,
    )
    entity = plan.entity_maps[0]
    entity.validations.append(
        ValidationSpec(
            id="forced_business_failure",
            kind="predicate",
            target=entity.target_table,
            columns=["amount_cents"],
            expression="amount_cents < 0",
            mapping_ids=[
                mapping.id for mapping in entity.mappings if mapping.target == "amount_cents"
            ],
        )
    )
    for mapping in entity.mappings:
        approve_mapping(
            plan,
            mapping.id,
            reviewer="docker-integration",
            acknowledge_issue_codes=mapping.issue_codes,
        )
    result = run_ephemeral_postgres(
        compile_plan(plan),
        setup_sql=(ROOT / "examples/ecommerce/setup.sql").read_text(encoding="utf-8"),
        postgres_major=major,
        plan=plan,
    )
    assert not result.passed
    assert result.rollback_verified
    assert any("Rollback verification passed" in item for item in result.diagnostics)
