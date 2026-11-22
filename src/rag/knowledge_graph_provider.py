"""扩展协议：适配器只读持久化组件，服务统一提供查询、缓存及 API 语义。

远程实现须返回相同归一化图与分类计数，并自行保证组件快照稳定性。
不得在 describe/read 中初始化或写回数据库。
"""
from typing import Protocol


class GraphError(Exception):
    def __init__(self, code: str, message: str, status: int = 503):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


class KnowledgeGraphProvider(Protocol):
    def describe(self) -> dict: ...
    def read(self, component: str) -> dict: ...
    def close(self) -> None: ...
