from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class KnowledgeModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True)


class ActivityChoice(KnowledgeModel):
    activity_id: str | None = None
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=500)


class ActionChoice(KnowledgeModel):
    action_id: str | None = None
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(min_length=1, max_length=500)


class RuleProposal(KnowledgeModel):
    name: str = Field(min_length=1, max_length=120)
    timing_rule: Literal['BEFORE_EVENT'] = 'BEFORE_EVENT'
    offset_days: int = Field(ge=0, le=365)
    condition_code: Literal['MEETING_PLACE_UNCONFIRMED', 'MEETING_TIME_UNCONFIRMED', 'PROJECT_PROGRESS_REVIEW'] | None = None


class ItemKnowledge(KnowledgeModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True,
        json_schema_extra={'oneOf': [
            {'required': ['candidateKey'], 'properties': {
                'candidateKey': {'type': 'string', 'minLength': 1},
                'activity': {'type': 'null'}, 'action': {'type': 'null'},
                'proposal': {'type': 'null'}}},
            {'required': ['activity', 'action'], 'properties': {
                'candidateKey': {'type': 'null'}, 'activity': {'type': 'object'},
                'action': {'type': 'object'}}},
        ]})
    candidateKey: str | None = Field(default=None, min_length=1)
    activity: ActivityChoice | None = None
    action: ActionChoice | None = None
    proposal: RuleProposal | None = None

    @model_validator(mode='after')
    def selection_mode(self):
        if self.candidateKey is not None:
            if any(value is not None for value in (self.activity, self.action, self.proposal)):
                raise ValueError('Candidate selection cannot include new knowledge.')
        elif self.activity is None or self.action is None:
            raise ValueError('New recommendations require activity and action.')
        return self


class LLMRecommendationItem(ItemKnowledge):
    title: str = Field(min_length=1)
    remind: str = Field(min_length=1)


class LLMRecommendationOutput(KnowledgeModel):
    """Complete generation contract; runtime validation remains staged."""
    message: str | None
    items: list[LLMRecommendationItem] = Field(max_length=4)
