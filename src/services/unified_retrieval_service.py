"""Agent 使用已发布统一库；只读查询不初始化 LightRAG 或取得写者锁。"""

import os
from pathlib import Path

from models.settings import index_model_settings
from rag.unified_lightrag_adapter import ImportFailure
from schemas.retrieval import RetrievedItem, RetrievalQuery
from services.knowledge_promotion_service import content_hash
from services.unified_knowledge_store import UnifiedKnowledgeStore
from utils.config_handler import knowledge_import_conf


def query_models():
    """检索只需要向量模型，不要求建图聊天模型的密钥。"""
    from models.factory import get_embeddings

    async def embed(texts: list[str]):
        return await get_embeddings().aembed_documents(texts)

    return None, embed


class UnifiedKnowledgeBackend:
    def __init__(self, root: Path | None = None, *, model_provider=query_models, config: dict | None = None):
        configured = root or os.getenv("SCENARIO_UNIFIED_RAG_ROOT")
        self.root = Path(configured) if configured else None
        if self.root and not self.root.is_absolute():
            self.root = Path(__file__).resolve().parents[2] / self.root
        self.store = UnifiedKnowledgeStore(
            self.root,
            config if config is not None else {**knowledge_import_conf, "index_model_settings": index_model_settings()},
            model_provider,
        ) if self.root else None

    async def retrieve(self, request: RetrievalQuery, *, top_k: int) -> list[RetrievedItem]:
        if self.store is None:
            raise ImportFailure("UNIFIED_STORE_UNCONFIGURED", "请配置 SCENARIO_UNIFIED_RAG_ROOT 并发布统一库", 503)
        # 统一导入将战法归入任务类；不再按旧七库的武器目录查战法。
        category = "task" if request.category.startswith("tactics_") else request.category
        if category not in {"environment", "formation", "weapon", "task"}:
            return []
        result = await self.store.search(
            request.query, category=category, side=request.side or "all",
            include_unknown=False, top_k=top_k,
        )
        revision = result["revision"]
        return [RetrievedItem(
            content=row["content"], backend="lightrag", category=request.category,
            score=row["score"], source="unified", source_id=f'{revision}:{row["chunk_id"]}',
            verified=False,
            metadata={"scope": "unified", "revision": revision, "chunk_id": row["chunk_id"],
                      "category": row["category"], "side": row["side"],
                      "content_hash": content_hash(row["content"]), **row["source"]},
        ) for row in result["items"]]
