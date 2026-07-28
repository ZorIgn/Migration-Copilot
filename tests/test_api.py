from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from semigrate.api import create_app
from semigrate.governance import approve_mapping
from semigrate.inspectors.ddl import inspect_ddl
from semigrate.matching import propose_plan
from semigrate.serialization import dump_model


def test_api_requires_bearer_token(tmp_path: Path) -> None:
    app = create_app(tmp_path, token="secret", allowed_origin="http://127.0.0.1:8765")
    client = TestClient(app)
    assert client.get("/api/health").status_code == 401
    response = client.get(
        "/api/health",
        headers={"Authorization": "Bearer secret"},
    )
    assert response.status_code == 200
    assert response.json()["ok"] is True


def _write_plan(root: Path) -> tuple[str, str]:
    fixture_root = Path(__file__).resolve().parents[1] / "examples" / "ecommerce"
    source = inspect_ddl(fixture_root / "source.sql", postgres_major=17)
    target = inspect_ddl(fixture_root / "target.sql", postgres_major=17)
    plan = propose_plan(source, target, plan_id="api-plan")
    mapping = plan.entity_maps[0].mappings[0]
    approve_mapping(plan, mapping.id, reviewer="initial-reviewer")
    dump_model(root / "semantic-migrations" / "api-plan" / "migration.yaml", plan)
    return plan.metadata.id, mapping.id


def test_mapping_edit_clears_prior_approval(tmp_path: Path) -> None:
    plan_id, mapping_id = _write_plan(tmp_path)
    app = create_app(tmp_path, token="secret", allowed_origin="http://127.0.0.1:8765")
    client = TestClient(app)
    headers = {"Authorization": "Bearer secret"}
    detail = client.get(f"/api/plans/{plan_id}", headers=headers).json()
    mapping = detail["plan"]["entity_maps"][0]["mappings"][0]
    mapping["evidence"].append("reviewer-edited")
    response = client.patch(
        f"/api/plans/{plan_id}/mappings/{mapping_id}",
        headers=headers,
        json={"mapping": mapping},
    )
    assert response.status_code == 200
    assert response.json()["approval_status"] == "proposed"
    refreshed = client.get(f"/api/plans/{plan_id}", headers=headers).json()
    assert refreshed["plan"]["entity_maps"][0]["mappings"][0]["approval"]["status"] == "proposed"


def test_api_rejects_path_escape(tmp_path: Path) -> None:
    app = create_app(tmp_path, token="secret", allowed_origin="http://127.0.0.1:8765")
    client = TestClient(app)
    response = client.get(
        "/api/plans/../../outside",
        headers={"Authorization": "Bearer secret"},
    )
    assert response.status_code in {400, 404}
