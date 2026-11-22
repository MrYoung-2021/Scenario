"""四步工作流的模型适配；版本、确认和并发规则由服务层负责。"""

import json
from collections.abc import AsyncIterator
from copy import deepcopy
from typing import Any

from agents.runtime import stream_agent_with_sources
from schemas.scenario import GenerationMode, StepType
from services.citation_service import restore_citation_markers, valid_source
from utils.config_handler import models_conf
from utils.prompt_loader import load_prompt


_STEP_AGENTS = {
    StepType.BACKGROUND: "background_agent",
    StepType.FORMATION: "formation_agent",
    StepType.TASK: "task_agent",
    StepType.FINAL: "output_agent",
}
_PREREQUISITES = {
    StepType.BACKGROUND: (),
    StepType.FORMATION: ("background",),
    StepType.TASK: ("background", "formation"),
    StepType.FINAL: ("background", "formation", "task"),
}


def _structured_prompt(
    selections: dict[str, Any],
    confirmed_context: dict[str, Any],
    extra: str | None = None,
) -> str:
    selections = dict(selections)
    custom_requirements = selections.pop("custom_requirements", "")
    selections.pop("recommendation_snapshots", None)
    blocks = (
        ("USER_SELECTIONS", selections),
        ("CUSTOM_REQUIREMENTS", custom_requirements),
        ("CONFIRMED_CONTEXT", confirmed_context),
        ("RETRIEVED_KNOWLEDGE", "Use the bound knowledge tools and preserve their source scope."),
    )
    prompt = "\n\n".join(
        f"<{name}>\n{json.dumps(value, ensure_ascii=False, indent=2)}\n</{name}>"
        for name, value in blocks
    )
    if extra:
        prompt = f"{prompt}\n\n<STEP_INSTRUCTION>\n{extra}\n</STEP_INSTRUCTION>"
    return prompt


class LangChainScenarioGenerator:
    @property
    def model_name(self) -> str:
        return models_conf["chat_model"]["model_name"]

    async def stream(
        self,
        step: StepType,
        mode: GenerationMode,
        input_data: dict[str, Any],
        confirmed_context: dict[str, Any],
        current_output: str | None = None,
        revision_instruction: str | None = None,
        current_sources: list[dict[str, Any]] | None = None,
    ) -> AsyncIterator[str | dict[str, Any]]:
        confirmed_context = deepcopy(confirmed_context)
        for snapshot in confirmed_context.values():
            snapshot["output"] = restore_citation_markers(
                snapshot.get("output", ""), snapshot.get("sources", []),
            )
        current_sources = current_sources or []
        instruction = None
        if mode == GenerationMode.REVISE:
            assert current_output is not None and revision_instruction is not None
            agent_name = "revise_agent"
            selections = {}
            context = confirmed_context
            instruction = (
                f"Revise only the '{step}' step.\n"
                f"REVISION_INSTRUCTION:\n{revision_instruction}\n\n"
                f"CURRENT_STEP_OUTPUT:\n{restore_citation_markers(current_output, current_sources)}\n\n"
                f"CURRENT_SOURCES:\n{json.dumps(current_sources, ensure_ascii=False)}\n\n"
                "Return the complete revised content for this step only. "
                "Never rewrite confirmed prerequisite content."
            )
        else:
            agent_name = _STEP_AGENTS[step]
            selections = {} if step == StepType.FINAL else input_data
            context = {name: confirmed_context[name] for name in _PREREQUISITES[step]}
            if step == StepType.FINAL:
                instruction = (
                    "Integrate only the confirmed context into the final document. "
                    "Do not change confirmed facts or silently fill conflicts."
                )
        prompt = _structured_prompt(selections, context, instruction)
        prompt = f"{prompt}\n\n{load_prompt('citation')}"
        inherited = [source for snapshot in context.values() for source in snapshot.get("sources", [])]
        if mode == GenerationMode.REVISE:
            inherited.extend(current_sources)
        for value in inherited:
            if source := valid_source(value):
                yield {"source": source}
        async for chunk in stream_agent_with_sources(agent_name, [prompt]):
            yield chunk
