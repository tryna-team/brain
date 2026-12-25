from pydantic import Field

from app.schemas.recommendation.knowledge import (
    KnowledgeModel, ActivityChoice, ActionChoice, ConditionCode,
)


class ExistingCandidateOutput(KnowledgeModel):
    title: str = Field(min_length=1)
    candidateKey: str = Field(min_length=1)


class NewRecommendationOutput(KnowledgeModel):
    title: str = Field(min_length=1)
    offsetDays: int = Field(ge=0)
    activity: ActivityChoice
    action: ActionChoice
    conditionCode: ConditionCode


class StructuredRecommendationOutput(KnowledgeModel):
    message: str | None
    items: list[ExistingCandidateOutput | NewRecommendationOutput] = Field(max_length=4)


def generation_schema(*, activity_ids=(), candidates=None):
    schema = StructuredRecommendationOutput.model_json_schema()

    # 요청에 없는 참조는 생성 단계에서 차단한다. 신규 개념의 ID는 null이다.
    definitions = schema['$defs']
    candidates = candidates or {}
    for model, field, ids in (
        ('ActivityChoice', 'activity_id', activity_ids),
        ('ActionChoice', 'action_id', sorted({row.action_id for row in candidates.values()})),
    ):
        nullable = {'type': 'null'}
        definitions[model]['properties'][field] = (
            {'anyOf': [{'type': 'string', 'enum': list(ids)}, nullable]} if ids else nullable
        )
    if candidates:
        definitions['ExistingCandidateOutput']['properties']['candidateKey']['enum'] = list(candidates)
    else:
        schema['properties']['items']['items'] = {'$ref': '#/$defs/NewRecommendationOutput'}
        del definitions['ExistingCandidateOutput']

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
