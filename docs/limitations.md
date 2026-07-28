# v1 limitations

The compiler deliberately blocks the following instead of guessing:

- PostgreSQL partitions, domains, composite/range types, custom collations, and
  extension-managed objects.
- Triggers, functions, procedures, views, and materialized views.
- Multi-source fusion, many-to-many joins, aggregation migrations, and fuzzy
  entity matching.
- Lookup CSV staging; v0.2 only supports exact equality lookup against a source
  table in the same connection.
- Unstable row identity for sampling, upsert, re-keying, or FK remapping.
- Arbitrary SQL or Python transformations.
- JSON/array structural rewrites beyond identity copy and lossless JSON to JSONB.
- Named timezone conversion; v0.2 only compiles UTC/GMT datetime transforms
  because DST gap/fold resolution cannot be inferred safely.
- Plans spanning more than one selected source or target schema.
- CDC, dual writes, zero-downtime cutover, and production execution.

PostgreSQL live profiling, deterministic bottom-k sampling and FK-closure
materialization are not implemented in v0.2. CSV profiling is bounded and local.

PostgreSQL source and target schemas must ultimately be visible in the same
external PostgreSQL session. Cross-instance transport is left to a DBA-controlled
staging process.
