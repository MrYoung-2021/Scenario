"""知识管理 HTTP 适配；存储初始化和同步操作使用有界线程池。"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from starlette.concurrency import run_in_threadpool

from schemas.retrieval import KnowledgeCreate
from services.knowledge_service import KNOWLEDGE_BASES, KnowledgeService
from services.retrieval_registry import get_store
from utils.config_handler import rag_conf


router = APIRouter(prefix="/api", tags=["knowledge"])


async def get_knowledge_service(request: Request) -> KnowledgeService:
    service = getattr(request.app.state, "knowledge_service", None)
    if service is None:
        service = KnowledgeService(get_store, rag_conf.setdefault("knowledge_deduplication", {}))
        request.app.state.knowledge_service = service
    return service


KnowledgeServiceDependency = Annotated[KnowledgeService, Depends(get_knowledge_service)]


@router.get("/get_knowledge_bases")
async def get_knowledge_bases() -> list[dict[str, str]]:
    return KNOWLEDGE_BASES


@router.get("/knowledge_deduplication")
async def get_knowledge_deduplication() -> dict[str, float | bool]:
    settings = rag_conf.setdefault("knowledge_deduplication", {})
    return {"enabled": bool(settings.get("enabled", True)), "threshold": float(settings.get("threshold", 0.95))}


@router.post("/knowledge_deduplication/toggle")
async def toggle_knowledge_deduplication() -> dict[str, float | bool]:
    settings = rag_conf.setdefault("knowledge_deduplication", {})
    settings["enabled"] = not bool(settings.get("enabled", True))
    return {"enabled": bool(settings["enabled"]), "threshold": float(settings.get("threshold", 0.95))}


@router.get("/get_knowledge")
async def get_knowledge(
    service: KnowledgeServiceDependency,
    kb_id: list[str] = Query(default_factory=list),
) -> list[dict]:
    return await run_in_threadpool(service.list, kb_id)


@router.post("/add_knowledge", status_code=201)
async def add_knowledge(request: KnowledgeCreate, service: KnowledgeServiceDependency) -> dict:
    return await run_in_threadpool(service.add, request)


@router.post("/knowledge/{knowledge_id}/approve")
async def approve_knowledge(knowledge_id: str, service: KnowledgeServiceDependency) -> dict[str, bool]:
    if await run_in_threadpool(service.approve, knowledge_id):
        return {"success": True, "verified": True}
    raise HTTPException(status_code=404, detail="知识条目不存在")


@router.delete("/delete_knowledge")
async def delete_knowledge(
    k_id: str, service: KnowledgeServiceDependency, kb_id: str | None = None
) -> dict[str, bool]:
    try:
        deleted = await service.delete(k_id, kb_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if deleted:
        return {"success": True}
    raise HTTPException(status_code=404, detail="知识条目不存在或已删除")
