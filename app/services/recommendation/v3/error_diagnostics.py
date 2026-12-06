"""외부 오류의 허용된 필드만 기록하며 원본 본문은 로그에 남기지 않는다."""
import re


def provider_error_details(response, *, api_key: str, messages: list[dict]) -> dict:
    if response is None:
        return {"bodyStatus": "NO_RESPONSE"}
    if len(response.content) > 65536:
        return {"bodyStatus": "TOO_LARGE"}
    try:
        body = response.json()
    except ValueError:
        # HTML 차단 페이지나 일반 텍스트는 그대로 출력하지 않는다.
        return {"bodyStatus": "NON_JSON"}
    if not isinstance(body, dict):
        return {"bodyStatus": "UNSUPPORTED_SHAPE"}

    sensitive = [api_key] + [m["content"] for m in messages if isinstance(m.get("content"), str)]

    def sanitize(value):
        text = str(value)
        for secret in sorted(filter(None, sensitive), key=len, reverse=True):
            text = text.replace(secret, "[REDACTED]")
        text = re.sub(r"(?i)bearer\s+[^\s,;\"']+", "Bearer [REDACTED]", text)
        text = re.sub(r"\bsk-[A-Za-z0-9_-]+", "[REDACTED]", text)
        text = re.sub(r"https?://[^\s<>\"']+", "[URL_REDACTED]", text)
        text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "[EMAIL_REDACTED]", text)
        # 로그 줄 삽입을 방지하고 길이를 제한한다.
        return " ".join(text.split())[:500]

    details = {"bodyStatus": "JSON"}
    sources = [("", body)]
    if isinstance(body.get("error"), dict):
        sources.append(("error.", body["error"]))
    elif isinstance(body.get("error"), str):
        details["error.message"] = sanitize(body["error"])
    for prefix, source in sources:
        for field in ("code", "type", "title", "name", "message", "detail"):
            value = source.get(field)
            if isinstance(value, (str, int)) and not isinstance(value, bool):
                details[prefix + field] = sanitize(value)
    return details
