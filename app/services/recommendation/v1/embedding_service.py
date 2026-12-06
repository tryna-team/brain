"""사용 중단된 v1 import 경로 유지. 실제 구현은 공통 서비스에서 관리한다.

과거 D102의 4096차원 저장 데이터와의 검색 호환성을 보장하지 않는다.
"""
from app.services.recommendation.embedding_service import EmbeddingService

__all__ = ["EmbeddingService"]
