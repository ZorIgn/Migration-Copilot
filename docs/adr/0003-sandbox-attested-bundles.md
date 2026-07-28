# ADR 0003: Sandbox-attested release bundles

Status: accepted

A release bundle requires a successful ephemeral PostgreSQL run whose plan
fingerprint, compiler version, and server major match the reviewed plan. Syntax
parsing alone produces only a `compiled` run and cannot satisfy the bundle gate.

The run manifest is evidence of the tested snapshot, not a production guarantee.
External execution repeats preflight and validation in one transaction.
