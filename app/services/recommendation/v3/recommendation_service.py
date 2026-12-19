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
from app.services.recommendation.ontology_retrieval_service import OntologyRetrievalService
from app.services.recommendation.v3.knowledge_service import process_knowledge, attach_item_metadata, normalize_candidate_output
from app.graph.repositories.knowledge_repo import KnowledgeRepo
from app.graph.neo4j_client import neo4j_client
from app.core.config import settings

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
    graph_lookup_attempted = False
    service = HarnessLLMService()
    try:
        end_date = request.event.end_date or request.event.start_date
        expired = end_date < local_now.date()
        if request.event.end_time is not None:
            expired = datetime.combine(end_date, request.event.end_time, local_now.tzinfo) <= local_now
        if expired:
            response = RecommendationResponse(**common, status="EMPTY",
                warnings=[Issue(code="EVENT_ENDED", message="No new preparation is generated for an ended event.")],
                processing=Processing(duration_ms=0, llm_duration_ms=0, llm_attempt_count=0))
        else:
            graph_lookup_attempted = True
            retrieval = OntologyRetrievalService().search(request.event, request.owner_id)
            output, llm_ms = service.generate(build_messages(request, now, retrieval))
            attempts = 1
            validation_date = (
                datetime.now(timezone.utc).astimezone(ZoneInfo(request.event.timezone)).date()
                if use_live_clock else local_now.date()
            )
            output = normalize_candidate_output(output, retrieval, request.event)
            retained_indices = []
            message, items, warnings = validate_output(output, request.event.start_date, validation_date,
                                                       retained_indices=retained_indices, request_id=request.request_id)
            if retrieval.mapping_status == 'ERROR' or retrieval.lookup_status == 'ERROR':
                warnings.append(Issue(code='GRAPH_LOOKUP_FAILED', message='Graph lookup failed; knowledge storage was skipped.'))
            if settings.recommendation_knowledge_write_enabled:
                warnings.extend(process_knowledge(request, output, retrieval, retained_indices,
                    lambda: KnowledgeRepo(neo4j_client.driver, settings)))
            else:
                from app.services.recommendation.v3.knowledge_service import validate_knowledge, log_knowledge_validation_failure
                from pydantic import ValidationError
                try:
                    validate_knowledge(retrieval, output.items, retained_indices, request.event)
                except (ValidationError, ValueError, TypeError, KeyError) as exc:
                    log_knowledge_validation_failure(request, exc)
                    warnings.append(Issue(code='INVALID_KNOWLEDGE_OUTPUT', message='Knowledge references failed validation.'))
                warnings.append(Issue(code='KNOWLEDGE_STORAGE_DISABLED', message='Knowledge storage is disabled.'))
            attach_item_metadata(items, output, retrieval, retained_indices, request.event)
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
        "graphLookupAttempted": graph_lookup_attempted, **response.processing.model_dump(by_alias=True),
    }))
    return response
