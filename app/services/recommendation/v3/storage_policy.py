"""사용자에게 표시할 추천 중 공유 가능한 준비 규칙만 구성한다."""
import re
import unicodedata

from app.schemas.recommendation.knowledge import ItemKnowledge
from app.schemas.recommendation.v3.recommendation import RecommendationRequest


def condition_satisfied(code, event):
    if code is None:
        return True
    if code == 'MEETING_PLACE_UNCONFIRMED':
        return not event.place
    if code == 'MEETING_TIME_UNCONFIRMED':
        return event.start_time is None
    return False


def compact(text):
    return ''.join(unicodedata.normalize('NFKC', text).casefold().split())


def contains_specific_data(request, fields):
    # 명시적 위치, 연락처, 날짜, 동행자 등 식별 가능한 단서를 보수적으로 차단한다.
    event = request.event
    locations = [event.place, request.origin, *(e.place for e in request.nearby_events)]
    for context in (request.weather_context, request.map_context):
        if context:
            locations.append(context.location)
    if request.parsing_result:
        locations.append(request.parsing_result.place_candidate)
    source = ' '.join(filter(None, [event.title, event.description, request.original_text]))
    names = re.findall(r'([가-힣A-Za-z]{2,20}?)\s{0,3}(?:이랑|랑|와|과|님|씨)(?=\s|$)', source)
    tokens = [compact(t) for t in locations + names if t and t.strip()]
    for field in fields:
        text = compact(field)
        if any(token in text for token in tokens):
            return True
        if re.search(r'@|https?://|www\.|\d{2,}|\d[월일시]|비밀번호|연락처[:：]', text):
            return True
    return False


def build_entry(request: RecommendationRequest, item: ItemKnowledge):
    """기존 후보와 조건이 불확실한 추천은 표시만 하고 전역 규칙으로 만들지 않는다."""
    if item.candidateKey is not None:
        return None, 'EXISTING_CANDIDATE'
    if item.conditionCode is None:
        return None, 'MISSING_CONDITION_CODE'
    code = None if item.conditionCode == 'NONE' else item.conditionCode
    # 미확정 조건은 검토용으로만 보존한다. 추천 시에는 계속 불충족으로 처리한다.
    if code != 'UNSUPPORTED' and not condition_satisfied(code, request.event):
        return None, 'UNCONFIRMED_CONDITION'

    activity, action = item.activity, item.action
    if contains_specific_data(request, (activity.name, activity.description, action.name, action.description)):
        return None, 'SPECIFIC_DATA'
    if compact(activity.name) == compact(action.name):
        return None, 'GENERIC_KNOWLEDGE'

    when = f'{item.offsetDays}일 전' if item.offsetDays else '당일'
    rule = dict(name=f'{activity.name} {when} {action.name}'[:120],
                timing_rule='BEFORE_EVENT', offset_days=item.offsetDays, condition_code=code)
    return dict(activity=activity.model_dump(), action=action.model_dump(), rule=rule), None
