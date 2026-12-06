import logging
import math

from app.core.config import settings
from app.core.exceptions import BusinessException
from app.graph.neo4j_client import neo4j_client
from app.graph.repositories.ontology_repo import OntologyLookupError, OntologyRepo
from app.schemas.recommendation.ontology import RetrievalResult
from app.schemas.recommendation.v3.recommendation import EventInput
from app.services.recommendation.v1.embedding_service import EmbeddingService

logger = logging.getLogger(__name__)


def activity_embedding_text(name: str, description: str | None, aliases: list[str]) -> str:
    return "\n".join(value.strip() for value in [name, description or "", *aliases] if value.strip())


def event_query_text(event: EventInput) -> str:
    return "\n".join(f"{label}: {value.strip()}" for label, value in (
        ("title", event.title), ("description", event.description), ("place", event.place)
    ) if value and value.strip())


class OntologyRetrievalService:
    def __init__(self, *, repository=None, embedder=None, config=None):
        self.config = config if config is not None else settings
        self.repository = repository
        self.embedder = embedder if embedder is not None else EmbeddingService(
            dimension=self.config.ontology_embedding_dimension,
        )

    def search(self, event: EventInput, owner_id: str) -> RetrievalResult:
        if not owner_id.strip() or owner_id != owner_id.strip() or owner_id == "GLOBAL":
            raise ValueError("A non-reserved owner ID is required.")
        text = event_query_text(event)
        if not text:
            return RetrievalResult(mapping_status="NO_MATCH", lookup_status="SKIPPED")
        try:
            if self.repository is not None:
                repo = self.repository
            else:
                if self.config.skip_neo4j_connection:
                    raise OntologyLookupError("NEO4J_DISABLED")
                repo = OntologyRepo(neo4j_client.driver, self.config)
        except (BusinessException, OntologyLookupError) as exc:
            return self._error("ACTIVITY_SEARCH", getattr(exc, "code", "NEO4J_UNAVAILABLE"))
        try:
            vector = self.embedder.embed_query(text)
            if (not isinstance(vector, list) or len(vector) != self.config.ontology_embedding_dimension
                    or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in vector)
                    or not any(vector)):
                raise ValueError("Invalid query embedding.")
        except (BusinessException, ValueError):
            return self._error("EMBEDDING", "EMBEDDING_UNAVAILABLE")
        try:
            candidates = repo.find_activities(vector)
        except OntologyLookupError as exc:
            return self._error("ACTIVITY_SEARCH", exc.code)
        by_id = {}
        for candidate in candidates:
            if candidate.score < self.config.ontology_candidate_min_score:
                continue
            if candidate.activity_id not in by_id or candidate.score > by_id[candidate.activity_id].score:
                by_id[candidate.activity_id] = candidate
        candidates = sorted(by_id.values(), key=lambda c: (-c.score, c.activity_id))[:self.config.ontology_candidate_limit]
        if not candidates:
            return RetrievalResult(mapping_status="NO_MATCH", lookup_status="SKIPPED")
        top = candidates[0]
        margin = top.score - candidates[1].score if len(candidates) > 1 else top.score - self.config.ontology_candidate_min_score
        matched = top.score >= self.config.ontology_match_min_score and margin >= self.config.ontology_match_min_margin
        result = RetrievalResult(
            mapping_status="MATCHED" if matched else "NEEDS_REVIEW", lookup_status="EMPTY",
            activities=candidates, selected_activity_id=top.activity_id if matched else None,
        )
        try:
            result.actions = repo.find_actions([c.activity_id for c in candidates], owner_id)
            result.lookup_status = "FOUND" if result.actions else "EMPTY"
        except OntologyLookupError as exc:
            result.lookup_status = "ERROR"
            result.error_stage = "ACTION_LOOKUP"
            result.error_code = exc.code
            logger.warning("ontology_lookup_failure stage=ACTION_LOOKUP code=%s", exc.code)
        return result

    @staticmethod
    def _error(stage, code):
        logger.warning("ontology_lookup_failure stage=%s code=%s", stage, code)
        return RetrievalResult(mapping_status="ERROR", lookup_status="ERROR", error_stage=stage, error_code=code)
