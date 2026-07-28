from __future__ import annotations

import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import cast

from semigrate import __version__
from semigrate.canonical import sha256_file
from semigrate.compiler import CompiledMigration, compile_plan
from semigrate.governance import evaluate_gate
from semigrate.models import BundleFile, BundleManifest, MigrationPlan, RunManifest
from semigrate.serialization import dump_model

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
            f"<td>{row['mapping_id']}</td><td>{row['target']}</td>"
            f"<td>{row['transform']}</td><td>{row['risk']}</td>"
            f"<td>{row['approval']}</td>"
            "</tr>"
        )
    return (
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        "<title>semigrate risk report</title>"
        "<style>body{font:15px sans-serif;margin:3rem;color:#18201f}"
        "table{border-collapse:collapse;width:100%}th,td{padding:.6rem;"
        "border-bottom:1px solid #c9c3b5;text-align:left}th{font-size:.75rem;"
        "text-transform:uppercase}</style><body>"
        f"<h1>{report['plan_id']}</h1><p>Fingerprint: <code>"
        f"{report['plan_fingerprint']}</code></p>"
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
    if not checksum_path.is_file():
        raise ValueError("checksums.sha256 is missing")
    failures: list[str] = []
    expected_names: set[str] = set()
    for line in checksum_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        expected, separator, name = line.partition("  ")
        if not separator or "/" in name or "\\" in name or name in {".", ".."}:
            failures.append(f"Malformed checksum entry: {line}")
            continue
        expected_names.add(name)
        path = directory / name
        if not path.is_file():
            failures.append(f"Missing {name}")
        elif sha256_file(path) != expected:
            failures.append(f"Checksum mismatch: {name}")
    actual_names = {
        path.name
        for path in directory.iterdir()
        if path.is_file() and path.name != "checksums.sha256"
    }
    for unexpected in sorted(actual_names - expected_names):
        failures.append(f"Untracked file: {unexpected}")
    return failures
