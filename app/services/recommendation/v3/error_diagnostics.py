"""외부 오류는 검증된 식별자와 고정 분류만 기록한다. 자유 텍스트는 기록하지 않는다."""

KNOWN_CODES = frozenset({
    'api_key_is_not_allowed', 'api_key_is_blocked', 'invalid_api_key',
    'model_not_found', 'invalid_request_body', 'context_length_exceeded',
    'rate_limit_exceeded', 'insufficient_quota', 'permission_denied',
})
KNOWN_TYPES = frozenset({
    'invalid_request_error', 'authentication_error', 'permission_denied',
    'rate_limit_error', 'server_error', 'api_error',
})
KNOWN_TITLES = frozenset({'Forbidden', 'Unauthorized', 'Too Many Requests', 'Bad Request'})


def provider_error_details(response, *, api_key: str, messages: list[dict]) -> dict:
    # 기존 호출부와의 호환을 위해 인자를 유지하되 입력 원문을 로그 재료로 사용하지 않는다.
    if response is None:
        return {'bodyStatus': 'NO_RESPONSE'}
    if len(response.content) > 65536:
        return {'bodyStatus': 'TOO_LARGE'}
    try:
        body = response.json()
    except (ValueError, RecursionError):
        return {'bodyStatus': 'NON_JSON'}
    if not isinstance(body, dict):
        return {'bodyStatus': 'UNSUPPORTED_SHAPE'}
    details = {'bodyStatus': 'JSON'}
    sources = [('', body)]
    if isinstance(body.get('error'), dict):
        sources.append(('error.', body['error']))
    elif isinstance(body.get('error'), str):
        details['error.message'] = '[OMITTED]'
    for prefix, source in sources:
        for field in ('code', 'type', 'title', 'name', 'message', 'detail'):
            value = source.get(field)
            if not isinstance(value, (str, int)) or isinstance(value, bool):
                continue
            if isinstance(value, str) and len(value) > 500:
                details[prefix + field] = '[OVERSIZED]'
                continue
            allowed = {'code': KNOWN_CODES, 'type': KNOWN_TYPES, 'title': KNOWN_TITLES}.get(field, ())
            if isinstance(value, str) and value in allowed:
                details[prefix + field] = value
            elif field == 'code' and type(value) is int and 400 <= value <= 599:
                details[prefix + field] = value
            else:
                details[prefix + field] = '[OMITTED]'
            if field == 'message' and isinstance(value, str) and value.startswith(
                'API key suspended due to insufficient credit.'
            ):
                # 공급자 문장의 나머지 부분(링크/사용자 정보)을 출력하지 않는다.
                details['reasonCategory'] = 'INSUFFICIENT_CREDIT'
    return details
