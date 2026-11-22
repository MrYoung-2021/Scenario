"""旧会话与装备接口的数据契约。"""

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str
    conv_id: str
    title: str
    elements: str


class ElementModel(BaseModel):
    name: str = Field(min_length=1, max_length=50)
    element: str = Field(min_length=1, max_length=100)
