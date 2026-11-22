import asyncio

import pytest

from schemas.retrieval import DepositionJob, StructuredKnowledgeEntry
from services.knowledge_deposition_service import KnowledgeDepositionWorker
from services.knowledge_promotion_service import KnowledgePromotionService


class Promoter:
    def __init__(self):
        self.calls = []

    def promote(self, entries, *, source, source_id, extra_metadata=None):
        self.calls.append((entries, source, source_id, extra_metadata))
        return [{"k_id": "id-1", "duplicate": False}]


class Summarizer:
    def __init__(self):
        self.calls = []

    async def summarize(self, job):
        self.calls.append(job)
        return [StructuredKnowledgeEntry(
            title="总结", category=job.category, level=job.level,
            principle="可复用内容", source=job.scope, side=job.side,
        )]


@pytest.mark.asyncio
async def test_worker_summarizes_and_direct_writes_without_blocking() -> None:
    promoter = Promoter()
    summarizer = Summarizer()
    worker = KnowledgeDepositionWorker(promoter, summarizer, queue_size=2, worker_count=1)
    await worker.start()
    assert worker.dispatch(DepositionJob(
        content="raw", category="environment", scope="environment",
        source_id="source-1", source="environment",
    ))
    await asyncio.wait_for(worker.queue.join(), timeout=1)
    await worker.stop()
    assert len(summarizer.calls) == 1
    assert promoter.calls[0][3]["source_backend"] == "lightrag"


@pytest.mark.asyncio
async def test_inflight_deduplication_allows_retry_after_failure() -> None:
    started, release = asyncio.Event(), asyncio.Event()

    class FailingSummarizer(Summarizer):
        async def summarize(self, job):
            started.set()
            await release.wait()
            raise RuntimeError("temporary model failure")

    worker = KnowledgeDepositionWorker(Promoter(), FailingSummarizer(), worker_count=1)
    job = DepositionJob(content="raw", category="environment", scope="environment", source_id="one", source="environment")
    await worker.start()
    try:
        assert worker.dispatch(job)
        await asyncio.wait_for(started.wait(), timeout=1)
        assert not worker.dispatch(job)
        release.set()
        await asyncio.wait_for(worker.queue.join(), timeout=1)
        assert not worker._keys
        assert worker.dispatch(job)
        await asyncio.wait_for(worker.queue.join(), timeout=1)
    finally:
        release.set()
        await worker.stop()


@pytest.mark.asyncio
async def test_timed_out_shutdown_discards_pending_jobs_and_can_restart() -> None:
    started, release = asyncio.Event(), asyncio.Event()

    class BlockingSummarizer(Summarizer):
        async def summarize(self, job):
            started.set()
            await release.wait()
            return await super().summarize(job)

    worker = KnowledgeDepositionWorker(Promoter(), BlockingSummarizer(), queue_size=1, worker_count=1)
    first = DepositionJob(content="first", category="environment", scope="environment", source_id="one", source="environment")
    second = first.model_copy(update={"content": "second", "source_id": "two"})
    await worker.start()
    assert worker.dispatch(first)
    await asyncio.wait_for(started.wait(), timeout=1)
    assert worker.dispatch(second)
    third = first.model_copy(update={"content": "third", "source_id": "three"})
    assert not worker.dispatch(third)
    await asyncio.wait_for(worker.stop(timeout_seconds=0.1), timeout=1)
    assert worker.queue.empty()
    assert not worker._keys
    await asyncio.wait_for(worker.queue.join(), timeout=1)
    release.set()
    await worker.start()
    try:
        assert worker.dispatch(first)
        await asyncio.wait_for(worker.queue.join(), timeout=1)
    finally:
        await worker.stop()


class PromotionStore:
    def __init__(self):
        self.entries = {}
        self.added = []

    def find_by_content_hash(self, value):
        return self.entries.get(value)

    def add_text(self, text, category, metadata=None):
        knowledge_id = f"knowledge-{len(self.added) + 1}"
        self.added.append((text, category, metadata))
        self.entries[metadata["content_hash"]] = {"k_id": knowledge_id}
        return [knowledge_id]

    def set_verified(self, knowledge_id, verified):
        self.approved = (knowledge_id, verified)
        return True


def structured_entry() -> StructuredKnowledgeEntry:
    return StructuredKnowledgeEntry(
        title="Low visibility reconnaissance",
        category="tactics_tactical",
        level="tactical",
        applicable_conditions=["low visibility"],
        principle="Use redundant observation paths.",
        constraints=["shorten sortie intervals"],
        source="red_weapon",
    )


def test_promotion_deduplicates_hash_and_defaults_unverified() -> None:
    store = PromotionStore()
    service = KnowledgePromotionService(store)

    first = service.promote([structured_entry()], source="red_weapon", source_id="doc-4")
    second = service.promote([structured_entry()], source="red_weapon", source_id="doc-4")

    assert first == [{"k_id": "knowledge-1", "duplicate": False}]
    assert second == [{"k_id": "knowledge-1", "duplicate": True}]
    metadata = store.added[0][2]
    assert metadata["verified"] is False
    assert metadata["source"] == "red_weapon"
    assert metadata["source_id"] == "doc-4"


@pytest.mark.asyncio
async def test_worker_propagates_context_and_folds_repeated_exception_tracebacks(scenario_caplog) -> None:
    now = [100.0]

    class AlwaysFailSummarizer(Summarizer):
        async def summarize(self, job):
            raise RuntimeError("adapter rejected response_format")

    worker = KnowledgeDepositionWorker(
        Promoter(),
        AlwaysFailSummarizer(),
        worker_count=1,
        error_traceback_window_seconds=60.0,
        clock=lambda: now[0],
    )
    await worker.start()
    try:
        scenario_caplog.clear()
        for idx in range(2):
            assert worker.dispatch(DepositionJob(
                content=f"raw-{idx}",
                category="task",
                scope="unified",
                source_id=f"src-{idx}",
                source="unified",
                request_id="req-ctx-1",
                scenario_id="scen-ctx-1",
            ))
        await asyncio.wait_for(worker.queue.join(), timeout=1)

        now[0] += 61.0
        assert worker.dispatch(DepositionJob(
            content="raw-2",
            category="task",
            scope="unified",
            source_id="src-2",
            source="unified",
            request_id="req-ctx-2",
            scenario_id="scen-ctx-1",
        ))
        await asyncio.wait_for(worker.queue.join(), timeout=1)
    finally:
        await worker.stop()

    failed_records = [
        record for record in scenario_caplog.records
        if "event=knowledge_deposition_failed" in record.getMessage()
    ]
    assert len(failed_records) == 3
    assert failed_records[0].exc_info is not None
    assert "request_id=req-ctx-1" in failed_records[0].getMessage()
    assert "scenario_id=scen-ctx-1" in failed_records[0].getMessage()
    assert failed_records[1].exc_info is None
    assert "traceback_suppressed=true" in failed_records[1].getMessage().lower()
    assert "suppressed_count=1" in failed_records[1].getMessage()
    assert failed_records[2].exc_info is not None
    assert "request_id=req-ctx-2" in failed_records[2].getMessage()
    assert "suppressed_since_last=1" in failed_records[2].getMessage()
