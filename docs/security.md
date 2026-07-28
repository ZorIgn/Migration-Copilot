# Security model

## Guarantees

- Live PostgreSQL inspection begins a `REPEATABLE READ READ ONLY` transaction.
- Inspection sets statement, lock, and idle-in-transaction timeouts.
- Unsupported DDL becomes a stable `BLOCKED` issue.
- There is no production `apply` command or arbitrary write DSN.
- Remote LLM mode aliases identifiers and removes comments and raw values unless
  an explicit version-controlled allowlist permits a field.
- Scalar expressions reject subqueries, DDL, DML, semicolons, undeclared columns,
  and volatile functions.
- Review approvals become stale when their canonical mapping context changes.
- Bundle verification checks every manifest file and rejects untracked files.
- The review server binds to loopback and requires a random bearer token.

## Non-guarantees

Checksums detect accidental or unauthorized modification after bundle creation;
they are not signatures and do not identify an author. Sandbox success proves
the tested snapshot and PostgreSQL major, not future production state. The tool
does not claim zero-downtime migration, legal compliance, or automatic business
meaning discovery.

## Secret handling

DSNs are accepted through CLI arguments or environment references and are never
serialized into plans or bundles. The API redacts authorization headers and does
not return connection strings. `.semigrate/` is local state and is ignored by
Git.

## Reporting vulnerabilities

Do not open a public issue containing credentials or production data. Report the
minimal reproduction privately to the repository owner and rotate any exposed
secret immediately.
