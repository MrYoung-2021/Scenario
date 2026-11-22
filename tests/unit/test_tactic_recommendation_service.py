import pytest

from schemas.retrieval import RetrievedItem, RetrievalResult
from services.tactic_recommendation_service import TacticRecommendationService


class ScenarioService:
    async def get(self, scenario_id):
        return {
            "id": scenario_id,
            "steps": [
                {
                    "step_type": "background",
                    "status": "confirmed",
                    "current_output": "山地夏季",
                },
                {
                    "step_type": "formation",
                    "status": "confirmed",
                    "current_output": "双方旅级编成",
                },
                {"step_type": "task", "status": "draft", "input": {}},
                {"step_type": "final", "status": "empty"},
            ],
        }


class Retriever:
    def __init__(self):
        self.requests = []

    async def retrieve(self, request):
        self.requests.append(request)
        return RetrievalResult(
            items=[
                RetrievedItem(
                    content=f"{request.side} task doctrine",
                    backend="standard",
                    category="task",
                    score=0.91,
                    source=f"{request.side}_task",
                    source_id=f"task-{request.side}",
                    verified=True,
                )
            ]
        )


async def summarizer(context, red_result, blue_result):
    assert red_result.items[0].source == "red_task"
    assert blue_result.items[0].source == "blue_task"
    return {
        "red_objectives": [{"name": "夺控通道", "content": "控制山地交通要点。"}],
        "blue_objectives": [{"name": "固守要点", "content": "依托既设阵地迟滞对方。"}],
        "campaign_tactics": [{"name": "纵深分割", "content": "分阶段割裂对方部署。"}],
        "tactical_tactics": [{"name": "要点伏击", "content": "在狭窄通道设置伏击。"}],
    }


@pytest.mark.asyncio
async def test_recommendations_use_red_and_blue_task_retrieval_and_cache() -> None:
    retriever = Retriever()
    service = TacticRecommendationService(
        ScenarioService(), retriever, summarizer=summarizer
    )

    first = await service.recommend("scenario-1")
    second = await service.recommend("scenario-1")

    assert [(request.category, request.side) for request in retriever.requests] == [
        ("task", "red"),
        ("task", "blue"),
    ]
    assert first.red_objectives[0].label == "夺控通道"
    assert first.red_objectives[0].content == "控制山地交通要点。"
    assert first.red_objectives[0].source == "red_task · AI提炼"
    assert first.red_objectives[0].verified is True
    assert second.cache_hit is True


@pytest.mark.asyncio
async def test_recommendations_dispatch_direct_tactics_and_objectives() -> None:
    class Dispatcher:
        def __init__(self):
            self.jobs = []

        def dispatch(self, job):
            self.jobs.append(job)
            return True

    dispatcher = Dispatcher()
    service = TacticRecommendationService(
        ScenarioService(), retriever=Retriever(), summarizer=summarizer,
        deposition_dispatcher=dispatcher,
    )

    await service.recommend("scenario-1")

    assert [(job.category, job.side, job.mode) for job in dispatcher.jobs] == [
        ("tactics_campaign", "all", "direct"),
        ("tactics_tactical", "all", "direct"),
        ("task", "red", "direct"),
        ("task", "blue", "direct"),
    ]
    assert dispatcher.jobs[0].title == "纵深分割"
    assert dispatcher.jobs[2].scope == "objective_recommendation"
