import pytest

from schemas.retrieval import RetrievedItem, RetrievalQuery
from services.retrieval_service import TieredRetriever


def item(content: str, *, score: float, verified: bool = True, category: str = "environment") -> RetrievedItem:
    return RetrievedItem(
        content=content,
        backend="standard",
        category=category,
        score=score,
        source="manual",
        source_id=content,
        verified=verified,
    )


class StandardBackend:
    def __init__(self, items):
        self.items = items
        self.calls = []

    async def asearch(self, query, *, k, metadata_filter):
        self.calls.append((query, k, metadata_filter))
        return self.items


class UnifiedBackend:
    def __init__(self, content):
        self.content = content
        self.calls = []

    async def retrieve(self, request, *, top_k):
        self.calls.append((request.query, top_k))
        return [RetrievedItem(
            content=self.content, backend="lightrag", category=request.category,
            source="unified", source_id="revision:chunk-1", metadata={"side": "shared"},
        )]


def retriever(standard, unified=None, minimum=1):
    return TieredRetriever(
        standard,
        score_threshold=0.65,
        standard_top_k=5,
        lightrag_top_k=4,
        minimum_verified_hits=minimum,
        unified_backend=unified,
    )


@pytest.mark.asyncio
async def test_verified_standard_hits_suppress_lightrag() -> None:
    standard = StandardBackend([item("verified", score=0.88)])
    light = UnifiedBackend("fallback")

    result = await retriever(standard, light).retrieve(
        RetrievalQuery(query="weather", category="environment")
    )

    assert result.used_fallback is False
    assert [entry.content for entry in result.items] == ["verified"]
    assert light.calls == []
    assert standard.calls[0][2] == {"category": "environment"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("items", "reason"),
    [
        ([], "no_standard_hits"),
        ([item("weak", score=0.2)], "low_relevance"),
        ([item("draft", score=0.9, verified=False)], "unverified_only"),
        ([item("verified", score=0.9)], "insufficient_verified_hits"),
    ],
)
async def test_weak_standard_results_use_matching_fallback(items, reason) -> None:
    light = UnifiedBackend("scoped context")
    result = await retriever(StandardBackend(items), light, minimum=2).retrieve(
        RetrievalQuery(query="weather", category="environment")
    )

    assert result.fallback_reason == reason
    assert result.fallback_scopes == ["unified"]
    assert light.calls == [("weather", 4)]


@pytest.mark.asyncio
async def test_task_deduplicates_standard_and_unified_results() -> None:
    duplicate = item("same guidance", score=0.9, verified=False, category="task")
    unified = UnifiedBackend("same guidance")

    result = await retriever(
        StandardBackend([duplicate]),
        unified,
    ).retrieve(RetrievalQuery(query="planning", category="task", side="all"))

    assert result.fallback_scopes == ["unified"]
    assert result.items == [duplicate]


@pytest.mark.asyncio
async def test_oversized_fallback_is_bounded_for_deposition_without_failing_retrieval() -> None:
    class Dispatcher:
        def __init__(self):
            self.jobs = []

        def dispatch(self, job):
            self.jobs.append(job)
            return True

    content = "x" * 30001
    query = "q" * 12001
    dispatcher = Dispatcher()
    result = await TieredRetriever(
        StandardBackend([]),
        score_threshold=0.65,
        standard_top_k=5,
        lightrag_top_k=4,
        minimum_verified_hits=1,
        deposition_dispatcher=dispatcher,
        unified_backend=UnifiedBackend(content),
    ).retrieve(RetrievalQuery(query=query, category="task", side="red"))

    assert result.items[0].content == content
    assert len(dispatcher.jobs) == 1
    assert len(dispatcher.jobs[0].query) == 12000
    assert len(dispatcher.jobs[0].content) == 30000
