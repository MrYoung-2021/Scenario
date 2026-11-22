from __future__ import annotations

from copy import deepcopy
import json
from types import SimpleNamespace
from typing import Any
import asyncio

import httpx
import openai
import pytest
import pytest_asyncio

from models import factory
from repositories.mission_brief_repository import MissionBriefRepository
from repositories.scenario_repository import ScenarioRepository
from schemas.scenario import GenerationRequest, StepType
from services.generation_service import GenerationService
from services.mission_brief_service import (
    LangChainMissionBriefAnalyzer,
    MissionBriefService,
)
from services.scenario_service import ScenarioService, ScenarioServiceError
from utils.chat_history_handler import AsyncConversationStore


OPTIONS = {
    "terrain_types": [{"value": "山地", "label": "山地", "builtin": True}],
    "seasons": ["春", "夏", "秋", "冬"],
    "operation_contexts": ["演训", "危机", "对抗", "其他"],
    "scenario_scales": ["战区/战役", "师旅级", "营级及以下", "自定义"],
    "red_branches": ["陆军"],
    "blue_branches": ["陆军"],
    "echelons": ["班", "排", "连", "营", "团", "旅", "师", "军", "战区"],
    "red_weapon_categories": [],
    "blue_weapon_categories": [],
}


def acceptance_payload(season: str = "冬") -> dict[str, Any]:
    season_evidence = f"{season}季"
    return {
        "prefill": {
            "background": {
                "location_mode": "terrain_template",
                "terrain_types": ["山地"],
                "season": season,
                "operation_context": "演训",
            },
            "formation": {
                "scenario_scale": "营级及以下",
                "red": {"branches": ["陆军"], "echelon": "营"},
            },
            "task": {},
        },
        "field_evidence": [
            {
                "path": "background.location_mode",
                "value": "terrain_template",
                "evidence": "山地",
                "basis": "normalized",
                "normalization_note": "仅有地形，使用地理类型模板",
            },
            {
                "path": "background.terrain_types",
                "value": ["山地"],
                "evidence": "山地",
                "basis": "explicit",
            },
            {
                "path": "background.season",
                "value": season,
                "evidence": season_evidence,
                "basis": "normalized",
                "normalization_note": "归一化季节名称",
            },
            {
                "path": "background.operation_context",
                "value": "演训",
                "evidence": "演训",
                "basis": "explicit",
            },
            {
                "path": "formation.scenario_scale",
                "value": "营级及以下",
                "evidence": "整体规模为营级及以下",
                "basis": "explicit",
            },
            {
                "path": "formation.red.branches",
                "value": ["陆军"],
                "evidence": "红方为陆军营",
                "basis": "explicit",
            },
            {
                "path": "formation.red.echelon",
                "value": "营",
                "evidence": "红方为陆军营",
                "basis": "normalized",
                "normalization_note": "归一化为编成层级",
            },
        ],
        "issues": [],
        "unmapped_fragments": [],
    }


class FakeAnalyzer:
    model_name = "fake-brief-model"

    def __init__(self, payloads: list[dict[str, Any]]):
        self.payloads = list(payloads)
        self.calls = 0

    async def analyze(self, text: str, options: dict[str, Any]) -> dict[str, Any]:
        payload = deepcopy(self.payloads[min(self.calls, len(self.payloads) - 1)])
        self.calls += 1
        return payload


class UnusedGenerator:
    model_name = "unused-generator"

    async def stream(self, *args, **kwargs):
        yield "不会执行"


@pytest_asyncio.fixture
async def brief_workflow(tmp_path):
    store = await AsyncConversationStore.create(str(tmp_path / "mission-brief.db"))
    scenario_repository = ScenarioRepository(store.conn)
    scenario_service = ScenarioService(scenario_repository)
    try:
        yield store, scenario_service
    finally:
        await store.close()


def make_service(store, analyzer) -> MissionBriefService:
    return MissionBriefService(
        MissionBriefRepository(store.conn),
        analyzer=analyzer,
        options=OPTIONS,
        config={
            "prompt_version": "test-v1",
            "timeout_seconds": 1,
            "max_input_characters": 2000,
        },
    )


@pytest.mark.asyncio
async def test_analyze_and_apply_prefills_only_explicit_fields(brief_workflow) -> None:
    store, scenario_service = brief_workflow
    scenario = await scenario_service.create("概述预填", start_with_brief=True)
    scenario_id = scenario["id"]
    analyzer = FakeAnalyzer([acceptance_payload()])
    service = make_service(store, analyzer)
    text = "开展一次冬季山地演训，整体规模为营级及以下，红方为陆军营，蓝方编成待定。"

    brief = await service.update_brief(scenario_id, text, 0, "editing")
    result = await service.analyze(scenario_id, "analysis-1", brief["revision"])

    assert result["auto_apply_allowed"] is True
    assert result["prefill"]["task"] == {}
    applied = await service.apply(
        scenario_id,
        result["analysis_id"],
        brief["revision"],
        {"background": 0, "formation": 0, "task": 0},
        "apply-1",
        [],
    )

    assert applied["prefilled_count"] == 7
    assert applied["drafts"]["background"]["input"]["season"] == "冬"
    assert applied["drafts"]["formation"]["input"]["red"] == {
        "branches": ["陆军"],
        "echelon": "营",
    }
    assert "formation.blue.branches" in applied["missing_fields"]["formation"]
    assert applied["drafts"]["task"]["input"] == {}
    scenario = await scenario_service.get(scenario_id)
    assert scenario["steps"][0]["input"] == {"custom_terrain_types": []}
    assert scenario["steps"][0]["status"] == "empty"

    with pytest.raises(ScenarioServiceError) as request_conflict:
        await service.apply(
            scenario_id,
            result["analysis_id"],
            brief["revision"],
            {"background": 0, "formation": 0, "task": 0},
            "apply-1",
            ["background.season"],
        )
    assert request_conflict.value.code == "REQUEST_ID_CONFLICT"
    with pytest.raises(ScenarioServiceError) as already_applied:
        await service.apply(
            scenario_id,
            result["analysis_id"],
            brief["revision"],
            {"background": 0, "formation": 0, "task": 0},
            "apply-again",
            [],
        )
    assert already_applied.value.code == "ANALYSIS_ALREADY_APPLIED"


@pytest.mark.asyncio
async def test_analysis_request_is_idempotent_and_payload_bound(brief_workflow) -> None:
    store, scenario_service = brief_workflow
    scenario_id = (await scenario_service.create("幂等", True))["id"]
    service = make_service(store, FakeAnalyzer([acceptance_payload()]))
    text = "开展一次冬季山地演训，整体规模为营级及以下，红方为陆军营，蓝方编成待定。"
    brief = await service.update_brief(scenario_id, text, 0, "editing")

    first = await service.analyze(scenario_id, "same-request", brief["revision"])
    replay = await service.analyze(scenario_id, "same-request", brief["revision"])
    assert replay["analysis_id"] == first["analysis_id"]
    assert replay["replayed"] is True

    updated_brief = await service.update_brief(
        scenario_id, text + " 请重新核对。", brief["revision"], "editing"
    )
    state = await service.get_state(scenario_id)
    assert state["latest_successful_analysis"]["analysis_id"] == first["analysis_id"]
    assert state["preview"] is None

    with pytest.raises(ScenarioServiceError) as conflict:
        await service.analyze(
            scenario_id, "same-request", updated_brief["revision"]
        )
    assert conflict.value.code == "REQUEST_ID_CONFLICT"


@pytest.mark.asyncio
async def test_user_edit_is_protected_from_reanalysis(brief_workflow) -> None:
    store, scenario_service = brief_workflow
    scenario_id = (await scenario_service.create("保护手填", True))["id"]
    analyzer = FakeAnalyzer([acceptance_payload("冬"), acceptance_payload("冬")])
    service = make_service(store, analyzer)
    first_text = "开展一次冬季山地演训，整体规模为营级及以下，红方为陆军营，蓝方编成待定。"
    brief = await service.update_brief(scenario_id, first_text, 0, "editing")
    first = await service.analyze(scenario_id, "analysis-a", brief["revision"])
    applied = await service.apply(
        scenario_id,
        first["analysis_id"],
        brief["revision"],
        {"background": 0, "formation": 0, "task": 0},
        "apply-a",
        [],
    )
    background = applied["drafts"]["background"]
    edited_input = deepcopy(background["input"])
    edited_input["season"] = "夏"
    edited = await service.save_draft(
        scenario_id,
        "background",
        edited_input,
        background["revision"],
        ["background.season"],
    )

    second_text = "冬季山地演训，整体规模为营级及以下，红方为陆军营。"
    brief = await service.update_brief(
        scenario_id, second_text, brief["revision"], "editing"
    )
    second = await service.analyze(scenario_id, "analysis-b", brief["revision"])
    assert any(
        item["path"] == "background.season"
        for item in second["preview"]["background"]["conflicts"]
    )
    reapplied = await service.apply(
        scenario_id,
        second["analysis_id"],
        brief["revision"],
        {
            "background": edited["revision"],
            "formation": applied["drafts"]["formation"]["revision"],
            "task": applied["drafts"]["task"]["revision"],
        },
        "apply-b",
        [],
    )
    assert reapplied["drafts"]["background"]["input"]["season"] == "夏"


@pytest.mark.asyncio
async def test_invalid_model_field_or_evidence_never_reaches_draft(brief_workflow) -> None:
    store, scenario_service = brief_workflow
    scenario_id = (await scenario_service.create("恶意结果", True))["id"]
    payload = acceptance_payload()
    payload["field_evidence"][2]["evidence"] = "原文不存在的季节证据"
    service = make_service(store, FakeAnalyzer([payload]))
    text = "开展一次冬季山地演训，整体规模为营级及以下，红方为陆军营，蓝方编成待定。"
    brief = await service.update_brief(scenario_id, text, 0, "editing")

    with pytest.raises(ScenarioServiceError) as failed:
        await service.analyze(scenario_id, "invalid-result", brief["revision"])
    assert failed.value.code == "BRIEF_ANALYSIS_FAILED"
    with pytest.raises(ScenarioServiceError) as replayed:
        await service.analyze(scenario_id, "invalid-result", brief["revision"])
    assert replayed.value.code == "BRIEF_ANALYSIS_FAILED"
    assert replayed.value.details["replayed"] is True
    state = await service.get_state(scenario_id)
    assert state["drafts"]["background"]["input"] == {}
    assert state["latest_analysis"]["status"] == "failed"


@pytest.mark.asyncio
async def test_model_cannot_prefill_a_fabricated_location(brief_workflow) -> None:
    store, scenario_service = brief_workflow
    scenario_id = (await scenario_service.create("伪造地点", True))["id"]
    payload = {
        "prefill": {
            "background": {
                "location": {
                    "place_id": "fake-id",
                    "display_name": "星港市",
                    "latitude": 30.0,
                    "longitude": 120.0,
                    "source": "fake",
                }
            },
            "formation": {},
            "task": {},
        },
        "field_evidence": [],
        "issues": [],
        "unmapped_fragments": [],
    }
    service = make_service(store, FakeAnalyzer([payload]))
    brief = await service.update_brief(
        scenario_id, "在星港市开展任务。", 0, "editing"
    )

    with pytest.raises(ScenarioServiceError) as failed:
        await service.analyze(scenario_id, "fake-location", brief["revision"])
    assert failed.value.code == "BRIEF_ANALYSIS_FAILED"
    assert (await service.get_draft(scenario_id, "background"))["input"] == {}


@pytest.mark.asyncio
async def test_explicitly_cleared_field_stays_empty_without_override(brief_workflow) -> None:
    store, scenario_service = brief_workflow
    scenario_id = (await scenario_service.create("保护清空", True))["id"]
    service = make_service(
        store, FakeAnalyzer([acceptance_payload(), acceptance_payload()])
    )
    text = "开展一次冬季山地演训，整体规模为营级及以下，红方为陆军营，蓝方编成待定。"
    brief = await service.update_brief(scenario_id, text, 0, "editing")
    first = await service.analyze(scenario_id, "clear-a", brief["revision"])
    applied = await service.apply(
        scenario_id,
        first["analysis_id"],
        brief["revision"],
        {"background": 0, "formation": 0, "task": 0},
        "clear-apply-a",
        [],
    )
    background = applied["drafts"]["background"]
    cleared = deepcopy(background["input"])
    cleared.pop("season")
    saved = await service.save_draft(
        scenario_id,
        "background",
        cleared,
        background["revision"],
        ["background.season"],
    )
    brief = await service.update_brief(
        scenario_id, text + " 任务保持不变。", brief["revision"], "editing"
    )
    second = await service.analyze(scenario_id, "clear-b", brief["revision"])
    result = await service.apply(
        scenario_id,
        second["analysis_id"],
        brief["revision"],
        {
            "background": saved["revision"],
            "formation": applied["drafts"]["formation"]["revision"],
            "task": applied["drafts"]["task"]["revision"],
        },
        "clear-apply-b",
        [],
    )
    assert "season" not in result["drafts"]["background"]["input"]
    assert any(
        item["path"] == "background.season" for item in result["conflicts"]
    )


@pytest.mark.asyncio
async def test_dirty_draft_blocks_old_client_overwrite_and_confirmation(brief_workflow) -> None:
    store, scenario_service = brief_workflow
    scenario_id = (await scenario_service.create("草稿保护"))["id"]
    formal = {
        "location_mode": "terrain_template",
        "terrain_types": ["山地"],
        "season": "冬",
        "operation_context": "演训",
    }
    await scenario_service.save_input(scenario_id, StepType.BACKGROUND, formal)
    repository = ScenarioRepository(store.conn)
    version = await repository.add_version(
        scenario_id, StepType.BACKGROUND, "已有背景正文", {}, []
    )
    service = make_service(store, FakeAnalyzer([acceptance_payload()]))
    draft = await service.get_draft(scenario_id, "background")
    changed = deepcopy(draft["input"])
    changed["season"] = "夏"
    saved = await service.save_draft(
        scenario_id,
        "background",
        changed,
        draft["revision"],
        ["background.season"],
    )
    assert saved["dirty"] is True

    with pytest.raises(ScenarioServiceError) as overwrite:
        await scenario_service.save_input(
            scenario_id, StepType.BACKGROUND, formal
        )
    assert overwrite.value.code == "UNCOMMITTED_DRAFT"
    with pytest.raises(ScenarioServiceError) as confirm:
        await scenario_service.confirm(scenario_id, StepType.BACKGROUND, version)
    assert confirm.value.code == "UNCOMMITTED_DRAFT"

    saved_scenario = await scenario_service.save_input(
        scenario_id,
        StepType.BACKGROUND,
        changed,
        saved["revision"],
    )
    assert saved_scenario["input_drafts"]["background"]["dirty"] is False
    assert saved_scenario["steps"][0]["input"]["season"] == "夏"


@pytest.mark.asyncio
async def test_generation_start_and_draft_write_are_mutually_exclusive(
    brief_workflow,
) -> None:
    store, scenario_service = brief_workflow
    scenario_id = (await scenario_service.create("生成竞态"))["id"]
    formal = {
        "location_mode": "terrain_template",
        "terrain_types": ["山地"],
        "season": "冬",
        "operation_context": "演训",
    }
    await scenario_service.save_input(scenario_id, StepType.BACKGROUND, formal)
    repository = ScenarioRepository(store.conn)
    brief_service = make_service(store, FakeAnalyzer([acceptance_payload()]))
    current_draft = await brief_service.get_draft(scenario_id, "background")
    changed = deepcopy(current_draft["input"])
    changed["season"] = "夏"
    generation_service = GenerationService(
        repository, scenario_service, UnusedGenerator()
    )
    gate = asyncio.Event()

    async def begin_generation():
        await gate.wait()
        try:
            return "generation", await generation_service.prepare(
                scenario_id,
                StepType.BACKGROUND,
                GenerationRequest(request_id="race-generation"),
            )
        except ScenarioServiceError as exc:
            return "generation_error", exc.code

    async def write_draft():
        await gate.wait()
        try:
            return "draft", await brief_service.save_draft(
                scenario_id,
                "background",
                changed,
                current_draft["revision"],
                ["background.season"],
            )
        except ScenarioServiceError as exc:
            return "draft_error", exc.code

    generation_task = asyncio.create_task(begin_generation())
    draft_task = asyncio.create_task(write_draft())
    gate.set()
    generation_result, draft_result = await asyncio.gather(
        generation_task, draft_task
    )
    outcomes = {generation_result[0], draft_result[0]}
    assert outcomes in (
        {"generation", "draft_error"},
        {"generation_error", "draft"},
    )
    if generation_result[0] == "generation":
        assert draft_result == ("draft_error", "GENERATION_IN_PROGRESS")
        await repository.fail_generation(
            "race-generation", "TEST_CLEANUP", "测试结束"
        )
    else:
        assert generation_result == ("generation_error", "UNCOMMITTED_DRAFT")


@pytest.mark.asyncio
async def test_langchain_analyzer_falls_back_when_temperature_is_unsupported(
    monkeypatch,
) -> None:
    calls: list[dict[str, Any]] = []
    valid_json = json.dumps(acceptance_payload(), ensure_ascii=False)

    class BoundModel:
        def __init__(self, kwargs: dict[str, Any]):
            self.kwargs = kwargs

        async def ainvoke(self, messages: list[Any]) -> Any:
            calls.append(dict(self.kwargs))
            if "temperature" in self.kwargs:
                response = httpx.Response(
                    400,
                    request=httpx.Request("POST", "http://127.0.0.1:8788/v1/chat/completions"),
                )
                body = {
                    "error": {
                        "message": "Official CLI adapter does not support temperature. Remove that parameter.",
                        "type": "official_client_error",
                    }
                }
                raise openai.BadRequestError(
                    f"Error code: 400 - {body}",
                    response=response,
                    body=body,
                )
            return SimpleNamespace(content=valid_json)

    class BaseModel(BoundModel):
        def __init__(self) -> None:
            super().__init__({})

        def bind(self, **kwargs: Any) -> BoundModel:
            return BoundModel(kwargs)

    model = BaseModel()
    monkeypatch.setattr(factory, "get_model", lambda role: model)

    first_analyzer = LangChainMissionBriefAnalyzer(
        {"temperature": 0, "max_repair_attempts": 1}
    )
    first_result = await first_analyzer.analyze(
        "开展一次冬季山地演训，整体规模为营级及以下，红方为陆军营，蓝方编成待定。",
        OPTIONS,
    )
    assert first_result.prefill.background.season == "冬"
    assert calls == [
        {"temperature": 0, "extra_body": {"enable_thinking": False}},
        {"extra_body": {"enable_thinking": False}},
    ]

    second_analyzer = LangChainMissionBriefAnalyzer(
        {"temperature": 0, "max_repair_attempts": 1}
    )
    second_result = await second_analyzer.analyze(
        "开展一次冬季山地演训，整体规模为营级及以下，红方为陆军营，蓝方编成待定。",
        OPTIONS,
    )
    assert second_result.prefill.background.season == "冬"
    assert calls == [
        {"temperature": 0, "extra_body": {"enable_thinking": False}},
        {"extra_body": {"enable_thinking": False}},
        {"extra_body": {"enable_thinking": False}},
    ]


