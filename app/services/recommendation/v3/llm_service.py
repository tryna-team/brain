import logging
import json
import re
from time import perf_counter

import requests
from pydantic import ValidationError

from app.core.config import settings
from app.core.upstage_key_pool import upstage_key_pool
from app.schemas.recommendation.v3.recommendation import RawHarnessOutput
from app.schemas.recommendation.structured_output import generation_schema
from app.services.recommendation.v3.error_diagnostics import provider_error_details

logger = logging.getLogger(__name__)


def normalize_json_content(content: str) -> tuple[str, str]:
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
                json={"model": self.model, "messages": messages, "stream": False,
                      "response_format": {"type": "json_schema", "json_schema": {
                          "name": "recommendation_v3", "strict": True, "schema": generation_schema()}}},
                timeout=self.timeout,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            duration = int((perf_counter()-started)*1000)
            code = "TIMEOUT" if isinstance(exc, requests.Timeout) else "REQUEST_FAILED"
            status = exc.response.status_code if exc.response is not None else None
            logger.warning(
                "harness_request_failure code=%s exceptionType=%s httpStatus=%s durationMs=%d providerError=%s",
                code, type(exc).__name__, status, duration,
                json.dumps(provider_error_details(exc.response, api_key=key, messages=messages), ensure_ascii=True),
            )
            message = "LLM request timed out." if code == "TIMEOUT" else "LLM request failed."
            raise HarnessError(code, message, duration_ms=duration) from None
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
            if any(e['type'] == 'json_invalid' for e in exc.errors(include_input=False)):
                try:
                    json.loads(normalized)
                except RecursionError:
                    logger.warning("harness_json_failure reason=maximum_nesting_depth_exceeded")
                except json.JSONDecodeError as parse_error:
                    logger.warning(
                        "harness_json_failure line=%d column=%d position=%d reason=%s",
                        parse_error.lineno, parse_error.colno, parse_error.pos, parse_error.msg,
                    )
            fields = {'message', 'items'}
            errors = [{
                'loc': [part if isinstance(part, int) or part in fields else '<unknown_field>'
                        for part in e['loc']],
                'type': e['type'],
            } for e in exc.errors(include_input=False, include_context=False, include_url=False)]
            logger.warning("harness_schema_failure errors=%s format=%s contentLength=%d",
                           json.dumps(errors[:20]), output_format, len(content))
            raise HarnessError("INVALID_OUTPUT", "LLM output does not match the harness contract.", duration_ms=duration) from None
