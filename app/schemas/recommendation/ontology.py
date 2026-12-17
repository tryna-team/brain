from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class SearchModel(BaseModel):
    model_config = ConfigDict(strict=True, str_strip_whitespace=True, allow_inf_nan=False)


class ActivityCandidate(SearchModel):
    activity_id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str | None = None
    aliases: list[str] = Field(default_factory=list)
    score: float = Field(ge=0, le=1)


class RuleActionCandidate(SearchModel):
    activity_id: str = Field(min_length=1)
    rule_id: str = Field(min_length=1)
    rule_name: str = Field(min_length=1)
    owner_id: str = Field(min_length=1)
    version: int = Field(ge=1)
    source_type: Literal["CURATED", "LLM_PROPOSED", "REVIEWED_LLM"]
    timing_rule: str = Field(min_length=1)
    offset_days: int | None = Field(default=None, ge=0)
    condition_code: str | None = Field(default=None, min_length=1)
    importance: int | None = None
    action_id: str = Field(min_length=1)
    action_name: str = Field(min_length=1)
    description: str | None = None
    message_template: str | None = None
    template_slots: list[str] = Field(default_factory=list)
    condition_status: Literal["NOT_REQUIRED", "UNRESOLVED"] = "NOT_REQUIRED"

    @model_validator(mode="after")
    def mark_unresolved_condition(self):
        self.condition_status = "UNRESOLVED" if self.condition_code else "NOT_REQUIRED"
        return self


class RetrievalResult(SearchModel):
    mapping_status: Literal["MATCHED", "NEEDS_REVIEW", "NO_MATCH", "ERROR"]
    lookup_status: Literal["FOUND", "EMPTY", "SKIPPED", "ERROR"]
    activities: list[ActivityCandidate] = Field(default_factory=list)
    selected_activity_id: str | None = None
    actions: list[RuleActionCandidate] = Field(default_factory=list)
    error_stage: Literal["INPUT", "EMBEDDING", "ACTIVITY_SEARCH", "ACTION_LOOKUP"] | None = None
    error_code: str | None = None
