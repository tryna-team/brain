"""기존 Upstage 설정·키 풀을 재사용하는 1회 호출 경로. 도구·재생성·재시도 없음."""
import logging
import re
from time import perf_counter

import requests
from pydantic import ValidationError

from app.core.config import settings
from app.core.upstage_key_pool import upstage_key_pool
from app.schemas.recommendation.v3.recommendation import RawHarnessOutput

logger = logging.getLogger(__name__)


def normalize_json_content(content: str) -> tuple[str, str]:
    """응답 전체를 감싼 코드 펜스만 제거한다. 본문 추출·JSON 복구는 하지 않는다."""
    text = content.strip()
    fenced = re.fullmatch(r"```(?:json)?[ \t]*\r?\n(.*?)\r?\n```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        return fenced[1].strip(), "fenced"
    return text, "json_like" if text.startswith(("{", "[")) else "text"


class HarnessError(Exception):
    def __init__(self, code: str, message: str, attempts: int = 1, duration_ms: int = 0):
        super().__init__(message)
        self.code = code
        self.attempts = attempts
        self.duration_ms = duration_ms


class HarnessLLMService:
    def __init__(self):
        self.model = settings.upstage_chat_model
        self.timeout = settings.upstage_chat_timeout_seconds

    def generate(self, messages: list[dict[str, str]]) -> tuple[RawHarnessOutput, int]:
        key = upstage_key_pool.acquire()
        if key is None:
            raise HarnessError("NOT_CONFIGURED", "Upstage API key is not configured.", attempts=0)
        started = perf_counter()
        try:
            response = requests.post(
                "https://api.upstage.ai/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                json={"model": self.model, "messages": messages, "stream": False},
                timeout=self.timeout,
            )
            response.raise_for_status()
        except requests.Timeout:
            raise HarnessError("TIMEOUT", "LLM request timed out.", duration_ms=int((perf_counter()-started)*1000)) from None
        except requests.RequestException:
            raise HarnessError("REQUEST_FAILED", "LLM request failed.", duration_ms=int((perf_counter()-started)*1000)) from None
        duration = int((perf_counter()-started)*1000)
        try:
            choice = response.json()["choices"][0]
            content = choice["message"]["content"]
            finish = choice.get("finish_reason")
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise HarnessError("INVALID_RESPONSE", "Invalid provider response.", duration_ms=duration) from None
        if finish not in (None, "stop"):
            raise HarnessError("INCOMPLETE_OUTPUT", "LLM output was not completed.", duration_ms=duration)
        if not isinstance(content, str) or not content.strip():
            raise HarnessError("EMPTY_CONTENT", "LLM returned empty content.", duration_ms=duration)
        normalized, output_format = normalize_json_content(content)
        try:
            return RawHarnessOutput.model_validate_json(normalized), duration
        except ValidationError as exc:
            # 입력값, 자유 키, 예외 원문 및 모델 출력은 운영 로그에 남기지 않는다.
            logger.warning("harness_schema_failure types=%s format=%s contentLength=%d",
                           sorted({e['type'] for e in exc.errors(include_input=False, include_context=False)}),
                           output_format, len(content))
            raise HarnessError("INVALID_OUTPUT", "LLM output does not match the harness contract.", duration_ms=duration) from None
