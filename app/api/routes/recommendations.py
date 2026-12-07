"""POST /internal/v1/recommendations/search 경계.

BLOCKED: musicSimilarity 공식과 resultVersion 발급이 정해지지 않아 성공 응답을 만들 수 없다.
그래서 이 router는 app/main.py에 등록하지 않는다(테스트 전용 app에서만 mount).
내부 예외의 status·code 매핑(ModelNotReady→503 등)도 code 목록이 정해질 때까지 등록하지 않는다.
"""

from fastapi import APIRouter, Depends

from app.api.dependencies import get_model_runtime
from app.api.schemas.recommendations import (
    RecommendationSearchRequest,
    RecommendationSearchResponse,
)
from app.matching.recommendation_service import (
    RecommendationSearchBlocked,
    RecommendationSearchService,
)


router = APIRouter(prefix="/internal/v1/recommendations", tags=["recommendations"])


def get_recommendation_service(runtime=Depends(get_model_runtime)) -> RecommendationSearchService:
    return RecommendationSearchService(runtime)


@router.post("/search", response_model=RecommendationSearchResponse)
def search_recommendations(
    request: RecommendationSearchRequest,
    service: RecommendationSearchService = Depends(get_recommendation_service),
):
    # runtime API는 동기이므로 def 엔드포인트(threadpool)에서 호출한다(ADR-0011).
    service.rank(request.canonicalText, request.candidate_pairs())
    # raw cosine을 대신 노출하거나 임시 점수로 응답을 완성하지 않는다.
    raise RecommendationSearchBlocked("music_similarity_and_result_version_blocked")
