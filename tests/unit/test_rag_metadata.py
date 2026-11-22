from langchain_core.documents import Document
import pytest

from rag.rag import RAG


class FakeVectorStore:
    def __init__(self):
        self.search_call = None

    async def asimilarity_search_with_relevance_scores(self, query, *, k, filter):
        self.search_call = (query, k, filter)
        return [
            (
                Document(
                    page_content="knowledge",
                    metadata={
                        "category": "formation",
                        "source": "manual",
                        "source_id": "source-1",
                        "verified": True,
                    },
                ),
                0.87,
            )
        ]


class FakeWriteVectorStore:
    def __init__(self):
        self.search_call = None
        self.metadata = None

    def similarity_search_with_relevance_scores(self, query, *, k, filter):
        self.search_call = (query, k, filter)
        return [(Document(page_content="existing knowledge", metadata={}), 0.97)]

    def add_texts(self, texts, *, metadatas, ids):
        self.metadata = metadatas[0]
        return ids


@pytest.mark.asyncio
async def test_rag_serializes_relevance_score_and_metadata_filter() -> None:
    vector_store = FakeVectorStore()
    rag = RAG(vector_store=vector_store, embeddings=object())

    result = await rag.asearch(
        "formation",
        k=5,
        metadata_filter={"category": "formation", "side": "red"},
    )

    assert vector_store.search_call == (
        "formation",
        5,
        {
            "$and": [
                {"category": "formation"},
                {"$or": [{"side": "red"}, {"side": "all"}]},
            ]
        },
    )
    assert result[0].score == 0.87
    assert result[0].source_id == "source-1"
    assert result[0].verified is True


def test_write_similarity_check_is_scoped_and_returned_in_metadata() -> None:
    store = FakeWriteVectorStore()
    rag = RAG(vector_store=store, embeddings=object())
    metadata = {}

    rag.add_text("new knowledge", "expert", metadata)

    assert store.search_call == ("new knowledge", 1, {"category": "expert"})
    assert metadata["similarity_warning"] is True
    assert metadata["similarity_score"] == 0.97
    assert metadata["similar_content"] == "existing knowledge"


def test_text_ids_are_isolated_by_knowledge_base() -> None:
    rag = RAG(vector_store=object(), embeddings=object())

    assert rag.get_text_id("same content", "expert") != rag.get_text_id("same content", "task")


@pytest.mark.asyncio
async def test_sync_and_async_writes_preserve_identical_chunks_ids_and_review_metadata():
    class Store(FakeWriteVectorStore):
        def add_texts(self, texts, *, metadatas, ids):
            self.written = (texts, metadatas, ids)

        async def asimilarity_search_with_relevance_scores(self, *args, **kwargs):
            return self.similarity_search_with_relevance_scores(*args, **kwargs)

        async def aadd_texts(self, *args, **kwargs):
            self.add_texts(*args, **kwargs)

    synchronous, asynchronous = Store(), Store()
    metadata = {"source": "unified", "source_id": "revision:chunk", "verified": True,
                "content_hash": "original-hash", "side": "red", "created_at": "fixed-time"}
    sync_metadata, async_metadata = dict(metadata), dict(metadata)
    text = "知识正文。" * 600
    sync_ids = RAG(vector_store=synchronous, embeddings=object()).add_text(text, "task", sync_metadata)
    async_ids = await RAG(vector_store=asynchronous, embeddings=object()).aadd_text(text, "task", async_metadata)
    assert sync_ids == async_ids and len(sync_ids) > 1
    assert synchronous.written == asynchronous.written
    assert sync_metadata == async_metadata
    assert all(sync_metadata[key] == value for key, value in metadata.items())
    assert sync_metadata["category"] == "task" and sync_metadata["similarity_warning"] is True


class VectorStore:
    def __init__(self, present=True, fail=False):
        self.present = present
        self.fail = fail
        self.delete_calls = []

    def get(self, ids, include):
        return {"ids": ids if self.present else []}

    async def adelete(self, ids):
        self.delete_calls.append(ids)
        if self.fail:
            raise RuntimeError("delete failed")
        self.present = False


@pytest.mark.asyncio
async def test_rag_delete_checks_existence_before_and_after() -> None:
    vector = VectorStore()
    rag = RAG(vector_store=vector, embeddings=object())
    assert await rag.adelete_text_by_id("entry") is True
    assert vector.delete_calls == [["entry"]]
    assert await rag.adelete_text_by_id("entry") is False
    assert vector.delete_calls == [["entry"]]


@pytest.mark.asyncio
async def test_rag_delete_exception_returns_false() -> None:
    rag = RAG(vector_store=VectorStore(fail=True), embeddings=object())
    assert await rag.adelete_text_by_id("entry") is False
