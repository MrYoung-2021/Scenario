"""按需创建 Agent，并统一处理消息调用与文本流。"""

from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Any

from langchain.agents import create_agent
from langchain.messages import AIMessageChunk
from langchain_core.messages import AIMessage, ToolMessage

from agents.tools.agent_tools import (
    search_blue_formation_KB,
    search_blue_task_KB,
    search_blue_weapon_KB,
    search_environment_KB,
    search_experience_KB,
    search_expert_KB,
    search_red_formation_KB,
    search_red_task_KB,
    search_red_weapon_KB,
    search_task_KB,
)
from models.factory import get_model
from utils.prompt_loader import load_prompt


@lru_cache(maxsize=6)
def get_agent(name: str) -> Any:
    """仅在使用时创建 Agent；反馈总结使用辅助模型。"""
    definitions = {
        "background_agent": ("background", [search_environment_KB]),
        "formation_agent": ("formation", [
            search_red_formation_KB, search_blue_formation_KB,
            search_red_weapon_KB, search_blue_weapon_KB,
        ]),
        "task_agent": ("task", [
            search_red_weapon_KB, search_blue_weapon_KB,
            search_red_task_KB, search_blue_task_KB,
        ]),
        "output_agent": ("system", [search_expert_KB, search_experience_KB]),
        "revise_agent": ("revise", [
            search_expert_KB, search_experience_KB,
            search_red_weapon_KB, search_blue_weapon_KB, search_task_KB,
        ]),
        "summary_agent": ("summary", []),
    }
    prompt_name, tools = definitions[name]
    role = "mini_model" if name == "summary_agent" else "chat_model"
    return create_agent(model=get_model(role), tools=tools, system_prompt=load_prompt(prompt_name), name=name)


async def invoke_agent(name: str, messages: list[str]) -> str:
    result = await get_agent(name).ainvoke(_messages(messages))
    return result["messages"][-1].content.strip()


async def stream_agent(name: str, messages: list[str]) -> AsyncIterator[str]:
    async for chunk, _ in get_agent(name).astream(_messages(messages), stream_mode="messages"):
        if isinstance(chunk, AIMessageChunk):
            yield chunk.content


async def stream_agent_with_sources(
    name: str, messages: list[str],
) -> AsyncIterator[str | dict[str, Any]]:
    """四步流程读取工具产物；旧聊天仍使用原来的纯文本流。"""
    async for chunk, _ in get_agent(name).astream(_messages(messages), stream_mode="messages"):
        if isinstance(chunk, ToolMessage) and isinstance(chunk.artifact, dict):
            for source in chunk.artifact.get("sources", []):
                yield {"source": source}
        elif isinstance(chunk, AIMessage):
            if isinstance(chunk.content, str):
                yield chunk.content
            else:
                for block in chunk.content:
                    if isinstance(block, str):
                        yield block
                    elif isinstance(block, dict) and block.get("type") == "text":
                        yield block.get("text", "")


def _messages(messages: list[str]) -> dict[str, list[dict[str, str]]]:
    return {"messages": [{"role": "user", "content": message} for message in messages]}
