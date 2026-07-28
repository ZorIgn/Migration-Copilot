from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from semigrate.canonical import canonical_json, sha256_value
from semigrate.inspectors.ddl import inspect_ddl
from semigrate.models import ApprovalStatus, RiskLevel

ROOT = Path(__file__).resolve().parents[1]


def test_canonical_json_is_order_independent() -> None:
    left = {"b": [2, 1], "a": {"z": True}}
    right = {"a": {"z": True}, "b": [2, 1]}
    assert canonical_json(left) == canonical_json(right)
    assert sha256_value(left) == sha256_value(right)


def test_ddl_fingerprint_is_stable() -> None:
    schema = inspect_ddl(ROOT / "examples/ecommerce/source.sql", postgres_major=17)
    clone = schema.model_copy(deep=True)
    assert schema.fingerprint == clone.fingerprint
    assert schema.tables[0].identity_columns == ["id"]


def test_strict_models_reject_unknown_fields() -> None:
    schema = inspect_ddl(ROOT / "examples/ecommerce/source.sql", postgres_major=17)
    payload = schema.model_dump(mode="json")
    payload["surprise"] = True
    with pytest.raises(ValidationError):
        type(schema).model_validate(payload)


def test_risk_order_and_approval_values() -> None:
    assert RiskLevel.BLOCKED.rank > RiskLevel.HIGH.rank > RiskLevel.LOW.rank
    assert ApprovalStatus.PROPOSED.value == "proposed"
