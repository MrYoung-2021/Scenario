from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from typing import Any
import uuid

import aiosqlite

from repositories.transaction_lock import get_connection_lock


EDITABLE_STEPS = ("background", "formation", "task")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def canonical_business_input(value: Any) -> str:
    """Canonicalize editable input while treating omitted and null fields alike."""

    def without_none(item: Any) -> Any:
        if isinstance(item, dict):
            return {
                key: without_none(child)
                for key, child in item.items()
                if child is not None
            }
        if isinstance(item, list):
            return [without_none(child) for child in item]
        return item

    return canonical_json(without_none(value))


def input_hash(value: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_business_input(value).encode("utf-8")).hexdigest()


def _loads(value: str | None, fallback: Any) -> Any:
    return json.loads(value) if value else deepcopy(fallback)


def nonempty_leaf_paths(value: Any, prefix: str = "") -> list[str]:
    if isinstance(value, dict):
        paths: list[str] = []
        for key, item in value.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            paths.extend(nonempty_leaf_paths(item, child))
        return paths
    if isinstance(value, list):
        return [prefix] if value else []
    if value is None or value == "":
        return []
    return [prefix] if prefix else []


class MissionBriefRepositoryError(Exception):
    def __init__(self, code: str, message: str, **details: Any):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


class MissionBriefRepository:
    def __init__(self, conn: aiosqlite.Connection):
        self.conn = conn
        self.transaction_lock = get_connection_lock(conn)

    async def scenario_exists(self, scenario_id: str) -> bool:
        cursor = await self.conn.execute(
            "SELECT 1 FROM scenarios WHERE id = ?", (scenario_id,)
        )
        return await cursor.fetchone() is not None

    async def get_brief(self, scenario_id: str) -> dict[str, Any] | None:
        cursor = await self.conn.execute(
            "SELECT * FROM scenario_briefs WHERE scenario_id = ?", (scenario_id,)
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def update_brief(
        self,
        scenario_id: str,
        text: str,
        base_revision: int,
        status: str,
    ) -> dict[str, Any]:
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                if not await self.scenario_exists(scenario_id):
                    raise MissionBriefRepositoryError(
                        "SCENARIO_NOT_FOUND", "想定项目不存在"
                    )
                current = await self.get_brief(scenario_id)
                actual_revision = int(current["revision"]) if current else 0
                if base_revision != actual_revision:
                    raise MissionBriefRepositoryError(
                        "BRIEF_VERSION_CONFLICT",
                        "任务概述版本已变化，请刷新后重试",
                        expected_revision=base_revision,
                        actual_revision=actual_revision,
                    )
                next_revision = actual_revision + 1
                if current is None:
                    await self.conn.execute(
                        """
                        INSERT INTO scenario_briefs(
                            scenario_id, text, revision, status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (scenario_id, text, next_revision, status, now, now),
                    )
                else:
                    await self.conn.execute(
                        """
                        UPDATE scenario_briefs
                        SET text = ?, revision = ?, status = ?, updated_at = ?
                        WHERE scenario_id = ?
                        """,
                        (text, next_revision, status, now, scenario_id),
                    )
                await self.conn.execute(
                    "UPDATE scenarios SET updated_at = ? WHERE id = ?", (now, scenario_id)
                )
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise
        updated = await self.get_brief(scenario_id)
        assert updated is not None
        return updated

    async def get_analysis(
        self, scenario_id: str, analysis_id: str
    ) -> dict[str, Any] | None:
        cursor = await self.conn.execute(
            """
            SELECT * FROM scenario_brief_analyses
            WHERE scenario_id = ? AND analysis_id = ?
            """,
            (scenario_id, analysis_id),
        )
        row = await cursor.fetchone()
        return self._decode_analysis(dict(row)) if row else None

    async def get_latest_analysis(self, scenario_id: str) -> dict[str, Any] | None:
        cursor = await self.conn.execute(
            """
            SELECT * FROM scenario_brief_analyses
            WHERE scenario_id = ? ORDER BY started_at DESC LIMIT 1
            """,
            (scenario_id,),
        )
        row = await cursor.fetchone()
        return self._decode_analysis(dict(row)) if row else None

    async def begin_analysis(
        self,
        scenario_id: str,
        request_id: str,
        request_fingerprint: str,
        brief_revision: int,
        prompt_version: str,
        model: str | None,
    ) -> tuple[dict[str, Any], bool]:
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                if not await self.scenario_exists(scenario_id):
                    raise MissionBriefRepositoryError(
                        "SCENARIO_NOT_FOUND", "想定项目不存在"
                    )
                cursor = await self.conn.execute(
                    """
                    SELECT * FROM scenario_brief_analyses
                    WHERE scenario_id = ? AND request_id = ?
                    """,
                    (scenario_id, request_id),
                )
                existing = await cursor.fetchone()
                if existing is not None:
                    existing_value = self._decode_analysis(dict(existing))
                    if existing_value["request_fingerprint"] != request_fingerprint:
                        raise MissionBriefRepositoryError(
                            "REQUEST_ID_CONFLICT",
                            "request_id 已用于不同的任务概述分析请求",
                        )
                    await self.conn.commit()
                    return existing_value, False

                cursor = await self.conn.execute(
                    """
                    SELECT request_id FROM scenario_brief_analyses
                    WHERE scenario_id = ? AND status = 'running' LIMIT 1
                    """,
                    (scenario_id,),
                )
                running = await cursor.fetchone()
                if running is not None:
                    raise MissionBriefRepositoryError(
                        "ANALYSIS_IN_PROGRESS",
                        "该项目已有任务概述分析正在运行",
                        request_id=running["request_id"],
                    )

                brief = await self.get_brief(scenario_id)
                if brief is None or int(brief["revision"]) != brief_revision:
                    raise MissionBriefRepositoryError(
                        "BRIEF_VERSION_CONFLICT",
                        "任务概述版本已变化，请刷新后重试",
                        actual_revision=int(brief["revision"]) if brief else 0,
                    )
                if not str(brief["text"]).strip():
                    raise MissionBriefRepositoryError(
                        "INVALID_MISSION_BRIEF", "任务概述不能为空"
                    )

                analysis_id = uuid.uuid4().hex
                await self.conn.execute(
                    """
                    INSERT INTO scenario_brief_analyses(
                        analysis_id, scenario_id, request_id, request_fingerprint,
                        brief_revision, brief_text_snapshot, status, model,
                        prompt_version, started_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'running', ?, ?, ?)
                    """,
                    (
                        analysis_id,
                        scenario_id,
                        request_id,
                        request_fingerprint,
                        brief_revision,
                        brief["text"],
                        model,
                        prompt_version,
                        now,
                    ),
                )
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise
        created = await self.get_analysis(scenario_id, analysis_id)
        assert created is not None
        return created, True

    async def complete_analysis(
        self,
        scenario_id: str,
        analysis_id: str,
        result: dict[str, Any],
    ) -> None:
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                analysis = await self.get_analysis(scenario_id, analysis_id)
                if analysis is None:
                    raise MissionBriefRepositoryError(
                        "SCENARIO_NOT_FOUND",
                        "想定项目已删除，分析结果未应用",
                    )
                brief = await self.get_brief(scenario_id)
                if (
                    brief is None
                    or int(brief["revision"]) != int(analysis["brief_revision"])
                ):
                    await self.conn.execute(
                        """
                        UPDATE scenario_brief_analyses
                        SET status = 'failed', error_code = 'BRIEF_VERSION_CONFLICT',
                            error_message = '分析期间任务概述已发生变化', finished_at = ?
                        WHERE analysis_id = ? AND status = 'running'
                        """,
                        (now, analysis_id),
                    )
                    await self.conn.commit()
                    raise MissionBriefRepositoryError(
                        "BRIEF_VERSION_CONFLICT",
                        "分析期间任务概述已发生变化，请使用新请求重试",
                    )
                cursor = await self.conn.execute(
                    """
                    UPDATE scenario_brief_analyses
                    SET status = 'completed', result_json = ?, finished_at = ?
                    WHERE analysis_id = ? AND status = 'running'
                    """,
                    (canonical_json(result), now, analysis_id),
                )
                if cursor.rowcount != 1:
                    raise MissionBriefRepositoryError(
                        "REQUEST_ID_CONFLICT", "分析请求已结束"
                    )
                await self.conn.execute(
                    """
                    UPDATE scenario_briefs
                    SET last_successful_analysis_id = ?, updated_at = ?
                    WHERE scenario_id = ?
                    """,
                    (analysis_id, now, scenario_id),
                )
                await self.conn.commit()
            except MissionBriefRepositoryError as exc:
                if exc.code != "BRIEF_VERSION_CONFLICT":
                    await self.conn.rollback()
                raise
            except Exception:
                await self.conn.rollback()
                raise

    async def fail_analysis(
        self,
        scenario_id: str,
        analysis_id: str,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                await self.conn.execute(
                    """
                    UPDATE scenario_brief_analyses
                    SET status = 'failed', error_code = ?, error_message = ?,
                        error_details_json = ?, finished_at = ?
                    WHERE scenario_id = ? AND analysis_id = ? AND status = 'running'
                    """,
                    (
                        code,
                        message,
                        canonical_json(details or {}),
                        now,
                        scenario_id,
                        analysis_id,
                    ),
                )
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise

    async def get_draft_record(
        self, scenario_id: str, step: str
    ) -> dict[str, Any]:
        if step not in EDITABLE_STEPS:
            raise MissionBriefRepositoryError(
                "STEP_HAS_NO_DRAFT", "定稿步骤没有输入草稿", step=step
            )
        cursor = await self.conn.execute(
            """
            SELECT d.*, s.input_json
            FROM scenario_steps s
            LEFT JOIN scenario_input_drafts d
              ON d.scenario_id = s.scenario_id AND d.step_type = s.step_type
            WHERE s.scenario_id = ? AND s.step_type = ?
            """,
            (scenario_id, step),
        )
        row = await cursor.fetchone()
        if row is None:
            raise MissionBriefRepositoryError(
                "SCENARIO_NOT_FOUND", "想定项目不存在"
            )
        value = dict(row)
        formal_input = _loads(value.pop("input_json"), {})
        if value.get("scenario_id") is None:
            sources = {
                f"{step}.{path}": {"source": "legacy"}
                for path in nonempty_leaf_paths(formal_input)
            }
            return {
                "scenario_id": scenario_id,
                "step_type": step,
                "draft": deepcopy(formal_input),
                "field_sources": sources,
                "user_touched_paths": [],
                "auxiliary": {},
                "revision": 0,
                "base_input_hash": input_hash(formal_input),
                "formal_input": formal_input,
                "persisted": False,
                "last_apply_request_id": None,
                "last_apply_fingerprint": None,
            }
        return {
            "scenario_id": scenario_id,
            "step_type": step,
            "draft": _loads(value["draft_json"], {}),
            "field_sources": _loads(value["field_sources_json"], {}),
            "user_touched_paths": _loads(value["user_touched_paths_json"], []),
            "auxiliary": _loads(value["auxiliary_json"], {}),
            "revision": int(value["revision"]),
            "base_input_hash": value["base_input_hash"],
            "formal_input": formal_input,
            "persisted": True,
            "last_apply_request_id": value["last_apply_request_id"],
            "last_apply_fingerprint": value["last_apply_fingerprint"],
        }

    async def get_all_draft_records(self, scenario_id: str) -> dict[str, dict[str, Any]]:
        return {
            step: await self.get_draft_record(scenario_id, step)
            for step in EDITABLE_STEPS
        }

    async def save_draft(
        self,
        scenario_id: str,
        step: str,
        draft: dict[str, Any],
        auxiliary: dict[str, Any],
        base_revision: int,
        touched_paths: list[str],
    ) -> dict[str, Any]:
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                await self._ensure_input_mutation_allowed(scenario_id)
                current = await self.get_draft_record(scenario_id, step)
                if int(current["revision"]) != base_revision:
                    raise MissionBriefRepositoryError(
                        "DRAFT_VERSION_CONFLICT",
                        "步骤草稿版本已变化，请刷新后重试",
                        step=step,
                        expected_revision=base_revision,
                        actual_revision=current["revision"],
                    )
                touched = sorted(
                    set(current["user_touched_paths"]) | set(touched_paths)
                )
                sources = deepcopy(current["field_sources"])
                for path in touched_paths:
                    sources[path] = {"source": "user"}
                if step == "background":
                    for path in (
                        "background.location_mode",
                        "background.weather_mode",
                    ):
                        relative = path.removeprefix("background.")
                        if draft.get(relative) and path not in sources:
                            sources[path] = {"source": "default"}
                changed = any(
                    (
                        canonical_business_input(draft)
                        != canonical_business_input(current["draft"]),
                        canonical_json(auxiliary) != canonical_json(current["auxiliary"]),
                        canonical_json(touched) != canonical_json(current["user_touched_paths"]),
                        canonical_json(sources) != canonical_json(current["field_sources"]),
                    )
                )
                if not changed:
                    await self.conn.commit()
                    return current
                revision = base_revision + 1
                await self.conn.execute(
                    """
                    INSERT INTO scenario_input_drafts(
                        scenario_id, step_type, draft_json, field_sources_json,
                        user_touched_paths_json, auxiliary_json, revision,
                        base_input_hash, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(scenario_id, step_type) DO UPDATE SET
                        draft_json = excluded.draft_json,
                        field_sources_json = excluded.field_sources_json,
                        user_touched_paths_json = excluded.user_touched_paths_json,
                        auxiliary_json = excluded.auxiliary_json,
                        revision = excluded.revision,
                        updated_at = excluded.updated_at
                    """,
                    (
                        scenario_id,
                        step,
                        canonical_json(draft),
                        canonical_json(sources),
                        canonical_json(touched),
                        canonical_json(auxiliary),
                        revision,
                        current["base_input_hash"],
                        now,
                        now,
                    ),
                )
                await self.conn.execute(
                    "UPDATE scenarios SET updated_at = ? WHERE id = ?", (now, scenario_id)
                )
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise
        return await self.get_draft_record(scenario_id, step)

    async def apply_prefill(
        self,
        scenario_id: str,
        analysis_id: str,
        brief_revision: int,
        base_draft_revisions: dict[str, int],
        request_id: str,
        request_fingerprint: str,
        merger: Callable[[dict[str, dict[str, Any]]], tuple[dict[str, dict[str, Any]], dict[str, Any]]],
    ) -> tuple[dict[str, Any], bool]:
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                await self._ensure_input_mutation_allowed(scenario_id)
                analysis = await self.get_analysis(scenario_id, analysis_id)
                if analysis is None or analysis["status"] != "completed":
                    raise MissionBriefRepositoryError(
                        "ANALYSIS_NOT_AVAILABLE", "指定的任务概述分析结果不可用"
                    )
                if int(analysis["brief_revision"]) != brief_revision:
                    raise MissionBriefRepositoryError(
                        "BRIEF_VERSION_CONFLICT", "分析结果不属于当前概述版本"
                    )
                brief = await self.get_brief(scenario_id)
                if brief is None or int(brief["revision"]) != brief_revision:
                    raise MissionBriefRepositoryError(
                        "BRIEF_VERSION_CONFLICT", "任务概述版本已变化，请重新分析"
                    )
                if analysis.get("apply_receipt") is not None:
                    if analysis.get("apply_request_id") == request_id:
                        if analysis.get("apply_fingerprint") == request_fingerprint:
                            await self.conn.commit()
                            return analysis["apply_receipt"], True
                        raise MissionBriefRepositoryError(
                            "REQUEST_ID_CONFLICT",
                            "预填 request_id 已用于不同的请求内容",
                        )
                    raise MissionBriefRepositoryError(
                        "ANALYSIS_ALREADY_APPLIED", "该分析结果已经应用"
                    )
                cursor = await self.conn.execute(
                    """
                    SELECT 1 FROM scenario_brief_analyses
                    WHERE scenario_id = ? AND apply_request_id = ? AND analysis_id <> ?
                    """,
                    (scenario_id, request_id, analysis_id),
                )
                if await cursor.fetchone():
                    raise MissionBriefRepositoryError(
                        "REQUEST_ID_CONFLICT", "预填 request_id 已用于其他分析结果"
                    )

                current = {
                    step: await self.get_draft_record(scenario_id, step)
                    for step in EDITABLE_STEPS
                }
                for step, expected in base_draft_revisions.items():
                    actual = int(current[step]["revision"])
                    if actual != expected:
                        raise MissionBriefRepositoryError(
                            "DRAFT_VERSION_CONFLICT",
                            "步骤草稿版本已变化，请刷新预览后重试",
                            step=step,
                            expected_revision=expected,
                            actual_revision=actual,
                        )

                merged, change_summary = merger(deepcopy(current))
                result_revisions: dict[str, int] = {}
                for step in EDITABLE_STEPS:
                    before = current[step]
                    after = merged[step]
                    changed = any(
                        canonical_json(before[key]) != canonical_json(after[key])
                        for key in (
                            "draft",
                            "field_sources",
                            "user_touched_paths",
                            "auxiliary",
                        )
                    )
                    revision = int(before["revision"]) + (1 if changed else 0)
                    result_revisions[step] = revision
                    if not changed:
                        continue
                    await self.conn.execute(
                        """
                        INSERT INTO scenario_input_drafts(
                            scenario_id, step_type, draft_json, field_sources_json,
                            user_touched_paths_json, auxiliary_json, revision,
                            base_input_hash, last_apply_request_id,
                            last_apply_fingerprint, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(scenario_id, step_type) DO UPDATE SET
                            draft_json = excluded.draft_json,
                            field_sources_json = excluded.field_sources_json,
                            user_touched_paths_json = excluded.user_touched_paths_json,
                            auxiliary_json = excluded.auxiliary_json,
                            revision = excluded.revision,
                            last_apply_request_id = excluded.last_apply_request_id,
                            last_apply_fingerprint = excluded.last_apply_fingerprint,
                            updated_at = excluded.updated_at
                        """,
                        (
                            scenario_id,
                            step,
                            canonical_json(after["draft"]),
                            canonical_json(after["field_sources"]),
                            canonical_json(after["user_touched_paths"]),
                            canonical_json(after["auxiliary"]),
                            revision,
                            before["base_input_hash"],
                            request_id,
                            request_fingerprint,
                            now,
                            now,
                        ),
                    )

                receipt = {
                    "analysis_id": analysis_id,
                    "brief_revision": brief_revision,
                    "request_id": request_id,
                    "draft_revisions": result_revisions,
                    "changes": change_summary,
                }
                await self.conn.execute(
                    """
                    UPDATE scenario_brief_analyses
                    SET apply_request_id = ?, apply_fingerprint = ?, apply_receipt_json = ?
                    WHERE analysis_id = ?
                    """,
                    (request_id, request_fingerprint, canonical_json(receipt), analysis_id),
                )
                await self.conn.execute(
                    """
                    UPDATE scenario_briefs
                    SET status = 'applied', last_applied_analysis_id = ?, updated_at = ?
                    WHERE scenario_id = ?
                    """,
                    (analysis_id, now, scenario_id),
                )
                await self.conn.execute(
                    "UPDATE scenarios SET updated_at = ? WHERE id = ?", (now, scenario_id)
                )
                await self.conn.commit()
                return receipt, False
            except Exception:
                await self.conn.rollback()
                raise

    async def _ensure_input_mutation_allowed(self, scenario_id: str) -> None:
        if not await self.scenario_exists(scenario_id):
            raise MissionBriefRepositoryError("SCENARIO_NOT_FOUND", "想定项目不存在")
        cursor = await self.conn.execute(
            """
            SELECT step_type FROM generation_runs
            WHERE scenario_id = ? AND status = 'running' LIMIT 1
            """,
            (scenario_id,),
        )
        running = await cursor.fetchone()
        if running is not None:
            raise MissionBriefRepositoryError(
                "GENERATION_IN_PROGRESS",
                "正文生成期间不能修改步骤输入",
                step=running["step_type"],
            )

    @staticmethod
    def _decode_analysis(value: dict[str, Any]) -> dict[str, Any]:
        value["result"] = _loads(value.pop("result_json"), None)
        value["error_details"] = _loads(value.pop("error_details_json"), {})
        value["apply_receipt"] = _loads(value.pop("apply_receipt_json"), None)
        return value
