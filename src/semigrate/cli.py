from __future__ import annotations

import json
import os
import re
import secrets
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, NoReturn
from uuid import uuid4

import typer

from semigrate.api import create_app
from semigrate.bundle import (
    build_bundle,
    compile_to_directory,
    verify_bundle,
)
from semigrate.canonical import sha256_file
from semigrate.compiler import compile_plan
from semigrate.governance import approve_mapping, evaluate_gate
from semigrate.inspectors import (
    CSVOptions,
    inspect_csv,
    inspect_ddl,
    inspect_postgresql,
    profile_csv,
)
from semigrate.matching import propose_plan
from semigrate.models import (
    DatasetProfile,
    DataSnapshotManifest,
    MigrationPlan,
    PlanMetadata,
    RunManifest,
    SchemaIR,
)
from semigrate.sandbox import run_ephemeral_postgres, syntax_check
from semigrate.serialization import dump_model, load_model

app = typer.Typer(
    name="semigrate",
    help="Compile reviewed semantic mappings into verifiable PostgreSQL bundles.",
    no_args_is_help=True,
)


def _safe_error(error: Exception) -> str:
    message = str(error)
    message = re.sub(
        r"(?i)(postgres(?:ql)?(?:\+psycopg)?://[^\s:/]+:)[^@\s]+@",
        r"\1***@",
        message,
    )
    return re.sub(r"(?i)(password\s*=\s*)[^\s]+", r"\1***", message)


def _fail(message: str, code: int = 2) -> NoReturn:
    typer.secho(message, fg=typer.colors.RED, err=True)
    raise typer.Exit(code)


@app.command()
def init(
    name: Annotated[str, typer.Argument(help="Project identifier")],
    root: Annotated[Path, typer.Option("--root")] = Path("."),
) -> None:
    """Initialize local state and a Git-native migration directory."""
    try:
        PlanMetadata(id=name, name=name)
    except Exception as exc:
        _fail(f"Invalid project identifier: {_safe_error(exc)}", 2)
    root = root.resolve()
    (root / ".semigrate" / "artifacts").mkdir(parents=True, exist_ok=True)
    (root / "semantic-migrations" / name).mkdir(parents=True, exist_ok=True)
    config = root / "semigrate.toml"
    if not config.exists():
        config.write_text(
            "[project]\n"
            f'name = "{name}"\n'
            "target_postgres_major = 17\n"
            'default_source_schema = "legacy"\n'
            'default_target_schema = "public"\n',
            encoding="utf-8",
            newline="\n",
        )
    typer.secho(f"Initialized {name} at {root}", fg=typer.colors.GREEN)


@app.command("inspect")
def inspect_command(
    source: Annotated[str, typer.Argument(help="DDL/CSV path or PostgreSQL DSN")],
    kind: Annotated[str, typer.Option("--kind", help="ddl, csv, or postgresql")] = "ddl",
    output: Annotated[Path, typer.Option("--output", "-o")] = Path("schema.json"),
    postgres_major: Annotated[int, typer.Option("--postgres-major")] = 17,
    schema: Annotated[list[str] | None, typer.Option("--schema")] = None,
    delimiter: Annotated[str | None, typer.Option("--delimiter")] = None,
    encoding: Annotated[str | None, typer.Option("--encoding")] = None,
) -> None:
    """Inspect a supported source into canonical SchemaIR."""
    try:
        if kind == "ddl":
            result = inspect_ddl(Path(source), postgres_major=postgres_major)
        elif kind == "csv":
            result = inspect_csv(
                Path(source),
                CSVOptions(delimiter=delimiter, encoding=encoding),
            )
        elif kind == "postgresql":
            result = inspect_postgresql(source, schemas=schema)
        else:
            _fail("kind must be ddl, csv, or postgresql")
            return
        dump_model(output, result)
    except Exception as exc:
        _fail(f"Inspection failed: {_safe_error(exc)}", 2)
    typer.echo(f"{output}  sha256:{result.fingerprint}")
    if result.blocked_objects:
        typer.secho(
            f"{len(result.blocked_objects)} unsupported objects are BLOCKED",
            fg=typer.colors.RED,
        )


@app.command()
def profile(
    csv_path: Annotated[Path, typer.Argument()],
    schema_path: Annotated[Path, typer.Argument()],
    output: Annotated[Path, typer.Option("--output", "-o")] = Path("profile.json"),
    sample_rows: Annotated[int, typer.Option("--sample-rows")] = 100_000,
    delimiter: Annotated[str | None, typer.Option("--delimiter")] = None,
) -> None:
    """Build a bounded local CSV profile; top values never leave this process by default."""
    try:
        schema = load_model(schema_path, SchemaIR)
        result = profile_csv(
            csv_path,
            schema,
            CSVOptions(sample_rows=sample_rows, delimiter=delimiter),
        )
        dump_model(output, result)
    except Exception as exc:
        _fail(f"Profile failed: {_safe_error(exc)}", 2)
    typer.echo(f"{output}  sha256:{result.fingerprint}")


@app.command("plan")
def plan_command(
    source_schema: Annotated[Path, typer.Argument()],
    target_schema: Annotated[Path, typer.Argument()],
    output: Annotated[Path, typer.Option("--output", "-o")],
    plan_id: Annotated[str | None, typer.Option("--id")] = None,
    name: Annotated[str | None, typer.Option("--name")] = None,
    target_postgres_major: Annotated[int | None, typer.Option("--target-postgres-major")] = None,
    allowed_reject_count: Annotated[int, typer.Option("--allowed-reject-count")] = 0,
    profile_path: Annotated[Path | None, typer.Option("--profile")] = None,
) -> None:
    """Generate deterministic, unapproved mapping candidates."""
    try:
        source = load_model(source_schema, SchemaIR)
        target = load_model(target_schema, SchemaIR)
        identifier = plan_id or output.parent.name or "migration"
        dataset_profile = (
            load_model(profile_path, DatasetProfile) if profile_path is not None else None
        )
        result = propose_plan(
            source,
            target,
            plan_id=identifier,
            name=name,
            target_postgres_major=target_postgres_major,
            profile=dataset_profile,
        )
        if allowed_reject_count < 0:
            _fail("--allowed-reject-count cannot be negative", 2)
        result.allowed_reject_count = allowed_reject_count
        dump_model(output, result)
    except Exception as exc:
        _fail(f"Plan generation failed: {_safe_error(exc)}", 2)
    mapping_count = sum(len(entity.mappings) for entity in result.entity_maps)
    typer.echo(f"{output}: {mapping_count} proposed mappings; fingerprint={result.fingerprint}")


@app.command()
def approve(
    plan_path: Annotated[Path, typer.Argument()],
    mapping_id: Annotated[str | None, typer.Option("--mapping")] = None,
    all_mappings: Annotated[bool, typer.Option("--all")] = False,
    reviewer: Annotated[str, typer.Option("--reviewer")] = os.environ.get(
        "GIT_AUTHOR_EMAIL", os.environ.get("USERNAME", "local-reviewer")
    ),
    acknowledge_high: Annotated[bool, typer.Option("--acknowledge-high")] = False,
    acknowledge_reject_threshold: Annotated[
        bool, typer.Option("--acknowledge-reject-threshold")
    ] = False,
) -> None:
    """Hash-bind an approval to exact mapping and plan context."""
    if not mapping_id and not all_mappings:
        _fail("Provide --mapping ID or --all")
    try:
        plan = load_model(plan_path, MigrationPlan)
        if acknowledge_reject_threshold:
            if plan.allowed_reject_count <= 0:
                _fail("No non-zero reject threshold to acknowledge", 2)
            plan.release_acknowledgements = sorted(
                {
                    *plan.release_acknowledgements,
                    "CSV_NONZERO_REJECT_THRESHOLD",
                }
            )
        ids = (
            [mapping_id]
            if mapping_id
            else [mapping.id for entity in plan.entity_maps for mapping in entity.mappings]
        )
        for current_id in ids:
            mapping = plan.mapping(current_id)
            acknowledgements = mapping.issue_codes if acknowledge_high else []
            approve_mapping(
                plan,
                current_id,
                reviewer=reviewer,
                acknowledge_issue_codes=acknowledgements,
            )
        dump_model(plan_path, plan)
    except Exception as exc:
        _fail(f"Approval failed: {_safe_error(exc)}", 3)
    typer.secho(f"Approved {len(ids)} mapping(s)", fg=typer.colors.GREEN)


@app.command()
def compile(
    plan_path: Annotated[Path, typer.Argument()],
    output: Annotated[Path, typer.Option("--output", "-o")],
) -> None:
    """Compile deterministic SQL without running it against production."""
    try:
        plan = load_model(plan_path, MigrationPlan)
        files = compile_to_directory(plan, output)
    except Exception as exc:
        _fail(f"Compilation failed: {_safe_error(exc)}", 4)
    typer.echo("\n".join(str(path) for path in files))


@app.command("test")
def test_command(
    plan_path: Annotated[Path, typer.Argument()],
    setup_sql: Annotated[Path | None, typer.Option("--setup-sql")] = None,
    docker: Annotated[bool, typer.Option("--docker")] = False,
    csv_path: Annotated[Path | None, typer.Option("--csv-path")] = None,
    run_report: Annotated[Path | None, typer.Option("--run-report")] = None,
) -> None:
    """Validate SQL syntax, and optionally run inside ephemeral PostgreSQL."""
    started_at = datetime.now(UTC)
    try:
        plan = load_model(plan_path, MigrationPlan)
        compiled = compile_plan(plan)
        errors = syntax_check(compiled)
        if errors:
            _fail("SQL syntax validation failed:\n" + "\n".join(errors), 4)
        diagnostics: list[str] = []
        status = "compiled"
        if docker:
            if setup_sql is None:
                _fail("--docker requires --setup-sql", 2)
            result = run_ephemeral_postgres(
                compiled,
                setup_sql=setup_sql.read_text(encoding="utf-8"),
                postgres_major=plan.target_postgres_major,
                plan=plan,
                csv_path=csv_path,
            )
            diagnostics.extend(result.diagnostics)
            if not result.passed:
                _fail("\n".join(result.diagnostics), 5)
            status = "passed"
        report = RunManifest(
            run_id=uuid4().hex,
            source_input_sha256=plan.source_input_sha256,
            plan_fingerprint=plan.fingerprint,
            compiler_version=plan.metadata.compiler_version,
            target_postgres_major=plan.target_postgres_major,
            status=status,
            sandboxed=docker,
            database_image=(f"postgres:{plan.target_postgres_major}-alpine" if docker else None),
            snapshot=DataSnapshotManifest(
                source_fingerprint=plan.source_fingerprint,
                profile_fingerprint=plan.profile_fingerprint,
                coverage=plan.coverage,
            ),
            started_at=started_at,
            completed_at=datetime.now(UTC),
            diagnostics=diagnostics,
        )
        destination = run_report or (
            Path(".semigrate") / "artifacts" / plan.metadata.id / "run-report.json"
        )
        dump_model(destination, report)
    except typer.Exit:
        raise
    except Exception as exc:
        _fail(f"Test failed: {_safe_error(exc)}", 4)
    typer.secho("SQL validation passed", fg=typer.colors.GREEN)


@app.command()
def bundle(
    plan_path: Annotated[Path, typer.Argument()],
    output: Annotated[Path, typer.Option("--output", "-o")],
    run_report: Annotated[Path | None, typer.Option("--run-report")] = None,
    allow_sample_release: Annotated[bool, typer.Option("--allow-sample-release")] = False,
) -> None:
    """Build a content-addressed bundle after the governance gate passes."""
    try:
        plan = load_model(plan_path, MigrationPlan)
        report_path = run_report or (
            Path(".semigrate") / "artifacts" / plan.metadata.id / "run-report.json"
        )
        run_manifest = load_model(report_path, RunManifest)
        manifest = build_bundle(
            plan,
            output,
            run_manifest=run_manifest,
            allow_sample_release=allow_sample_release,
        )
    except Exception as exc:
        _fail(f"Bundle failed: {_safe_error(exc)}", 3)
    typer.echo(json.dumps(manifest.model_dump(mode="json"), ensure_ascii=False, indent=2))


@app.command("verify-input")
def verify_input(
    plan_path: Annotated[Path, typer.Argument()],
    source_path: Annotated[Path, typer.Argument()],
) -> None:
    """Verify that a CSV input is the exact byte sequence bound to the plan."""
    try:
        plan = load_model(plan_path, MigrationPlan)
        if plan.source_kind != "csv" or plan.source_input_sha256 is None:
            _fail("verify-input is only available for checksum-bound CSV plans", 2)
        actual = sha256_file(source_path)
        if not secrets.compare_digest(actual, plan.source_input_sha256):
            _fail(
                f"Input drift: expected {plan.source_input_sha256}, got {actual}",
                6,
            )
    except typer.Exit:
        raise
    except Exception as exc:
        _fail(f"Input verification failed: {_safe_error(exc)}", 6)
    typer.secho("Input checksum verified", fg=typer.colors.GREEN)


@app.command()
def verify(directory: Annotated[Path, typer.Argument()]) -> None:
    """Verify every file named by checksums.sha256 and reject untracked files."""
    try:
        failures = verify_bundle(directory)
    except Exception as exc:
        _fail(f"Verification failed: {_safe_error(exc)}", 6)
    if failures:
        _fail("\n".join(failures), 6)
    typer.secho("Bundle verified", fg=typer.colors.GREEN)


@app.command()
def gate(
    plan_path: Annotated[Path, typer.Argument()],
    allow_sample_release: Annotated[bool, typer.Option("--allow-sample-release")] = False,
) -> None:
    """Show the exact release gate result without compiling."""
    plan = load_model(plan_path, MigrationPlan)
    result = evaluate_gate(plan, allow_sample_release=allow_sample_release)
    for warning in result.warnings:
        typer.secho(f"WARN  {warning}", fg=typer.colors.YELLOW)
    for error in result.errors:
        typer.secho(f"BLOCK {error}", fg=typer.colors.RED)
    if not result.allowed:
        raise typer.Exit(3)
    typer.secho("ALLOW", fg=typer.colors.GREEN)


@app.command()
def review(
    root: Annotated[Path, typer.Option("--root")] = Path("."),
    host: Annotated[str, typer.Option("--host")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port")] = 0,
) -> None:
    """Run the token-protected local review API and web workbench."""
    if host not in {"127.0.0.1", "localhost"}:
        _fail("v1 only binds the review server to loopback", 7)
    import uvicorn

    if port == 0:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", 0))
            port = int(probe.getsockname()[1])
    token = secrets.token_urlsafe(32)
    local_app = create_app(
        root.resolve(),
        token=token,
        allowed_origin=f"http://127.0.0.1:{port}",
    )
    typer.echo(f"Review URL: http://127.0.0.1:{port}/#token={token}")
    uvicorn.run(local_app, host="127.0.0.1", port=port, log_level="info")
