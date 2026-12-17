import json
from datetime import date, datetime
from unittest.mock import Mock, patch

import pytest

from app.graph.repositories.knowledge_repo import KnowledgeRepo, KnowledgeWriteError
from app.graph.repositories.ontology_repo import OntologyRepo
from app.schemas.recommendation.ontology import ActivityCandidate, RetrievalResult, RuleActionCandidate
from app.schemas.recommendation.v3.recommendation import RecommendationRequest, RawHarnessOutput
from app.services.recommendation.v3.knowledge_service import attach_item_metadata, validate_knowledge
from app.services.recommendation.v3.llm_service import HarnessError, HarnessLLMService
from app.services.recommendation.v3.prompt import build_messages
from app.services.recommendation.v3.result_service import validate_output


@pytest.fixture
def req():
    return RecommendationRequest(requestId='review', ownerId='42', tempEventId='draft', draftRevision=0,
        event={'title': '회의', 'startDate': '2027-02-20'})


@pytest.fixture
def graph():
    return RetrievalResult(mapping_status='MATCHED', lookup_status='FOUND',
        activities=[ActivityCandidate(activity_id='a1', name='회의', score=.9)],
        actions=[RuleActionCandidate(activity_id='a1', action_id='b1', action_name='안건 정리',
            rule_id='r1', rule_name='회의 준비', owner_id='GLOBAL', version=1,
            source_type='CURATED', timing_rule='BEFORE_EVENT', offset_days=7)])


@pytest.mark.parametrize('label,id_property', [('Activity', 'activityId'), ('Action', 'actionId')])
@pytest.mark.parametrize('name', ['Meeting  Prep', 'Ｍｅｅｔｉｎｇ\tPrep', ' meeting\nPREP '])
def test_legacy_names_use_identical_normalization(label, id_property, name):
    tx = Mock()
    tx.run.return_value = [{'id': 'existing', 'status': 'ACTIVE', 'canonical': None, 'name': name}]
    assert KnowledgeRepo.resolve_node(tx, label, id_property,
        {'name': 'Meeting Prep', 'description': 'test'}) == 'existing'
    tx.run.assert_called_once()
    assert 'MERGE' not in tx.run.call_args.args[0]


def test_normalized_legacy_duplicates_are_not_merged():
    tx = Mock()
    tx.run.return_value = [
        {'id': id, 'status': 'ACTIVE', 'canonical': None, 'name': name}
        for id, name in [('a1', 'Meeting  Prep'), ('a2', 'MEETING PREP')]]
    with pytest.raises(KnowledgeWriteError, match='KNOWLEDGE_AMBIGUOUS_DUPLICATE'):
        KnowledgeRepo.resolve_node(tx, 'Activity', 'activityId', {'name': 'meeting prep'})
    tx.run.assert_called_once()


def test_padded_candidate_key_preserves_metadata_and_due_date(req, graph):
    output = RawHarnessOutput(message='회의 준비', items=[
        {'title': '안건 정리', 'offsetDays': 7, 'candidateKey': ' c1 '}])
    retained = []
    _, items, _ = validate_output(output, req.event.start_date, date(2027, 1, 1), retained_indices=retained)
    attach_item_metadata(items, output, graph, retained, req.event)
    assert items[0].source == 'NEO4J'
    assert items[0].activity.activity_id == 'a1'
    assert items[0].due_date == date(2027, 2, 13)


@pytest.mark.parametrize('offset,remind', [(7, 0), (None, 0)])
def test_candidate_invalid_or_missing_offset_rejected(req, graph, offset, remind):
    graph.actions[0].offset_days = offset
    with pytest.raises(ValueError):
        validate_knowledge(graph, [{'title': '준비', 'offsetDays': remind, 'candidateKey': 'c1'}], [0], req.event)


def test_zero_offset_is_valid(req, graph):
    graph.actions[0].offset_days = 0
    assert validate_knowledge(graph, [{'title': '준비', 'offsetDays': 0, 'candidateKey': 'c1'}], [0], req.event) == []


def test_prompt_exposes_action_id_and_offset(req, graph):
    candidate = json.loads(build_messages(req, datetime.fromisoformat('2027-01-01T12:00:00+09:00'), graph)[1]['content'])['retrievedGraph']['candidates'][0]
    assert candidate['action_id'] == 'b1'
    assert candidate['offset_days'] == 7 and candidate['timing_eligible']
    assert 'rule_id' not in candidate


def test_reuse_action_id_for_new_rule(req, graph):
    item = {'title': '준비', 'offsetDays': 1,
        'activity': {'activity_id': 'a1', 'name': '회의', 'description': '회의 활동'},
        'action': {'action_id': 'b1', 'name': '안건 정리', 'description': '안건 준비'},
        'proposal': {'name': '하루 전 준비'}}
    plan = validate_knowledge(graph, [item], [0], req.event)
    assert plan[0]['action']['action_id'] == 'b1'


def test_retrieval_projects_offset(graph):
    repo = OntologyRepo(Mock(), Mock())
    repo._read = Mock(return_value=[graph.actions[0].model_dump()])
    assert repo.find_actions(['a1'], '42')[0].offset_days == 7
    query = repo._read.call_args.args[0]
    assert 'rule.offsetDays AS offset_days' in query
    assert 'timing_rule, offset_days, condition_code' in query


def test_deep_json_remains_structured_error(caplog):
    response = Mock()
    content = '[' * 2000 + '0' + ']' * 2000
    response.json.return_value = {'choices': [{'message': {'content': content}, 'finish_reason': 'stop'}]}
    module = 'app.services.recommendation.v3.llm_service'
    with patch(f'{module}.upstage_key_pool.acquire', return_value='test'), patch(
        f'{module}.requests.post', return_value=response) as post, patch(
        f'{module}.json.loads', side_effect=RecursionError):
        with pytest.raises(HarnessError) as error:
            HarnessLLMService().generate([{'role': 'system', 'content': 'JSON'}])
    assert error.value.code == 'INVALID_OUTPUT'
    assert 'maximum_nesting_depth_exceeded' in caplog.text
    post.assert_called_once()


@pytest.mark.parametrize('mixed,code', [(True, 'knowledge_mixed_selection'), (False, 'knowledge_missing_new_fields')])
def test_selection_diagnostics_are_specific_and_private(req, graph, caplog, mixed, code):
    from app.services.recommendation.v3.knowledge_service import process_knowledge
    item = {'title': 'PRIVATE_TITLE', 'offsetDays': 1}
    if mixed:
        item.update(candidateKey=' c1 ', activity={'name': 'PRIVATE_NAME', 'description': 'PRIVATE_DESCRIPTION'}, proposal={})
    output = RawHarnessOutput(message='안내', items=[item])
    factory = Mock()
    warnings = process_knowledge(req, output, graph, [0], factory)
    factory.assert_not_called()
    assert warnings[0].code == 'INVALID_KNOWLEDGE_OUTPUT'
    record = next(r for r in caplog.records if 'recommendation_knowledge_validation_failed' in r.message)
    error = json.loads(record.message.split(' ', 1)[1])['errors'][0]
    assert error['type'] == code
    assert error['candidateKeyKnown'] is mixed
    assert error['fieldStates']['activity'] == ('object' if mixed else 'missing')
    assert 'reason' in error
    assert 'PRIVATE_' not in record.message


@pytest.mark.parametrize('remind', [None, 0, 'invalid'])
def test_candidate_normalization_uses_db_and_discards_extra_objects(req, graph, remind):
    from app.services.recommendation.v3.knowledge_service import normalize_candidate_output
    raw = {'title': '안건 정리', 'candidateKey': ' c1 ',
           'activity': {'name': 'DO_NOT_USE'}, 'action': 'malformed ignored object'}
    if remind is not None:
        raw['offsetDays'] = remind
    output = RawHarnessOutput(message='준비', items=[raw])
    original = output.model_copy(deep=True)
    normalized = normalize_candidate_output(output, graph, req.event)
    assert output == original
    assert normalized.items[0]['offsetDays'] == 7
    assert 'activity' not in normalized.items[0]
    retained = []
    _, items, _ = validate_output(normalized, req.event.start_date, date(2027, 1, 1), retained_indices=retained)
    attach_item_metadata(items, normalized, graph, retained, req.event)
    assert items[0].due_date == date(2027, 2, 13)
    assert items[0].activity.name == '회의' and items[0].source == 'NEO4J'
    assert validate_knowledge(graph, normalized.items, retained, req.event) == []


@pytest.mark.parametrize('kind', ['unknown', 'proposal', 'condition', 'missing_offset'])
def test_invalid_candidate_is_not_silently_normalized(req, graph, kind):
    from app.services.recommendation.v3.knowledge_service import normalize_candidate_output
    raw = {'title': '안건', 'offsetDays': 0, 'candidateKey': 'c1'}
    if kind == 'unknown': raw['candidateKey'] = 'c999'
    if kind == 'proposal': raw['proposal'] = {}
    if kind == 'condition': graph.actions[0].condition_code = 'UNSUPPORTED'
    if kind == 'missing_offset': graph.actions[0].offset_days = None
    output = RawHarnessOutput(message='준비', items=[raw])
    original = output.model_copy(deep=True)
    normalized = normalize_candidate_output(output, graph, req.event)
    assert normalized.items == output.items
    with pytest.raises(ValueError):
        validate_knowledge(graph, normalized.items, [0], req.event)


def test_db_timing_is_applied_before_expired_date_filter(req, graph):
    from app.services.recommendation.v3.knowledge_service import normalize_candidate_output
    output = RawHarnessOutput(message='준비', items=[{'title': '안건', 'candidateKey': 'c1', 'offsetDays': 0}])
    normalized = normalize_candidate_output(output, graph, req.event)
    _, items, warnings = validate_output(normalized, req.event.start_date, date(2027, 2, 19))
    assert items == [] and warnings[0].code == 'PAST_DUE_DATE'


@pytest.mark.parametrize('offset,expected_date', [(0, date(2027, 2, 20)), (1, date(2027, 2, 19)), (7, date(2027, 2, 13))])
def test_new_numeric_offset_controls_both_date_and_saved_rule(req, graph, offset, expected_date):
    item = {'title': '안건 정리', 'offsetDays': offset,
        'activity': {'name': '회의 참여', 'description': '회의'},
        'action': {'name': '안건 정리', 'description': '안건 목록 작성'},
        'proposal': {'name': '회의 전 안건 준비'}}
    output = RawHarnessOutput(message='준비', items=[item])
    retained = []
    _, items, _ = validate_output(output, req.event.start_date, date(2027, 1, 1), retained_indices=retained)
    plan = validate_knowledge(graph, output.items, retained, req.event)
    assert items[0].due_date == expected_date
    assert plan[0]['rule']['offset_days'] == offset
    assert 'offsetDays' not in items[0].model_dump(by_alias=True)


@pytest.mark.parametrize('offset', [None, -1, True, 1.5, '1'])
def test_new_offset_rejects_missing_or_non_integer_values(offset):
    from app.schemas.recommendation.knowledge import LLMRecommendationOutput
    from pydantic import ValidationError
    item = {'title': '준비', 'activity': {'name': '회의', 'description': '회의'},
            'action': {'name': '안건', 'description': '안건'}}
    if offset is not None:
        item['offsetDays'] = offset
    with pytest.raises(ValidationError):
        LLMRecommendationOutput.model_validate({'message': '준비', 'items': [item]})
    with pytest.raises(HarnessError):
        validate_output(RawHarnessOutput(message='준비', items=[item]), date(2027, 2, 20), date(2027, 1, 1))


def test_prompt_schema_uses_one_numeric_offset():
    from app.schemas.recommendation.knowledge import LLMRecommendationOutput
    schema = LLMRecommendationOutput.model_json_schema()
    item = schema['$defs']['LLMRecommendationItem']
    assert 'offsetDays' in item['properties']
    assert 'remind' not in item['properties']
    assert 'offset_days' not in schema['$defs']['RuleProposal']['properties']
    assert 'offsetDays' in item['oneOf'][1]['required']


def test_numeric_offset_full_pipeline_one_call_and_store(req, graph):
    from app.services.recommendation.v3.recommendation_service import recommend
    output = RawHarnessOutput(message='준비', items=[{
        'title': '안건 정리', 'offsetDays': 2,
        'activity': {'name': '회의', 'description': '회의'},
        'action': {'name': '안건 정리', 'description': '안건'},
        'proposal': {'name': '회의 준비'}}])
    module = 'app.services.recommendation.v3.recommendation_service'
    with patch(f'{module}.OntologyRetrievalService.search', return_value=graph), patch(
        f'{module}.HarnessLLMService.generate', return_value=(output, 10)) as llm, patch(
        f'{module}.KnowledgeRepo') as repository, patch(f'{module}.neo4j_client'), patch(
        f'{module}.settings.recommendation_knowledge_write_enabled', True):
        repository.return_value.store.return_value = 'STORED'
        response = recommend(req, now=datetime.fromisoformat('2027-01-01T12:00:00+09:00'))
    llm.assert_called_once()
    assert response.status == 'READY'
    assert response.items[0].due_date == date(2027, 2, 18)
    assert repository.return_value.store.call_args.args[1][0]['rule']['offset_days'] == 2


def test_structured_generation_requires_activity_and_strict_objects():
    from app.schemas.recommendation.structured_output import generation_schema, StructuredRecommendationOutput
    from pydantic import ValidationError
    schema = generation_schema()
    def check(node):
        if isinstance(node, dict):
            assert 'oneOf' not in node and 'default' not in node
            if node.get('type') == 'object':
                assert node['additionalProperties'] is False
                assert set(node['required']) == set(node['properties'])
            for value in node.values(): check(value)
        elif isinstance(node, list):
            for value in node: check(value)
    check(schema)
    new = schema['$defs']['NewRecommendationOutput']
    assert new['properties']['activity'] == {'$ref': '#/$defs/ActivityChoice'}
    for activity in [None, 'missing']:
        item = {'title': '안건', 'offsetDays': 1, 'action': {'name': '안건', 'description': '정리'}, 'proposal': None}
        if activity is None: item['activity'] = None
        with pytest.raises(ValidationError):
            StructuredRecommendationOutput.model_validate({'message': '준비', 'items': [item]})
    StructuredRecommendationOutput.model_validate({'message': '준비', 'items': [{'title': '안건', 'candidateKey': 'c1'}]})


def test_provider_receives_structured_schema_once():
    from app.schemas.recommendation.structured_output import generation_schema
    response = Mock()
    response.json.return_value = {'choices': [{'message': {'content': '{"message":null,"items":[]}'}, 'finish_reason': 'stop'}]}
    module = 'app.services.recommendation.v3.llm_service'
    with patch(f'{module}.upstage_key_pool.acquire', return_value='test'), patch(f'{module}.requests.post', return_value=response) as post:
        output, _ = HarnessLLMService().generate([{'role': 'system', 'content': 'JSON'}])
    post.assert_called_once()
    fmt = post.call_args.kwargs['json']['response_format']
    assert fmt['type'] == 'json_schema' and fmt['json_schema']['strict'] is True
    assert fmt['json_schema']['schema'] == generation_schema()
    assert output.items == []
