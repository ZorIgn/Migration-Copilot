from __future__ import annotations

import json
from pathlib import Path

from semigrate.inspectors.csv import inspect_csv
from semigrate.inspectors.ddl import inspect_ddl
from semigrate.matching import propose_plan

ROOT = Path(__file__).resolve().parents[2]


def source_name(mapping) -> str | None:
    transform = mapping.transform
    if hasattr(transform, "source"):
        return str(transform.source)
    return None


def main() -> int:
    cases = json.loads((ROOT / "benchmarks/v1/cases.json").read_text(encoding="utf-8"))
    correct = 0
    total = 0
    for case in cases:
        source_path = ROOT / case["source"]
        target_path = ROOT / case["target"]
        source = (
            inspect_csv(source_path)
            if source_path.suffix == ".csv"
            else inspect_ddl(source_path, postgres_major=17)
        )
        target = inspect_ddl(target_path, postgres_major=17)
        plan = propose_plan(source, target, plan_id=case["id"])
        actual = {
            mapping.target: source_name(mapping)
            for entity in plan.entity_maps
            for mapping in entity.mappings
        }
        for target_name, expected_source in case["expected"].items():
            total += 1
            correct += actual.get(target_name) == expected_source
    accuracy = correct / total if total else 0
    print(
        json.dumps(
            {"correct": correct, "total": total, "top1_accuracy": accuracy},
            indent=2,
        )
    )
    return 0 if accuracy >= 0.90 else 1


if __name__ == "__main__":
    raise SystemExit(main())
