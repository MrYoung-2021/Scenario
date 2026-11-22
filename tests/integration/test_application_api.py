from contextlib import asynccontextmanager
import json

from httpx import ASGITransport, AsyncClient
import pytest

from api import legacy_routes
from application import create_app
from utils.chat_history_handler import AsyncConversationStore


@pytest.mark.asyncio
async def test_assembled_application_preserves_legacy_stream_and_workflow(tmp_path, monkeypatch):
    calls = []

    async def first(prompt, conv_id):
        calls.append(("first", prompt, conv_id))
        yield {"thinking": "准备"}
        yield {"content": "原"}
        yield {"content": "文"}

    async def revise(prompt, conv_id):
        calls.append(("revise", prompt, conv_id))
        yield {"content": "修订"}

    monkeypatch.setattr(legacy_routes, "get_chat_runners", lambda: (first, revise))

    @asynccontextmanager
    async def isolated_lifespan(app):
        async with await AsyncConversationStore.create(str(tmp_path / "app.db")) as store:
            app.state.sqlite_conn = store
            yield

    app = create_app(lifespan=isolated_lifespan)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            health = await client.get("/api/health")
            assert health.status_code == 200
            assert health.json() == {"status": "ok"}
            assert (await client.get("/static/new_new.html")).status_code == 200
            assert (await client.get("/api/scenario-options")).status_code == 200
            created = await client.post("/api/scenarios", json={"title": "workflow"})
            assert created.status_code == 201
            blocked = await client.post(
                f"/api/scenarios/{created.json()['id']}/steps/background/confirm", json={"version": 1}
            )
            assert blocked.status_code == 409
            assert blocked.json()["error"]["code"] == "VERSION_CONFLICT"
            for message in ("初稿", "调整"):
                response = await client.post("/api/chat", json={
                    "message": message, "conv_id": "legacy", "title": "旧项目", "elements": "示例装备",
                })
                assert response.status_code == 200
                assert response.headers["Deprecation"] == "true"
                assert response.headers["Link"] == '</api/scenarios>; rel="successor-version"'
                assert response.headers["content-type"].startswith("application/x-ndjson")
                events = [json.loads(line) for line in response.text.splitlines()]
                assert "".join(event.get("content", "") for event in events) == ("原文" if message == "初稿" else "修订")
            assert calls == [
                ("first", "用户输入：初稿\n要求使用武器：示例装备", "legacy"),
                ("revise", "用户修改意见：调整\n原军事想定内容：原文", "legacy"),
            ]
            messages = await client.get("/api/get_messages", params={"conv_id": "legacy"})
            assert [item["content"] for item in messages.json()] == ["初稿", "原文", "调整", "修订"]
            assert (await client.get("/api/get_conversations")).json() == [{"conv_id": "legacy", "title": "旧项目"}]
            assert (await client.delete("/api/delete_conversation", params={"conv_id": "legacy"})).json() == {"success": True}
            assert (await client.get("/api/get_messages", params={"conv_id": "legacy"})).json() == []


@pytest.mark.asyncio
async def test_request_id_and_exception_logging_middleware(tmp_path, scenario_caplog):
    from utils.logger import SensitiveDataFilter

    @asynccontextmanager
    async def isolated_lifespan(app):
        async with await AsyncConversationStore.create(str(tmp_path / "app.db")) as store:
            app.state.sqlite_conn = store
            yield

    app = create_app(lifespan=isolated_lifespan)

    @app.get("/api/test-boom")
    async def boom():
        raise RuntimeError("Authorization: Bearer top-secret-token")

    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=ASGITransport(app=app, raise_app_exceptions=False), base_url="http://test") as client:
            scenario_caplog.clear()
            ok = await client.get("/api/health", headers={"X-Request-ID": "client-req-42"})
            assert ok.status_code == 200
            assert ok.headers["X-Request-ID"] == "client-req-42"

            not_found = await client.get("/api/scenarios/missing-id")
            assert not_found.status_code == 404
            assert not_found.headers["X-Request-ID"]
            assert any(
                "event=scenario_request_failed" in r.getMessage()
                and f"request_id={not_found.headers['X-Request-ID']}" in r.getMessage()
                for r in scenario_caplog.records
            )

            error_resp = await client.get("/api/test-boom", headers={"X-Request-ID": "boom-req-1"})
            assert error_resp.status_code == 500
            assert error_resp.headers["X-Request-ID"] == "boom-req-1"
            assert error_resp.json()["error"]["code"] == "INTERNAL_SERVER_ERROR"
            assert error_resp.json()["error"]["request_id"] == "boom-req-1"

            boom_record = next(
                r for r in scenario_caplog.records
                if "event=http_unhandled_exception" in r.getMessage()
            )
            assert "request_id=boom-req-1" in boom_record.getMessage()
            SensitiveDataFilter().filter(boom_record)
            assert "top-secret-token" not in (boom_record.exc_text or "")
