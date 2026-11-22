import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from agents import legacy_chat


@pytest.mark.asyncio
async def test_cached_stages_are_reused_and_new_stages_feed_downstream(monkeypatch):
    store = SimpleNamespace(
        get_config_field=AsyncMock(side_effect=["已有背景", None, None]),
        set_config_field=AsyncMock(),
    )
    monkeypatch.setattr(legacy_chat, "get_conv_store", AsyncMock(return_value=store))
    invoke = AsyncMock(side_effect=["新编成", "新任务"])
    monkeypatch.setattr(legacy_chat, "invoke_agent", invoke)
    calls = []

    async def stream(name, messages):
        calls.append((name, messages))
        yield "最终正文"

    monkeypatch.setattr(legacy_chat, "stream_agent", stream)
    events = [event async for event in legacy_chat.run_agent("用户要求", "conversation")]
    assert [call.args for call in invoke.await_args_list] == [
        ("formation_agent", ["已有背景"]), ("task_agent", ["已有背景", "新编成"]),
    ]
    assert [call.args for call in store.set_config_field.await_args_list] == [
        ("conversation", "formation", "新编成"), ("conversation", "task", "新任务"),
    ]
    assert calls == [("output_agent", ["已有背景", "新编成", "新任务"])]
    assert events[-1] == {"content": "最终正文"}


@pytest.mark.asyncio
async def test_stage_failure_keeps_previous_cached_results(monkeypatch):
    store = SimpleNamespace(get_config_field=AsyncMock(return_value=None), set_config_field=AsyncMock())
    monkeypatch.setattr(legacy_chat, "get_conv_store", AsyncMock(return_value=store))
    monkeypatch.setattr(legacy_chat, "invoke_agent", AsyncMock(side_effect=["有效背景", RuntimeError("model failed")]))
    with pytest.raises(RuntimeError, match="model failed"):
        _ = [event async for event in legacy_chat.run_agent("用户要求", "conversation")]
    store.set_config_field.assert_awaited_once_with("conversation", "background", "有效背景")


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [False, True])
async def test_interrupted_revision_cleans_up_feedback_task(monkeypatch, failure):
    started, stopped = asyncio.Event(), asyncio.Event()

    async def summarize(user_input):
        started.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()

    async def stream(name, messages):
        await started.wait()
        if failure:
            raise RuntimeError("revision failed")
        yield "partial"

    monkeypatch.setattr(legacy_chat, "run_agent_summary", summarize)
    monkeypatch.setattr(legacy_chat, "stream_agent", stream)
    result = legacy_chat.run_agent_again("修订意见", "conversation")
    await anext(result)
    if failure:
        with pytest.raises(RuntimeError, match="revision failed"):
            await anext(result)
    else:
        assert await anext(result) == {"content": "partial"}
        await result.aclose()
    assert stopped.is_set()


@pytest.mark.asyncio
async def test_feedback_summary_retries_json_and_writes_only_feedback(monkeypatch):
    store = SimpleNamespace(aadd_text=AsyncMock())
    categories = []

    def get_store(category):
        categories.append(category)
        return store

    monkeypatch.setattr(legacy_chat, "get_store", get_store)
    monkeypatch.setattr(legacy_chat, "invoke_agent", AsyncMock(side_effect=["invalid", '[{"principle": "经验"}]']))
    await legacy_chat.run_agent_summary("反馈")
    assert categories == ["feedback"]
    store.aadd_text.assert_awaited_once_with('{"principle": "经验"}', "feedback")
