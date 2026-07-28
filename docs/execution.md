# External execution contract

The release bundle is reviewed and executed by a DBA or an existing CI/CD
system. Run all SQL in one `psql` session with `ON_ERROR_STOP=1`.

1. Run `semigrate verify <bundle>`.
2. Verify the target server major and input fingerprint.
3. For CSV mode, run `semigrate verify-input <plan> <csv>` and supply a file
   whose byte SHA-256 matches the manifest.
4. Execute `preflight.sql`.
5. Execute `staging.sql` and `load-template.psql` when present.
6. Execute `migration.sql`.
7. Execute `validation.sql`, which commits only after required checks pass.

`preflight.sql` acquires a plan-derived advisory transaction lock. `insert_only`
plans assert that owned targets are empty. Any failure aborts the transaction.

Rollback SQL is emitted only for exclusive, empty-target, insert-only plans with
deterministic identity. All other plans receive `rollback.md` describing the
required external backup recovery.
