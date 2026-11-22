"""保留旧聊天、会话和装备管理接口。"""

from collections.abc import AsyncIterator
import json
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from schemas.legacy import ChatRequest, ElementModel
from utils.chat_history_handler import AsyncConversationStore
from utils.config_handler import ConfigHandler


router = APIRouter(prefix="/api", tags=["legacy"])


def get_conversation_store(request: Request) -> AsyncConversationStore:
    return request.app.state.sqlite_conn


ConversationStoreDependency = Annotated[AsyncConversationStore, Depends(get_conversation_store)]


def get_chat_runners():
    # 普通页面和健康检查无需构建 LangChain Agent。
    from agents.legacy_chat import run_agent, run_agent_again

    return run_agent, run_agent_again


@router.post("/chat", deprecated=True)
async def chat_endpoint(payload: ChatRequest, store: ConversationStoreDependency):
    turn_count = await store.get_turn_count(payload.conv_id)

    async def generate_response() -> AsyncIterator[str]:
        run_agent, run_agent_again = get_chat_runners()
        if turn_count == 0:
            runner = run_agent
            prompt = f"用户输入：{payload.message}\n要求使用武器：{payload.elements}"
        else:
            runner = run_agent_again
            previous = await store.get_latest_assistant_message(payload.conv_id)
            prompt = f"用户修改意见：{payload.message}\n原军事想定内容：{previous}"
        content_parts: list[str] = []
        async for chunk in runner(prompt, payload.conv_id):
            if "content" in chunk:
                content_parts.append(chunk["content"])
            yield json.dumps(chunk, ensure_ascii=False) + "\n"
        await store.add_message(payload.conv_id, "assistant", "".join(content_parts))

    await store.create_conversation_with_id(payload.conv_id, payload.title)
    await store.add_message(payload.conv_id, "user", payload.message)
    return StreamingResponse(
        generate_response(),
        media_type="application/x-ndjson",
        headers={"Deprecation": "true", "Link": '</api/scenarios>; rel="successor-version"'},
    )


@router.get("/get_conversations")
async def get_conversations(store: ConversationStoreDependency):
    return await store.get_conversation_id_title_list()


@router.get("/get_messages")
async def get_messages(conv_id: str, store: ConversationStoreDependency):
    return await store.get_messages_formatted(conv_id)


@router.delete("/delete_conversation")
async def delete_conversation(conv_id: str, store: ConversationStoreDependency):
    await store.delete_conversation(conv_id)
    return {"success": True}


@router.get("/get_elements")
async def get_elements():
    return ConfigHandler.load_elements_json()


@router.post("/add_element")
async def add_element(payload: ElementModel):
    added = ConfigHandler.update_elements_json({"name": payload.name, "element": payload.element})
    return {"success": True, "added": added}


@router.delete("/delete_element")
async def delete_element(name: str, element: str):
    ConfigHandler.delete_element(name, element)
    return {"success": True}


@router.delete("/delete_category")
async def delete_category(name: str):
    ConfigHandler.delete_category(name)
    return {"success": True}
