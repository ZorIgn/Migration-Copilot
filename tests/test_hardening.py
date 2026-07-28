from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from typer.testing import CliRunner

from semigrate.bundle import _risk_html, build_bundle, verify_bundle
from semigrate.cli import _safe_error, app
from semigrate.compiler import _round_expression, compile_plan
from semigrate.governance import approve_mapping, evaluate_gate
from semigrate.inspectors.csv import inspect_csv, profile_csv
from semigrate.inspectors.ddl import inspect_ddl
from semigrate.matching import propose_plan
from semigrate.models import (
    DataSnapshotManifest,
    DateTimeTransform,
    MigrationPlan,
    RunManifest,
    ScaleRoundTransform,
)
from semigrate.serialization import dump_model
from semigrate.state import StateStore

ROOT = Path(__file__).resolve().parents[1]


def _approved_plan():
    source = inspect_ddl(ROOT / "examples/ecommerce/source.sql", postgres_major=17)
    target = inspect_ddl(ROOT / "examples/ecommerce/target.sql", postgres_major=17)
    plan = propose_plan(source, target, plan_id="hardening")
    for entity in plan.entity_maps:
        for mapping in entity.mappings:
            approve_mapping(
                plan,
                mapping.id,
                reviewer="security-reviewer",
                acknowledge_issue_codes=mapping.issue_codes,
            )
    return plan


def _passed_run(plan) -> RunManifest:
    return RunManifest(
        run_id="hardening-run",
        plan_fingerprint=plan.fingerprint,
        source_input_sha256=plan.source_input_sha256,
        compiler_version=plan.metadata.compiler_version,
        target_postgres_major=plan.target_postgres_major,
        status="passed",
        sandboxed=True,
        snapshot=DataSnapshotManifest(
            source_fingerprint=plan.source_fingerprint,
            profile_fingerprint=plan.profile_fingerprint,
            coverage=plan.coverage,
        ),
    )


def test_required_validations_raise_before_commit() -> None:
    sql = compile_plan(_approved_plan()).validation_sql
    assert "Required semigrate validation failed" in sql
    assert sql.index("RAISE EXCEPTION") < sql.rindex("COMMIT;")
    assert "__semigrate_validation_results" in sql


def test_scale_factor_is_parsed_as_a_finite_decimal() -> None:
    plan = _approved_plan()
    mapping = plan.entity_maps[0].mappings[0]
    mapping.transform = ScaleRoundTransform(
        source="id",
        factor="1); DROP TABLE orders; --",
        scale=0,
        rounding="HALF_UP",
    )
    with pytest.raises(ValueError, match="Invalid numeric scale factor"):
        compile_plan(plan)


@given(
    st.decimals(
        min_value="-1000000",
        max_value="1000000",
        places=6,
        allow_nan=False,
        allow_infinity=False,
    )
)
def test_scale_factor_property_never_emits_statement_boundaries(factor) -> None:
    expression = _round_expression('"s"."amount"', str(factor), 2, "HALF_UP")
    assert ";" not in expression
    assert "--" not in expression
    assert str(factor) in expression


def test_named_timezone_is_blocked_by_gate_and_compiler() -> None:
    plan = _approved_plan()
    mapping = plan.entity_maps[0].mappings[0]
    mapping.transform = DateTimeTransform(
        source="id",
        source_format="YYYY",
        source_timezone="America/New_York",
    )
    mapping.risk = "MEDIUM"
    gate = evaluate_gate(plan)
    assert any("DST_POLICY_UNRESOLVED" in error for error in gate.errors)
    with pytest.raises(ValueError, match="DST_POLICY_UNRESOLVED"):
        compile_plan(plan)


def test_lookup_contract_is_bound_and_preflight_checks_data() -> None:
    plan = _approved_plan()
    payload = plan.model_dump(mode="json")
    entity = payload["entity_maps"][0]
    fingerprint = "0" * 64
    entity["lookups"] = [
        {
            "name": "status_lookup",
            "kind": "source_table",
            "location": "legacy.status_lookup",
            "fingerprint": fingerprint,
            "key_columns": ["legacy_status"],
        }
    ]
    mapping = entity["mappings"][0]
    mapping["transform"] = {
        "kind": "lookup",
        "source": "id",
        "lookup_name": "status_lookup",
        "lookup_key": "legacy_status",
        "lookup_value": "new_status",
        "lookup_fingerprint": fingerprint,
        "missing": "error",
    }
    mapping["risk"] = "HIGH"
    mapping["approval"]["status"] = "proposed"
    rebuilt = MigrationPlan.model_validate(payload)
    sql = compile_plan(rebuilt).preflight_sql
    assert "Lookup key is not unique" in sql
    assert "Lookup coverage is incomplete" in sql

    mapping["transform"]["lookup_fingerprint"] = "f" * 64
    with pytest.raises(ValueError, match="lookup fingerprint does not match"):
        MigrationPlan.model_validate(payload)


def test_csv_plan_binds_bytes_and_profile(tmp_path: Path) -> None:
    csv_path = ROOT / "examples/crm_import/customers.csv"
    source = inspect_csv(csv_path)
    profile = profile_csv(csv_path, source)
    target = inspect_ddl(ROOT / "examples/crm_import/target.sql", postgres_major=17)
    plan = propose_plan(source, target, plan_id="crm-profiled", profile=profile)
    assert plan.source_input_sha256 == source.input_fingerprint
    assert plan.profile_fingerprint == profile.fingerprint
    assert plan.coverage == profile.coverage
    assert any(
        evidence.startswith("profile_null_rate=")
        for entity in plan.entity_maps
        for mapping in entity.mappings
        for evidence in mapping.evidence
    )

    plan_path = tmp_path / "migration.yaml"
    dump_model(plan_path, plan)
    runner = CliRunner()
    assert runner.invoke(app, ["verify-input", str(plan_path), str(csv_path)]).exit_code == 0
    changed = tmp_path / "changed.csv"
    changed.write_bytes(csv_path.read_bytes() + b"\n")
    result = runner.invoke(app, ["verify-input", str(plan_path), str(changed)])
    assert result.exit_code == 6
    assert "Input drift" in result.output


def test_bundle_verification_rejects_deleted_artifacts(tmp_path: Path) -> None:
    plan = _approved_plan()
    output = tmp_path / "bundle"
    build_bundle(plan, output, run_manifest=_passed_run(plan))
    (output / "migration.sql").unlink()
    checksum_path = output / "checksums.sha256"
    checksum_path.write_text(
        "".join(
            line
            for line in checksum_path.read_text(encoding="utf-8").splitlines(keepends=True)
            if not line.endswith("  migration.sql\n")
        ),
        encoding="utf-8",
    )
    failures = verify_bundle(output)
    assert "Required bundle file is untracked: migration.sql" in failures
    assert "manifest.json file set does not match checksums.sha256" in failures


def test_risk_report_escapes_untrusted_values() -> None:
    rendered = _risk_html(
        {
            "plan_id": "<script>alert(1)</script>",
            "plan_fingerprint": "0" * 64,
            "mappings": [
                {
                    "mapping_id": "<img src=x>",
                    "target": "<b>target</b>",
                    "transform": "copy",
                    "risk": "LOW",
                    "approval": "proposed",
                }
            ],
        }
    )
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert "<img" not in rendered


def test_stale_project_lock_is_recovered(tmp_path: Path) -> None:
    store = StateStore(tmp_path)
    store.lock_path.write_text("99999999", encoding="ascii")
    with store.write_lock():
        assert store.lock_path.is_file()
    assert not store.lock_path.exists()


def test_cli_error_redacts_database_passwords() -> None:
    message = _safe_error(
        RuntimeError(
            "postgresql+psycopg://alice:super-secret@db.example/app "
            "password=another-secret"
        )
    )
    assert "super-secret" not in message
    assert "another-secret" not in message
    assert message.count("***") == 2


def test_invalid_plan_identifier_is_rejected_before_writing(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["init", "../escape", "--root", str(tmp_path)])
    assert result.exit_code == 2
    assert not (tmp_path.parent / "escape").exists()
