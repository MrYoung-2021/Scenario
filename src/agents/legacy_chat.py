"""旧 /api/chat 的缓存生成与反馈总结，独立于四步工作流。"""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Any

from agents.runtime import invoke_agent, stream_agent
from services.retrieval_registry import get_store
from utils.chat_history_handler import get_conv_store
from utils.logger import get_logger, log_event


logger = get_logger(__name__)


async def run_agent(user_input: str, conv_id: str) -> AsyncIterator[dict[str, str]]:
    store = await get_conv_store()
    context: list[str] = []
    for step, label in (
        ("background", "地理与气象"),
        ("formation", "红蓝双方兵力部署与武器"),
        ("task", "红蓝双方战术与任务"),
    ):
        content = await store.get_config_field(conv_id, step)
        if content is None:
            yield {"thinking": f"正在查询{label}知识库，请稍等...\n\n"}
            messages = [user_input] if step == "background" else context.copy()
            content = await invoke_agent(f"{step}_agent", messages)
            await store.set_config_field(conv_id, step, content)
            yield {"thinking": f"{label}知识库查询完成！\n\n"}
        context.append(content)
    async for chunk in stream_agent("output_agent", context):
        yield {"content": chunk}


async def run_agent_summary(user_input: str, max_retries: int = 2) -> None:
    store = await asyncio.to_thread(get_store, "feedback")
    for _ in range(max_retries):
        try:
            records: list[dict[str, Any]] = json.loads(
                await invoke_agent("summary_agent", [user_input])
            )
        except json.JSONDecodeError:
            log_event(
                logger,
                logging.WARNING,
                "legacy_feedback_summary_invalid_json",
                exc_info=True,
            )
            continue
        for record in records:
            await store.aadd_text(json.dumps(record, ensure_ascii=False), "feedback")
        return


async def run_agent_again(user_input: str, conv_id: str) -> AsyncIterator[dict[str, str]]:
    summary_task = asyncio.create_task(run_agent_summary(user_input))
    try:
        yield {"thinking": "正在根据建议进行修改，请稍等...\n"}
        async for chunk in stream_agent("revise_agent", [user_input]):
            yield {"content": chunk}
        await summary_task
    finally:
        # 客户端中断或修订失败时，不遗留后台总结任务。
        if not summary_task.done():
            summary_task.cancel()
        await asyncio.gather(summary_task, return_exceptions=True)
