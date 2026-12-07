"""POST /internal/v1/recommendations/search (017, 오류 status·code는 017 후속·024 Proposed).

처리 순서: 요청 ID → 인증 → 본문 크기(middleware) → schema 검증 → 빈 후보·후보 상한 → 추론 → DB 검색.
- 후보 하나라도 쓸 수 없으면 전체 요청이 422 CANDIDATE_UNUSABLE이다. 대체·제외하지 않는다.
- musicSimilarity·resultVersion은 시연 한정 임시식이다(app/matching/music_similarity.py).
- ModelNotReady(503), InferenceBusy(429), DB 장애(503), 그 밖의 오류(500)는 공통 handler가 응답한다.
- 504 AI_TIMEOUT: AI 내부 요청 시간 한도가 정해지지 않아 내지 않는다.
"""

import logging

from fastapi import APIRouter, Request

from app.api.dependencies import get_model_runtime
from app.api.errors import ApiError, validation_error_code
from app.api.schemas.recommendations import (
    InvalidCandidate,
    RecommendationSearchRequest,
    RecommendationSearchResponse,
    build_search_response,
)
from app.embedding.text_embedding import TextEmbeddingError, TextTokenLimitExceeded
from app.matching.candidate_search import CandidateValidationFailed
from app.matching.recommendation_service import RecommendationSearchService
from app.repository.embedding_repository import CandidateCompatibilityStatus as Status

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal/v1/recommendations", tags=["recommendations"])

MAX_INVALID_CANDIDATES = 100
# 내부 진단 → 외부 reason(Proposed). 목록에 없는 상태는 500 INTERNAL_ERROR다(Main 승인 12-07).
_REASONS = {
    Status.MISSING_SOURCE: "NOT_FOUND",
    Status.MISSING_EMBEDDING: "EMBEDDING_MISSING",
    Status.INCOMPATIBLE_PROFILE: "PROFILE_INCOMPATIBLE",
    Status.INVALID_DIMENSION: "PROFILE_INCOMPATIBLE",
    Status.DELETED: "DELETED",
}


def _validation_code(errors):
    """여러 오류가 있으면 canonicalText → 중복 → 후보 형식 순으로 code를 정한다."""
    fields = {tuple(error.get("loc", ()))[1:2] for error in errors}
    if ("canonicalText",) in fields:
        return "INVALID_CANONICAL_TEXT"
    if any(error.get("type") == "duplicate_candidate" for error in errors):
        return "DUPLICATE_CANDIDATE"
    return "INVALID_CANDIDATE_FORMAT"


def _unprocessable(code, message, extra=None):
    return ApiError(status_code=422, code=code, message=message, retryable=False, extra=extra)


def _internal_error():
    return ApiError(status_code=500, code="INTERNAL_ERROR", message="internal error", retryable=False)


def _candidate_failure(error, request_id):
    invalid = [diagnostic for diagnostic in error.diagnostics if diagnostic.status != Status.COMPATIBLE]
    unmapped = sorted({diagnostic.status.value for diagnostic in invalid if diagnostic.status not in _REASONS})
    if unmapped or not invalid:
        # 데이터 불일치(AMBIGUOUS_PROFILE 등)는 진단 상태만 남긴다. 경로·vector는 남기지 않는다.
        logger.error("candidate validation inconsistent statuses=%s request_id=%s", unmapped, request_id)
        return _internal_error()
    items = [InvalidCandidate(musicId=diagnostic.music_id, audioRevision=diagnostic.audio_revision,
                              reason=_REASONS[diagnostic.status]).model_dump()
             for diagnostic in invalid[:MAX_INVALID_CANDIDATES]]
    return _unprocessable("CANDIDATE_UNUSABLE", "one or more candidates cannot be used",
                          extra={"invalidCandidates": items, "invalidCandidateCount": len(invalid)})


@router.post("/search", response_model=RecommendationSearchResponse)
@validation_error_code(_validation_code)
def search_recommendations(body: RecommendationSearchRequest, request: Request):
    settings = request.app.state.recommendation_settings
    pairs = body.candidate_pairs()
    if not pairs:
        raise _unprocessable("EMPTY_CANDIDATES", "candidates must not be empty")
    if len(pairs) > settings.max_candidates:
        raise _unprocessable("TOO_MANY_CANDIDATES", "too many candidates")

    service = RecommendationSearchService(get_model_runtime(request))
    try:
        result_version, items = service.search(body.canonicalText, pairs)
    except TextTokenLimitExceeded:
        raise _unprocessable("INVALID_CANONICAL_TEXT", "canonicalText exceeds the token limit") from None
    except TextEmbeddingError:
        logger.exception("text embedding failed request_id=%s", request.state.request_id)
        raise ApiError(status_code=500, code="INFERENCE_FAILED", message="inference failed",
                       retryable=False) from None
    except CandidateValidationFailed as error:
        raise _candidate_failure(error, request.state.request_id) from None
    return build_search_response(items, result_version)
