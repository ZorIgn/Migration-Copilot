# ADR 0001: Local-first with no production apply

Status: accepted

The v1 product emits a reviewed migration bundle but never accepts a
user-supplied writable production DSN. Database migration mistakes are
high-impact, and correctness depends on business decisions outside the tool.

Live connections are inspection-only. All writes happen inside a container
created by the sandbox runner. A DBA or existing deployment system owns the
final transaction, backup, maintenance window, and recovery decision.
