import pytest
from pydantic import ValidationError

from schemas.mission_brief import BackgroundDraft
from schemas.scenario import BackgroundInput, TaskInput


def test_exact_location_requires_selected_result() -> None:
    with pytest.raises(ValidationError, match="selected location"):
        BackgroundInput.model_validate(
            {
                "location_mode": "exact_location",
                "season": "summer",
                "operation_context": "exercise",
            }
        )


def test_new_task_contract_requires_objectives_and_tactic() -> None:
    with pytest.raises(ValidationError):
        TaskInput.model_validate({
            "red_objective": {"selected": [], "custom": ""},
            "blue_objective": {"selected": ["目标"], "custom": ""},
            "campaign_tactics": {"selected": [], "custom": []},
            "tactical_tactics": {"selected": [], "custom": []},
        })


def test_partial_background_draft_does_not_relax_formal_input() -> None:
    draft = BackgroundDraft.model_validate({"season": "冬"})
    assert draft.season == "冬"

    with pytest.raises(ValidationError):
        BackgroundInput.model_validate({"season": "冬"})
