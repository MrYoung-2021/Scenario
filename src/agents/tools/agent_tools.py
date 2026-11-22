"""Knowledge tools backed by standard-first tiered retrieval."""

import json
import logging

from langchain_core.tools import tool

from schemas.retrieval import RetrievalQuery
from services.citation_service import source_snapshot
from services.retrieval_registry import get_feedback_retriever, get_tiered_retriever
from utils.logger import get_logger, log_event


logger = get_logger(__name__)


async def _search(
    query: str,
    category: str,
    *,
    side: str | None = None,
    level: str | None = None,
    feedback: bool = False,
) -> tuple[str, dict]:
    retriever = get_feedback_retriever() if feedback else get_tiered_retriever()
    result = await retriever.retrieve(
        RetrievalQuery(query=query, category=category, side=side, level=level)
    )
    log_event(
        logger,
        logging.DEBUG,
        "agent_tool_search",
        category=category,
        side=side,
        feedback=feedback,
        fallback=result.used_fallback,
        reason=result.fallback_reason or "none",
    )
    sources = [source_snapshot(item) for item in result.items]
    payload = result.model_dump()
    for item, source in zip(payload["items"], sources):
        item["citation_id"] = source["id"]
    return json.dumps(payload, ensure_ascii=False), {"sources": sources}


@tool(response_format="content_and_artifact", description="从军事想定地理和气象知识库中检索相关资料")
async def search_environment_KB(query: str) -> tuple[str, dict]:
    return await _search(query, "environment")


@tool(response_format="content_and_artifact", description="从红方军事想定兵力与编成部署知识库中检索相关资料")
async def search_red_formation_KB(query: str) -> tuple[str, dict]:
    return await _search(query, "formation", side="red")


@tool(response_format="content_and_artifact", description="从蓝方军事想定兵力与编成部署知识库中检索相关资料")
async def search_blue_formation_KB(query: str) -> tuple[str, dict]:
    return await _search(query, "formation", side="blue")


@tool(response_format="content_and_artifact", description="从红方军事想定兵器运用与战术知识库中检索相关资料")
async def search_red_weapon_KB(query: str) -> tuple[str, dict]:
    return await _search(query, "weapon", side="red")


@tool(response_format="content_and_artifact", description="从蓝方军事想定兵器运用与战术知识库中检索相关资料")
async def search_blue_weapon_KB(query: str) -> tuple[str, dict]:
    return await _search(query, "weapon", side="blue")


@tool(response_format="content_and_artifact", description="从红方任务规划与流程约束库中检索相关资料")
async def search_red_task_KB(query: str) -> tuple[str, dict]:
    return await _search(query, "task", side="red")


@tool(response_format="content_and_artifact", description="从蓝方任务规划与流程约束库中检索相关资料")
async def search_blue_task_KB(query: str) -> tuple[str, dict]:
    return await _search(query, "task", side="blue")


@tool(response_format="content_and_artifact", description="从红蓝双方任务规划与流程约束库中检索相关资料")
async def search_task_KB(query: str) -> tuple[str, dict]:
    return await _search(query, "task", side="all")


@tool(response_format="content_and_artifact", description="从已审核专家知识库中检索相关资料")
async def search_expert_KB(query: str) -> tuple[str, dict]:
    return await _search(query, "expert")


@tool(response_format="content_and_artifact", description="从经验与反馈知识库中检索相关资料")
async def search_experience_KB(query: str) -> tuple[str, dict]:
    return await _search(query, "feedback", feedback=True)
