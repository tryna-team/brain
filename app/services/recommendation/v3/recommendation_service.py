import json
import logging
from datetime import datetime, timezone
from time import perf_counter
from zoneinfo import ZoneInfo

from app.schemas.recommendation.v3.recommendation import (
    HARNESS_VERSION, Issue, Processing, RecommendationRequest, RecommendationResponse,
)
from app.services.recommendation.v3.llm_service import HarnessError, HarnessLLMService
from app.services.recommendation.v3.prompt import build_messages
from app.services.recommendation.v3.result_service import validate_output

logger = logging.getLogger(__name__)


def recommend(request: RecommendationRequest, *, now: datetime | None = None) -> RecommendationResponse:
    started = perf_counter()
    use_live_clock = now is None
    now = now if now is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware.")
    local_now = now.astimezone(ZoneInfo(request.event.timezone))
    common = dict(request_id=request.request_id, temp_event_id=request.temp_event_id,
                  event_id=request.event_id, draft_revision=request.draft_revision,
                  event=request.event.model_copy(deep=True))
    attempts = 0
    llm_ms = 0
    service = HarnessLLMService()
    try:
        # 이미 지난 날짜/명시된 종료시각의 일정에는 새 준비 행동을 생성하지 않는다.
        end_date = request.event.end_date or request.event.start_date
        expired = end_date < local_now.date()
        if request.event.end_time is not None:
            expired = datetime.combine(end_date, request.event.end_time, local_now.tzinfo) <= local_now
        if expired:
            response = RecommendationResponse(**common, status="EMPTY",
                warnings=[Issue(code="EVENT_ENDED", message="No new preparation is generated for an ended event.")],
                processing=Processing(duration_ms=0, llm_duration_ms=0, llm_attempt_count=0))
        else:
            output, llm_ms = service.generate(build_messages(request, now))
            attempts = 1
            # 생성 중 현지 자정을 넘겼다면 지난 준비일을 제외한다. 주입된 시각은 고정한다.
            validation_date = (
                datetime.now(timezone.utc).astimezone(ZoneInfo(request.event.timezone)).date()
                if use_live_clock else local_now.date()
            )
            message, items, warnings = validate_output(output, request.event.start_date, validation_date)
            response = RecommendationResponse(**common,
                status=("PARTIAL" if warnings else "READY") if items else "EMPTY",
                message=message, items=items, warnings=warnings,
                processing=Processing(duration_ms=0, llm_duration_ms=llm_ms, llm_attempt_count=1))
    except HarnessError as exc:
        attempts = max(attempts, exc.attempts)
        llm_ms = max(llm_ms, exc.duration_ms)
        response = RecommendationResponse(**common, status="ERROR",
            error=Issue(code=exc.code, message=str(exc)),
            processing=Processing(duration_ms=0, llm_duration_ms=llm_ms, llm_attempt_count=attempts))
    response.processing.duration_ms = int((perf_counter()-started)*1000)
    logger.info("recommendation_harness_result %s", json.dumps({
        "requestId": request.request_id, "harnessVersion": HARNESS_VERSION, "model": service.model,
        "timeoutSeconds": service.timeout, "status": response.status, "itemCount": len(response.items),
        "schemaPassed": (response.error is None and not any(w.code == "INVALID_ITEM" for w in response.warnings)) if response.processing.llm_attempt_count else None,
        "errorCode": response.error.code if response.error else None,
        "externalLookupCount": 0, **response.processing.model_dump(by_alias=True),
    }))
    return response
