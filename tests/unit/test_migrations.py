from __future__ import annotations

import asyncio

import aiosqlite
import pytest
import pytest_asyncio

from repositories.migrations import MIGRATIONS, apply_migrations
from repositories.mission_brief_repository import MissionBriefRepository
from repositories.scenario_repository import ScenarioRepository
from utils import chat_history_handler as history
from utils.chat_history_handler import AsyncConversationStore


@pytest.mark.asyncio
async def test_migrations_are_idempotent(tmp_path) -> None:
    conn = await aiosqlite.connect(tmp_path / "scenario.db")
    try:
        latest_version = MIGRATIONS[-1][0]
        assert await apply_migrations(conn) == latest_version
        assert await apply_migrations(conn) == latest_version
        cursor = await conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'scenario%'"
        )
        names = {row[0] for row in await cursor.fetchall()}
        assert {
            "scenarios",
            "scenario_steps",
            "scenario_step_versions",
            "scenario_briefs",
            "scenario_brief_analyses",
            "scenario_input_drafts",
        } <= names
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_failed_migration_rolls_back(tmp_path) -> None:
    conn = await aiosqlite.connect(tmp_path / "rollback.db")
    broken_version = MIGRATIONS[-1][0] + 1
    broken = (
        *MIGRATIONS,
        (broken_version, ("CREATE TABLE partial_table(id INTEGER)", "INVALID SQL")),
    )
    try:
        with pytest.raises(aiosqlite.OperationalError):
            await apply_migrations(conn, broken)
        cursor = await conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'partial_table'"
        )
        assert await cursor.fetchone() is None
        cursor = await conn.execute("SELECT MAX(version) FROM schema_migrations")
        assert (await cursor.fetchone())[0] == MIGRATIONS[-1][0]
    finally:
        await conn.close()


@pytest.mark.asyncio
async def test_legacy_sessions_are_migrated_without_changing_source_rows(tmp_path) -> None:
    database = tmp_path / "legacy.db"
    conn = await aiosqlite.connect(database)
    conn.row_factory = aiosqlite.Row
    try:
        await conn.executescript(
            """
            CREATE TABLE conversations (
                id TEXT PRIMARY KEY, title TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,
                role TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL
            );
            CREATE TABLE task_configs (
                id INTEGER PRIMARY KEY AUTOINCREMENT, background TEXT, formation TEXT,
                task TEXT, conversation_id TEXT NOT NULL UNIQUE
            );
            INSERT INTO conversations VALUES (
                'legacy-1', 'Legacy operation', '2026-01-01T00:00:00+00:00', '2026-01-02T00:00:00+00:00'
            );
            INSERT INTO messages(conversation_id, role, content, created_at)
            VALUES ('legacy-1', 'user', 'original prompt', '2026-01-01T00:00:00+00:00');
            INSERT INTO task_configs(background, formation, task, conversation_id)
            VALUES ('legacy background', 'legacy formation', NULL, 'legacy-1');
            """
        )
        await conn.commit()

        assert await apply_migrations(conn) == MIGRATIONS[-1][0]
        assert await apply_migrations(conn) == MIGRATIONS[-1][0]

        cursor = await conn.execute("SELECT COUNT(*), MAX(content) FROM messages")
        assert tuple(await cursor.fetchone()) == (1, "original prompt")
        cursor = await conn.execute("SELECT background, formation, task FROM task_configs")
        assert tuple(await cursor.fetchone()) == (
            "legacy background",
            "legacy formation",
            None,
        )
        cursor = await conn.execute("SELECT id, title FROM scenarios")
        assert tuple(await cursor.fetchone()) == ("legacy-1", "Legacy operation")
        cursor = await conn.execute(
            """
            SELECT step_type, version, output_text FROM scenario_step_versions
            WHERE scenario_id = 'legacy-1' ORDER BY step_type
            """
        )
        assert [tuple(row) for row in await cursor.fetchall()] == [
            ("background", 1, "legacy background"),
            ("formation", 1, "legacy formation"),
        ]
        cursor = await conn.execute("SELECT COUNT(*) FROM legacy_session_migrations")
        assert (await cursor.fetchone())[0] == 1
    finally:
        await conn.close()


@pytest_asyncio.fixture
async def repositories(tmp_path):
    store = await AsyncConversationStore.create(str(tmp_path / "brief-repository.db"))
    scenario_repository = ScenarioRepository(store.conn)
    brief_repository = MissionBriefRepository(store.conn)
    try:
        yield store, scenario_repository, brief_repository
    finally:
        await store.close()


@pytest.mark.asyncio
async def test_apply_prefill_transaction_rolls_back_all_three_drafts(repositories) -> None:
    store, scenario_repository, brief_repository = repositories
    scenario_id = await scenario_repository.create("原子应用", start_with_brief=True)
    brief = await brief_repository.update_brief(
        scenario_id, "冬季山地演训", 0, "editing"
    )
    analysis, _ = await brief_repository.begin_analysis(
        scenario_id,
        "analysis-request",
        "analysis-fingerprint",
        brief["revision"],
        "test-v1",
        "fake",
    )
    result = {
        "analysis_id": analysis["analysis_id"],
        "brief_revision": brief["revision"],
        "prefill": {"background": {"season": "冬"}, "formation": {}, "task": {}},
        "field_evidence": [
            {
                "path": "background.season",
                "value": "冬",
                "evidence": "冬季",
                "basis": "normalized",
                "normalization_note": "季节归一化",
            }
        ],
        "issues": [],
        "unmapped_fragments": [],
    }
    await brief_repository.complete_analysis(scenario_id, analysis["analysis_id"], result)
    await store.conn.execute(
        """
        CREATE TRIGGER fail_formation_draft BEFORE INSERT ON scenario_input_drafts
        WHEN NEW.step_type = 'formation'
        BEGIN SELECT RAISE(ABORT, 'injected failure'); END
        """
    )
    await store.conn.commit()

    def merge(states):
        for step in states:
            states[step]["draft"] = {"marker": step}
        return states, {step: {"added": [], "replaced": [], "removed": [], "conflicts": []} for step in states}

    with pytest.raises(aiosqlite.IntegrityError):
        await brief_repository.apply_prefill(
            scenario_id,
            analysis["analysis_id"],
            brief["revision"],
            {"background": 0, "formation": 0, "task": 0},
            "apply-request",
            "apply-fingerprint",
            merge,
        )

    cursor = await store.conn.execute(
        "SELECT COUNT(*) FROM scenario_input_drafts WHERE scenario_id = ?",
        (scenario_id,),
    )
    assert (await cursor.fetchone())[0] == 0
    analysis_after = await brief_repository.get_analysis(
        scenario_id, analysis["analysis_id"]
    )
    assert analysis_after["apply_receipt"] is None
    assert (await brief_repository.get_brief(scenario_id))["last_applied_analysis_id"] is None


@pytest.mark.asyncio
async def test_delete_explicitly_cleans_brief_records(repositories) -> None:
    store, scenario_repository, brief_repository = repositories
    scenario_id = await scenario_repository.create("删除概述", start_with_brief=True)
    await brief_repository.update_brief(scenario_id, "做一个演训想定", 0, "editing")
    await brief_repository.save_draft(
        scenario_id,
        "task",
        {"custom_requirements": "保留原文"},
        {},
        0,
        ["task.custom_requirements"],
    )

    assert await scenario_repository.delete(scenario_id) is True
    for table in (
        "scenario_briefs",
        "scenario_brief_analyses",
        "scenario_input_drafts",
    ):
        cursor = await store.conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE scenario_id = ?", (scenario_id,)
        )
        assert (await cursor.fetchone())[0] == 0


@pytest.mark.asyncio
async def test_singleton_initialization_is_serialized_and_reopens_after_close(tmp_path, monkeypatch):
    monkeypatch.setattr(history, "_conv_store", None)
    monkeypatch.setattr(history, "_conv_store_lock", asyncio.Lock())
    path = str(tmp_path / "concurrent.db")
    stores = await asyncio.gather(*(history.get_conv_store(path) for _ in range(5)))
    try:
        assert all(store is stores[0] for store in stores)
        conv_id = await stores[0].create_conversation("saved")
    finally:
        await stores[0].close()
    reopened = await history.get_conv_store(path)
    try:
        assert reopened is not stores[0]
        assert await reopened.get_conversation_id_title_list() == [{"conv_id": conv_id, "title": "saved"}]
    finally:
        await reopened.close()
