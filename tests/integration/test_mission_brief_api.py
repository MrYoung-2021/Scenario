from __future__ import annotations

from copy import deepcopy
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from api.scenario_routes import options_router, router
from services.scenario_service import ScenarioServiceError
from utils.chat_history_handler import AsyncConversationStore


class ApiBriefAnalyzer:
    model_name = "api-fake"

    async def analyze(self, text: str, options: dict[str, Any]) -> dict[str, Any]:
        assert "演训" in text
        return {
            "prefill": {
                "background": {"operation_context": "演训"},
                "formation": {},
                "task": {},
            },
            "field_evidence": [
                {
                    "path": "background.operation_context",
                    "value": "演训",
                    "evidence": "演训",
                    "basis": "explicit",
                }
            ],
            "issues": [],
            "unmapped_fragments": [],
        }


@pytest.mark.asyncio
async def test_mission_brief_api_prefill_draft_and_legacy_compatibility(tmp_path) -> None:
    store = await AsyncConversationStore.create(str(tmp_path / "mission-brief-api.db"))
    app = FastAPI()
    app.state.sqlite_conn = store
    app.state.mission_brief_analyzer = ApiBriefAnalyzer()
    app.include_router(router)
    app.include_router(options_router)

    @app.exception_handler(ScenarioServiceError)
    async def handle_error(request: Request, exc: ScenarioServiceError):
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details,
                }
            },
        )

    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as client:
            created = await client.post(
                "/api/scenarios",
                json={"title": "概述 API", "start_with_brief": True},
            )
            assert created.status_code == 201
            scenario_id = created.json()["id"]
            assert created.json()["mission_brief"]["revision"] == 0

            saved = await client.put(
                f"/api/scenarios/{scenario_id}/mission-brief",
                json={
                    "text": "做一个演训想定。",
                    "base_revision": 0,
                    "status": "editing",
                },
            )
            assert saved.status_code == 200
            brief_revision = saved.json()["revision"]

            analyzed = await client.post(
                f"/api/scenarios/{scenario_id}/mission-brief/analyze",
                json={"request_id": "api-analysis", "brief_revision": brief_revision},
            )
            assert analyzed.status_code == 200
            analysis = analyzed.json()
            assert analysis["auto_apply_allowed"] is True

            applied = await client.post(
                f"/api/scenarios/{scenario_id}/mission-brief/apply",
                json={
                    "analysis_id": analysis["analysis_id"],
                    "brief_revision": brief_revision,
                    "base_draft_revisions": {
                        "background": 0,
                        "formation": 0,
                        "task": 0,
                    },
                    "request_id": "api-apply",
                    "override_paths": [],
                },
            )
            assert applied.status_code == 200
            body = applied.json()
            background = body["drafts"]["background"]
            assert background["input"] == {"operation_context": "演训"}
            assert background["dirty"] is True
            assert body["prefilled_count"] == 1

            invalid_formal = await client.put(
                f"/api/scenarios/{scenario_id}/steps/background/input",
                json={
                    "input": background["input"],
                    "draft_revision": background["revision"],
                },
            )
            assert invalid_formal.status_code == 422
            assert invalid_formal.json()["error"]["code"] == "INVALID_STEP_INPUT"

            modified = deepcopy(background["input"])
            modified["operation_context"] = "危机"
            saved_draft = await client.put(
                f"/api/scenarios/{scenario_id}/steps/background/draft",
                json={
                    "input": modified,
                    "base_revision": background["revision"],
                    "touched_paths": ["background.operation_context"],
                },
            )
            assert saved_draft.status_code == 200
            assert saved_draft.json()["input"]["operation_context"] == "危机"

            replay = await client.post(
                f"/api/scenarios/{scenario_id}/mission-brief/apply",
                json={
                    "analysis_id": analysis["analysis_id"],
                    "brief_revision": brief_revision,
                    "base_draft_revisions": {
                        "background": 0,
                        "formation": 0,
                        "task": 0,
                    },
                    "request_id": "api-apply",
                    "override_paths": [],
                },
            )
            assert replay.status_code == 200
            assert replay.json()["replayed"] is True
            assert replay.json()["drafts"]["background"]["input"]["operation_context"] == "危机"

            blocked = await client.post(
                f"/api/scenarios/{scenario_id}/steps/background/generate",
                json={"mode": "generate", "request_id": "blocked-by-draft"},
            )
            assert blocked.status_code == 409
            assert blocked.json()["error"]["code"] == "UNCOMMITTED_DRAFT"

            legacy = await client.post(
                "/api/scenarios", json={"title": "旧客户端创建"}
            )
            assert legacy.status_code == 201
            legacy_id = legacy.json()["id"]
            assert legacy.json()["mission_brief"] is None
            state = await client.get(
                f"/api/scenarios/{legacy_id}/mission-brief"
            )
            assert state.status_code == 200
            assert state.json()["mission_brief"] is None
    finally:
        await store.close()
