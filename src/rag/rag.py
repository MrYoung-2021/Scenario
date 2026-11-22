"""Chroma 知识存储：分类读写、相似度检查和已审核结果检索。"""

import hashlib
from datetime import datetime, timezone
import logging
from typing import Any

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from utils.logger import get_logger, log_event
from models.factory import get_embeddings
from utils.config_handler import db_conf, rag_conf
from utils.path_tools import get_abs_path
from schemas.retrieval import RetrievedItem

_VALID_CATEGORIES = {
    "environment", "formation", "weapon", "tactics_campaign", "tactics_tactical", "task", "expert", "feedback"
}


logger = get_logger(__name__)

class RAG:
    """RAG功能实现，用于存储和检索专业知识"""
    
    def __init__(self, collection_name=db_conf["data_collection_name"], persist_directory=get_abs_path(db_conf["directory"]), *, vector_store=None, embeddings=None):
        """初始化RAG
        """
        log_event(logger, logging.DEBUG, "rag_initialized", collection=collection_name)
        self.embeddings = embeddings or get_embeddings()
        self.vector_store = vector_store or Chroma(
            collection_name=collection_name,
            embedding_function=self.embeddings,
            persist_directory=persist_directory,
        )
        self.text_splitter = RecursiveCharacterTextSplitter(
            chunk_size=1000,
            chunk_overlap=200,
            length_function=len
        )
        
    def get_text_id(self, text: str, category: str = "") -> str:
        """根据知识库和标准化后的文本生成唯一 ID。"""
        normalized = f"{category}\0{text.strip()}"
        return hashlib.md5(normalized.encode("utf-8")).hexdigest()

    def _deduplication_settings(self) -> tuple[bool, float]:
        settings = rag_conf.get("knowledge_deduplication", {}) if isinstance(rag_conf, dict) else {}
        enabled = bool(settings.get("enabled", True))
        try:
            threshold = float(settings.get("threshold", 0.95))
        except (TypeError, ValueError):
            threshold = 0.95
        return enabled, min(1.0, max(0.0, threshold))

    def _find_similar(self, text: str, category: str) -> dict[str, Any] | None:
        enabled, threshold = self._deduplication_settings()
        if not enabled or not hasattr(self.vector_store, "similarity_search_with_relevance_scores"):
            return None
        try:
            try:
                pairs = self.vector_store.similarity_search_with_relevance_scores(text, k=1, filter={"category": category})
            except TypeError:
                pairs = self.vector_store.similarity_search_with_relevance_scores(text, k=1, where={"category": category})
            return self._similarity_match(pairs, threshold)
        except Exception:
            log_event(logger, logging.WARNING, "knowledge_dedup_check_failed", exc_info=True, category=category)
            return None

    async def _find_similar_async(self, text: str, category: str) -> dict[str, Any] | None:
        enabled, threshold = self._deduplication_settings()
        if not enabled or not hasattr(self.vector_store, "asimilarity_search_with_relevance_scores"):
            return None
        try:
            try:
                pairs = await self.vector_store.asimilarity_search_with_relevance_scores(text, k=1, filter={"category": category})
            except TypeError:
                pairs = await self.vector_store.asimilarity_search_with_relevance_scores(text, k=1, where={"category": category})
            return self._similarity_match(pairs, threshold)
        except Exception:
            log_event(logger, logging.WARNING, "knowledge_dedup_check_failed", exc_info=True, category=category)
            return None

    @staticmethod
    def _similarity_match(pairs: list[tuple[Document, float]], threshold: float) -> dict[str, Any] | None:
        if not pairs:
            return None
        document, score = pairs[0]
        if float(score) < threshold:
            return None
        metadata = dict(document.metadata or {})
        return {
            "score": float(score), "content": document.page_content,
            "k_id": metadata.get("k_id") or metadata.get("id"),
        }

    def _prepare_texts(
        self,
        text: str,
        category: str,
        metadata: dict[str, Any] | None,
        similar: dict[str, Any] | None,
    ) -> tuple[list[str], dict[str, Any], list[str]]:
        """同步和异步写入共用分块、ID 及元数据规则。"""
        if len(text) > db_conf["chunk_size"]:
            knowledge_chunks: list[str] = self.text_splitter.split_text(text)
        else:
            knowledge_chunks = [text]

        caller_metadata = metadata
        metadata = {"category": category, **(metadata or {})}
        if similar:
            metadata.update({"similarity_warning": True, "similarity_score": similar["score"], "similar_content": similar["content"], "similar_k_id": similar.get("k_id") or ""})
        metadata.setdefault("level", "general")
        metadata.setdefault("domain", "general")
        metadata.setdefault("side", "all")
        metadata.setdefault("scenario_type", "all")
        metadata.setdefault("source", "manual")
        metadata.setdefault("source_id", "")
        metadata.setdefault("verified", False)
        metadata.setdefault("content_hash", "")
        metadata.setdefault("created_at", datetime.now(timezone.utc).isoformat())
        metadata.setdefault("version", 1)
        if caller_metadata is not None:
            caller_metadata.update(metadata)

        ids = [self.get_text_id(chunk, category) for chunk in knowledge_chunks]
        return knowledge_chunks, metadata, ids

    def add_text(self, text: str, category: str, metadata: dict[str, Any] | None = None) -> list[str]:
        chunks, prepared, ids = self._prepare_texts(text, category, metadata, self._find_similar(text, category))
        self.vector_store.add_texts(chunks, metadatas=[prepared for _ in chunks], ids=ids)
        log_event(logger, logging.INFO, "knowledge_added", category=category, characters=len(text), chunks=len(ids))
        return ids

    async def aadd_text(self, text: str, category: str, metadata: dict[str, Any] | None = None) -> list[str]:
        similar = await self._find_similar_async(text, category)
        chunks, prepared, ids = self._prepare_texts(text, category, metadata, similar)
        await self.vector_store.aadd_texts(chunks, metadatas=[prepared for _ in chunks], ids=ids)
        log_event(logger, logging.INFO, "knowledge_added", category=category, characters=len(text), chunks=len(ids))
        return ids


    async def asearch(
        self,
        query: str,
        *,
        k: int = 3,
        metadata_filter: dict[str, Any] | None = None,
    ) -> list[RetrievedItem]:
        """Return serializable scored items for tiered retrieval."""
        if not self.vector_store:
            return []
        where = self._where_filter(metadata_filter or {})
        try:
            pairs = await self.vector_store.asimilarity_search_with_relevance_scores(
                query, k=k, filter=where
            )
        except TypeError:
            pairs = await self.vector_store.asimilarity_search_with_relevance_scores(query, k=k, where=where)
        items: list[RetrievedItem] = []
        for document, score in pairs:
            metadata = dict(document.metadata or {})
            category = metadata.get("category", "expert")
            if category == "tactics":
                category = "tactics_tactical"
            elif category not in _VALID_CATEGORIES:
                category = "expert"
            items.append(
                RetrievedItem(
                    content=document.page_content,
                    backend="standard",
                    category=category,
                    score=float(score),
                    source=str(metadata.get("source", "standard")),
                    source_id=str(metadata.get("source_id") or metadata.get("id") or ""),
                    verified=bool(metadata.get("verified", False)),
                    metadata=metadata,
                )
            )
        return items

    @staticmethod
    def _where_filter(filters: dict[str, Any]) -> dict[str, Any] | None:
        filters = {key: value for key, value in filters.items() if value is not None}
        if not filters:
            return None
        clauses = []
        for key, value in filters.items():
            if key == "side" and value != "all":
                clauses.append({"$or": [{"side": value}, {"side": "all"}]})
            else:
                clauses.append({key: value})
        if len(clauses) == 1:
            return clauses[0]
        return {"$and": clauses}


    def get_texts_by_category(self, category: str):
        """
        根据类别获取所有文本，返回字典列表，包含 id、文本。
        """
        results = self.vector_store.get(
            where={"category": category},
            include=["documents", "metadatas"]
        )
        if results["ids"]:
            return [
                {"k_id": id_, "kb_id": category, "content": doc, **(metadata or {})}
                for id_, doc, metadata in zip(
                    results["ids"], results["documents"], results.get("metadatas", [])
                )
            ]
        return []

    def find_by_content_hash(self, value: str, category: str | None = None) -> dict | None:
        where: dict[str, Any] = {"content_hash": value}
        if category is not None:
            where = {"$and": [{"content_hash": value}, {"category": category}]}
        results = self.vector_store.get(where=where, include=["documents", "metadatas"])
        if not results.get("ids"):
            return None
        return {"k_id": results["ids"][0], "content": results.get("documents", [""])[0], **(results.get("metadatas", [{}])[0] or {})}

    def set_verified(self, knowledge_id: str, verified: bool) -> bool:
        results = self.vector_store.get(ids=[knowledge_id], include=["documents", "metadatas"])
        if not results.get("ids"):
            return False
        metadata = dict((results.get("metadatas") or [{}])[0] or {})
        metadata["verified"] = verified
        self.vector_store.update_documents(
            [knowledge_id],
            [Document(page_content=(results.get("documents") or [""])[0], metadata=metadata)],
        )
        return True
    
    async def adelete_text_by_id(self, id: str) -> bool:
        """
        根据文本内容删除对应记录。
        返回 True 表示删除成功，False 表示未找到。
        """
        try:
            before = self.vector_store.get(ids=[id], include=["metadatas"])
            if not before.get("ids"):
                return False
            await self.vector_store.adelete(ids=[id])
            after = self.vector_store.get(ids=[id], include=["metadatas"])
            if after.get("ids"):
                log_event(logger, logging.ERROR, "knowledge_delete_incomplete", knowledge_id=id)
                return False

        except Exception:
            log_event(logger, logging.ERROR, "knowledge_delete_failed", exc_info=True, knowledge_id=id)
            return False
        
        return True
