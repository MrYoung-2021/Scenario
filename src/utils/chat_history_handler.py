import asyncio
import os
import uuid
from datetime import datetime, timezone
from typing import List, Dict, Optional

import aiosqlite
from utils.path_tools import get_abs_path
from utils.config_handler import db_conf
from repositories.migrations import apply_migrations


class AsyncConversationStore:
    """基于 SQLite 的异步对话存储，使用 aiosqlite。"""

    def __init__(self, conn: aiosqlite.Connection):
        """
        不要直接调用 __init__，请使用类方法 create(db_path)。
        """
        self.conn = conn

    @classmethod
    async def create(cls, db_path: str) -> "AsyncConversationStore":
        """异步工厂方法：建立连接，建表，返回实例。"""
        conn = await aiosqlite.connect(db_path)
        try:
            await cls._initialize_connection(conn)
        except BaseException:
            await conn.close()
            raise
        return cls(conn)

    @staticmethod
    async def _initialize_connection(conn: aiosqlite.Connection) -> None:
        conn.row_factory = aiosqlite.Row
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY,
                title TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        await conn.execute("""
            CREATE TABLE IF NOT EXISTS messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                conversation_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id)
            )
        """)

        await conn.execute("""
            CREATE TABLE IF NOT EXISTS task_configs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                background TEXT,
                formation TEXT,
                task TEXT,
                conversation_id TEXT NOT NULL UNIQUE,
                FOREIGN KEY (conversation_id) REFERENCES conversations(id)
            )
        """)
        await conn.commit()
        await apply_migrations(conn)

    async def create_conversation(self, title: Optional[str] = None) -> str:
        conv_id = uuid.uuid4().hex
        now = datetime.now(timezone.utc).isoformat()
        title = title or f"Conversation {now[:19]}"
        await self.conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, title, now, now)
        )
        await self.conn.commit()
        return conv_id

    async def create_conversation_with_id(self, conv_id: str, title: Optional[str] = None):
        cursor = await self.conn.execute(
            "SELECT 1 FROM conversations WHERE id = ?", (conv_id,)
        )
        exists = await cursor.fetchone()
        if exists:
            return
        now = datetime.now(timezone.utc).isoformat()
        title = title or f"Conversation {now[:19]}"
        await self.conn.execute(
            "INSERT INTO conversations (id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
            (conv_id, title, now, now)
        )
        await self.conn.commit()

    async def add_message(self, conversation_id: str, role: str, content: str) -> int:
        now = datetime.now(timezone.utc).isoformat()
        await self.conn.execute(
            "UPDATE conversations SET updated_at = ? WHERE id = ?",
            (now, conversation_id)
        )
        cursor = await self.conn.execute(
            "INSERT INTO messages (conversation_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            (conversation_id, role, content, now)
        )
        await self.conn.commit()
        return cursor.lastrowid

    # 类属性，可允许的字段名
    VALID_CONFIG_FIELDS = {"background", "formation", "task"}
    async def set_config_field(self, conversation_id: str, field: str, value: str):
        """
        设置指定会话的某个配置字段的文本值。
        若该会话尚无配置记录，会自动创建；若已有记录则更新该字段。
        字段名不合法时抛出 ValueError。
        """
        if field not in self.VALID_CONFIG_FIELDS:
            raise ValueError(f"字段名无效: {field}，仅允许 {self.VALID_CONFIG_FIELDS}")
        query = f"""INSERT INTO task_configs (conversation_id, {field}) 
                    VALUES (?, ?) 
                    ON CONFLICT(conversation_id) DO UPDATE SET {field} = excluded.{field}"""
        await self.conn.execute(query, (conversation_id, value))
        await self.conn.commit()

    async def get_config_field(self, conversation_id: str, field: str) -> Optional[str]:
        """
        获取指定会话的某个配置字段的文本值。
        若字段名不合法，抛出 ValueError。
        若没有该会话的配置记录或字段为空，返回 None。
        """
        if field not in self.VALID_CONFIG_FIELDS:
            raise ValueError(f"字段名无效: {field}，仅允许 {self.VALID_CONFIG_FIELDS}")
        # 字段名已经过白名单校验，可直接拼接进 SQL
        query = f"SELECT {field} FROM task_configs WHERE conversation_id = ?"
        cursor = await self.conn.execute(query, (conversation_id,))
        row = await cursor.fetchone()
        return row[field] if row else None


    async def get_messages_formatted(self, conversation_id: str) -> List[Dict[str, str]]:
        cursor = await self.conn.execute(
            "SELECT role, content FROM messages WHERE conversation_id = ? ORDER BY created_at ASC",
            (conversation_id,)
        )
        rows = await cursor.fetchall()

        return [{"role": row["role"], "content": row["content"]} for row in rows]

    async def get_conversation_id_title_list(
        self, limit: Optional[int] = None, offset: int = 0
    ) -> List[Dict[str, str]]:
        query = "SELECT id, title FROM conversations ORDER BY updated_at DESC"
        params = []
        if limit is not None:
            query += " LIMIT ? OFFSET ?"
            params.extend([limit, offset])
        cursor = await self.conn.execute(query, params)
        rows = await cursor.fetchall()
        return [{"conv_id": row["id"], "title": row["title"]} for row in rows]
    
    async def get_latest_assistant_message(self, conversation_id: str) -> Optional[str]:
        """
        返回指定会话中最新一条助手消息的文本内容。
        如果没有助手消息，返回 None。
        """
        cursor = await self.conn.execute(
            "SELECT content FROM messages WHERE conversation_id = ? AND role = 'assistant' ORDER BY created_at DESC LIMIT 1",
            (conversation_id,)
        )
        row = await cursor.fetchone()
        return row["content"] if row else None

    async def get_turn_count(self, conversation_id: str) -> int:
        cursor = await self.conn.execute(
            "SELECT COUNT(*) AS cnt FROM messages WHERE conversation_id = ? AND role = 'assistant'",
            (conversation_id,)
        )
        row = await cursor.fetchone()
        return row["cnt"]
    

    async def delete_conversation(self, conversation_id: str):
        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            await self.conn.execute("DELETE FROM task_configs WHERE conversation_id = ?", (conversation_id,))
            await self.conn.execute("DELETE FROM messages WHERE conversation_id = ?", (conversation_id,))
            await self.conn.execute("DELETE FROM conversations WHERE id = ?", (conversation_id,))
            await self.conn.commit()
        except Exception:
            await self.conn.rollback()
            raise

    async def close(self):
        global _conv_store
        async with _conv_store_lock:
            try:
                await self.conn.close()
            finally:
                if _conv_store is self:
                    _conv_store = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.close()


# 全局单例懒加载（异步）
_conv_store: Optional[AsyncConversationStore] = None
_conv_store_lock = asyncio.Lock()

async def get_conv_store(db_path: Optional[str] = None) -> AsyncConversationStore:
    global _conv_store
    async with _conv_store_lock:
        if _conv_store is None:
            if db_path is None:
                db_path = os.environ.get(
                    "SCENARIO_DB_PATH",
                    get_abs_path(os.path.join(db_conf["directory"], "chat_history.db")),
                )
            _conv_store = await AsyncConversationStore.create(db_path)
        return _conv_store
