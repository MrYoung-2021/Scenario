"""知识管理规则；同步存储操作由 HTTP 边界放入有界线程池。"""

from collections.abc import Callable
import logging
from threading import Lock
from typing import Any, Protocol

from starlette.concurrency import run_in_threadpool

from schemas.retrieval import KnowledgeCreate
from services.knowledge_promotion_service import KnowledgeStore, content_hash
from utils.logger import get_logger, log_event


logger = get_logger(__name__)


KNOWLEDGE_BASES = [
    {"kb_id": "environment", "name": "环境知识库"},
    {"kb_id": "formation", "name": "编成知识库"},
    {"kb_id": "weapon", "name": "武器知识库"},
    {"kb_id": "tactics_campaign", "name": "战役级战法知识库"},
    {"kb_id": "tactics_tactical", "name": "战术级战法知识库"},
    {"kb_id": "task", "name": "任务流程知识库"},
    {"kb_id": "expert", "name": "专家知识库"},
    {"kb_id": "feedback", "name": "反馈知识库"},
]


class ManagedKnowledgeStore(KnowledgeStore, Protocol):
    def get_texts_by_category(self, category: str) -> list[dict]: ...
    async def adelete_text_by_id(self, knowledge_id: str) -> bool: ...


class KnowledgeService:
    def __init__(
        self,
        store_provider: Callable[[str], ManagedKnowledgeStore],
        deduplication_settings: dict[str, Any],
    ) -> None:
        self.store_provider = store_provider
        self.deduplication_settings = deduplication_settings
        self._add_lock = Lock()

    def list(self, categories: list[str]) -> list[dict]:
        entries: list[dict] = []
        for category in categories:
            entries.extend(self.store_provider(category).get_texts_by_category(category))
        return entries

    def add(self, request: KnowledgeCreate) -> dict:
        # 将去重检查和写入作为一个操作，避免线程池并发造成重复新增。
        with self._add_lock:
            return self._add(request)

    def _add(self, request: KnowledgeCreate) -> dict:
        store = self.store_provider(request.kb_id)
        digest = content_hash(request.content)
        try:
            existing = store.find_by_content_hash(digest, request.kb_id)
        except TypeError:
            existing = store.find_by_content_hash(digest)
        if existing:
            result = {
                "k_id": existing["k_id"], "duplicate": True,
                "verified": bool(existing.get("verified", False)),
            }
            if bool(self.deduplication_settings.get("enabled", True)):
                result.update({
                    "similarity_warning": True, "similarity_score": 1.0,
                    "similar_content": existing.get("content", request.content),
                })
            log_event(
                logger,
                logging.INFO,
                "knowledge_created",
                category=request.kb_id,
                knowledge_id=existing["k_id"],
                duplicate=True,
            )
            return result
        metadata = {
            "level": request.level, "domain": request.domain, "side": request.side,
            "scenario_type": request.scenario_type, "source": request.source,
            "source_id": request.source_id or digest,
            "verified": False, "content_hash": digest,
        }
        ids = store.add_text(request.content, request.kb_id, metadata)
        result = {"k_id": ids[0], "duplicate": False, "verified": False}
        if metadata.get("similarity_warning"):
            result.update({
                "similarity_warning": True,
                "similarity_score": metadata.get("similarity_score"),
                "similar_content": metadata.get("similar_content", ""),
            })
        log_event(
            logger,
            logging.INFO,
            "knowledge_created",
            category=request.kb_id,
            knowledge_id=ids[0],
            duplicate=False,
        )
        return result

    def approve(self, knowledge_id: str) -> bool:
        visited: set[int] = set()
        for category in ("feedback", *(item["kb_id"] for item in KNOWLEDGE_BASES)):
            store = self.store_provider(category)
            if id(store) in visited:
                continue
            visited.add(id(store))
            if store.set_verified(knowledge_id, True):
                log_event(
                    logger,
                    logging.INFO,
                    "knowledge_approved",
                    category=category,
                    knowledge_id=knowledge_id,
                )
                return True
        return False

    async def delete(self, knowledge_id: str, category_hint: str | None = None) -> bool:
        categories = [item["kb_id"] for item in KNOWLEDGE_BASES]
        if category_hint is not None and category_hint not in categories:
            raise ValueError("未知的知识库")
        ordered = ([category_hint] if category_hint else []) + [
            category for category in categories if category != category_hint
        ]
        visited: set[int] = set()
        for category in ordered:
            store = await run_in_threadpool(self.store_provider, category)
            if id(store) in visited:
                continue
            visited.add(id(store))
            if await store.adelete_text_by_id(knowledge_id):
                log_event(
                    logger,
                    logging.INFO,
                    "knowledge_deleted",
                    category=category,
                    knowledge_id=knowledge_id,
                )
                return True
        return False
