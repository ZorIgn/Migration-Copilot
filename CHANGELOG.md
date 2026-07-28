# Changelog

All notable changes follow Keep a Changelog. The project uses semantic
versioning after the v1 DSL is frozen.

## [Unreleased]

## [0.2.0] - 2026-07-28

### Added

- Canonical PostgreSQL/DDL/CSV schema inspection and fingerprints.
- Bounded CSV profiling with local PII classification.
- Deterministic mapping proposals and strict `semigrate.io/v1alpha1` DSL.
- Hash-bound human approvals, stale detection, and non-waivable blocked issues.
- PostgreSQL SQL compiler, ephemeral sandbox runner, typed validation, and
  constrained rollback generation.
- Sandbox-attested bundle gate and content-addressed bundle verification.
- Token-protected FastAPI review service and editorial React workbench.
- Optional fail-closed OpenAI Responses structured-output proposer.
- E-commerce, CRM import, multi-tenant, and blocked examples.

### Fixed

- Required validation failures now abort before commit and are rollback-probed.
- CSV bytes and profiles are bound to plans, approvals, runs, and bundles.
- Bundle verification enforces its required artifact set and manifest consistency.
- Live PostgreSQL inspection uses psycopg 3, records indexes, and blocks unsupported objects.
- Mapping review reports stale approvals accurately and ships inside the Python package.
- Scale factors, HTML reports, project identifiers, locks, and API concurrency were hardened.

## [0.1.0] - 2026-07-28

- Initial local-first alpha.
