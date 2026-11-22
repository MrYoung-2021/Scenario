"""引用跨四步、修订、历史恢复的 API 回归；不打开真实知识库。"""

from copy import deepcopy
import json

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import httpx
import pytest

from agents import scenario_generator
from api.scenario_routes import router
from schemas.retrieval import RetrievedItem
from services.citation_service import source_snapshot
from services.scenario_service import ScenarioServiceError
from utils.chat_history_handler import AsyncConversationStore


@pytest.mark.asyncio
async def test_citations_survive_four_steps_revision_replay_and_failed_regeneration(tmp_path, monkeypatch):
    first = source_snapshot(RetrievedItem(
        content="背景原文", backend="lightrag", category="environment", source="unified", source_id="old:chunk-a",
        metadata={"revision": "rev_old", "chunk_id": "chunk-a", "name": "背景.md", "location": {"page": 4}},
    ))
    second = source_snapshot(RetrievedItem(
        content="编成摘要", backend="standard", category="formation", source="unified", source_id="old:chunk-b",
        metadata={"deposition_mode": "summarize"},
    ))
    expected_first = deepcopy(first)
    calls = []
    fail = False

    async def stream(name, messages):
        calls.append((name, messages[0]))
        if fail:
            raise RuntimeError("temporary model failure")
        if name == "background_agent":
            yield {"source": first}
            yield f'背景[[cite:{first["id"]}]]'
        elif name == "formation_agent":
            yield {"source": second}
            yield f'编成[[cite:{second["id"]}]]依据背景[[cite:{first["id"]}]]'
        else:
            # 修订与定稿在没有新检索时仍能沿用有效的历史来源。
            yield f'完整内容[[cite:{first["id"]}]][[cite:{second["id"]}]]'
            if name == "revise_agent":
                yield "缺失引用[[cite:invented]]正文仍保留"

    monkeypatch.setattr(scenario_generator, "stream_agent_with_sources", stream)
    store = await AsyncConversationStore.create(str(tmp_path / "citations.db"))
    app = FastAPI()
    app.state.sqlite_conn = store
    app.state.scenario_generator = scenario_generator.LangChainScenarioGenerator()
    app.include_router(router)

    @app.exception_handler(ScenarioServiceError)
    async def error_handler(request: Request, error: ScenarioServiceError):
        return JSONResponse(status_code=error.status_code, content={"error": {"code": error.code, "message": error.message}})

    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            scenario_id = (await client.post("/api/scenarios", json={"title": "来源快照"})).json()["id"]
            base = f"/api/scenarios/{scenario_id}"
            inputs = {
                "background": {"location_mode": "terrain_template", "terrain_types": ["山地"], "season": "秋", "operation_context": "演训"},
                "formation": {"scenario_scale": "营级及以下", "red": {"branches": ["陆军"], "echelon": "营"}, "blue": {"branches": ["陆军"], "echelon": "营"}},
                "task": {"red_objective": {"custom": "演训目标甲"}, "blue_objective": {"custom": "演训目标乙"}, "tactical_tactics": {"custom": ["既定战法"]}},
            }

            async def generate(step, payload):
                url = f"{base}/finalize" if step == "final" else f"{base}/steps/{step}/generate"
                response = await client.post(url, json=payload)
                assert response.status_code == 200, response.text
                return [json.loads(line) for line in response.text.splitlines()]

            for step, data in inputs.items():
                assert (await client.put(f"{base}/steps/{step}/input", json={"input": data})).status_code == 200
                events = await generate(step, {"request_id": f"initial-{step}"})
                assert events[-1]["type"] == "done"
                assert (await client.post(f"{base}/steps/{step}/confirm", json={"version": 1})).status_code == 200

            # 编成版本中的 [1] 是 second，背景版本中的 [1] 是 first；提示词须恢复为来源 ID。
            task_prompt = next(prompt for name, prompt in calls if name == "task_agent")
            assert f'背景[[cite:{first["id"]}]]' in task_prompt
            assert f'编成[[cite:{second["id"]}]]' in task_prompt
            revision_payload = {"request_id": "revision", "mode": "revise", "base_version": 1, "revision_instruction": "调整表达"}
            revision = await generate("task", revision_payload)
            assert revision[-1]["version"] == 2
            revision_prompt = next(prompt for name, prompt in calls if name == "revise_agent")
            assert "CURRENT_SOURCES" in revision_prompt and second["id"] in revision_prompt
            assert (await client.post(f"{base}/steps/task/confirm", json={"version": 2})).status_code == 200
            final = await generate("final", {"request_id": "final"})
            assert [item["id"] for item in final[-1]["sources"]] == [first["id"], second["id"]]
            assert [item["citation_number"] for item in final[-1]["sources"]] == [1, 2]

            initial = await client.get(f"{base}/steps/background/versions")
            assert initial.json()[0]["sources"][0] == {**expected_first, "citation_number": 1}
            first["content"] = "知识库后来变更的文本"
            restored = (await client.get(base)).json()
            assert restored["steps"][0]["current_sources"][0]["content"] == "背景原文"
            assert "〔来源未核验〕正文仍保留" in restored["steps"][2]["current_output"]
            count = len(calls)
            replay = await generate("task", revision_payload)
            assert len(calls) == count
            assert replay[0]["replayed"] and replay[0]["sources"] == revision[-1]["sources"]

            before = restored["steps"][0]
            fail = True
            failed = await generate("background", {"request_id": "failure", "mode": "regenerate"})
            assert failed[-1]["type"] == "error"
            after = (await client.get(base)).json()["steps"][0]
            assert after["current_output"] == before["current_output"]
            assert after["current_sources"] == before["current_sources"]
    finally:
        await store.close()
