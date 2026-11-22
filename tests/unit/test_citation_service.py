from copy import deepcopy

import pytest

from schemas.retrieval import RetrievedItem
from services.citation_service import CitationStream, restore_citation_markers, source_snapshot


def source(text="完整文本", **kwargs):
    return source_snapshot(RetrievedItem(
        content=text, backend="standard", category="environment", source="manual", source_id="original", **kwargs,
    ))


def test_source_identity_preserves_origin_and_is_independent_of_score_and_audit():
    first = source(score=0.4, verified=False, metadata={"name": "资料.md", "location": {"page": 2}})
    assert first["id"] == source(score=0.9, verified=True, metadata={"name": "资料.md", "location": {"page": 2}})["id"]
    assert first["id"] != source("新正文", metadata={"name": "资料.md", "location": {"page": 2}})["id"]
    assert first["id"] != source(metadata={"name": "其他资料.md", "location": {"page": 2}})["id"]


def test_stream_numbers_only_cited_sources_and_keeps_immutable_snapshots():
    stream = CitationStream()
    first, second, unused = source("第一块"), source("第二块"), source("未引用")
    for item in (first, second, unused):
        assert stream.add_source(item)
    assert stream.add_source(first) is None
    text = f'正文[[cite:{second["id"]}]][[cite:{first["id"]}]][[cite:{second["id"]}]]'
    expected = f'正文[1](#source-{second["id"]})[2](#source-{first["id"]})[1](#source-{second["id"]})'
    assert "".join(stream.feed(char) for char in text) + stream.feed("", final=True) == expected
    assert [s["content"] for s in stream.sources] == ["第二块", "第一块"]
    snapshot = stream.sources
    snapshot[0]["metadata"]["changed"] = True
    second["content"] = "之后的库内容"
    assert "changed" not in stream.sources[0]["metadata"]
    assert stream.sources[0]["content"] == "第二块"
    assert CitationStream().feed(text, final=True) == "正文〔来源未核验〕〔来源未核验〕〔来源未核验〕"


@pytest.mark.parametrize("text,expected", [
    ("文本[[cite:missing]]保留", "文本〔来源未核验〕保留"),
    ("文本[[cite:unfinished", "文本〔来源未核验〕"),
    ("文本[[cite:unfinished 后续正文", "文本〔来源未核验〕 后续正文"),
    ("普通 [[", "普通 [["),
    ("普通 [1] 和 [链接](https://example.com)", "普通 [1] 和 [链接](https://example.com)"),
    ("`[[cite:missing]]` 与 ```\n[[cite:missing]]\n```", "`[[cite:missing]]` 与 ```\n[[cite:missing]]\n```"),
])
def test_invalid_citations_and_markdown_survive_arbitrary_splits(text, expected):
    for split in range(len(text) + 1):
        stream = CitationStream()
        assert stream.feed(text[:split]) + stream.feed(text[split:]) + stream.feed("", final=True) == expected


def test_restore_uses_snapshot_identity_without_mutating_or_inventing_legacy_sources():
    item = {**source(), "citation_number": 7}
    original = deepcopy(item)
    assert restore_citation_markers(f'[7](#source-{item["id"]})', [item]) == f'[[cite:{item["id"]}]]'
    assert item == original
    stream = CitationStream()
    assert stream.add_source({"id": "old-id", "backend": "standard"}) is None
    assert stream.sources == []
