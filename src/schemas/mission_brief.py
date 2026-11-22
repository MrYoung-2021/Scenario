from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from schemas.location import LocationProfile, LocationResult
from schemas.scenario import TaskRecommendationSnapshots, _unique_text


EDITABLE_STEPS = ("background", "formation", "task")


class MissionBriefStatus(StrEnum):
    EDITING = "editing"
    SKIPPED = "skipped"


class EvidenceBasis(StrEnum):
    EXPLICIT = "explicit"
    NORMALIZED = "normalized"


class MissionBriefUpdate(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    text: str = Field(default="", max_length=2000)
    base_revision: int = Field(ge=0)
    status: MissionBriefStatus

    @model_validator(mode="after")
    def require_editing_text(self) -> "MissionBriefUpdate":
        if self.status == MissionBriefStatus.EDITING and not self.text:
            raise ValueError("mission brief text is required while editing")
        return self


class MissionBriefAnalyzeRequest(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    request_id: str = Field(min_length=1, max_length=100)
    brief_revision: int = Field(ge=1)


class WeatherDraft(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    temperature: str | None = Field(default=None, max_length=100)
    precipitation: str | None = Field(default=None, max_length=100)
    wind: str | None = Field(default=None, max_length=100)
    visibility: str | None = Field(default=None, max_length=100)
    special: str | None = Field(default=None, max_length=200)


class BackgroundDraft(BaseModel):
    """A field-valid background draft without whole-form requirements."""

    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    location_mode: Literal["exact_location", "terrain_template"] | None = None
    location: LocationResult | None = None
    location_profile: LocationProfile | None = None
    location_query: str | None = Field(default=None, max_length=200)
    terrain_types: list[str] | None = Field(default=None, max_length=11)
    custom_terrain_types: list[str] | None = Field(default=None, max_length=10)
    season: str | None = Field(default=None, max_length=30)
    weather_mode: Literal["inferred", "manual"] | None = None
    weather: WeatherDraft | None = None
    time_condition: str | None = Field(default=None, max_length=100)
    operation_context: str | None = Field(default=None, max_length=50)
    custom_requirements: str | None = Field(default=None, max_length=1000)

    @field_validator("terrain_types", "custom_terrain_types")
    @classmethod
    def normalize_terrain_types(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return _unique_text(values, max_item_length=50)


class SideFormationDraft(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    branches: list[str] | None = Field(default=None, max_length=20)
    echelon: str | None = Field(default=None, max_length=100)
    approximate_scale: str | None = Field(default=None, max_length=200)
    weapons: list[str] | None = Field(default=None, max_length=100)
    custom_weapons: list[str] | None = Field(default=None, max_length=50)
    initial_deployment: str | None = Field(default=None, max_length=500)
    reserve_requirements: str | None = Field(default=None, max_length=500)
    support_requirements: str | None = Field(default=None, max_length=500)
    custom_requirements: str | None = Field(default=None, max_length=1000)

    @field_validator("branches", "weapons", "custom_weapons")
    @classmethod
    def normalize_lists(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return _unique_text(values, max_item_length=100)


class FormationDraft(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    scenario_scale: str | None = Field(default=None, max_length=100)
    red: SideFormationDraft | None = None
    blue: SideFormationDraft | None = None


class SelectionDraft(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    selected: list[str] | None = Field(default=None, max_length=30)
    custom: list[str] | None = Field(default=None, max_length=20)

    @field_validator("selected", "custom")
    @classmethod
    def normalize_values(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return _unique_text(values, max_item_length=200)


class ObjectiveDraft(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    selected: list[str] | None = Field(default=None, max_length=20)
    custom: str | None = Field(default=None, max_length=1000)

    @field_validator("selected")
    @classmethod
    def normalize_selected(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return _unique_text(values, max_item_length=500)


class TaskDraft(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    red_objective: ObjectiveDraft | None = None
    blue_objective: ObjectiveDraft | None = None
    campaign_tactics: SelectionDraft | None = None
    tactical_tactics: SelectionDraft | None = None
    red_campaign_tactics: SelectionDraft | None = None
    blue_campaign_tactics: SelectionDraft | None = None
    red_tactical_tactics: SelectionDraft | None = None
    blue_tactical_tactics: SelectionDraft | None = None
    recommendation_snapshots: TaskRecommendationSnapshots | None = None
    trigger_conditions: list[str] | None = Field(default=None, max_length=20)
    termination_conditions: list[str] | None = Field(default=None, max_length=20)
    coordination_focus: list[str] | None = Field(default=None, max_length=20)
    constraints: list[str] | None = Field(default=None, max_length=20)
    custom_requirements: str | None = Field(default=None, max_length=1000)

    @field_validator(
        "trigger_conditions",
        "termination_conditions",
        "coordination_focus",
        "constraints",
    )
    @classmethod
    def normalize_conditions(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        return _unique_text(values, max_item_length=300)


class BriefPrefill(BaseModel):
    model_config = {"extra": "forbid"}

    background: BackgroundDraft = Field(default_factory=BackgroundDraft)
    formation: FormationDraft = Field(default_factory=FormationDraft)
    task: TaskDraft = Field(default_factory=TaskDraft)


class FieldEvidence(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    path: str = Field(min_length=1, max_length=160)
    value: Any
    evidence: str = Field(min_length=1, max_length=2000)
    basis: EvidenceBasis
    normalization_note: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def require_normalization_note(self) -> "FieldEvidence":
        if self.basis == EvidenceBasis.NORMALIZED and not self.normalization_note:
            raise ValueError("normalized evidence requires normalization_note")
        return self


class AnalysisIssue(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    evidence: str = Field(min_length=1, max_length=2000)
    paths: list[str] = Field(default_factory=list, max_length=10)
    question: str = Field(min_length=1, max_length=500)

    @field_validator("paths")
    @classmethod
    def normalize_paths(cls, values: list[str]) -> list[str]:
        return _unique_text(values, max_item_length=160)


class BriefAnalysisPayload(BaseModel):
    model_config = {"extra": "forbid"}

    prefill: BriefPrefill = Field(default_factory=BriefPrefill)
    field_evidence: list[FieldEvidence] = Field(default_factory=list, max_length=100)
    issues: list[AnalysisIssue] = Field(default_factory=list, max_length=30)
    unmapped_fragments: list[str] = Field(default_factory=list, max_length=30)

    @field_validator("unmapped_fragments")
    @classmethod
    def normalize_unmapped(cls, values: list[str]) -> list[str]:
        return _unique_text(values, max_item_length=2000)


class BriefAnalysisResult(BriefAnalysisPayload):
    analysis_id: str = Field(min_length=1, max_length=100)
    brief_revision: int = Field(ge=1)


class DraftUpdate(BaseModel):
    model_config = {"extra": "forbid"}

    input: dict[str, Any]
    base_revision: int = Field(ge=0)
    touched_paths: list[str] = Field(default_factory=list, max_length=200)

    @field_validator("touched_paths")
    @classmethod
    def normalize_paths(cls, values: list[str]) -> list[str]:
        return _unique_text(values, max_item_length=160)


class ApplyPrefillRequest(BaseModel):
    model_config = {"extra": "forbid", "str_strip_whitespace": True}

    analysis_id: str = Field(min_length=1, max_length=100)
    brief_revision: int = Field(ge=1)
    base_draft_revisions: dict[Literal["background", "formation", "task"], int]
    request_id: str = Field(min_length=1, max_length=100)
    override_paths: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("base_draft_revisions")
    @classmethod
    def validate_draft_revisions(
        cls, values: dict[str, int]
    ) -> dict[str, int]:
        if set(values) != set(EDITABLE_STEPS):
            raise ValueError("base_draft_revisions must contain all editable steps")
        if any(value < 0 for value in values.values()):
            raise ValueError("draft revisions must be non-negative")
        return values

    @field_validator("override_paths")
    @classmethod
    def normalize_override_paths(cls, values: list[str]) -> list[str]:
        return _unique_text(values, max_item_length=160)


DRAFT_MODELS = {
    "background": BackgroundDraft,
    "formation": FormationDraft,
    "task": TaskDraft,
}
