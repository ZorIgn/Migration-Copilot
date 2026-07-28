# ADR 0002: Versioned MigrationPlan intermediate representation

Status: accepted

Candidate generation and SQL emission are separated by a strict,
human-reviewed `semigrate.io/v1alpha1` model. This makes model providers
optional, allows deterministic compilation, and binds approvals to an exact
semantic decision instead of generated SQL text alone.

Unknown fields and unrecognized transforms fail validation. Breaking DSL changes
require a new API version and an explicit converter.
