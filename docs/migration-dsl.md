# MigrationPlan DSL

The public intermediate representation is a strict
`semigrate.io/v1alpha1` Pydantic model. Unknown fields are rejected.

```yaml
api_version: semigrate.io/v1alpha1
kind: MigrationPlan
metadata:
  id: orders-v2
  name: Orders v1 to v2
  compiler_version: 0.1.0
source_fingerprint: "sha256-of-source-ir"
target_fingerprint: "sha256-of-target-ir"
source_kind: ddl
target_postgres_major: 17
source_schema: legacy
target_schema: public
coverage: schema_only
allowed_reject_count: 0
entity_maps:
  - id: orders_to_orders
    source_table: legacy.orders
    target_table: public.orders
    row_identity: [id]
    write_policy: insert_only
    target_owned: true
    mappings:
      - id: order_id
        target: id
        transform: {kind: copy, source: id}
        null_policy: error
        error_policy: abort
        risk: LOW
        evidence: [exact_name, exact_type]
        issue_codes: []
        approval: {status: proposed, acknowledged_issue_codes: []}
    validations:
      - id: row_count
        kind: row_count
        target: public.orders
        required: true
risks: []
```

## Typed transforms

Supported transforms are `copy`, `cast`, `constant`, `scale_round`, `concat`,
`split_regex`, `enum_map`, `case_when`, `parse_datetime_timezone`, `lookup`,
`rekey_uuidv5`, `fk_remap`, `custom_expression`, and `ignore`.

Every transform declares NULL/error behavior at the mapping level. High-risk
transforms require issue-code acknowledgement and a business invariant. A user
may accept risk but cannot lower the compiler-assigned level or waive `BLOCKED`.

## Approval binding

An approval hash covers the mapping body, dependencies and validations, source
and target fingerprints, profile fingerprint, PostgreSQL major, and exact
compiler version. Editing any covered value makes the approval stale.

## Validation

Arbitrary validation SQL is intentionally unsupported. The DSL exposes typed
`row_count`, `not_null`, `unique`, `foreign_key`, `enum_coverage`,
`aggregate_compare`, `row_compare`, and `predicate` checks.
