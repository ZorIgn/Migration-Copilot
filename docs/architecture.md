# Architecture

Semantic Migration Compiler is a local-first compiler, not a production data
mover. Its stable boundary is the reviewed `MigrationPlan`; inspection,
profiling, candidate generation, SQL compilation, validation, and bundle
verification are replaceable stages around that intermediate representation.

```text
DDL / read-only PostgreSQL / CSV
              |
          SchemaIR
              |
    deterministic candidates
              |
       human-reviewed DSL
              |
        PostgreSQL compiler
              |
     sandbox + validation gate
              |
    content-addressed bundle
```

## Package boundaries

- `inspectors` normalizes supported inputs and emits explicit blocked objects.
- `matching` proposes candidates using deterministic name and type evidence.
- `models` owns versioned, strict Pydantic schemas for the public contract.
- `governance` binds approval hashes to mappings, dependencies, fingerprints,
  compiler version, and validation policy.
- `compiler` emits preflight, staging, migration, validation, and constrained
  rollback artifacts.
- `sandbox` validates SQL and can run a plan in an ephemeral PostgreSQL
  container.
- `bundle` creates deterministic files and rejects untracked or changed files.
- `api` and `web` expose the same review operations as the CLI.

## Determinism

Canonical JSON uses sorted keys, UTF-8, LF line endings, and compact separators.
YAML and generated SQL use stable iteration order. Approval timestamps and run
diagnostics are not part of the plan fingerprint. A bundle manifest records
which files are deterministic.

## Trust boundaries

The compiler trusts neither LLM output nor user-authored scalar expressions.
Both pass strict typed validation. Live database connections are inspection-only;
the sandbox writer constructs its own Testcontainers DSN and never accepts a
user-supplied write DSN.
