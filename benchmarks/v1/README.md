# Benchmark v1

This fixed benchmark measures deterministic candidate quality independently of
the optional LLM proposer. Ground truth is intentionally small and auditable;
new cases must be reviewed rather than silently changing expected mappings.

Run:

```powershell
python benchmarks/v1/evaluate.py
```

The harness reports top-1 field mapping accuracy. Complex split/merge recall and
defect injection suites are tracked separately because the deterministic matcher
does not invent business semantics.
