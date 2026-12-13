from fastapi import APIRouter, Depends

from app.core.internal_auth import verify_internal_api_key
from app.schemas.recommendation.v3.recommendation import RecommendationRequest, RecommendationResponse
from app.services.recommendation.v3.recommendation_service import recommend

api_router = APIRouter(tags=["Recommendation V3"], dependencies=[Depends(verify_internal_api_key)])


@api_router.post("/recommendations", response_model=RecommendationResponse)
def get_recommendations(request: RecommendationRequest) -> RecommendationResponse:
    return recommend(request)
