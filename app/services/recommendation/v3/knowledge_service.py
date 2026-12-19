import json
import logging

from pydantic import ValidationError

from app.schemas.recommendation.knowledge import ItemKnowledge
from app.services.recommendation.v3.candidates import candidate_map, matches_action_title
from app.schemas.recommendation.v3.recommendation import Issue, RecommendationActivity


logger = logging.getLogger(__name__)
# Use the server logger so INFO outcomes are visible with the default Uvicorn setup.
outcome_logger = logging.getLogger("uvicorn.error")


class KnowledgeValidationError(ValueError):
    """Only server-defined messages and field paths, never model content."""

    def __init__(self, message, loc):
        super().__init__(message)
        self.loc = loc


def log_knowledge_validation_failure(request, exc):
    if isinstance(exc, ValidationError):
        # Exclude input/context, which can contain the complete generated response.
        fields = {'items', 'activity', 'action', 'proposal',
                  'activity_id', 'action_id', 'name', 'description', 'item_index',
                  'activity_ref', 'action_ref', 'candidateKey', 'timing_rule',
                  'offsetDays', 'offset_days', 'condition_code'}
        errors = []
        for error in exc.errors(include_input=False, include_context=False, include_url=False):
            loc = [part if isinstance(part, int) or part in fields else '<unknown_field>'
                   for part in error['loc']]
            detail = {'loc': ['items', getattr(exc, 'item_index', 0), *loc], 'type': error['type']}
            reasons = {
                'knowledge_mixed_selection': 'Candidate selection cannot include new knowledge.',
                'knowledge_missing_new_fields': 'New recommendations require activity, action and offsetDays.',
            }
            if error['type'] in reasons:
                detail['reason'] = reasons[error['type']]
            if hasattr(exc, 'field_states'):
                detail['fieldStates'] = exc.field_states
                detail['candidateKeyKnown'] = exc.candidate_key_known
            errors.append(detail)
    elif isinstance(exc, KnowledgeValidationError):
        errors = [{'loc': exc.loc, 'type': 'knowledge_rule_error',
                   'reason': str(exc)}]
    else:
        errors = [{'loc': ['knowledge'], 'type': type(exc).__name__,
                   'reason': 'Unexpected knowledge value structure.'}]
    logger.warning('recommendation_knowledge_validation_failed %s', json.dumps({
        'requestId': request.request_id, 'errorCount': len(errors),
        'errors': errors[:20], 'truncated': len(errors) > 20,
    }, ensure_ascii=True))


def validate_knowledge(retrieval, output_items, retained_indices, event):
    available_activities = {a.activity_id for a in retrieval.activities if retrieval.mapping_status == 'MATCHED' and a.activity_id == retrieval.selected_activity_id}
    available_actions = {a.action_id for a in candidate_map(retrieval).values()}
    candidates = candidate_map(retrieval)
    rows = []
    for index in retained_indices:
        raw = output_items[index]
        try:
            item = ItemKnowledge.model_validate({key: value for key, value in raw.items() if key != 'title'})
        except ValidationError as exc:
            # Keep the item position without copying sensitive error input/context.
            exc.item_index = index
            exc.field_states = {key: ('missing' if key not in raw else 'null' if raw[key] is None
                                      else 'object' if isinstance(raw[key], dict)
                                      else 'string' if isinstance(raw[key], str) else 'other')
                                for key in ('candidateKey', 'activity', 'action', 'offsetDays', 'proposal')}
            key = raw.get('candidateKey')
            exc.candidate_key_known = isinstance(key, str) and key.strip() in candidates
            raise
        def fail(message, field):
            raise KnowledgeValidationError(message, ['items', index, field])
        if item.candidateKey is not None:
            candidate = candidates.get(item.candidateKey)
            if candidate is None:
                fail('Candidate key was not provided for this request.', 'candidateKey')
            if not matches_action_title(raw.get('title'), candidate.action_name):
                fail('Selected candidate action must not be rewritten.', 'candidateKey')
            if not condition_satisfied(candidate.condition_code, event):
                fail('Rule condition is not confirmed.', 'candidateKey')
            if candidate.timing_rule != 'BEFORE_EVENT' or candidate.offset_days is None:
                fail('Candidate rule has no supported timing offset.', 'candidateKey')
            if raw.get('offsetDays') != candidate.offset_days:
                fail('Offset does not match the selected rule timing offset.', 'candidateKey')
            # The complete relationship comes from retrieval, never model-supplied IDs.
            continue
        if item.activity.activity_id is not None and item.activity.activity_id not in available_activities:
            fail('Activity ID was not retrieved.', 'activity')
        if item.action.action_id is not None and item.action.action_id not in available_actions:
            fail('Action ID was not retrieved.', 'action')
        proposal = item.proposal
        if proposal is None:
            continue
        if not condition_satisfied(proposal.condition_code, event):
            fail('Proposal condition is not confirmed.', 'proposal')
        rows.append(dict(activity=item.activity.model_dump(), action=item.action.model_dump(),
                         rule={**proposal.model_dump(), 'offset_days': item.offsetDays}))
    return rows


def condition_satisfied(code, event):
    if code is None:
        return True
    if code == 'MEETING_PLACE_UNCONFIRMED':
        return not event.place
    if code == 'MEETING_TIME_UNCONFIRMED':
        return event.start_time is None
    # 프로젝트 진행 여부 등은 현재 일정 스키마로 확정할 수 없다.
    return False


def process_knowledge(request, output, retrieval, retained_indices, repository_factory):
    warnings = []
    try:
        plan = validate_knowledge(retrieval, output.items, retained_indices, request.event)
    except (ValidationError, ValueError, TypeError, KeyError) as exc:
        log_knowledge_validation_failure(request, exc)
        return [Issue(code='INVALID_KNOWLEDGE_OUTPUT', message='Knowledge references failed validation; nothing was stored.')]
    proposal_count = sum(isinstance(item, dict) and item.get('proposal') is not None for item in output.items)
    def log_outcome(outcome):
        outcome_logger.info('recommendation_knowledge_storage %s', json.dumps({
            'requestId': request.request_id, 'outcome': outcome,
            'proposalCount': proposal_count,
            'planCount': len(plan), 'retainedItemCount': len(retained_indices),
            'mappingStatus': retrieval.mapping_status, 'lookupStatus': retrieval.lookup_status,
        }))

    if retrieval.mapping_status == 'ERROR' or retrieval.lookup_status == 'ERROR':
        log_outcome('SKIPPED_LOOKUP_ERROR')
        return []  # 호출부가 조회 실패 경고를 반환한다. 신규 지식으로 오인하여 저장하지 않는다.
    if not plan:
        log_outcome('SKIPPED_NO_PROPOSALS' if not proposal_count else 'SKIPPED_FILTERED_ITEMS')
        return []
    from app.core.exceptions import BusinessException
    from app.graph.repositories.knowledge_repo import KnowledgeWriteError
    try:
        outcome = repository_factory().store(request, plan)
        log_outcome(outcome)
    except (KnowledgeWriteError, BusinessException) as exc:
        code = exc.code if isinstance(exc, KnowledgeWriteError) else 'KNOWLEDGE_STORE_UNAVAILABLE'
        log_outcome(code)
        warnings.append(Issue(code=code, message='Recommendations are available, but knowledge was not stored.'))
    return warnings


def attach_item_metadata(items, output, retrieval, retained_indices, event):
    """Expose verified origin independently of storage success; never invent IDs."""
    candidates = candidate_map(retrieval)
    activities = {a.activity_id: a for a in retrieval.activities}
    for public_item, index in zip(items, retained_indices, strict=True):
        try:
            validate_knowledge(retrieval, output.items, [index], event)
        except (ValidationError, ValueError, TypeError, KeyError):
            continue  # UNKNOWN/null defaults; usable text remains visible.
        raw = output.items[index]
        validated = ItemKnowledge.model_validate({key: value for key, value in raw.items()
            if key != 'title'})
        if validated.candidateKey is not None:
            selected = candidates[validated.candidateKey]
            activity = activities[selected.activity_id]
            public_item.source = 'NEO4J'
            public_item.activity = RecommendationActivity(activity_id=activity.activity_id,
                name=activity.name, description=activity.description, resolution='EXISTING')
        else:
            selected = validated.activity
            public_item.source = 'LLM'
            if selected.activity_id is not None:
                activity = activities[selected.activity_id]
                public_item.activity = RecommendationActivity(activity_id=activity.activity_id,
                    name=activity.name, description=activity.description, resolution='EXISTING')
            else:
                public_item.activity = RecommendationActivity(name=selected.name,
                    description=selected.description, resolution='NEW')


def normalize_candidate_output(output, retrieval, event):
    """Use database timing for valid existing candidates before date filtering."""
    normalized = output.model_copy(deep=True)
    candidates = candidate_map(retrieval)
    for raw in normalized.items:
        if not isinstance(raw, dict):
            continue
        try:
            item = ItemKnowledge.model_validate({key: value for key, value in raw.items()
                if key != 'title'})
        except ValidationError:
            if raw.get('candidateKey') is not None:
                raw.clear()
            continue
        if item.candidateKey is None:
            continue
        candidate = candidates.get(item.candidateKey)
        if (candidate is None or not matches_action_title(raw.get('title'), candidate.action_name)
                or not condition_satisfied(candidate.condition_code, event)
                or candidate.timing_rule != 'BEFORE_EVENT' or candidate.offset_days is None):
            raw.clear()
            continue
        raw['candidateKey'] = item.candidateKey
        raw.pop('activity', None)
        raw.pop('action', None)
        raw['offsetDays'] = candidate.offset_days
    return normalized
