from collections import Counter
import json
import logging

from pydantic import ValidationError

from app.schemas.recommendation.knowledge import ItemKnowledge
from app.services.recommendation.v3.storage_policy import build_entry, condition_satisfied
from app.services.recommendation.v3.candidates import candidate_map, matched_activities, matches_action_title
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
        fields = {'items', 'activity', 'action', 'conditionCode',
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


def validate_item(raw, index, candidates, activities, event):
    try:
        item = ItemKnowledge.model_validate({key: value for key, value in raw.items() if key != 'title'})
    except ValidationError as exc:
        # Keep the item position without copying sensitive error input/context.
        exc.item_index = index
        exc.field_states = {key: ('missing' if key not in raw else 'null' if raw[key] is None
                                  else 'object' if isinstance(raw[key], dict)
                                  else 'string' if isinstance(raw[key], str) else 'other')
                            for key in ('candidateKey', 'activity', 'action', 'offsetDays', 'conditionCode')}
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
        return item
    if item.activity.activity_id is not None and item.activity.activity_id not in activities:
        fail('Activity ID was not retrieved.', 'activity')
    if item.activity.activity_id and activities[item.activity.activity_id].name != item.activity.name:
        fail('Activity name does not match its ID.', 'activity')
    if item.action.action_id is not None and not any(
        row.action_id == item.action.action_id and row.action_name == item.action.name
        for row in candidates.values()
    ):
        fail('Action ID and name must match a retrieved action.', 'action')
    return item


def process_knowledge(request, output, retrieval, retained_indices, repository_factory, *, items):
    """Validate each retained item once. Storage eligibility never determines display origin."""
    candidates = candidate_map(retrieval)
    activities = matched_activities(retrieval)
    warnings = []
    plan = []
    skipped = Counter()
    for public_item, index in zip(items, retained_indices, strict=True):
        try:
            item = validate_item(output.items[index], index, candidates, activities, request.event)
        except (ValidationError, KnowledgeValidationError) as exc:
            log_knowledge_validation_failure(request, exc)
            skipped['INVALID_KNOWLEDGE'] += 1
            continue
        if item.candidateKey is not None:
            activity = activities[candidates[item.candidateKey].activity_id]
            public_item.source = 'NEO4J'
        else:
            activity = activities.get(item.activity.activity_id, item.activity)
            public_item.source = 'LLM'
        public_item.activity = RecommendationActivity(
            activity_id=activity.activity_id, name=activity.name, description=activity.description,
            resolution='EXISTING' if activity.activity_id else 'NEW')
        entry, reason = build_entry(request, item)
        if reason:
            skipped[reason] += 1
        else:
            plan.append(entry)

    if skipped['INVALID_KNOWLEDGE']:
        warnings.append(Issue(code='INVALID_KNOWLEDGE_OUTPUT',
                              message='Items with invalid knowledge references were excluded from storage.'))

    def log_outcome(outcome, created=0, duplicates=0):
        outcome_logger.info('recommendation_knowledge_storage %s', json.dumps({
            'requestId': request.request_id, 'outcome': outcome,
            'unsupportedConditionPlanCount': sum(
                entry['rule']['condition_code'] == 'UNSUPPORTED' for entry in plan
            ),
            'planCount': len(plan), 'retainedItemCount': len(retained_indices),
            'skippedCounts': skipped, 'createdRuleCount': created, 'duplicateRuleCount': duplicates,
            'mappingStatus': retrieval.mapping_status, 'lookupStatus': retrieval.lookup_status,
        }))

    if repository_factory is None:
        log_outcome('SKIPPED_DISABLED')
        warnings.append(Issue(code='KNOWLEDGE_STORAGE_DISABLED', message='Knowledge storage is disabled.'))
    elif retrieval.mapping_status == 'ERROR' or retrieval.lookup_status == 'ERROR':
        log_outcome('SKIPPED_LOOKUP_ERROR')
    elif not plan:
        log_outcome('SKIPPED_NO_ELIGIBLE_ITEMS')
    else:
        from app.core.exceptions import BusinessException
        from app.graph.repositories.knowledge_repo import KnowledgeWriteError
        try:
            result = repository_factory().store(request, plan)
            log_outcome(result.outcome, result.created, result.duplicates)
        except (KnowledgeWriteError, BusinessException) as exc:
            code = exc.code if isinstance(exc, KnowledgeWriteError) else 'KNOWLEDGE_STORE_UNAVAILABLE'
            log_outcome(code)
            warnings.append(Issue(code=code, message='Recommendations are available, but knowledge was not stored.'))
    return warnings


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
