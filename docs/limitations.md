# v1 limitations

The compiler deliberately blocks the following instead of guessing:

- PostgreSQL partitions, domains, composite/range types, custom collations, and
  extension-managed objects.
- Triggers, functions, procedures, views, and materialized views.
- Multi-source fusion, many-to-many joins, aggregation migrations, and fuzzy
  entity matching.
- Unstable row identity for sampling, upsert, re-keying, or FK remapping.
- Arbitrary SQL or Python transformations.
- JSON/array structural rewrites beyond identity copy and lossless JSON to JSONB.
- CDC, dual writes, zero-downtime cutover, and production execution.

PostgreSQL and CSV sources must ultimately be visible in the same external
PostgreSQL session. Cross-instance transport is left to a DBA-controlled staging
process.
