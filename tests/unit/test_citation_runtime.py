import asyncio
import json

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

from agents import runtime
from agents.tools import agent_tools
from schemas.retrieval import RetrievedItem, RetrievalResult


class LocalModel(BaseChatModel):
    @property
    def _llm_type(self):
        return "citation-test"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if tool_messages := [m for m in messages if isinstance(m, ToolMessage)]:
            key = json.loads(tool_messages[-1].content)["items"][0]["citation_id"]
            message = AIMessage(content=f"正文[[cite:{key}]]")
        else:
            message = AIMessage(content="", tool_calls=[{
                "id": "test-call", "name": "search_environment_KB", "args": {"query": messages[-1].content},
            }])
        return ChatResult(generations=[ChatGeneration(message=message)])


@pytest.mark.asyncio
async def test_real_agent_message_stream_carries_tool_artifacts_and_isolates_requests(monkeypatch):
    class Retriever:
        async def retrieve(self, request):
            await asyncio.sleep(0)
            return RetrievalResult(items=[RetrievedItem(
                content=request.query, backend="standard", category=request.category,
                source="manual", source_id=request.query, metadata={"side": "all"},
            )])

    monkeypatch.setattr(agent_tools, "get_tiered_retriever", lambda: Retriever())
    agent = create_agent(model=LocalModel(), tools=[agent_tools.search_environment_KB])
    monkeypatch.setattr(runtime, "get_agent", lambda name: agent)

    async def collect(query):
        return [event async for event in runtime.stream_agent_with_sources("background_agent", [query])]

    first, second = await asyncio.gather(collect("请求甲"), collect("请求乙"))
    for events, query in ((first, "请求甲"), (second, "请求乙")):
        sources = [event["source"] for event in events if isinstance(event, dict)]
        assert len(sources) == 1 and sources[0]["content"] == query
        assert f'[[cite:{sources[0]["id"]}]]' in "".join(e for e in events if isinstance(e, str))
    again = await collect("请求甲")
    assert next(e["source"]["id"] for e in first if isinstance(e, dict)) == next(e["source"]["id"] for e in again if isinstance(e, dict))


@pytest.mark.asyncio
@pytest.mark.parametrize("backend,category,metadata", [
    ("lightrag", "task", {"revision": "rev_test", "chunk_id": "chunk", "name": "原件.md", "location": {"page": 3}}),
    ("standard", "environment", {"deposition_mode": "summarize", "source_backend": "lightrag"}),
    ("standard", "feedback", {}),
])
async def test_tool_content_and_artifact_preserve_full_provenance(monkeypatch, backend, category, metadata):
    item = RetrievedItem(content="完整来源正文", backend=backend, category=category, source="test", source_id="original", metadata=metadata)

    class Retriever:
        async def retrieve(self, request):
            return RetrievalResult(items=[item])

    monkeypatch.setattr(agent_tools, "get_tiered_retriever", lambda: Retriever())
    monkeypatch.setattr(agent_tools, "get_feedback_retriever", lambda: Retriever())
    tool = agent_tools.search_experience_KB if category == "feedback" else agent_tools.search_environment_KB
    message = await tool.ainvoke({"name": tool.name, "type": "tool_call", "id": "call", "args": {"query": "测试"}})
    snapshot = message.artifact["sources"][0]
    assert json.loads(message.content)["items"][0]["citation_id"] == snapshot["id"]
    assert snapshot["content"] == item.content
    assert all(snapshot["metadata"][key] == value for key, value in metadata.items())
    assert snapshot["source_id"] == "original"
