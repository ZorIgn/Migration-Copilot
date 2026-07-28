from __future__ import annotations

import html
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import cast

from semigrate import __version__
from semigrate.canonical import sha256_file
from semigrate.compiler import CompiledMigration, compile_plan
from semigrate.governance import evaluate_gate
from semigrate.models import BundleFile, BundleManifest, MigrationPlan, RunManifest
from semigrate.serialization import dump_model, load_model

DETERMINISTIC_FILES = {
    "migration.yaml",
    "preflight.sql",
    "staging.sql",
    "load-template.psql",
    "migration.sql",
    "validation.sql",
    "rollback.sql",
    "rollback.md",
    "risk-report.json",
    "risk-report.html",
    "profile-summary.json",
    "manifest.json",
    "execution.md",
}


def _write_text(path: Path, text: str) -> None:
    path.write_text(text.replace("\r\n", "\n"), encoding="utf-8", newline="\n")


def _write_compiled(directory: Path, compiled: CompiledMigration) -> None:
    _write_text(directory / "preflight.sql", compiled.preflight_sql)
    _write_text(directory / "staging.sql", compiled.staging_sql)
    _write_text(directory / "load-template.psql", compiled.load_template_psql)
    _write_text(directory / "migration.sql", compiled.migration_sql)
    _write_text(directory / "validation.sql", compiled.validation_sql)
    _write_text(directory / "execution.md", compiled.execution_markdown)
    if compiled.rollback_sql is not None:
        _write_text(directory / "rollback.sql", compiled.rollback_sql)
    else:
        _write_text(directory / "rollback.md", compiled.rollback_markdown or "")


def compile_to_directory(plan: MigrationPlan, output: Path) -> list[Path]:
    if output.exists() and any(output.iterdir()):
        raise FileExistsError(f"Refusing to mix compiled output with existing files in {output}")
    output.mkdir(parents=True, exist_ok=True)
    compiled = compile_plan(plan)
    _write_compiled(output, compiled)
    dump_model(output / "migration.yaml", plan)
    return sorted(path for path in output.iterdir() if path.is_file())


def _risk_report(plan: MigrationPlan) -> dict[str, object]:
    mapping_rows = []
    for entity in plan.entity_maps:
        for mapping in entity.mappings:
            mapping_rows.append(
                {
                    "entity": entity.id,
                    "mapping_id": mapping.id,
                    "target": mapping.target,
                    "transform": mapping.transform.kind,
                    "risk": mapping.risk.value,
                    "approval": mapping.approval.status.value,
                    "issues": mapping.issue_codes,
                    "evidence": mapping.evidence,
                }
            )
    return {
        "plan_id": plan.metadata.id,
        "plan_fingerprint": plan.fingerprint,
        "coverage": plan.coverage,
        "blocked": [
            risk.model_dump(mode="json") for risk in plan.risks if risk.level.value == "BLOCKED"
        ],
        "mappings": mapping_rows,
    }


def _risk_html(report: dict[str, object]) -> str:
    rows: list[str] = []
    for mapping in cast(list[dict[str, object]], report["mappings"]):
        row = mapping
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(row['mapping_id']))}</td>"
            f"<td>{html.escape(str(row['target']))}</td>"
            f"<td>{html.escape(str(row['transform']))}</td>"
            f"<td>{html.escape(str(row['risk']))}</td>"
            f"<td>{html.escape(str(row['approval']))}</td>"
            "</tr>"
        )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        "<title>semigrate risk report</title>"
        "<style>body{font:15px sans-serif;margin:3rem;color:#18201f}"
        "table{border-collapse:collapse;width:100%}th,td{padding:.6rem;"
        "border-bottom:1px solid #c9c3b5;text-align:left}th{font-size:.75rem;"
        "text-transform:uppercase}</style><body>"
        f"<h1>{html.escape(str(report['plan_id']))}</h1><p>Fingerprint: <code>"
        f"{html.escape(str(report['plan_fingerprint']))}</code></p>"
        "<table><thead><tr><th>Mapping</th><th>Target</th><th>Transform</th>"
        "<th>Risk</th><th>Approval</th></tr></thead><tbody>"
        + "".join(rows)
        + "</tbody></table></body></html>\n"
    )


def build_bundle(
    plan: MigrationPlan,
    output: Path,
    *,
    run_manifest: RunManifest,
    allow_sample_release: bool = False,
) -> BundleManifest:
    gate = evaluate_gate(plan, allow_sample_release=allow_sample_release)
    run_errors: list[str] = []
    if run_manifest.status != "passed" or not run_manifest.sandboxed:
        run_errors.append("A passed PostgreSQL sandbox run is required.")
    if run_manifest.plan_fingerprint != plan.fingerprint:
        run_errors.append("Sandbox run is stale for the current plan fingerprint.")
    if run_manifest.compiler_version != plan.metadata.compiler_version:
        run_errors.append("Sandbox run used a different compiler version.")
    if run_manifest.target_postgres_major != plan.target_postgres_major:
        run_errors.append("Sandbox run used a different PostgreSQL major.")
    errors = [*gate.errors, *run_errors]
    if errors:
        raise ValueError("Bundle gate failed:\n- " + "\n- ".join(errors))
    if output.exists():
        raise FileExistsError(f"Refusing to replace existing bundle {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    temp_root = Path(
        tempfile.mkdtemp(prefix=f".{output.name}.tmp-", dir=str(output.parent.resolve()))
    )
    try:
        compile_to_directory(plan, temp_root)
        report = _risk_report(plan)
        _write_text(
            temp_root / "risk-report.json",
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )
        _write_text(temp_root / "risk-report.html", _risk_html(report))
        _write_text(
            temp_root / "profile-summary.json",
            json.dumps(
                {
                    "source_fingerprint": plan.source_fingerprint,
                    "profile_fingerprint": plan.profile_fingerprint,
                    "coverage": plan.coverage,
                    "raw_samples_included": False,
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
        )
        dump_model(temp_root / "run-report.json", run_manifest)
        initial_files = sorted(path for path in temp_root.iterdir() if path.is_file())
        manifest = BundleManifest(
            plan_id=plan.metadata.id,
            plan_fingerprint=plan.fingerprint,
            source_input_sha256=plan.source_input_sha256,
            compiler_version=__version__,
            target_postgres_major=plan.target_postgres_major,
            coverage=plan.coverage,
            files=[
                BundleFile(
                    path=path.name,
                    sha256=sha256_file(path),
                    deterministic=path.name in DETERMINISTIC_FILES,
                )
                for path in initial_files
            ],
        )
        dump_model(temp_root / "manifest.json", manifest)
        checksum_files = sorted(
            path
            for path in temp_root.iterdir()
            if path.is_file() and path.name != "checksums.sha256"
        )
        checksum_text = "".join(f"{sha256_file(path)}  {path.name}\n" for path in checksum_files)
        _write_text(temp_root / "checksums.sha256", checksum_text)
        os.replace(temp_root, output)
    except Exception:
        shutil.rmtree(temp_root, ignore_errors=True)
        raise
    return manifest


def verify_bundle(directory: Path) -> list[str]:
    checksum_path = directory / "checksums.sha256"
    if not directory.is_dir():
        raise ValueError(f"Bundle directory does not exist: {directory}")
    if not checksum_path.is_file():
        raise ValueError("checksums.sha256 is missing")
    failures: list[str] = []
    expected_names: set[str] = set()
    expected_hashes: dict[str, str] = {}
    for line in checksum_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        expected, separator, name = line.partition("  ")
        malformed = (
            not separator
            or not re.fullmatch(r"[0-9a-f]{64}", expected)
            or "/" in name
            or "\\" in name
            or name in {".", ".."}
            or name in expected_names
        )
        if malformed:
            failures.append(f"Malformed checksum entry: {line}")
            continue
        expected_names.add(name)
        expected_hashes[name] = expected
        candidate = directory / name
        if not candidate.is_file():
            failures.append(f"Missing {name}")
        elif sha256_file(candidate) != expected:
            failures.append(f"Checksum mismatch: {name}")

    base_required = {
        "migration.yaml",
        "preflight.sql",
        "staging.sql",
        "load-template.psql",
        "migration.sql",
        "validation.sql",
        "risk-report.json",
        "risk-report.html",
        "profile-summary.json",
        "run-report.json",
        "manifest.json",
        "execution.md",
    }
    missing_required = base_required - expected_names
    failures.extend(
        f"Required bundle file is untracked: {name}" for name in sorted(missing_required)
    )
    rollback_files = expected_names & {"rollback.sql", "rollback.md"}
    if len(rollback_files) != 1:
        failures.append("Bundle must track exactly one of rollback.sql or rollback.md")

    actual_names = {
        candidate.name
        for candidate in directory.iterdir()
        if candidate.is_file() and candidate.name != "checksums.sha256"
    }
    for unexpected in sorted(actual_names - expected_names):
        failures.append(f"Untracked file: {unexpected}")

    manifest_path = directory / "manifest.json"
    plan_path = directory / "migration.yaml"
    if manifest_path.is_file():
        try:
            manifest = load_model(manifest_path, BundleManifest)
        except Exception as exc:
            failures.append(f"Invalid manifest.json: {exc}")
        else:
            listed = {item.path: item.sha256 for item in manifest.files}
            manifest_expected = expected_names - {"manifest.json"}
            if set(listed) != manifest_expected:
                failures.append("manifest.json file set does not match checksums.sha256")
            for name, digest in listed.items():
                if expected_hashes.get(name) != digest:
                    failures.append(f"Manifest checksum mismatch: {name}")
            if plan_path.is_file():
                try:
                    plan = load_model(plan_path, MigrationPlan)
                except Exception as exc:
                    failures.append(f"Invalid migration.yaml: {exc}")
                else:
                    if manifest.plan_id != plan.metadata.id:
                        failures.append("Manifest plan_id does not match migration.yaml")
                    if manifest.plan_fingerprint != plan.fingerprint:
                        failures.append("Manifest plan fingerprint does not match migration.yaml")
                    if manifest.source_input_sha256 != plan.source_input_sha256:
                        failures.append("Manifest input checksum does not match migration.yaml")
    return failures
