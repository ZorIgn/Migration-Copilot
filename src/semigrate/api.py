from __future__ import annotations

import json
import secrets
from collections.abc import Iterator
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field

from semigrate.bundle import build_bundle, compile_to_directory
from semigrate.governance import approve_mapping, evaluate_gate
from semigrate.models import MigrationPlan
from semigrate.serialization import dump_model, load_model
from semigrate.state import StateStore


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mapping_id: str
    reviewer: str
    acknowledge_issue_codes: list[str] = Field(default_factory=list)


class BundleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    allow_sample_release: bool = False


def _plan_files(project_root: Path) -> list[Path]:
    root = project_root / "semantic-migrations"
    if not root.exists():
        return []
    return sorted(root.glob("*/migration.yaml"))


def _find_plan(project_root: Path, plan_id: str) -> tuple[Path, MigrationPlan]:
    for path in _plan_files(project_root):
        plan = load_model(path, MigrationPlan)
        if plan.metadata.id == plan_id:
            return path, plan
    raise HTTPException(status_code=404, detail="Unknown plan")


def create_app(
    project_root: Path,
    *,
    token: str | None = None,
    allowed_origin: str = "http://127.0.0.1",
) -> FastAPI:
    project_root = project_root.resolve()
    token = token or secrets.token_urlsafe(32)
    store = StateStore(project_root)
    app = FastAPI(title="Semantic Migration Compiler", version="0.1.0")
    app.state.session_token = token
    app.state.project_root = project_root
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[allowed_origin],
        allow_credentials=False,
        allow_methods=["GET", "POST"],
        allow_headers=["Authorization", "Content-Type"],
    )

    def authorize(authorization: str | None = Header(default=None)) -> None:
        expected = f"Bearer {token}"
        if not authorization or not secrets.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="Invalid local session token")

    @app.get("/api/health")
    def health(_: None = Depends(authorize)) -> dict[str, object]:
        return {"ok": True, "project_root": str(project_root)}

    @app.get("/api/plans")
    def plans(_: None = Depends(authorize)) -> list[dict[str, object]]:
        response = []
        for path in _plan_files(project_root):
            plan = load_model(path, MigrationPlan)
            gate = evaluate_gate(plan)
            response.append(
                {
                    "id": plan.metadata.id,
                    "name": plan.metadata.name,
                    "fingerprint": plan.fingerprint,
                    "coverage": plan.coverage,
                    "gate_allowed": gate.allowed,
                    "mapping_count": sum(len(entity.mappings) for entity in plan.entity_maps),
                    "blocked_count": sum(
                        risk.level.value == "BLOCKED" for risk in plan.risks
                    ),
                }
            )
        return response

    @app.get("/api/plans/{plan_id}")
    def plan_detail(plan_id: str, _: None = Depends(authorize)) -> dict[str, object]:
        _, plan = _find_plan(project_root, plan_id)
        gate = evaluate_gate(plan)
        return {
            "plan": plan.model_dump(mode="json"),
            "fingerprint": plan.fingerprint,
            "gate": {
                "allowed": gate.allowed,
                "errors": gate.errors,
                "warnings": gate.warnings,
            },
        }

    @app.post("/api/plans/{plan_id}/approve")
    def approve(
        plan_id: str,
        request: ApproveRequest,
        _: None = Depends(authorize),
    ) -> dict[str, object]:
        path, plan = _find_plan(project_root, plan_id)
        with store.write_lock():
            approve_mapping(
                plan,
                request.mapping_id,
                reviewer=request.reviewer,
                acknowledge_issue_codes=request.acknowledge_issue_codes,
            )
            dump_model(path, plan)
        return {"approved": request.mapping_id, "fingerprint": plan.fingerprint}

    @app.post("/api/plans/{plan_id}/compile")
    def compile_endpoint(plan_id: str, _: None = Depends(authorize)) -> dict[str, object]:
        _, plan = _find_plan(project_root, plan_id)
        output = project_root / ".semigrate" / "artifacts" / plan_id / "compiled"
        with store.write_lock():
            files = compile_to_directory(plan, output)
        return {"files": [str(path.relative_to(project_root)) for path in files]}

    @app.post("/api/plans/{plan_id}/bundle")
    def bundle_endpoint(
        plan_id: str,
        request: BundleRequest,
        _: None = Depends(authorize),
    ) -> dict[str, object]:
        _, plan = _find_plan(project_root, plan_id)
        output = project_root / "semantic-migrations" / plan_id / "bundle"
        with store.write_lock():
            manifest = build_bundle(
                plan,
                output,
                allow_sample_release=request.allow_sample_release,
            )
        return manifest.model_dump(mode="json")

    @app.get("/api/jobs")
    def jobs(_: None = Depends(authorize)) -> list[dict[str, str | None]]:
        return store.jobs()

    @app.get("/api/jobs/{job_id}/events")
    def job_events(job_id: str, _: None = Depends(authorize)) -> StreamingResponse:
        def events() -> Iterator[str]:
            payload = json.dumps({"job_id": job_id, "status": "snapshot"})
            yield f"event: status\ndata: {payload}\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")

    web_dist = project_root / "web" / "dist"
    if web_dist.exists():
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="web")
    return app

