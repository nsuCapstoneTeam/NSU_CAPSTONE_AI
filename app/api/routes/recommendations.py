"""POST /internal/v1/recommendations/search 경계.

BLOCKED: musicSimilarity 공식과 resultVersion 발급이 정해지지 않아 성공 응답을 만들 수 없다.
그래서 이 router는 app/main.py에 등록하지 않는다(테스트 전용 app에서만 mount).
내부 예외의 status·code 매핑(ModelNotReady→503 등)도 code 목록이 정해질 때까지 등록하지 않는다.
"""

from fastapi import APIRouter

from app.api.schemas.recommendations import (
    RecommendationSearchRequest,
    RecommendationSearchResponse,
)
from app.matching.recommendation_service import RecommendationSearchBlocked


router = APIRouter(prefix="/internal/v1/recommendations", tags=["recommendations"])


@router.post("/search", response_model=RecommendationSearchResponse)
def search_recommendations(request: RecommendationSearchRequest):
    # 요청 schema 검증은 FastAPI가 이 함수 호출 전에 끝낸다.
    # 응답을 완성할 수 없으므로 Text Embedding·DB 검색을 시작하기 전에 중단한다.
    # 내부 검색은 RecommendationSearchService.rank에 연결돼 있다.
    raise RecommendationSearchBlocked("music_similarity_and_result_version_blocked")
