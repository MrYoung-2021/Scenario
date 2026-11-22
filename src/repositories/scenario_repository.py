from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
import uuid

import aiosqlite

from repositories.mission_brief_repository import (
    MissionBriefRepositoryError,
    canonical_business_input,
    canonical_json,
    input_hash,
    nonempty_leaf_paths,
)
from repositories.transaction_lock import get_connection_lock
from schemas.scenario import GenerationMode, StepStatus, StepType


STEP_ORDER = tuple(StepType)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _nested_value(value: dict[str, Any], path: str) -> Any:
    current: Any = value
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


class ScenarioRepository:
    def __init__(self, conn: aiosqlite.Connection):
        self.conn = conn
        self.transaction_lock = get_connection_lock(conn)

    async def create(self, title: str, start_with_brief: bool = False) -> str:
        scenario_id = uuid.uuid4().hex
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                await self.conn.execute(
                    """
                    INSERT INTO scenarios(
                        id, title, current_step, status, final_output, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (scenario_id, title, StepType.BACKGROUND, "active", now, now),
                )
                await self.conn.executemany(
                    """
                    INSERT INTO scenario_steps(
                        scenario_id, step_type, input_json, status, created_at, updated_at
                    ) VALUES (?, ?, '{}', ?, ?, ?)
                    """,
                    [
                        (scenario_id, step, StepStatus.EMPTY, now, now)
                        for step in STEP_ORDER
                    ],
                )
                if start_with_brief:
                    await self.conn.execute(
                        """
                        INSERT INTO scenario_briefs(
                            scenario_id, text, revision, status, started_with_brief,
                            created_at, updated_at
                        ) VALUES (?, '', 0, 'editing', 1, ?, ?)
                        """,
                        (scenario_id, now, now),
                    )
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise
        return scenario_id

    async def list(self) -> list[dict[str, Any]]:
        cursor = await self.conn.execute(
            "SELECT * FROM scenarios ORDER BY updated_at DESC"
        )
        return [dict(row) for row in await cursor.fetchall()]

    async def get(self, scenario_id: str) -> dict[str, Any] | None:
        cursor = await self.conn.execute("SELECT * FROM scenarios WHERE id = ?", (scenario_id,))
        scenario = await cursor.fetchone()
        if scenario is None:
            return None
        cursor = await self.conn.execute(
            """
            SELECT s.*, v.output_text AS current_output,
                   v.sources_json AS current_sources_json,
                   v.created_at AS current_version_created_at
            FROM scenario_steps s
            LEFT JOIN scenario_step_versions v
              ON v.scenario_id = s.scenario_id
             AND v.step_type = s.step_type
             AND v.version = s.current_version
            WHERE s.scenario_id = ?
            ORDER BY s.id
            """,
            (scenario_id,),
        )
        result = dict(scenario)
        result["steps"] = []
        for row in await cursor.fetchall():
            step = dict(row)
            step["input"] = json.loads(step.pop("input_json"))
            sources_json = step.pop("current_sources_json")
            step["current_sources"] = json.loads(sources_json) if sources_json else []
            result["steps"].append(step)
        return result

    async def get_step(self, scenario_id: str, step: StepType) -> dict[str, Any] | None:
        cursor = await self.conn.execute(
            "SELECT * FROM scenario_steps WHERE scenario_id = ? AND step_type = ?",
            (scenario_id, step),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def save_input(
        self,
        scenario_id: str,
        step: StepType,
        input_data: dict[str, Any],
        draft_revision: int | None = None,
    ) -> None:
        serialized = canonical_json(input_data)
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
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
                current = await self.get_step(scenario_id, step)
                if current is None:
                    raise KeyError(scenario_id)
                cursor = await self.conn.execute(
                    """
                    SELECT * FROM scenario_input_drafts
                    WHERE scenario_id = ? AND step_type = ?
                    """,
                    (scenario_id, step),
                )
                draft_row = await cursor.fetchone()
                draft = dict(draft_row) if draft_row else None
                if draft is not None:
                    actual_revision = int(draft["revision"])
                    dirty = (
                        canonical_business_input(json.loads(draft["draft_json"]))
                        != canonical_business_input(json.loads(current["input_json"]))
                        or bool(json.loads(draft["auxiliary_json"] or "{}"))
                    )
                    if dirty and draft_revision is None:
                        raise MissionBriefRepositoryError(
                            "UNCOMMITTED_DRAFT",
                            "存在未提交草稿，请刷新后从草稿正式保存",
                            step=step,
                            draft_revision=actual_revision,
                        )
                    if draft_revision is not None and draft_revision != actual_revision:
                        raise MissionBriefRepositoryError(
                            "DRAFT_VERSION_CONFLICT",
                            "步骤草稿版本已变化，请刷新后重试",
                            step=step,
                            expected_revision=draft_revision,
                            actual_revision=actual_revision,
                        )
                elif draft_revision not in (None, 0):
                    raise MissionBriefRepositoryError(
                        "DRAFT_VERSION_CONFLICT",
                        "步骤草稿版本已变化，请刷新后重试",
                        step=step,
                        expected_revision=draft_revision,
                        actual_revision=0,
                    )

                input_changed = canonical_json(json.loads(current["input_json"])) != serialized
                if input_changed:
                    await self.conn.execute(
                        """
                        UPDATE scenario_steps
                        SET input_json = ?, status = ?, confirmed_version = NULL, updated_at = ?
                        WHERE scenario_id = ? AND step_type = ?
                        """,
                        (serialized, StepStatus.DRAFT, now, scenario_id, step),
                    )
                downstream = STEP_ORDER[STEP_ORDER.index(step) + 1 :]
                if input_changed and current["status"] == StepStatus.CONFIRMED and downstream:
                    placeholders = ",".join("?" for _ in downstream)
                    await self.conn.execute(
                        f"""
                        UPDATE scenario_steps
                        SET status = ?, confirmed_version = NULL, updated_at = ?
                        WHERE scenario_id = ? AND step_type IN ({placeholders})
                        """,
                        (StepStatus.STALE, now, scenario_id, *downstream),
                    )

                draft_input = json.loads(draft["draft_json"]) if draft else None
                sources = json.loads(draft["field_sources_json"]) if draft else {}
                touched_set = set(
                    json.loads(draft["user_touched_paths_json"]) if draft else []
                )
                if draft_input is not None:
                    prefix = f"{step}."
                    candidate_paths = set(nonempty_leaf_paths(draft_input)) | set(
                        nonempty_leaf_paths(input_data)
                    )
                    candidate_paths.update(
                        path.removeprefix(prefix)
                        for path in sources
                        if path.startswith(prefix)
                    )
                    for path in candidate_paths:
                        old_value = _nested_value(draft_input, path)
                        new_value = _nested_value(input_data, path)
                        if canonical_json(old_value) == canonical_json(new_value):
                            continue
                        full_path = f"{step}.{path}"
                        if (
                            full_path == "background.weather_mode"
                            and old_value is None
                            and new_value == "inferred"
                        ):
                            sources.setdefault(full_path, {"source": "default"})
                            continue
                        sources[full_path] = {"source": "user"}
                        touched_set.add(full_path)
                for path in nonempty_leaf_paths(input_data):
                    full_path = f"{step}.{path}"
                    sources.setdefault(full_path, {"source": "user"})
                touched = sorted(touched_set)
                current_revision = int(draft["revision"]) if draft else 0
                draft_changed = (
                    draft is None
                    or canonical_business_input(json.loads(draft["draft_json"]))
                    != canonical_business_input(input_data)
                    or bool(json.loads(draft["auxiliary_json"] or "{}"))
                )
                synced_revision = current_revision + (1 if draft_changed else 0)
                await self.conn.execute(
                    """
                    INSERT INTO scenario_input_drafts(
                        scenario_id, step_type, draft_json, field_sources_json,
                        user_touched_paths_json, auxiliary_json, revision,
                        base_input_hash, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, '{}', ?, ?, ?, ?)
                    ON CONFLICT(scenario_id, step_type) DO UPDATE SET
                        draft_json = excluded.draft_json,
                        field_sources_json = excluded.field_sources_json,
                        user_touched_paths_json = excluded.user_touched_paths_json,
                        auxiliary_json = '{}',
                        revision = excluded.revision,
                        base_input_hash = excluded.base_input_hash,
                        updated_at = excluded.updated_at
                    """,
                    (
                        scenario_id,
                        step,
                        serialized,
                        canonical_json(sources),
                        canonical_json(touched),
                        synced_revision,
                        input_hash(input_data),
                        now,
                        now,
                    ),
                )
                if input_changed:
                    await self.conn.execute(
                        "UPDATE scenarios SET current_step = ?, updated_at = ? WHERE id = ?",
                        (step, now, scenario_id),
                    )
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise

    async def add_version(
        self,
        scenario_id: str,
        step: StepType,
        output_text: str,
        context: dict[str, Any],
        sources: list[dict[str, Any]],
        mode: GenerationMode = GenerationMode.GENERATE,
        revision_instruction: str | None = None,
    ) -> int:
        current = await self.get_step(scenario_id, step)
        if current is None:
            raise KeyError(scenario_id)
        cursor = await self.conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 FROM scenario_step_versions WHERE scenario_id = ? AND step_type = ?",
            (scenario_id, step),
        )
        version = (await cursor.fetchone())[0]
        now = _now()
        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            await self.conn.execute(
                """
                INSERT INTO scenario_step_versions(
                    scenario_id, step_type, version, input_snapshot_json,
                    context_snapshot_json, output_text, sources_json,
                    generation_mode, revision_instruction, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    scenario_id,
                    step,
                    version,
                    current["input_json"],
                    json.dumps(context, ensure_ascii=False, sort_keys=True),
                    output_text,
                    json.dumps(sources, ensure_ascii=False, sort_keys=True),
                    mode,
                    revision_instruction,
                    now,
                ),
            )
            await self.conn.execute(
                """
                UPDATE scenario_steps SET status = ?, current_version = ?, updated_at = ?
                WHERE scenario_id = ? AND step_type = ?
                """,
                (StepStatus.GENERATED, version, now, scenario_id, step),
            )
            await self.conn.commit()
        except Exception:
            await self.conn.rollback()
            raise
        return version

    async def get_version(
        self,
        scenario_id: str,
        step: StepType,
        version: int,
    ) -> dict[str, Any] | None:
        cursor = await self.conn.execute(
            """
            SELECT * FROM scenario_step_versions
            WHERE scenario_id = ? AND step_type = ? AND version = ?
            """,
            (scenario_id, step, version),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        result = dict(row)
        for field in ("input_snapshot_json", "context_snapshot_json", "sources_json"):
            result[field.removesuffix("_json")] = json.loads(result.pop(field))
        return result

    async def get_confirmed_context(
        self,
        scenario_id: str,
        steps: tuple[StepType, ...],
    ) -> dict[str, dict[str, Any]]:
        context: dict[str, dict[str, Any]] = {}
        for step in steps:
            cursor = await self.conn.execute(
                """
                SELECT v.* FROM scenario_steps s
                JOIN scenario_step_versions v
                  ON v.scenario_id = s.scenario_id
                 AND v.step_type = s.step_type
                 AND v.version = s.confirmed_version
                WHERE s.scenario_id = ? AND s.step_type = ? AND s.status = ?
                """,
                (scenario_id, step, StepStatus.CONFIRMED),
            )
            row = await cursor.fetchone()
            if row is not None:
                version = dict(row)
                context[str(step)] = {
                    "version": version["version"],
                    "input": json.loads(version["input_snapshot_json"]),
                    "output": version["output_text"],
                    "sources": json.loads(version["sources_json"]),
                }
        return context

    async def get_generation_run(self, request_id: str) -> dict[str, Any] | None:
        cursor = await self.conn.execute(
            "SELECT * FROM generation_runs WHERE request_id = ?",
            (request_id,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None

    async def get_uncommitted_draft_steps(
        self,
        scenario_id: str,
        steps: tuple[StepType, ...] | None = None,
    ) -> list[str]:
        selected = tuple(str(step) for step in (steps or STEP_ORDER[:-1]))
        if not selected:
            return []
        placeholders = ",".join("?" for _ in selected)
        cursor = await self.conn.execute(
            f"""
            SELECT d.step_type, d.draft_json, d.auxiliary_json, s.input_json
            FROM scenario_input_drafts d
            JOIN scenario_steps s
              ON s.scenario_id = d.scenario_id AND s.step_type = d.step_type
            WHERE d.scenario_id = ? AND d.step_type IN ({placeholders})
            """,
            (scenario_id, *selected),
        )
        dirty: list[str] = []
        for row in await cursor.fetchall():
            if (
                canonical_business_input(json.loads(row["draft_json"]))
                != canonical_business_input(json.loads(row["input_json"]))
                or bool(json.loads(row["auxiliary_json"] or "{}"))
            ):
                dirty.append(row["step_type"])
        return dirty

    async def begin_generation(
        self,
        scenario_id: str,
        step: StepType,
        request_id: str,
        request_payload: dict[str, Any],
        model: str | None = None,
        protected_steps: tuple[StepType, ...] = (),
        expected_state: dict[str, dict[str, Any]] | None = None,
    ) -> tuple[dict[str, Any], bool]:
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = await self.conn.execute(
                    "SELECT * FROM generation_runs WHERE request_id = ?",
                    (request_id,),
                )
                existing = await cursor.fetchone()
                if existing is not None:
                    await self.conn.commit()
                    return dict(existing), False

                dirty_steps = await self.get_uncommitted_draft_steps(
                    scenario_id, protected_steps
                )
                if dirty_steps:
                    raise MissionBriefRepositoryError(
                        "UNCOMMITTED_DRAFT",
                        "存在未正式保存的步骤草稿",
                        steps=dirty_steps,
                    )
                cursor = await self.conn.execute(
                    """
                    SELECT step_type FROM generation_runs
                    WHERE scenario_id = ? AND status = 'running' LIMIT 1
                    """,
                    (scenario_id,),
                )
                running = await cursor.fetchone()
                if running is not None:
                    raise RuntimeError("generation already in progress")

                if expected_state:
                    cursor = await self.conn.execute(
                        """
                        SELECT step_type, input_json, status, current_version,
                               confirmed_version
                        FROM scenario_steps WHERE scenario_id = ?
                        """,
                        (scenario_id,),
                    )
                    actual_state = {
                        row["step_type"]: dict(row) for row in await cursor.fetchall()
                    }
                    prerequisites = tuple(
                        item for item in protected_steps if item != step
                    )
                    if step == StepType.FINAL:
                        prerequisites = protected_steps
                    for prerequisite in prerequisites:
                        actual = actual_state.get(str(prerequisite))
                        expected = expected_state.get(str(prerequisite), {})
                        if (
                            actual is None
                            or actual["status"] != StepStatus.CONFIRMED
                            or actual["confirmed_version"]
                            != expected.get("confirmed_version")
                        ):
                            raise MissionBriefRepositoryError(
                                "PREREQUISITE_NOT_CONFIRMED",
                                "生成启动前前置步骤状态已变化",
                                required_step=prerequisite,
                            )
                    actual_current = actual_state.get(str(step))
                    expected_current = expected_state.get(str(step), {})
                    if actual_current is None:
                        raise KeyError(scenario_id)
                    if (
                        actual_current["current_version"]
                        != expected_current.get("current_version")
                        or actual_current["status"] != expected_current.get("status")
                    ):
                        raise MissionBriefRepositoryError(
                            "WORKFLOW_STATE_CONFLICT",
                            "生成启动前步骤状态已变化，请重试",
                            step=step,
                        )
                    if step != StepType.FINAL and (
                        canonical_json(json.loads(actual_current["input_json"]))
                        != canonical_json(expected_current.get("input", {}))
                    ):
                        raise MissionBriefRepositoryError(
                            "WORKFLOW_STATE_CONFLICT",
                            "生成启动前步骤输入已变化，请重试",
                            step=step,
                        )

                cursor = await self.conn.execute(
                    "SELECT status FROM scenario_steps WHERE scenario_id = ? AND step_type = ?",
                    (scenario_id, step),
                )
                step_row = await cursor.fetchone()
                if step_row is None:
                    raise KeyError(scenario_id)
                previous_status = step_row["status"]

                await self.conn.execute(
                    """
                    INSERT INTO generation_runs(
                        request_id, scenario_id, step_type, status, started_at,
                        previous_step_status, request_payload_json, model
                    ) VALUES (?, ?, ?, 'running', ?, ?, ?, ?)
                    """,
                    (
                        request_id,
                        scenario_id,
                        step,
                        now,
                        previous_status,
                        canonical_json(request_payload),
                        model,
                    ),
                )
                await self.conn.execute(
                    """
                    UPDATE scenario_steps SET status = ?, updated_at = ?
                    WHERE scenario_id = ? AND step_type = ?
                    """,
                    (StepStatus.GENERATING, now, scenario_id, step),
                )
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise
        run = await self.get_generation_run(request_id)
        assert run is not None
        return run, True

    async def complete_generation(
        self,
        request_id: str,
        output_text: str,
        context: dict[str, Any],
        sources: list[dict[str, Any]],
        mode: GenerationMode,
        revision_instruction: str | None,
    ) -> int:
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = await self.conn.execute(
                    "SELECT * FROM generation_runs WHERE request_id = ? AND status = 'running'",
                    (request_id,),
                )
                run_row = await cursor.fetchone()
                if run_row is None:
                    raise RuntimeError("generation run is not active")
                run = dict(run_row)
                scenario_id = run["scenario_id"]
                step = StepType(run["step_type"])
                cursor = await self.conn.execute(
                    "SELECT input_json FROM scenario_steps WHERE scenario_id = ? AND step_type = ?",
                    (scenario_id, step),
                )
                input_json = (await cursor.fetchone())["input_json"]
                cursor = await self.conn.execute(
                    "SELECT COALESCE(MAX(version), 0) + 1 FROM scenario_step_versions WHERE scenario_id = ? AND step_type = ?",
                    (scenario_id, step),
                )
                version = (await cursor.fetchone())[0]
                await self.conn.execute(
                    """
                    INSERT INTO scenario_step_versions(
                        scenario_id, step_type, version, input_snapshot_json,
                        context_snapshot_json, output_text, sources_json,
                        generation_mode, revision_instruction, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        scenario_id,
                        step,
                        version,
                        input_json,
                        canonical_json(context),
                        output_text,
                        canonical_json(sources),
                        mode,
                        revision_instruction,
                        now,
                    ),
                )
                await self.conn.execute(
                    """
                    UPDATE scenario_steps
                    SET status = ?, current_version = ?, updated_at = ?
                    WHERE scenario_id = ? AND step_type = ?
                    """,
                    (StepStatus.GENERATED, version, now, scenario_id, step),
                )
                if run["previous_step_status"] == StepStatus.CONFIRMED:
                    downstream = STEP_ORDER[STEP_ORDER.index(step) + 1 :]
                    if downstream:
                        placeholders = ",".join("?" for _ in downstream)
                        await self.conn.execute(
                            f"""
                            UPDATE scenario_steps
                            SET status = ?, confirmed_version = NULL, updated_at = ?
                            WHERE scenario_id = ? AND step_type IN ({placeholders})
                            """,
                            (StepStatus.STALE, now, scenario_id, *downstream),
                        )
                started_at = datetime.fromisoformat(run["started_at"])
                duration_ms = max(
                    0,
                    int((datetime.fromisoformat(now) - started_at).total_seconds() * 1000),
                )
                await self.conn.execute(
                    """
                    UPDATE generation_runs
                    SET status = 'completed', finished_at = ?, result_version = ?, duration_ms = ?
                    WHERE request_id = ?
                    """,
                    (now, version, duration_ms, request_id),
                )
                if step == StepType.FINAL:
                    await self.conn.execute(
                        "UPDATE scenarios SET final_output = ?, status = 'generated', updated_at = ? WHERE id = ?",
                        (output_text, now, scenario_id),
                    )
                await self.conn.commit()
                return version
            except Exception:
                await self.conn.rollback()
                raise

    async def fail_generation(
        self,
        request_id: str,
        code: str,
        message: str,
    ) -> None:
        now = _now()
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = await self.conn.execute(
                    "SELECT scenario_id, step_type FROM generation_runs WHERE request_id = ? AND status = 'running'",
                    (request_id,),
                )
                run = await cursor.fetchone()
                if run is not None:
                    cursor = await self.conn.execute(
                        "SELECT started_at FROM generation_runs WHERE request_id = ?",
                        (request_id,),
                    )
                    started_at = (await cursor.fetchone())["started_at"]
                    duration_ms = max(
                        0,
                        int(
                            (
                                datetime.fromisoformat(now)
                                - datetime.fromisoformat(started_at)
                            ).total_seconds()
                            * 1000
                        ),
                    )
                    await self.conn.execute(
                        """
                        UPDATE generation_runs
                        SET status = 'failed', error_code = ?, error_message = ?,
                            finished_at = ?, duration_ms = ?
                        WHERE request_id = ?
                        """,
                        (code, message, now, duration_ms, request_id),
                    )
                    await self.conn.execute(
                        """
                        UPDATE scenario_steps SET status = ?, updated_at = ?
                        WHERE scenario_id = ? AND step_type = ? AND status = ?
                        """,
                        (
                            StepStatus.FAILED,
                            now,
                            run["scenario_id"],
                            run["step_type"],
                            StepStatus.GENERATING,
                        ),
                    )
                await self.conn.commit()
            except Exception:
                await self.conn.rollback()
                raise

    async def confirm(self, scenario_id: str, step: StepType, version: int) -> bool:
        now = _now()
        protected = STEP_ORDER[: STEP_ORDER.index(step) + 1]
        if step == StepType.FINAL:
            protected = STEP_ORDER[:-1]
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                dirty_steps = await self.get_uncommitted_draft_steps(
                    scenario_id, protected
                )
                if dirty_steps:
                    raise MissionBriefRepositoryError(
                        "UNCOMMITTED_DRAFT",
                        "存在未正式保存的步骤草稿，不能确认旧结果",
                        steps=dirty_steps,
                    )
                cursor = await self.conn.execute(
                    """
                    UPDATE scenario_steps SET status = ?, confirmed_version = ?, updated_at = ?
                    WHERE scenario_id = ? AND step_type = ? AND current_version = ? AND status = ?
                    """,
                    (
                        StepStatus.CONFIRMED,
                        version,
                        now,
                        scenario_id,
                        step,
                        version,
                        StepStatus.GENERATED,
                    ),
                )
                if cursor.rowcount != 1:
                    await self.conn.rollback()
                    return False
                next_index = STEP_ORDER.index(step) + 1
                current_step = (
                    STEP_ORDER[next_index]
                    if next_index < len(STEP_ORDER)
                    else StepType.FINAL
                )
                if step == StepType.FINAL:
                    await self.conn.execute(
                        "UPDATE scenarios SET current_step = ?, status = 'finalized', updated_at = ? WHERE id = ?",
                        (current_step, now, scenario_id),
                    )
                else:
                    await self.conn.execute(
                        "UPDATE scenarios SET current_step = ?, updated_at = ? WHERE id = ?",
                        (current_step, now, scenario_id),
                    )
                await self.conn.commit()
                return True
            except Exception:
                await self.conn.rollback()
                raise

    async def list_versions(self, scenario_id: str, step: StepType) -> list[dict[str, Any]]:
        cursor = await self.conn.execute(
            """
            SELECT * FROM scenario_step_versions
            WHERE scenario_id = ? AND step_type = ? ORDER BY version DESC
            """,
            (scenario_id, step),
        )
        versions: list[dict[str, Any]] = []
        for row in await cursor.fetchall():
            version = dict(row)
            for field in ("input_snapshot_json", "context_snapshot_json", "sources_json"):
                version[field.removesuffix("_json")] = json.loads(version.pop(field))
            versions.append(version)
        return versions

    async def delete(self, scenario_id: str) -> bool:
        async with self.transaction_lock:
            await self.conn.execute("BEGIN IMMEDIATE")
            try:
                for table in (
                    "scenario_brief_analyses",
                    "scenario_input_drafts",
                    "scenario_briefs",
                    "generation_runs",
                    "scenario_step_versions",
                    "scenario_steps",
                ):
                    await self.conn.execute(
                        f"DELETE FROM {table} WHERE scenario_id = ?", (scenario_id,)
                    )
                cursor = await self.conn.execute(
                    "DELETE FROM scenarios WHERE id = ?", (scenario_id,)
                )
                await self.conn.execute(
                    "DELETE FROM task_configs WHERE conversation_id = ?", (scenario_id,)
                )
                await self.conn.execute(
                    "DELETE FROM messages WHERE conversation_id = ?", (scenario_id,)
                )
                await self.conn.execute(
                    "DELETE FROM conversations WHERE id = ?", (scenario_id,)
                )
                await self.conn.commit()
                return cursor.rowcount == 1
            except Exception:
                await self.conn.rollback()
                raise
