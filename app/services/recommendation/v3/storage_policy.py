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


PERSON_NAME = re.compile(
    r'([가-힣A-Za-z]{2,20}?)\s{0,3}(?:이랑|랑|와|과|님|씨|에게|한테)(?=\W|$)'
)

IDENTIFYING_DATA = re.compile(
    r'@|https?://|www\.|비밀번호|연락처:'
    r'|(?:예약|주문|인증|회원|고객|접수|운송장|계좌)번호[:#-]?[a-z0-9-]*\d'
    r'|(?:전화|연락처)[:#-]?\d{3,}'
    r'|(?:\+82[-.]?|0)\(?\d{1,3}\)?[-.]?\d{3,4}[-.]?\d{4}'  # 전화번호
    r'|\d{3,4}[-.]\d{4}|\d{6}-\d{7}|\d{8,}'
    r'|(?<!\d)(?:\d{2,4}[-./])?(?:0?[1-9]|1[0-2])[-/](?:0?[1-9]|[12]\d|3[01])(?!\d)'
    r'|\d{2,4}\.\d{1,2}\.\d{1,2}|\d{4}년|\d월|\d일(?!간|동안)|\d시(?!간)'
    r'|(?<!\d)\d{1,2}:\d{2}(?!\d)'
)


def contains_specific_data(request, fields):
    locations = [request.origin]
    sources = [request.original_text, request.user_context]
    for event in (request.event, *request.nearby_events):
        locations.append(event.place)
        sources.extend((event.title, event.description))
    for context in (request.weather_context, request.map_context):
        if context:
            locations.append(context.location)
            sources.append(context.summary)
    parsed = request.parsing_result
    if parsed:
        locations.append(parsed.place_candidate)
        sources.extend((parsed.event_title, *parsed.to_embedding))
        for warning in parsed.warnings:
            sources.extend((warning.code, warning.message))

    tokens = {compact(t) for t in locations if t and t.strip()}
    for source in sources + locations:
        if source:
            tokens.update(compact(name) for name in PERSON_NAME.findall(unicodedata.normalize('NFKC', source)))
    for field in fields:
        text = compact(field)
        if IDENTIFYING_DATA.search(text) or any(token in text for token in tokens):
            return True
    return False


def build_entry(request: RecommendationRequest, item: ItemKnowledge):
    if item.candidateKey is not None:
        return None, 'EXISTING_CANDIDATE'
    if item.conditionCode is None:
        return None, 'MISSING_CONDITION_CODE'
    code = None if item.conditionCode == 'NONE' else item.conditionCode
    if code != 'UNSUPPORTED' and not condition_satisfied(code, request.event):
        return None, 'UNCONFIRMED_CONDITION'

    activity, action = item.activity, item.action
    fields = [activity.name, action.name]
    if activity.activity_id is None:
        fields.append(activity.description)
    if action.action_id is None:
        fields.append(action.description)
    if contains_specific_data(request, fields):
        return None, 'SPECIFIC_DATA'
    if compact(activity.name) == compact(action.name):
        return None, 'GENERIC_KNOWLEDGE'

    when = f'{item.offsetDays}일 전' if item.offsetDays else '당일'
    rule = dict(name=f'{activity.name} {when} {action.name}'[:120],
                timing_rule='BEFORE_EVENT', offset_days=item.offsetDays, condition_code=code)
    return dict(activity=activity.model_dump(), action=action.model_dump(), rule=rule), None
