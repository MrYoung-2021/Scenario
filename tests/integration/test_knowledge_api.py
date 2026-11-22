import asyncio
import threading

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest

from api import knowledge_routes
from api.system_routes import router as system_router
from services import retrieval_registry


@pytest.fixture(autouse=True)
def forbid_real_knowledge_store(monkeypatch):
    def unexpected_store(*args, **kwargs):
        raise AssertionError('知识 API 测试必须显式注入所有存储替身')
    monkeypatch.setattr(retrieval_registry, '_create_store', unexpected_store)


class Store:
    def __init__(self):
        self.entry = None
        self.verified = False

    def get_texts_by_category(self, category):
        return [] if self.entry is None else [{"k_id": "entry-1", "kb_id": category, **self.entry}]

    def find_by_content_hash(self, value):
        return {"k_id": "entry-1", "verified": self.verified} if self.entry else None

    def add_text(self, content, category, metadata):
        self.entry = {"content": content, "category": category, **metadata}
        return ["entry-1"]

    def set_verified(self, knowledge_id, verified):
        if not self.entry:
            return False
        self.verified = verified
        self.entry["verified"] = verified
        return True

    async def adelete_text_by_id(self, knowledge_id):
        if self.entry is None:
            return False
        self.entry = None
        return True


@pytest.mark.asyncio
async def test_knowledge_creation_review_and_duplicate_contract(monkeypatch) -> None:
    store = Store()
    monkeypatch.setattr(retrieval_registry, "_knowledge_store", store)
    # 审核先查反馈库；同时替换它，避免测试初始化用户 Chroma。
    monkeypatch.setattr(retrieval_registry, "_feedback_store", Store())
    app = FastAPI()
    app.include_router(knowledge_routes.router)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post(
            "/api/add_knowledge",
            json={"kb_id": "expert", "content": "Reusable guidance", "level": "tactical", "source": "manual"},
        )
        entries = await client.get("/api/get_knowledge", params={"kb_id": "expert"})
        approved = await client.post("/api/knowledge/entry-1/approve")
        duplicate = await client.post(
            "/api/add_knowledge",
            json={"kb_id": "expert", "content": "  reusable   guidance ", "source": "manual"},
        )

    assert created.status_code == 201
    assert created.json()["verified"] is False
    assert entries.json()[0]["source"] == "manual"
    assert entries.json()[0]["level"] == "tactical"
    assert approved.json() == {"success": True, "verified": True}
    assert duplicate.json() == {
        "k_id": "entry-1",
        "duplicate": True,
        "verified": True,
        "similarity_warning": True,
        "similarity_score": 1.0,
        "similar_content": "reusable   guidance",
    }


@pytest.mark.asyncio
async def test_delete_returns_404_when_missing_and_supports_kb_hint(monkeypatch) -> None:
    store = Store()
    store.entry = {"content": "delete me"}
    feedback = Store()
    monkeypatch.setattr(retrieval_registry, "_knowledge_store", store)
    monkeypatch.setattr(retrieval_registry, "_feedback_store", feedback)
    app = FastAPI()
    app.include_router(knowledge_routes.router)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        deleted = await client.delete("/api/delete_knowledge", params={"k_id": "entry-1", "kb_id": "expert"})
        repeated = await client.delete("/api/delete_knowledge", params={"k_id": "entry-1", "kb_id": "expert"})

    assert deleted.json() == {"success": True}
    assert repeated.status_code == 404


@pytest.mark.asyncio
async def test_delete_scans_later_feedback_store(monkeypatch) -> None:
    standard = Store()
    feedback = Store()
    feedback.entry = {"content": "feedback"}
    monkeypatch.setattr(retrieval_registry, "_knowledge_store", standard)
    monkeypatch.setattr(retrieval_registry, "_feedback_store", feedback)
    app = FastAPI()
    app.include_router(knowledge_routes.router)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        deleted = await client.delete("/api/delete_knowledge", params={"k_id": "entry-1"})

    assert deleted.json() == {"success": True}
    assert feedback.entry is None


@pytest.mark.asyncio
async def test_knowledge_write_keeps_health_responsive_and_serializes_duplicates(monkeypatch):
    started, release = threading.Event(), threading.Event()
    loop_thread = threading.get_ident()

    class BlockingStore(Store):
        writes = 0

        def add_text(self, content, category, metadata):
            assert threading.get_ident() != loop_thread
            self.writes += 1
            started.set()
            assert release.wait(3), "test did not release storage"
            return super().add_text(content, category, metadata)

    store = BlockingStore()
    monkeypatch.setattr(retrieval_registry, "_knowledge_store", store)
    app = FastAPI()
    app.include_router(knowledge_routes.router)
    app.include_router(system_router)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        payload = {"kb_id": "expert", "content": "same content", "source": "manual"}
        first = asyncio.create_task(client.post("/api/add_knowledge", json=payload))
        second = None
        try:
            assert await asyncio.to_thread(started.wait, 2)
            assert not first.done()
            second = asyncio.create_task(client.post("/api/add_knowledge", json=payload))
            health = await asyncio.wait_for(client.get("/api/health"), timeout=1)
            assert health.json() == {"status": "ok"}
        finally:
            release.set()
            responses = await asyncio.gather(*(task for task in (first, second) if task is not None))
    assert all(response.status_code == 201 for response in responses)
    assert [response.json()["duplicate"] for response in responses] == [False, True]
    assert store.writes == 1
