"""Standard-first retrieval with a published unified library fallback."""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable
from typing import Protocol

from schemas.retrieval import DepositionJob, RetrievedItem, RetrievalQuery, RetrievalResult
from services.knowledge_promotion_service import content_hash
from utils.logger import get_log_context, get_logger, log_event


logger = get_logger(__name__)

DEPOSITION_QUERY_MAX_LENGTH = 12000
DEPOSITION_CONTENT_MAX_LENGTH = 30000


class StandardKnowledgeBackend(Protocol):
    async def asearch(
        self,
        query: str,
        *,
        k: int,
        metadata_filter: dict[str, object],
    ) -> list[RetrievedItem]: ...


class UnifiedBackend(Protocol):
    async def retrieve(self, request: RetrievalQuery, *, top_k: int) -> list[RetrievedItem]: ...


class DepositionDispatcher(Protocol):
    def dispatch(self, job: DepositionJob) -> bool: ...


class TieredRetriever:
    def __init__(
        self,
        standard: StandardKnowledgeBackend,
        *,
        score_threshold: float,
        standard_top_k: int,
        lightrag_top_k: int,
        minimum_verified_hits: int,
        deposition_dispatcher: DepositionDispatcher | None = None,
        unified_backend: UnifiedBackend | None = None,
    ) -> None:
        self.standard = standard
        self.score_threshold = score_threshold
        self.standard_top_k = standard_top_k
        self.lightrag_top_k = lightrag_top_k
        self.minimum_verified_hits = minimum_verified_hits
        self.deposition_dispatcher = deposition_dispatcher
        self.unified_backend = unified_backend

    async def retrieve(self, request: RetrievalQuery) -> RetrievalResult:
        standard_items = await self.standard.asearch(
            request.query,
            k=self.standard_top_k,
            metadata_filter=request.metadata_filter(),
        )
        eligible = self._deduplicate(
            item for item in standard_items if (item.score or 0.0) >= self.score_threshold
        )
        verified = [item for item in eligible if item.verified]
        reason = self._fallback_reason(standard_items, eligible, verified)
        use_unified = (
            reason is not None
            and self.unified_backend is not None
            and request.category in {"environment", "formation", "weapon", "tactics_campaign", "tactics_tactical", "task"}
        )
        scopes = ["unified"] if use_unified else []

        fallback_items: list[RetrievedItem] = []
        if use_unified:
            fallback_items = await self.unified_backend.retrieve(request, top_k=self.lightrag_top_k)
            for item in fallback_items:
                self._dispatch_deposition(request, item)

        standard_hit_count = len(verified)
        fallback_count = len(fallback_items)
        log_event(
            logger,
            logging.INFO,
            "rag_retrieval",
            category=request.category,
            side=request.side,
            standard_hit_count=standard_hit_count,
            standard_candidate_count=len(standard_items),
            lightrag_fallback_count=fallback_count,
            lightrag_fallback_rate=1.0 if scopes else 0.0,
            fallback_reason=reason or "none",
        )
        return RetrievalResult(
            items=self._deduplicate([*eligible, *fallback_items]),
            used_fallback=bool(scopes),
            fallback_reason=reason,
            fallback_scopes=scopes,
        )

    def _dispatch_deposition(
        self, request: RetrievalQuery, item: RetrievedItem
    ) -> None:
        if self.deposition_dispatcher is None or request.category.startswith("tactics_"):
            return
        try:
            # 保留来源阵营，共享资料不能因本次查询而沉淀为红方或蓝方。
            side = item.metadata["side"]
            ctx = get_log_context()
            job = DepositionJob(
                query=request.query[:DEPOSITION_QUERY_MAX_LENGTH],
                content=item.content[:DEPOSITION_CONTENT_MAX_LENGTH],
                category=request.category,
                side=side if side in {"red", "blue"} else "all",
                scope="unified",
                source_id=item.source_id,
                source="unified",
                level=request.level or "general",
                domain=request.domain or "general",
                scenario_type=request.scenario_type or "all",
                context_hash=hashlib.sha256(request.query.encode("utf-8")).hexdigest(),
                request_id=str(ctx["request_id"]) if ctx.get("request_id") is not None else None,
                scenario_id=str(ctx["scenario_id"]) if ctx.get("scenario_id") is not None else None,
            )
            self.deposition_dispatcher.dispatch(job)
        except Exception:
            log_event(
                logger,
                logging.ERROR,
                "knowledge_deposition_failed",
                exc_info=True,
                reason="dispatch_exception",
                category=request.category,
                scope="unified",
            )

    def _fallback_reason(
        self,
        raw: list[RetrievedItem],
        eligible: list[RetrievedItem],
        verified: list[RetrievedItem],
    ) -> str | None:
        if len(verified) >= self.minimum_verified_hits:
            return None
        if not raw:
            return "no_standard_hits"
        if not eligible:
            return "low_relevance"
        if not verified:
            return "unverified_only"
        return "insufficient_verified_hits"

    @staticmethod
    def _deduplicate(items: Iterable[RetrievedItem]) -> list[RetrievedItem]:
        selected: dict[str, RetrievedItem] = {}
        for item in items:
            key = item.metadata.get("content_hash") or content_hash(item.content)
            current = selected.get(str(key))
            if current is None or TieredRetriever._priority(item) > TieredRetriever._priority(current):
                selected[str(key)] = item
        return list(selected.values())

    @staticmethod
    def _priority(item: RetrievedItem) -> tuple[int, int, float]:
        return (
            int(item.backend == "standard"),
            int(item.verified),
            item.score or 0.0,
        )
