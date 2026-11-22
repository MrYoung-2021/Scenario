"""Application-lifetime registry for Chroma and the published unified library."""

from __future__ import annotations

from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rag.rag import RAG
from services.retrieval_service import TieredRetriever
from services.unified_retrieval_service import UnifiedKnowledgeBackend
from services.knowledge_deposition_service import AIKnowledgeSummarizer, KnowledgeDepositionWorker
from services.knowledge_promotion_service import KnowledgePromotionService
from utils.config_handler import db_conf, rag_conf


_retriever: TieredRetriever | None = None
_feedback_retriever: TieredRetriever | None = None
_deposition_worker: KnowledgeDepositionWorker | None = None
_knowledge_store: RAG | None = None
_feedback_store: RAG | None = None
_store_lock = Lock()


def _create_store(collection_name: str) -> RAG:
    from rag.rag import RAG

    return RAG(collection_name)


def get_store(category: str) -> RAG:
    """管理、检索及沉淀共用存储，反馈与事实知识使用独立集合。"""
    global _knowledge_store, _feedback_store
    with _store_lock:
        if category == "feedback":
            if _feedback_store is None:
                _feedback_store = _create_store(db_conf["feedback_collection_name"])
            return _feedback_store
        if _knowledge_store is None:
            _knowledge_store = _create_store(db_conf["data_collection_name"])
        return _knowledge_store


def _build(standard: RAG, *, include_unified: bool = True) -> TieredRetriever:
    settings = rag_conf["retrieval"]
    return TieredRetriever(
        standard,
        score_threshold=float(settings["score_threshold"]),
        standard_top_k=int(settings["standard_top_k"]),
        lightrag_top_k=int(settings["lightrag_top_k"]),
        minimum_verified_hits=int(settings["minimum_verified_hits"]),
        deposition_dispatcher=get_deposition_worker() if include_unified else None,
        unified_backend=UnifiedKnowledgeBackend() if include_unified else None,
    )


def get_deposition_worker() -> KnowledgeDepositionWorker | None:
    global _deposition_worker
    settings = rag_conf.get("knowledge_deposition", {})
    if not settings.get("enabled", True):
        return None
    if _deposition_worker is None:
        _deposition_worker = KnowledgeDepositionWorker(
            KnowledgePromotionService(get_store("environment")),
            AIKnowledgeSummarizer(),
            queue_size=int(settings.get("queue_size", 100)),
            worker_count=int(settings.get("worker_count", 2)),
            max_summary_entries=int(settings.get("max_summary_entries", 8)),
        )
    return _deposition_worker


async def start_deposition_worker() -> None:
    worker = get_deposition_worker()
    if worker is not None:
        await worker.start()


async def stop_deposition_worker() -> None:
    # 清理不能隐式创建尚未使用的 Chroma 或后台消费者。
    worker = _deposition_worker
    if worker is not None:
        await worker.stop(float(rag_conf.get("knowledge_deposition", {}).get("shutdown_timeout_seconds", 10)))


def get_tiered_retriever() -> TieredRetriever:
    global _retriever
    if _retriever is None:
        _retriever = _build(get_store("environment"))
    return _retriever


def get_feedback_retriever() -> TieredRetriever:
    global _feedback_retriever
    if _feedback_retriever is None:
        _feedback_retriever = _build(
            get_store("feedback"),
            include_unified=False,
        )
    return _feedback_retriever
