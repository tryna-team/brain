"""Provider generation contract, separate from tolerant runtime validation."""
from pydantic import Field

from app.schemas.recommendation.knowledge import (
    KnowledgeModel, ActivityChoice, ActionChoice, RuleProposal,
)


class ExistingCandidateOutput(KnowledgeModel):
    title: str = Field(min_length=1)
    candidateKey: str = Field(min_length=1)


class NewRecommendationOutput(KnowledgeModel):
    title: str = Field(min_length=1)
    offsetDays: int = Field(ge=0)
    activity: ActivityChoice
    action: ActionChoice
    proposal: RuleProposal | None = None


class StructuredRecommendationOutput(KnowledgeModel):
    message: str | None
    items: list[ExistingCandidateOutput | NewRecommendationOutput] = Field(max_length=4)


def generation_schema():
    schema = StructuredRecommendationOutput.model_json_schema()

    def strict_objects(node):
        if isinstance(node, dict):
            node.pop('default', None)
            if node.get('type') == 'object':
                node['additionalProperties'] = False
                node['required'] = list(node.get('properties', {}))
            for value in node.values():
                strict_objects(value)
        elif isinstance(node, list):
            for value in node:
                strict_objects(value)

    strict_objects(schema)
    return schema
