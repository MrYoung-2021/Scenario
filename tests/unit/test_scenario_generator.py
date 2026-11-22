import json
from copy import deepcopy

import pytest

from agents import scenario_generator
from schemas.scenario import GenerationMode, StepType


def block(prompt, name):
    return json.loads(prompt.split(f"<{name}>\n", 1)[1].split(f"\n</{name}>", 1)[0])


@pytest.mark.asyncio
@pytest.mark.parametrize(("step", "agent", "prerequisites"), [
    (StepType.BACKGROUND, "background_agent", []),
    (StepType.FORMATION, "formation_agent", ["background"]),
    (StepType.TASK, "task_agent", ["background", "formation"]),
    (StepType.FINAL, "output_agent", ["background", "formation", "task"]),
])
async def test_generator_preserves_step_prompt_and_confirmed_context(monkeypatch, step, agent, prerequisites):
    calls = []

    async def stream(name, messages):
        calls.append((name, messages[0]))
        yield "完整"
        yield "正文"

    monkeypatch.setattr(scenario_generator, "stream_agent_with_sources", stream)
    selections = {"selection": "用户选择", "custom_requirements": "额外要求", "recommendation_snapshots": ["来源"]}
    original = deepcopy(selections)
    context = {key: {"version": 2, "output": key} for key in ("background", "formation", "task")}
    generator = scenario_generator.LangChainScenarioGenerator()
    assert "".join([chunk async for chunk in generator.stream(step, GenerationMode.GENERATE, selections, context)]) == "完整正文"
    name, prompt = calls[0]
    assert name == agent
    assert block(prompt, "CONFIRMED_CONTEXT") == {key: context[key] for key in prerequisites}
    assert block(prompt, "USER_SELECTIONS") == ({} if step == StepType.FINAL else {"selection": "用户选择"})
    assert block(prompt, "CUSTOM_REQUIREMENTS") == ("" if step == StepType.FINAL else "额外要求")
    assert selections == original
    if step == StepType.FINAL:
        assert "Do not change confirmed facts" in prompt


@pytest.mark.asyncio
async def test_revision_keeps_current_output_instruction_and_prerequisites(monkeypatch):
    calls = []

    async def stream(name, messages):
        calls.append((name, messages[0]))
        yield "修订正文"

    monkeypatch.setattr(scenario_generator, "stream_agent_with_sources", stream)
    context = {"background": {"version": 1, "output": "已确认背景"}}
    generator = scenario_generator.LangChainScenarioGenerator()
    result = [chunk async for chunk in generator.stream(
        StepType.FORMATION, GenerationMode.REVISE, {"unused": "input"}, context,
        current_output="已有正文", revision_instruction="补充说明",
    )]
    assert result == ["修订正文"]
    name, prompt = calls[0]
    assert name == "revise_agent"
    assert block(prompt, "USER_SELECTIONS") == {}
    assert block(prompt, "CONFIRMED_CONTEXT") == context
    assert "已有正文" in prompt and "补充说明" in prompt
    assert "Never rewrite confirmed prerequisite content" in prompt
