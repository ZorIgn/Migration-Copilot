# Semantic Migration Compiler

`semigrate` turns an explicitly reviewed semantic mapping into a deterministic
PostgreSQL migration bundle. It supports PostgreSQL schema refactors and local
CSV imports, never exposes a production write command, and works without an LLM.

## Current capabilities

- Canonical schema IR and SHA-256 fingerprints.
- Conservative PostgreSQL DDL and CSV inspection.
- Bounded CSV profiling and deterministic field candidates.
- Versioned `semigrate.io/v1alpha1` migration DSL.
- Mapping-level risk, approval hashes, and stale detection.
- PostgreSQL preflight, migration, validation, and rollback-plan generation.
- Content-addressed bundles with checksum verification.
- Local CLI, FastAPI review API, and React workbench.
- Optional OpenAI Responses API structured-output proposer.

## Quick start

```powershell
uv sync --all-extras --frozen
uv run semigrate init demo
uv run semigrate inspect examples/ecommerce/source.sql --kind ddl --output source.schema.json
uv run semigrate inspect examples/ecommerce/target.sql --kind ddl --output target.schema.json
uv run semigrate plan source.schema.json target.schema.json --output semantic-migrations/demo/migration.yaml
uv run semigrate approve semantic-migrations/demo/migration.yaml --all
uv run semigrate compile semantic-migrations/demo/migration.yaml --output .semigrate/compiled
uv run semigrate test semantic-migrations/demo/migration.yaml --docker --setup-sql examples/ecommerce/setup.sql
uv run semigrate bundle semantic-migrations/demo/migration.yaml --output semantic-migrations/demo/bundle
uv run semigrate verify semantic-migrations/demo/bundle
```

A release bundle requires a successful ephemeral PostgreSQL run bound to the exact
plan fingerprint, compiler version, and PostgreSQL major. Syntax-only testing cannot
satisfy that gate. The generated SQL is for an external DBA or CI runner; `semigrate`
deliberately does not implement a production `apply` command.

## Safety model

- Live PostgreSQL inspection uses repeatable-read, read-only transactions.
- Remote LLM calls are optional and identifier/comment data is fail-closed.
- Unsupported objects are reported as `BLOCKED`; they are never silently ignored.
- Every bundle binds schema fingerprints, approvals, compiler version, and files.

See [docs/architecture.md](docs/architecture.md), [docs/security.md](docs/security.md),
and [docs/migration-dsl.md](docs/migration-dsl.md).

