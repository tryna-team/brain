from typing import Literal
from pydantic_core import PydanticCustomError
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
    condition_code: Literal['MEETING_PLACE_UNCONFIRMED', 'MEETING_TIME_UNCONFIRMED', 'PROJECT_PROGRESS_REVIEW'] | None = None


class ItemKnowledge(KnowledgeModel):
    model_config = ConfigDict(extra='forbid', strict=True, str_strip_whitespace=True,
        json_schema_extra={'oneOf': [
            {'required': ['candidateKey'], 'properties': {
                'candidateKey': {'type': 'string', 'minLength': 1},
                'activity': {'type': 'null'}, 'action': {'type': 'null'},
                'proposal': {'type': 'null'}}},
            {'required': ['activity', 'action', 'offsetDays'], 'properties': {
                'candidateKey': {'type': 'null'}, 'activity': {'type': 'object'},
                'action': {'type': 'object'}, 'offsetDays': {'type': 'integer', 'minimum': 0}}},
        ]})
    offsetDays: int | None = Field(default=None, ge=0)
    candidateKey: str | None = Field(default=None, min_length=1)
    activity: ActivityChoice | None = None
    action: ActionChoice | None = None
    proposal: RuleProposal | None = None

    @model_validator(mode='before')
    @classmethod
    def discard_redundant_candidate_fields(cls, value):
        if isinstance(value, dict) and isinstance(value.get('candidateKey'), str) and value['candidateKey'].strip():
            if value.get('proposal') is not None:
                raise PydanticCustomError('knowledge_mixed_selection', 'Candidate selection cannot include a proposal.')
            # These objects are never used to update or identify an existing candidate.
            return {**value, 'activity': None, 'action': None, 'offsetDays': None}
        return value

    @model_validator(mode='after')
    def selection_mode(self):
        if self.candidateKey is not None:
            if any(value is not None for value in (self.activity, self.action, self.proposal)):
                raise PydanticCustomError('knowledge_mixed_selection', 'Candidate selection cannot include new knowledge.')
        elif self.activity is None or self.action is None or self.offsetDays is None:
            raise PydanticCustomError('knowledge_missing_new_fields', 'New recommendations require activity, action and offsetDays.')
        return self


class LLMRecommendationItem(ItemKnowledge):
    title: str = Field(min_length=1)


class LLMRecommendationOutput(KnowledgeModel):
    """Complete generation contract; runtime validation remains staged."""
    message: str | None
    items: list[LLMRecommendationItem] = Field(max_length=4)
