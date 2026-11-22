from __future__ import annotations

import asyncio
from collections.abc import Mapping
from copy import deepcopy
import hashlib
import json
import logging
from time import perf_counter
from typing import Any, Protocol
import weakref

from pydantic import ValidationError

from repositories.mission_brief_repository import (
    EDITABLE_STEPS,
    MissionBriefRepository,
    MissionBriefRepositoryError,
    canonical_business_input,
    canonical_json,
)
from repositories.scenario_repository import _nested_value
from schemas.mission_brief import (
    BriefAnalysisPayload,
    BriefAnalysisResult,
    DRAFT_MODELS,
    MissionBriefStatus,
)
from schemas.scenario import StepType
from services.scenario_service import (
    INPUT_MODELS,
    ScenarioServiceError,
    brief_repository_error,
    normalize_step_input,
    validation_errors,
)
from utils.config_handler import mission_brief_conf, models_conf
from utils.logger import bind_log_context, get_logger, log_event
from utils.prompt_loader import load_prompt


logger = get_logger(__name__)

ANALYSIS_ALLOWED_PATHS = {
    "background.location_mode",
    "background.location_query",
    "background.terrain_types",
    "background.custom_terrain_types",
    "background.season",
    "background.weather_mode",
    "background.weather.temperature",
    "background.weather.precipitation",
    "background.weather.wind",
    "background.weather.visibility",
    "background.weather.special",
    "background.time_condition",
    "background.operation_context",
    "background.custom_requirements",
    "formation.scenario_scale",
    "formation.red.branches",
    "formation.red.echelon",
    "formation.red.approximate_scale",
    "formation.red.weapons",
    "formation.red.custom_weapons",
    "formation.red.initial_deployment",
    "formation.red.reserve_requirements",
    "formation.red.support_requirements",
    "formation.red.custom_requirements",
    "formation.blue.branches",
    "formation.blue.echelon",
    "formation.blue.approximate_scale",
    "formation.blue.weapons",
    "formation.blue.custom_weapons",
    "formation.blue.initial_deployment",
    "formation.blue.reserve_requirements",
    "formation.blue.support_requirements",
    "formation.blue.custom_requirements",
    "task.red_objective.custom",
    "task.blue_objective.custom",
    "task.red_campaign_tactics.custom",
    "task.blue_campaign_tactics.custom",
    "task.red_tactical_tactics.custom",
    "task.blue_tactical_tactics.custom",
    "task.trigger_conditions",
    "task.termination_conditions",
    "task.coordination_focus",
    "task.constraints",
    "task.custom_requirements",
}

DRAFT_TOUCH_PATHS = ANALYSIS_ALLOWED_PATHS | {
    "background.location",
    "background.location_profile",
    "task.red_objective.selected",
    "task.blue_objective.selected",
    "task.campaign_tactics.selected",
    "task.tactical_tactics.selected",
    "task.red_campaign_tactics.selected",
    "task.blue_campaign_tactics.selected",
    "task.red_tactical_tactics.selected",
    "task.blue_tactical_tactics.selected",
    "task.campaign_tactics.custom",
    "task.tactical_tactics.custom",
}


class MissionBriefAnalyzer(Protocol):
    model_name: str | None

    async def analyze(
        self, text: str, options: Mapping[str, Any]
    ) -> BriefAnalysisPayload | dict[str, Any]: ...


class BriefAnalyzerUnavailable(RuntimeError):
    pass


class BriefAnalyzerOutputError(RuntimeError):
    pass


_UNSUPPORTED_MODEL_CAPABILITIES: dict[
    int, tuple[weakref.ReferenceType[Any], set[str]]
] = {}


def _unsupported_capabilities(model: Any) -> set[str]:
    entry = _UNSUPPORTED_MODEL_CAPABILITIES.get(id(model))
    if entry is None:
        return set()
    ref, capabilities = entry
    if ref() is not model:
        return set()
    return set(capabilities)


def _mark_capabilities_unsupported(model: Any, *names: str) -> None:
    model_id = id(model)
    current = _unsupported_capabilities(model)
    current.update(names)
    try:
        ref = weakref.ref(
            model,
            lambda _, key=model_id: _UNSUPPORTED_MODEL_CAPABILITIES.pop(key, None),
        )
        _UNSUPPORTED_MODEL_CAPABILITIES[model_id] = (ref, current)
    except TypeError:
        pass


def _rejected_capabilities(exc: BaseException) -> set[str]:
    status_code = getattr(exc, "status_code", None)
    if status_code is not None and status_code != 400:
        return set()
    rejected: set[str] = set()
    param = getattr(exc, "param", None)
    if param == "temperature":
        rejected.add("temperature")
    elif param in {"enable_thinking", "extra_body"}:
        rejected.add("enable_thinking")
    body = getattr(exc, "body", None)
    if isinstance(body, Mapping):
        error_obj = body.get("error")
        if isinstance(error_obj, Mapping):
            err_param = error_obj.get("param")
            if err_param == "temperature":
                rejected.add("temperature")
            elif err_param in {"enable_thinking", "extra_body"}:
                rejected.add("enable_thinking")
    text = " ".join(
        str(part)
        for part in (exc, getattr(exc, "message", None), body)
        if part is not None
    ).casefold()
    markers = (
        "not support",
        "unsupported",
        "remove that parameter",
        "unknown parameter",
        "unrecognized",
        "not allowed",
        "invalid",
        "extra_forbidden",
        "不支持",
    )
    if any(marker in text for marker in markers):
        if "temperature" in text:
            rejected.add("temperature")
        if "enable_thinking" in text or "thinking" in text or "extra_body" in text:
            rejected.add("enable_thinking")
    return rejected


def _bind_analysis_model(base_model: Any, temperature: Any) -> Any:
    if not hasattr(base_model, "bind"):
        return base_model
    unsupported = _unsupported_capabilities(base_model)
    kwargs: dict[str, Any] = {}
    if temperature is not None and "temperature" not in unsupported:
        kwargs["temperature"] = temperature
    if "enable_thinking" not in unsupported:
        kwargs["extra_body"] = {"enable_thinking": False}
    return base_model.bind(**kwargs) if kwargs else base_model


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) >= 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return stripped


class LangChainMissionBriefAnalyzer:
    def __init__(self, config: Mapping[str, Any] | None = None):
        self.config = dict(config or mission_brief_conf)
        self.model_name = models_conf["mini_model"]["model_name"]

    async def analyze(
        self, text: str, options: Mapping[str, Any]
    ) -> BriefAnalysisPayload:
        try:
            from langchain_core.messages import HumanMessage, SystemMessage
            from models.factory import get_model

            model = get_model("mini_model")
        except Exception as exc:
            raise BriefAnalyzerUnavailable("任务概述分析模型初始化失败") from exc
        if model is None:
            raise BriefAnalyzerUnavailable("任务概述分析模型不可用")
        base_model = model
        temperature = self.config.get("temperature", 0)
        model = _bind_analysis_model(base_model, temperature)

        request_data = {
            "mission_brief": text,
            "allowed_paths": sorted(ANALYSIS_ALLOWED_PATHS),
            "options": _analysis_options(options),
        }
        system_prompt = load_prompt("mission_brief")
        messages: list[Any] = [
            SystemMessage(content=system_prompt),
            HumanMessage(
                content="请严格按系统规则分析以下 JSON 数据：\n"
                + canonical_json(request_data)
            ),
        ]
        attempts = int(self.config.get("max_repair_attempts", 1)) + 1
        last_error: Exception | None = None
        for attempt in range(attempts):
            while True:
                try:
                    response = await model.ainvoke(messages)
                    break
                except Exception as exc:
                    rejected = _rejected_capabilities(exc)
                    if model is not base_model and rejected:
                        _mark_capabilities_unsupported(base_model, *rejected)
                        model = _bind_analysis_model(base_model, temperature)
                        continue
                    raise
            content = _strip_code_fence(
                _message_text(getattr(response, "content", response))
            )
            try:
                parsed = json.loads(content)
                return validate_analysis_payload(parsed, text, options)
            except (json.JSONDecodeError, ValidationError, ValueError) as exc:
                last_error = exc
                if attempt + 1 >= attempts:
                    break
                messages.extend(
                    [
                        response,
                        HumanMessage(
                            content=(
                                "上一响应不是契约允许的严格 JSON。仅修复结构、字段和类型，"
                                "不要增加原文没有的事实；只返回修复后的 JSON 对象。\n"
                                f"校验错误：{exc}"
                            )
                        ),
                    ]
                )
        raise BriefAnalyzerOutputError("模型未返回有效的结构化提取结果") from last_error


class MissionBriefService:
    def __init__(
        self,
        repository: MissionBriefRepository,
        analyzer: MissionBriefAnalyzer | None = None,
        options: Mapping[str, Any] | None = None,
        config: Mapping[str, Any] | None = None,
    ):
        self.repository = repository
        self.config = dict(config or mission_brief_conf)
        self.analyzer = analyzer or LangChainMissionBriefAnalyzer(self.config)
        self.options = dict(options or {})
        self.prompt_version = str(
            self.config.get("prompt_version", "mission-brief-v1")
        )

    async def get_state(self, scenario_id: str) -> dict[str, Any]:
        await self._ensure_scenario(scenario_id)
        brief = await self.repository.get_brief(scenario_id)
        latest = await self.repository.get_latest_analysis(scenario_id)
        successful = None
        if brief and brief.get("last_successful_analysis_id"):
            successful = await self.repository.get_analysis(
                scenario_id, brief["last_successful_analysis_id"]
            )
        drafts = await self.get_all_drafts(scenario_id)
        result = {
            "mission_brief": _public_brief(brief),
            "latest_analysis": _public_analysis(latest),
            "latest_successful_analysis": _public_analysis(successful),
            "drafts": drafts,
        }
        successful_is_current = bool(
            successful
            and brief
            and int(successful["brief_revision"]) == int(brief["revision"])
        )
        if successful_is_current and successful and successful.get("result"):
            result["preview"] = await self._preview(
                scenario_id, successful["result"], override_paths=[]
            )
        else:
            result["preview"] = None
        return result

    async def get_scenario_metadata(self, scenario_id: str) -> dict[str, Any]:
        brief = await self.repository.get_brief(scenario_id)
        return {
            "mission_brief": _public_brief(brief),
            "input_drafts": await self.get_all_drafts(scenario_id),
        }

    async def update_brief(
        self,
        scenario_id: str,
        text: str,
        base_revision: int,
        status: MissionBriefStatus,
    ) -> dict[str, Any]:
        normalized = text.strip()
        if status == MissionBriefStatus.EDITING and not normalized:
            raise ScenarioServiceError(
                "INVALID_MISSION_BRIEF", "任务概述不能为空", 422
            )
        if len(normalized) > int(self.config.get("max_input_characters", 2000)):
            raise ScenarioServiceError(
                "INVALID_MISSION_BRIEF", "任务概述不能超过 2,000 个字符", 422
            )
        try:
            brief = await self.repository.update_brief(
                scenario_id, normalized, base_revision, str(status)
            )
        except MissionBriefRepositoryError as exc:
            raise brief_repository_error(exc) from exc
        return _public_brief(brief) or {}

    async def analyze(
        self,
        scenario_id: str,
        request_id: str,
        brief_revision: int,
    ) -> dict[str, Any]:
        fingerprint = _fingerprint(
            {
                "brief_revision": brief_revision,
                "prompt_version": self.prompt_version,
                "config": {
                    "max_input_characters": self.config.get(
                        "max_input_characters", 2000
                    ),
                    "temperature": self.config.get("temperature", 0),
                    "max_repair_attempts": self.config.get(
                        "max_repair_attempts", 1
                    ),
                    "model": getattr(self.analyzer, "model_name", None),
                },
                "options": _analysis_options(self.options),
            }
        )
        try:
            analysis, started = await self.repository.begin_analysis(
                scenario_id,
                request_id,
                fingerprint,
                brief_revision,
                self.prompt_version,
                getattr(self.analyzer, "model_name", None),
            )
        except MissionBriefRepositoryError as exc:
            raise brief_repository_error(exc) from exc
        if not started:
            return await self._replay_analysis(scenario_id, analysis)

        analysis_id = analysis["analysis_id"]
        started_at = perf_counter()
        with bind_log_context(request_id=request_id, scenario_id=scenario_id):
            try:
                timeout = float(self.config.get("timeout_seconds", 60))
                async with asyncio.timeout(timeout):
                    raw = await self.analyzer.analyze(
                        analysis["brief_text_snapshot"], self.options
                    )
                payload = validate_analysis_payload(
                    raw, analysis["brief_text_snapshot"], self.options
                )
                payload_data = payload.model_dump(mode="json", exclude_none=True)
                payload_data["prefill"] = _prune_prefill(payload_data["prefill"])
                result = BriefAnalysisResult(
                    analysis_id=analysis_id,
                    brief_revision=brief_revision,
                    **payload_data,
                ).model_dump(mode="json", exclude_none=True)
                await self.repository.complete_analysis(scenario_id, analysis_id, result)
                log_event(
                    logger,
                    logging.INFO,
                    "mission_brief_analysis_completed",
                    scenario_id=scenario_id,
                    request_id=request_id,
                    brief_revision=brief_revision,
                    duration_ms=round((perf_counter() - started_at) * 1000),
                    extracted_field_count=len(_flatten_prefill(result["prefill"])),
                )
                return await self._analysis_response(scenario_id, result)
            except TimeoutError as exc:
                await self._record_failure(
                    scenario_id,
                    analysis_id,
                    "BRIEF_ANALYSIS_TIMEOUT",
                    "任务概述分析超时，请使用新请求重试",
                    request_id=request_id,
                    brief_revision=brief_revision,
                    duration_ms=round((perf_counter() - started_at) * 1000),
                )
                raise ScenarioServiceError(
                    "BRIEF_ANALYSIS_TIMEOUT", "任务概述分析超时，请稍后重试", 504
                ) from exc
            except BriefAnalyzerUnavailable as exc:
                await self._record_failure(
                    scenario_id,
                    analysis_id,
                    "BRIEF_ANALYSIS_UNAVAILABLE",
                    str(exc),
                    request_id=request_id,
                    brief_revision=brief_revision,
                    duration_ms=round((perf_counter() - started_at) * 1000),
                )
                raise ScenarioServiceError(
                    "BRIEF_ANALYSIS_UNAVAILABLE", str(exc), 503
                ) from exc
            except (BriefAnalyzerOutputError, ValidationError, ValueError) as exc:
                await self._record_failure(
                    scenario_id,
                    analysis_id,
                    "BRIEF_ANALYSIS_FAILED",
                    "任务概述分析结果不符合字段契约",
                    request_id=request_id,
                    brief_revision=brief_revision,
                    duration_ms=round((perf_counter() - started_at) * 1000),
                )
                raise ScenarioServiceError(
                    "BRIEF_ANALYSIS_FAILED",
                    "任务概述分析结果无效，请使用新请求重试",
                    502,
                ) from exc
            except MissionBriefRepositoryError as exc:
                raise brief_repository_error(exc) from exc
            except Exception as exc:
                await self._record_failure(
                    scenario_id,
                    analysis_id,
                    "BRIEF_ANALYSIS_FAILED",
                    "任务概述分析失败",
                    request_id=request_id,
                    brief_revision=brief_revision,
                    duration_ms=round((perf_counter() - started_at) * 1000),
                    exc_info=True,
                )
                raise ScenarioServiceError(
                    "BRIEF_ANALYSIS_FAILED", "任务概述分析失败，请稍后重试", 502
                ) from exc

    async def apply(
        self,
        scenario_id: str,
        analysis_id: str,
        brief_revision: int,
        base_draft_revisions: dict[str, int],
        request_id: str,
        override_paths: list[str],
    ) -> dict[str, Any]:
        analysis = await self.repository.get_analysis(scenario_id, analysis_id)
        if analysis is None or not analysis.get("result"):
            raise ScenarioServiceError(
                "ANALYSIS_NOT_AVAILABLE", "指定的任务概述分析结果不可用", 409
            )
        result = analysis["result"]
        proposed_paths = set(_flatten_prefill(result["prefill"]))
        invalid_overrides = set(override_paths) - proposed_paths
        if invalid_overrides:
            raise ScenarioServiceError(
                "INVALID_DRAFT_INPUT",
                "覆盖字段不属于该分析结果",
                422,
                paths=sorted(invalid_overrides),
            )
        request_fingerprint = _fingerprint(
            {
                "analysis_id": analysis_id,
                "brief_revision": brief_revision,
                "base_draft_revisions": base_draft_revisions,
                "override_paths": sorted(override_paths),
            }
        )

        def merger(
            states: dict[str, dict[str, Any]],
        ) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
            merged, changes = merge_analysis_into_drafts(
                states, result, override_paths=override_paths
            )
            for step in EDITABLE_STEPS:
                validate_draft_payload(step, {
                    **merged[step]["draft"],
                    **(
                        {"location_query": merged[step]["auxiliary"].get("location_query")}
                        if step == "background"
                        and merged[step]["auxiliary"].get("location_query")
                        else {}
                    ),
                })
            return merged, changes

        try:
            receipt, replayed = await self.repository.apply_prefill(
                scenario_id,
                analysis_id,
                brief_revision,
                base_draft_revisions,
                request_id,
                request_fingerprint,
                merger,
            )
        except MissionBriefRepositoryError as exc:
            raise brief_repository_error(exc) from exc
        drafts = await self.get_all_drafts(scenario_id)
        changes = receipt.get("changes", {})
        prefilled_count = sum(
            len(changes.get(step, {}).get("added", []))
            + len(changes.get(step, {}).get("replaced", []))
            for step in EDITABLE_STEPS
        )
        return {
            "receipt": receipt,
            "replayed": replayed,
            "drafts": drafts,
            "prefilled_count": prefilled_count,
            "missing_fields": {
                step: drafts[step]["missing_fields"] for step in EDITABLE_STEPS
            },
            "conflicts": [
                item
                for step in EDITABLE_STEPS
                for item in changes.get(step, {}).get("conflicts", [])
            ],
        }

    async def get_draft(self, scenario_id: str, step: StepType | str) -> dict[str, Any]:
        value = str(step)
        try:
            record = await self.repository.get_draft_record(scenario_id, value)
        except MissionBriefRepositoryError as exc:
            raise brief_repository_error(exc) from exc
        return draft_view(value, record)

    async def get_all_drafts(self, scenario_id: str) -> dict[str, dict[str, Any]]:
        try:
            records = await self.repository.get_all_draft_records(scenario_id)
        except MissionBriefRepositoryError as exc:
            raise brief_repository_error(exc) from exc
        return {step: draft_view(step, records[step]) for step in EDITABLE_STEPS}

    async def save_draft(
        self,
        scenario_id: str,
        step: StepType | str,
        input_data: dict[str, Any],
        base_revision: int,
        touched_paths: list[str],
    ) -> dict[str, Any]:
        value = str(step)
        if value not in EDITABLE_STEPS:
            raise ScenarioServiceError(
                "STEP_HAS_NO_DRAFT", "定稿步骤没有输入草稿", 400
            )
        invalid_paths = [
            path
            for path in touched_paths
            if path not in DRAFT_TOUCH_PATHS or not path.startswith(f"{value}.")
        ]
        if invalid_paths:
            raise ScenarioServiceError(
                "INVALID_DRAFT_INPUT",
                "草稿包含不允许的字段路径",
                422,
                paths=invalid_paths,
            )
        try:
            draft, auxiliary = validate_draft_payload(value, input_data)
            record = await self.repository.save_draft(
                scenario_id,
                value,
                draft,
                auxiliary,
                base_revision,
                touched_paths,
            )
        except ValidationError as exc:
            raise ScenarioServiceError(
                "INVALID_DRAFT_INPUT",
                "步骤草稿校验失败",
                422,
                errors=validation_errors(exc),
            ) from exc
        except MissionBriefRepositoryError as exc:
            raise brief_repository_error(exc) from exc
        return draft_view(value, record)

    async def _analysis_response(
        self, scenario_id: str, result: dict[str, Any]
    ) -> dict[str, Any]:
        response = deepcopy(result)
        response["preview"] = await self._preview(
            scenario_id, result, override_paths=[]
        )
        brief = await self.repository.get_brief(scenario_id)
        states = await self.repository.get_all_draft_records(scenario_id)
        response["auto_apply_allowed"] = bool(
            brief
            and brief.get("started_with_brief")
            and not brief.get("last_applied_analysis_id")
            and all(
                not state["formal_input"]
                and not state["user_touched_paths"]
                and not state["persisted"]
                for state in states.values()
            )
        )
        return response

    async def _preview(
        self,
        scenario_id: str,
        result: dict[str, Any],
        override_paths: list[str],
    ) -> dict[str, Any]:
        states = await self.repository.get_all_draft_records(scenario_id)
        _, changes = merge_analysis_into_drafts(
            deepcopy(states), result, override_paths=override_paths
        )
        return changes

    async def _replay_analysis(
        self, scenario_id: str, analysis: dict[str, Any]
    ) -> dict[str, Any]:
        if analysis["status"] == "running":
            raise ScenarioServiceError(
                "ANALYSIS_IN_PROGRESS",
                "该任务概述分析请求仍在运行",
                409,
                request_id=analysis["request_id"],
            )
        if analysis["status"] == "completed" and analysis.get("result"):
            response = await self._analysis_response(scenario_id, analysis["result"])
            response["replayed"] = True
            return response
        code = analysis.get("error_code") or "BRIEF_ANALYSIS_FAILED"
        raise ScenarioServiceError(
            code,
            analysis.get("error_message") or "任务概述分析失败",
            _analysis_error_status(code),
            replayed=True,
            **(analysis.get("error_details") or {}),
        )

    async def _record_failure(
        self,
        scenario_id: str,
        analysis_id: str,
        code: str,
        message: str,
        *,
        request_id: str,
        brief_revision: int,
        duration_ms: int,
        exc_info: bool = False,
    ) -> None:
        log_event(
            logger,
            logging.ERROR,
            "mission_brief_analysis_failed",
            exc_info=exc_info,
            scenario_id=scenario_id,
            analysis_id=analysis_id,
            request_id=request_id,
            brief_revision=brief_revision,
            duration_ms=duration_ms,
            error_code=code,
        )
        try:
            await self.repository.fail_analysis(
                scenario_id, analysis_id, code, message
            )
        except Exception:
            log_event(
                logger,
                logging.ERROR,
                "mission_brief_failure_persist_failed",
                exc_info=True,
                scenario_id=scenario_id,
                analysis_id=analysis_id,
                request_id=request_id,
            )

    async def _ensure_scenario(self, scenario_id: str) -> None:
        if not await self.repository.scenario_exists(scenario_id):
            raise ScenarioServiceError("SCENARIO_NOT_FOUND", "想定项目不存在", 404)


def validate_draft_payload(
    step: str, input_data: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    model = DRAFT_MODELS[step].model_validate(input_data or {})
    normalized = model.model_dump(mode="json", exclude_none=True)
    auxiliary: dict[str, Any] = {}
    if step == "background":
        query = normalized.pop("location_query", None)
        if query:
            auxiliary["location_query"] = query
    return normalized, auxiliary


def draft_view(step: str, record: dict[str, Any]) -> dict[str, Any]:
    draft = record["draft"]
    auxiliary = record["auxiliary"]
    errors: list[dict[str, Any]] = []
    try:
        INPUT_MODELS[StepType(step)].model_validate(
            normalize_step_input(StepType(step), draft)
        )
    except ValidationError as exc:
        errors = validation_errors(exc)
    missing = _missing_fields(step, draft, auxiliary)
    dirty = (
        canonical_business_input(draft)
        != canonical_business_input(record["formal_input"])
        or bool(auxiliary)
    )
    return {
        "step_type": step,
        "input": deepcopy(draft),
        "auxiliary": deepcopy(auxiliary),
        "revision": int(record["revision"]),
        "field_sources": deepcopy(record["field_sources"]),
        "user_touched_paths": list(record["user_touched_paths"]),
        "base_input_hash": record["base_input_hash"],
        "dirty": dirty,
        "complete": not errors,
        "missing_fields": missing,
        "validation_errors": errors,
    }


def validate_analysis_payload(
    raw: BriefAnalysisPayload | dict[str, Any],
    brief_text: str,
    options: Mapping[str, Any],
) -> BriefAnalysisPayload:
    payload = (
        raw if isinstance(raw, BriefAnalysisPayload) else BriefAnalysisPayload.model_validate(raw)
    )
    dumped = payload.model_dump(mode="json", exclude_none=True)
    dumped["prefill"] = _prune_prefill(dumped.get("prefill", {}))
    payload = BriefAnalysisPayload.model_validate(dumped)
    prefill = payload.model_dump(mode="json", exclude_none=True)["prefill"]
    fields = _flatten_prefill(prefill)
    invalid = set(fields) - ANALYSIS_ALLOWED_PATHS
    if invalid:
        raise ValueError(f"analysis contains forbidden paths: {sorted(invalid)}")
    evidence_by_path: dict[str, dict[str, Any]] = {}
    for item in payload.field_evidence:
        evidence = item.model_dump(mode="json")
        path = evidence["path"]
        if path in evidence_by_path:
            raise ValueError(f"duplicate evidence for {path}")
        if path not in fields:
            raise ValueError(f"evidence path is not a non-empty prefill field: {path}")
        if canonical_json(evidence["value"]) != canonical_json(fields[path]):
            raise ValueError(f"evidence value does not match prefill: {path}")
        if evidence["evidence"] not in brief_text:
            raise ValueError(f"evidence is not present in mission brief: {path}")
        evidence_by_path[path] = evidence
    missing_evidence = set(fields) - set(evidence_by_path)
    if missing_evidence:
        raise ValueError(f"missing field evidence: {sorted(missing_evidence)}")
    for issue in payload.issues:
        if issue.evidence not in brief_text:
            raise ValueError("issue evidence is not present in mission brief")
        if any(
            path not in DRAFT_TOUCH_PATHS
            and not any(allowed.startswith(f"{path}.") for allowed in DRAFT_TOUCH_PATHS)
            for path in issue.paths
        ):
            raise ValueError("issue contains an invalid field path")
    for fragment in payload.unmapped_fragments:
        if fragment not in brief_text:
            raise ValueError("unmapped fragment is not present in mission brief")
    _validate_option_values(fields, options)
    return payload


def merge_analysis_into_drafts(
    states: dict[str, dict[str, Any]],
    result: dict[str, Any],
    *,
    override_paths: list[str],
) -> tuple[dict[str, dict[str, Any]], dict[str, Any]]:
    fields = _flatten_prefill(result.get("prefill", {}))
    evidence = {
        item["path"]: item for item in result.get("field_evidence", [])
    }
    overrides = set(override_paths)
    analysis_id = result["analysis_id"]
    brief_revision = result["brief_revision"]
    changes: dict[str, dict[str, list[dict[str, Any]]]] = {
        step: {"added": [], "replaced": [], "removed": [], "conflicts": []}
        for step in EDITABLE_STEPS
    }
    for step in EDITABLE_STEPS:
        state = states[step]
        touched = set(state["user_touched_paths"])
        current_sources = state["field_sources"]
        new_paths = {path for path in fields if path.startswith(f"{step}.")}
        prior_brief_paths = {
            path
            for path, source in current_sources.items()
            if path.startswith(f"{step}.") and source.get("source") == "brief"
        }
        for path in sorted(prior_brief_paths - new_paths):
            if path in touched:
                continue
            old_value = _state_path_value(state, path)
            _delete_state_path(state, path)
            current_sources.pop(path, None)
            if _is_nonempty(old_value):
                changes[step]["removed"].append(
                    {"path": path, "current": old_value}
                )

        for path in sorted(new_paths):
            proposed = deepcopy(fields[path])
            current = _state_path_value(state, path)
            source = current_sources.get(path, {})
            protected = path in touched or source.get("source") in {"user", "legacy"}
            same = canonical_json(current) == canonical_json(proposed)
            item_evidence = evidence[path]
            if protected and not same and path not in overrides:
                changes[step]["conflicts"].append(
                    {
                        "path": path,
                        "current": current,
                        "proposed": proposed,
                        "evidence": item_evidence["evidence"],
                    }
                )
                continue
            if protected and same:
                continue
            if same and source.get("source") == "brief":
                continue
            change_kind = "added" if not _is_nonempty(current) else "replaced"
            _set_state_path(state, path, proposed)
            current_sources[path] = {
                "source": "brief",
                "analysis_id": analysis_id,
                "brief_revision": brief_revision,
                "evidence": item_evidence["evidence"],
                "basis": item_evidence["basis"],
                **(
                    {"normalization_note": item_evidence["normalization_note"]}
                    if item_evidence.get("normalization_note")
                    else {}
                ),
            }
            if path in overrides:
                touched.discard(path)
            changes[step][change_kind].append(
                {
                    "path": path,
                    "current": current,
                    "proposed": proposed,
                    "evidence": item_evidence["evidence"],
                    "override": path in overrides,
                }
            )
        state["user_touched_paths"] = sorted(touched)
    return states, changes


def _state_path_value(state: dict[str, Any], path: str) -> Any:
    step, relative = path.split(".", 1)
    if path == "background.location_query":
        return state["auxiliary"].get("location_query")
    assert step == state["step_type"]
    return _nested_value(state["draft"], relative)


def _set_state_path(state: dict[str, Any], path: str, value: Any) -> None:
    _, relative = path.split(".", 1)
    if path == "background.location_query":
        state["auxiliary"]["location_query"] = value
        return
    _set_nested(state["draft"], relative, value)


def _delete_state_path(state: dict[str, Any], path: str) -> None:
    _, relative = path.split(".", 1)
    if path == "background.location_query":
        state["auxiliary"].pop("location_query", None)
        return
    _delete_nested(state["draft"], relative)


def _set_nested(value: dict[str, Any], path: str, item: Any) -> None:
    parts = path.split(".")
    current = value
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            child = {}
            current[part] = child
        current = child
    current[parts[-1]] = deepcopy(item)


def _delete_nested(value: dict[str, Any], path: str) -> None:
    parts = path.split(".")
    current = value
    parents: list[tuple[dict[str, Any], str]] = []
    for part in parts[:-1]:
        child = current.get(part)
        if not isinstance(child, dict):
            return
        parents.append((current, part))
        current = child
    current.pop(parts[-1], None)
    for parent, key in reversed(parents):
        child = parent.get(key)
        if isinstance(child, dict) and not child:
            parent.pop(key, None)


def _flatten_prefill(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in value.items():
            child = f"{prefix}.{key}" if prefix else key
            result.update(_flatten_prefill(item, child))
        return result
    if not _is_nonempty(value):
        return {}
    return {prefix: value}


def _prune_prefill(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: pruned
            for key, item in value.items()
            if _is_nonempty(pruned := _prune_prefill(item))
        }
    if isinstance(value, list):
        return value if value else None
    return value if value not in (None, "") else None


def _is_nonempty(value: Any) -> bool:
    return value not in (None, "", [], {})


def _missing_fields(
    step: str, draft: dict[str, Any], auxiliary: dict[str, Any]
) -> list[str]:
    missing: list[str] = []
    if step == "background":
        mode = draft.get("location_mode")
        if not mode:
            missing.append("background.location_mode")
        elif mode == "exact_location" and not draft.get("location"):
            missing.append("background.location")
        elif mode == "terrain_template" and not (
            draft.get("terrain_types") or draft.get("custom_terrain_types")
        ):
            missing.append("background.terrain_types")
        if not draft.get("season"):
            missing.append("background.season")
        if not draft.get("operation_context"):
            missing.append("background.operation_context")
        if draft.get("weather_mode") == "manual" and not draft.get("weather"):
            missing.append("background.weather")
        if auxiliary.get("location_query") and not draft.get("location"):
            if "background.location" not in missing:
                missing.append("background.location")
    elif step == "formation":
        if not draft.get("scenario_scale"):
            missing.append("formation.scenario_scale")
        for side in ("red", "blue"):
            value = draft.get(side) or {}
            if not value.get("branches"):
                missing.append(f"formation.{side}.branches")
            if not value.get("echelon"):
                missing.append(f"formation.{side}.echelon")
    else:
        for side in ("red", "blue"):
            objective = draft.get(f"{side}_objective") or {}
            if not (objective.get("selected") or objective.get("custom")):
                missing.append(f"task.{side}_objective")
        tactic_keys = (
            "campaign_tactics",
            "tactical_tactics",
            "red_campaign_tactics",
            "blue_campaign_tactics",
            "red_tactical_tactics",
            "blue_tactical_tactics",
        )
        if not any(
            (draft.get(key) or {}).get("selected")
            or (draft.get(key) or {}).get("custom")
            for key in tactic_keys
        ):
            missing.append("task.tactics")
    return missing


def _validate_option_values(
    fields: Mapping[str, Any], options: Mapping[str, Any]
) -> None:
    terrain = {
        item.get("value") if isinstance(item, dict) else item
        for item in options.get("terrain_types", [])
    }
    scalar_options = {
        "background.season": set(options.get("seasons", [])),
        "background.operation_context": set(options.get("operation_contexts", [])),
        "formation.scenario_scale": set(options.get("scenario_scales", [])),
        "formation.red.echelon": set(options.get("echelons", [])),
        "formation.blue.echelon": set(options.get("echelons", [])),
    }
    for path, allowed in scalar_options.items():
        if path in fields and fields[path] not in allowed:
            raise ValueError(f"analysis value is not an allowed option: {path}")
    if "background.terrain_types" in fields and any(
        item not in terrain for item in fields["background.terrain_types"]
    ):
        raise ValueError("analysis contains an unknown built-in terrain type")
    if "background.custom_terrain_types" in fields and any(
        item in terrain for item in fields["background.custom_terrain_types"]
    ):
        raise ValueError("built-in terrain values must use terrain_types")
    for side in ("red", "blue"):
        branches_path = f"formation.{side}.branches"
        allowed_branches = set(
            options.get(f"{side}_branches") or options.get("branches", [])
        )
        if branches_path in fields and any(
            item not in allowed_branches for item in fields[branches_path]
        ):
            raise ValueError(f"analysis contains an invalid {side} branch")
        weapons_path = f"formation.{side}.weapons"
        allowed_weapons = {
            item
            for category in options.get(f"{side}_weapon_categories", [])
            for item in category.get("elements", [])
        }
        if weapons_path in fields and any(
            item not in allowed_weapons for item in fields[weapons_path]
        ):
            raise ValueError(f"analysis contains an invalid {side} built-in weapon")
        custom_weapons_path = f"formation.{side}.custom_weapons"
        if custom_weapons_path in fields and any(
            item in allowed_weapons for item in fields[custom_weapons_path]
        ):
            raise ValueError(f"built-in {side} weapons must use weapons")


def _analysis_options(options: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: options.get(key, [])
        for key in (
            "terrain_types",
            "seasons",
            "operation_contexts",
            "scenario_scales",
            "red_branches",
            "blue_branches",
            "echelons",
            "red_weapon_categories",
            "blue_weapon_categories",
        )
    }


def _message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
        return "".join(parts)
    return str(content)


def _fingerprint(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _public_brief(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    result = {
        key: value.get(key)
        for key in (
            "scenario_id",
            "text",
            "revision",
            "status",
            "started_with_brief",
            "last_successful_analysis_id",
            "last_applied_analysis_id",
            "created_at",
            "updated_at",
        )
    }
    result["started_with_brief"] = bool(result["started_with_brief"])
    return result


def _public_analysis(value: dict[str, Any] | None) -> dict[str, Any] | None:
    if value is None:
        return None
    return {
        key: value.get(key)
        for key in (
            "analysis_id",
            "request_id",
            "brief_revision",
            "status",
            "result",
            "error_code",
            "error_message",
            "started_at",
            "finished_at",
            "apply_receipt",
        )
    }


def _analysis_error_status(code: str) -> int:
    if code in {"BRIEF_ANALYSIS_UNAVAILABLE"}:
        return 503
    if code in {"BRIEF_ANALYSIS_TIMEOUT"}:
        return 504
    if code in {"BRIEF_VERSION_CONFLICT", "REQUEST_ID_CONFLICT"}:
        return 409
    return 502
