import re
import json
import logging
from collections import Counter
from datetime import date, timedelta
from uuid import uuid4

from pydantic import ValidationError

from app.schemas.recommendation.v3.recommendation import HarnessItem, Issue, RawHarnessOutput, RecommendationItem
from app.services.recommendation.v3.llm_service import HarnessError

def _validate_output(output: RawHarnessOutput, start_date: date, today: date, *, retained_indices: list[int] | None = None, exclusions=None):
    if not output.items:
        if output.message is not None:
            raise HarnessError("INVALID_OUTPUT", "Empty items require a null message.")
        return None, [], []
    if not output.message or not output.message.strip() or '\n' in output.message.strip():
        raise HarnessError("INVALID_OUTPUT", "Items require one non-empty message line.")
    items = []
    warnings = []
    seen = set()
    structurally_valid = 0
    for index, raw in enumerate(output.items):
        try:
            item = HarnessItem.model_validate(raw)
            if any(char in item.title for char in ('·', 'ㆍ', '\n', '|')):
                raise ValueError("Invalid title punctuation.")
            due = start_date - timedelta(days=item.offset_days)
        except (ValidationError, ValueError, OverflowError) as exc:
            detail = {'index': index, 'reason': 'INVALID_ITEM'}
            if isinstance(exc, ValidationError):
                known = {'title', 'offsetDays', 'offset_days', 'candidateKey', 'activity', 'action', 'proposal'}
                detail['errors'] = [{'loc': [x if isinstance(x, int) or x in known else '<unknown_field>' for x in e['loc']], 'type': e['type']}
                    for e in exc.errors(include_input=False, include_context=False, include_url=False)]
            else:
                detail['validationReason'] = 'DATE_OVERFLOW' if isinstance(exc, OverflowError) else 'INVALID_TITLE_PUNCTUATION'
            exclusions.append(detail)
            warnings.append(Issue(code="INVALID_ITEM", message=f"Item at index {index} failed validation."))
            continue
        structurally_valid += 1
        if due < today:
            exclusions.append({'index': index, 'reason': 'PAST_DUE_DATE'})
            warnings.append(Issue(code="PAST_DUE_DATE", message=f"Item at index {index} has a past preparation date."))
            continue
        key = re.sub(r"\s+", "", item.title)
        if key in seen:
            exclusions.append({'index': index, 'reason': 'DUPLICATE_ITEM'})
            warnings.append(Issue(code="DUPLICATE_ITEM", message="A duplicate action was omitted."))
            continue
        seen.add(key)
        if len(items) >= 4:
            exclusions.append({'index': index, 'reason': 'ITEM_LIMIT'})
            warnings.append(Issue(code="ITEM_LIMIT", message="An item beyond the limit of four was omitted."))
            continue
        items.append(RecommendationItem(id=uuid4(), title=item.title, due_date=due))
        if retained_indices is not None:
            retained_indices.append(index)
    if structurally_valid == 0:
        raise HarnessError("INVALID_OUTPUT", "All generated items failed validation.")
    message = ("일정에 맞는 준비라면 확인해요!" if warnings else output.message) if items else None
    return message, items, warnings


def validate_output(output: RawHarnessOutput, start_date: date, today: date, *,
                    retained_indices: list[int] | None = None, request_id: str | None = None):
    exclusions = []
    retained = retained_indices if retained_indices is not None else []
    result_count = 0
    error_code = None
    try:
        result = _validate_output(output, start_date, today, retained_indices=retained, exclusions=exclusions)
        result_count = len(result[1])
        return result
    except HarnessError as exc:
        error_code = exc.code
        raise
    finally:
        logging.getLogger('uvicorn.error').info('recommendation_item_counts %s', json.dumps({
            'requestId': request_id, 'generatedCount': len(output.items),
            'excludedCount': len(exclusions), 'returnedCount': result_count,
            'unprocessedCount': len(output.items) - len(exclusions) - result_count,
            'exclusionCounts': dict(Counter(e['reason'] for e in exclusions)),
            'exclusions': exclusions, 'errorCode': error_code,
        }, ensure_ascii=True))
