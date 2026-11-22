"""Asynchronous, bounded promotion of retrieved and generated knowledge."""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable
import hashlib
import json
import logging
from pathlib import Path
import time
from typing import Any, Protocol

from pydantic import BaseModel

from schemas.retrieval import DepositionJob, StructuredKnowledgeEntry
from services.knowledge_promotion_service import KnowledgePromotionService
from utils.logger import bind_log_context, get_logger, log_event

logger = get_logger(__name__)


def _job_key(job: DepositionJob) -> str:
    return hashlib.sha256(
        f"{job.mode}|{job.category}|{job.side}|{job.scope}|{job.content.strip().casefold()}".encode("utf-8")
    ).hexdigest()


class JobSummarizer(Protocol):
    async def summarize(self, job: DepositionJob) -> list[StructuredKnowledgeEntry]: ...


class AIKnowledgeSummarizer:
    def __init__(self, model: Any | None = None, prompt: str | None = None) -> None:
        self.model = model
        self.prompt = prompt or (
            Path(__file__).resolve().parents[1] / "prompts" / "knowledge_summary_prompt.txt"
        ).read_text(encoding="utf-8")

    async def summarize(self, job: DepositionJob) -> list[StructuredKnowledgeEntry]:
        model = self.model
        if model is None:
            from models.factory import get_model

            model = get_model("mini_model")
        if model is None:
            raise RuntimeError("知识沉淀总结模型未配置")
        prompt = (
            f"{self.prompt}\n\n受控目标：{json.dumps({
                'category': job.category,
                'level': job.level,
                'side': job.side,
                'domain': job.domain,
                'scenario_type': job.scenario_type,
            }, ensure_ascii=False)}\n"
            f"查询：{job.query[:4000]}\n参考资料：{job.content[:24000]}"
        )
        # A small wrapper keeps the model contract easy to replace in tests.
        class Entries(BaseModel):
            entries: list[StructuredKnowledgeEntry]

        response = await model.with_structured_output(Entries).ainvoke(prompt)
        parsed = Entries.model_validate(response)
        accepted: list[StructuredKnowledgeEntry] = []
        for entry in parsed.entries:
            if entry.category != job.category:
                continue
            accepted.append(
                entry.model_copy(
                    update={
                        "category": job.category,
                        "level": job.level if job.level != "general" else entry.level,
                        "side": job.side,
                        "domain": job.domain,
                        "scenario_type": job.scenario_type,
                        "source": job.source,
                    }
                )
            )
        return accepted


class KnowledgeDepositionWorker:
    def __init__(
        self,
        promoter: KnowledgePromotionService,
        summarizer: JobSummarizer,
        *,
        queue_size: int = 100,
        worker_count: int = 2,
        max_summary_entries: int = 8,
        error_traceback_window_seconds: float = 60.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.promoter = promoter
        self.summarizer = summarizer
        self.queue: asyncio.Queue[DepositionJob | None] = asyncio.Queue(maxsize=max(1, queue_size))
        self.worker_count = max(1, worker_count)
        self.max_summary_entries = max(1, max_summary_entries)
        self.error_traceback_window_seconds = max(0.0, error_traceback_window_seconds)
        self._clock = clock
        self._error_throttle: OrderedDict[tuple[str, str], tuple[float, int]] = OrderedDict()
        self._tasks: list[asyncio.Task[None]] = []
        self._keys: set[str] = set()
        self._accepting = False

    async def start(self) -> None:
        if self._tasks:
            return
        self._accepting = True
        self._tasks = [asyncio.create_task(self._run(), name=f"knowledge-deposition-{i}") for i in range(self.worker_count)]

    def dispatch(self, job: DepositionJob) -> bool:
        if not self._accepting:
            log_event(
                logger,
                logging.INFO,
                "knowledge_deposition_dropped",
                reason="worker_not_started",
                category=job.category,
                request_id=job.request_id,
                scenario_id=job.scenario_id,
            )
            return False
        key = _job_key(job)
        if key in self._keys:
            log_event(
                logger,
                logging.INFO,
                "knowledge_deposition_duplicate",
                category=job.category,
                side=job.side,
                scope=job.scope,
                request_id=job.request_id,
                scenario_id=job.scenario_id,
            )
            return False
        try:
            self.queue.put_nowait(job)
        except asyncio.QueueFull:
            log_event(
                logger,
                logging.WARNING,
                "knowledge_deposition_dropped",
                reason="queue_full",
                category=job.category,
                side=job.side,
                scope=job.scope,
                request_id=job.request_id,
                scenario_id=job.scenario_id,
            )
            return False
        self._keys.add(key)
        log_event(
            logger,
            logging.INFO,
            "knowledge_deposition_enqueued",
            category=job.category,
            side=job.side,
            scope=job.scope,
            mode=job.mode,
            queue_depth=self.queue.qsize(),
            request_id=job.request_id,
            scenario_id=job.scenario_id,
        )
        return True

    def _log_job_failure(self, job: DepositionJob | None, exc: Exception) -> None:
        error_type = type(exc).__name__
        summary = str(exc).splitlines()[0][:200] if str(exc) else ""
        key = (error_type, summary)
        now = self._clock()
        entry = self._error_throttle.get(key)
        category = getattr(job, "category", "unknown")
        side = getattr(job, "side", "unknown")
        scope = getattr(job, "scope", "unknown")

        if entry is not None and (now - entry[0]) < self.error_traceback_window_seconds:
            suppressed_count = entry[1] + 1
            self._error_throttle[key] = (entry[0], suppressed_count)
            self._error_throttle.move_to_end(key)
            log_event(
                logger,
                logging.ERROR,
                "knowledge_deposition_failed",
                exc_info=False,
                category=category,
                side=side,
                scope=scope,
                error_type=error_type,
                error_message=summary,
                traceback_suppressed=True,
                suppressed_count=suppressed_count,
            )
            return

        previous_suppressed = entry[1] if entry is not None else 0
        self._error_throttle[key] = (now, 0)
        self._error_throttle.move_to_end(key)
        while len(self._error_throttle) > 128:
            self._error_throttle.popitem(last=False)
        log_event(
            logger,
            logging.ERROR,
            "knowledge_deposition_failed",
            exc_info=True,
            category=category,
            side=side,
            scope=scope,
            error_type=error_type,
            error_message=summary,
            suppressed_since_last=previous_suppressed if previous_suppressed else None,
        )

    async def _run(self) -> None:
        while True:
            job = await self.queue.get()
            try:
                if job is None:
                    return
                with bind_log_context(request_id=job.request_id, scenario_id=job.scenario_id):
                    try:
                        await self._process(job)
                    except Exception as exc:
                        self._log_job_failure(job, exc)
            finally:
                if job is not None:
                    self._keys.discard(_job_key(job))
                self.queue.task_done()

    async def _process(self, job: DepositionJob) -> None:
        if job.mode == "direct":
            entries = [StructuredKnowledgeEntry(
                title=job.title or job.content[:200], category=job.category, level=job.level,
                principle=job.content, source=job.source, domain=job.domain,
                side=job.side, scenario_type=job.scenario_type,
            )]
        else:
            entries = (await self.summarizer.summarize(job))[: self.max_summary_entries]
        results = await asyncio.to_thread(
            self.promoter.promote,
            entries,
            source=job.source,
            source_id=job.source_id,
            extra_metadata={
                "source_scope": job.scope,
                "source_backend": "generated" if job.mode == "direct" else "lightrag",
                "deposition_mode": job.mode,
                "context_hash": job.context_hash,
            },
        )
        log_event(
            logger,
            logging.INFO,
            "knowledge_deposition_succeeded",
            category=job.category,
            side=job.side,
            scope=job.scope,
            mode=job.mode,
            entries=len(results),
        )

    async def stop(self, timeout_seconds: float = 10.0) -> None:
        self._accepting = False
        if not self._tasks:
            return
        try:
            await asyncio.wait_for(self.queue.join(), timeout=max(0.1, timeout_seconds))
        except asyncio.TimeoutError:
            log_event(
                logger,
                logging.WARNING,
                "knowledge_deposition_shutdown_timeout",
                queue_depth=self.queue.qsize(),
            )
        finally:
            # join 成功后消费者都在等待；取消等待不依赖队列容量。
            # 超时时同样回收消费者和未执行任务，允许后续重新启动。
            for task in self._tasks:
                task.cancel()
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()
            while not self.queue.empty():
                self.queue.get_nowait()
                self.queue.task_done()
            self._keys.clear()
