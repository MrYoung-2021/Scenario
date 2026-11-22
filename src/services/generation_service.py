from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
import json
import logging
from time import perf_counter
from typing import Any, Protocol

from pydantic import ValidationError

from repositories.mission_brief_repository import (
    MissionBriefRepositoryError,
    canonical_json,
)
from repositories.scenario_repository import ScenarioRepository
from schemas.scenario import GenerationMode, GenerationRequest, StepStatus, StepType
from services.citation_service import CitationStream
from services.scenario_service import (
    INPUT_MODELS,
    PREREQUISITES,
    ScenarioService,
    ScenarioServiceError,
    brief_repository_error,
    normalize_step_input,
    validation_errors,
)
from utils.logger import bind_log_context, get_logger, log_event


logger = get_logger(__name__)

GENERATION_PROGRESS = {
    StepType.BACKGROUND: "正在生成背景与环境",
    StepType.FORMATION: "正在生成兵力编成",
    StepType.TASK: "正在生成战法与任务",
    StepType.FINAL: "正在生成完整定稿",
}


class ScenarioGenerator(Protocol):
    def stream(
        self,
        step: StepType,
        mode: GenerationMode,
        input_data: dict[str, Any],
        confirmed_context: dict[str, Any],
        current_output: str | None = None,
        revision_instruction: str | None = None,
        current_sources: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[str | dict[str, Any]]: ...


@dataclass(frozen=True)
class PreparedGeneration:
    scenario_id: str
    step: StepType
    request: GenerationRequest
    input_data: dict[str, Any]
    confirmed_context: dict[str, Any]
    current_output: str | None = None
    replay_run: dict[str, Any] | None = None
    current_sources: list[dict[str, Any]] = field(default_factory=list)


class GenerationService:
    def __init__(
        self,
        repository: ScenarioRepository,
        scenario_service: ScenarioService,
        generator: ScenarioGenerator,
    ):
        self.repository = repository
        self.scenario_service = scenario_service
        self.generator = generator

    async def prepare(
        self,
        scenario_id: str,
        step: StepType,
        request: GenerationRequest,
    ) -> PreparedGeneration:
        scenario = await self.scenario_service.get(scenario_id)
        existing = await self.repository.get_generation_run(request.request_id)
        if existing is not None:
            if existing["scenario_id"] != scenario_id or existing["step_type"] != step:
                raise ScenarioServiceError(
                    "REQUEST_ID_CONFLICT",
                    "request_id already belongs to another generation request",
                    409,
                )
            stored_payload = existing.get("request_payload_json")
            current_payload = canonical_json(request.model_dump(mode="json"))
            if (
                stored_payload is not None
                and canonical_json(json.loads(stored_payload)) != current_payload
            ):
                raise ScenarioServiceError(
                    "REQUEST_ID_CONFLICT",
                    "request_id was reused with a different request payload",
                    409,
                )
            if existing["status"] == "running":
                raise ScenarioServiceError(
                    "GENERATION_IN_PROGRESS",
                    "This generation request is still running",
                    409,
                    request_id=request.request_id,
                )
            return PreparedGeneration(
                scenario_id,
                step,
                request,
                {},
                {},
                replay_run=existing,
            )

        await self.scenario_service.validate_prerequisites(scenario_id, step)
        protected_steps = PREREQUISITES[step]
        if step != StepType.FINAL:
            protected_steps = (*protected_steps, step)
        dirty_steps = await self.repository.get_uncommitted_draft_steps(
            scenario_id, protected_steps
        )
        if dirty_steps:
            raise ScenarioServiceError(
                "UNCOMMITTED_DRAFT",
                "存在未正式保存的步骤草稿",
                409,
                steps=dirty_steps,
            )
        step_record = next(item for item in scenario["steps"] if item["step_type"] == step)
        if step != StepType.FINAL and not step_record["input"]:
            raise ScenarioServiceError(
                "STEP_INPUT_REQUIRED",
                "Step input must be saved before generation",
                409,
                step=step,
            )
        if step_record["status"] == StepStatus.GENERATING:
            raise ScenarioServiceError(
                "GENERATION_IN_PROGRESS",
                "Another generation request is already running for this step",
                409,
                step=step,
            )
        for protected_step in protected_steps:
            protected_record = next(
                item
                for item in scenario["steps"]
                if item["step_type"] == protected_step
            )
            try:
                validated_input = INPUT_MODELS[protected_step].model_validate(
                    normalize_step_input(protected_step, protected_record["input"])
                )
            except ValidationError as exc:
                raise ScenarioServiceError(
                    "INVALID_STEP_INPUT",
                    "步骤正式输入不完整，不能开始生成",
                    422,
                    step=protected_step,
                    errors=validation_errors(exc),
                ) from exc
            if protected_step == step:
                step_record = {
                    **step_record,
                    "input": validated_input.model_dump(mode="json"),
                }
        if request.mode == GenerationMode.GENERATE and step_record["current_version"] is not None:
            raise ScenarioServiceError(
                "GENERATION_MODE_CONFLICT",
                "Use regenerate when a successful version already exists",
                409,
            )
        if request.mode == GenerationMode.REGENERATE and step_record["current_version"] is None:
            raise ScenarioServiceError(
                "GENERATION_MODE_CONFLICT",
                "Regenerate requires an existing successful version",
                409,
            )

        current_output = None
        current_sources = []
        if request.mode == GenerationMode.REVISE:
            if request.base_version != step_record["current_version"]:
                raise ScenarioServiceError(
                    "VERSION_CONFLICT",
                    "The base version is no longer current",
                    409,
                    version=request.base_version,
                )
            version = await self.repository.get_version(
                scenario_id,
                step,
                request.base_version,
            )
            if version is None:
                raise ScenarioServiceError(
                    "VERSION_NOT_FOUND",
                    "The base version does not exist",
                    404,
                )
            current_output = version["output_text"]
            current_sources = version["sources"]

        prerequisites = PREREQUISITES[step]
        confirmed_context = await self.repository.get_confirmed_context(
            scenario_id,
            prerequisites,
        )
        if len(confirmed_context) != len(prerequisites):
            raise ScenarioServiceError(
                "CONFIRMED_CONTEXT_MISSING",
                "Confirmed prerequisite snapshot is incomplete",
                409,
            )
        relevant_steps = set(protected_steps) | {step}
        expected_state = {
            str(item["step_type"]): {
                "status": item["status"],
                "current_version": item["current_version"],
                "confirmed_version": item["confirmed_version"],
                "input": (
                    step_record["input"]
                    if item["step_type"] == step
                    else item["input"]
                ),
            }
            for item in scenario["steps"]
            if StepType(item["step_type"]) in relevant_steps
        }
        try:
            _, started = await self.repository.begin_generation(
                scenario_id,
                step,
                request.request_id,
                request.model_dump(mode="json"),
                getattr(self.generator, "model_name", None),
                protected_steps,
                expected_state,
            )
        except MissionBriefRepositoryError as exc:
            raise brief_repository_error(exc) from exc
        except RuntimeError as exc:
            raise ScenarioServiceError(
                "GENERATION_IN_PROGRESS",
                "Another generation request is already running for this step",
                409,
                step=step,
            ) from exc
        if not started:
            raise ScenarioServiceError(
                "REQUEST_ID_CONFLICT",
                "request_id was accepted concurrently",
                409,
            )
        return PreparedGeneration(
            scenario_id,
            step,
            request,
            step_record["input"],
            confirmed_context,
            current_output=current_output,
            current_sources=current_sources,
        )

    async def stream_events(
        self,
        prepared: PreparedGeneration,
    ) -> AsyncIterator[dict[str, Any]]:
        replay = prepared.replay_run
        if replay is not None:
            if replay["status"] == "completed":
                version = await self.repository.get_version(
                    prepared.scenario_id, prepared.step, replay["result_version"],
                )
                yield {
                    "type": "done",
                    "version": replay["result_version"],
                    "status": StepStatus.GENERATED,
                    "replayed": True,
                    "sources": version["sources"] if version else [],
                }
            else:
                yield {
                    "type": "error",
                    "code": replay["error_code"] or "GENERATION_FAILED",
                    "message": replay["error_message"] or "生成失败，请稍后重试",
                    "replayed": True,
                }
            return

        request_id = prepared.request.request_id
        started_at = perf_counter()
        with bind_log_context(
            request_id=request_id,
            scenario_id=prepared.scenario_id,
            step=str(prepared.step),
        ):
            try:
                yield {
                    "type": "progress",
                    "stage": "retrieval",
                    "message": "正在准备前置条件和知识检索",
                }
                yield {
                    "type": "progress",
                    "stage": "generation",
                    "message": GENERATION_PROGRESS[prepared.step],
                }
                chunks: list[str] = []
                citations = CitationStream()
                async for chunk in self.generator.stream(
                    prepared.step,
                    prepared.request.mode,
                    prepared.input_data,
                    prepared.confirmed_context,
                    prepared.current_output,
                    prepared.request.revision_instruction,
                    current_sources=prepared.current_sources,
                ):
                    if isinstance(chunk, dict):
                        source = chunk.get("source")
                        if not isinstance(source, dict):
                            raise TypeError("Agent source events must contain a source object")
                        if snapshot := citations.add_source(source):
                            yield {"type": "source", "source": snapshot}
                    elif isinstance(chunk, str) and chunk:
                        if delta := citations.feed(chunk):
                            chunks.append(delta)
                            yield {"type": "content", "delta": delta}
                    elif not isinstance(chunk, str):
                        raise TypeError("Agent stream chunks must be strings or source events")
                if delta := citations.feed("", final=True):
                    chunks.append(delta)
                    yield {"type": "content", "delta": delta}
                output_text = "".join(chunks).strip()
                if not output_text:
                    raise RuntimeError("Agent returned empty content")
                version = await self.repository.complete_generation(
                    request_id,
                    output_text,
                    prepared.confirmed_context,
                    citations.sources,
                    prepared.request.mode,
                    prepared.request.revision_instruction,
                )
                log_event(
                    logger,
                    logging.INFO,
                    "generation_completed",
                    scenario_id=prepared.scenario_id,
                    step=prepared.step,
                    request_id=request_id,
                    duration_ms=round((perf_counter() - started_at) * 1000),
                )
                yield {
                    "type": "done",
                    "version": version,
                    "status": StepStatus.GENERATED,
                    "sources": citations.sources,
                }
            except asyncio.CancelledError:
                log_event(
                    logger,
                    logging.WARNING,
                    "generation_cancelled",
                    scenario_id=prepared.scenario_id,
                    step=prepared.step,
                    request_id=request_id,
                    duration_ms=round((perf_counter() - started_at) * 1000),
                )
                await self.repository.fail_generation(
                    request_id,
                    "GENERATION_CANCELLED",
                    "生成已中断",
                )
                raise
            except Exception:
                log_event(
                    logger,
                    logging.ERROR,
                    "generation_failed",
                    exc_info=True,
                    scenario_id=prepared.scenario_id,
                    step=prepared.step,
                    request_id=request_id,
                    duration_ms=round((perf_counter() - started_at) * 1000),
                )
                await self.repository.fail_generation(
                    request_id,
                    "GENERATION_FAILED",
                    "生成失败，请稍后重试",
                )
                yield {
                    "type": "error",
                    "code": "GENERATION_FAILED",
                    "message": "生成失败，请稍后重试",
                }


async def encode_ndjson(
    events: AsyncIterator[dict[str, Any]],
) -> AsyncIterator[str]:
    async for event in events:
        yield json.dumps(event, ensure_ascii=False) + "\n"
