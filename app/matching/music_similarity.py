"""시연 한정 표시 점수(Slack 합의 12-07). 정식 calibration이 아니며 정확도·확률이 아니다.

musicSimilarity = clamp(100 × raw cosine / 0.4, 0, 100)
- 순위는 raw cosine이 정한다. 이 값으로 재정렬하지 않는다(단조 변환이라 순서가 뒤집히지 않는다).
- 반올림하지 않는다. 정수 표시는 Spring이 한다.
- resultVersion과 Audio/Text generation profile의 대응은 docs/guides/RECOMMENDATION_SEARCH_API.md에 둔다.
"""

import math

from app.matching.recommendation_result import SafeRecommendationItem

RESULT_VERSION = "rec1.msclap2023.rawcos.lin0-0.4.provisional"
# raw cosine 0.4를 100으로 보는 시연용 임시 기준점이다.
_FULL_SCALE_COSINE = 0.4


def provisional_music_similarity(raw_cosine):
    if type(raw_cosine) not in (int, float) or not math.isfinite(raw_cosine) or not -1 <= raw_cosine <= 1:
        raise ValueError("invalid_raw_cosine")
    return min(100.0, max(0.0, 100.0 * raw_cosine / _FULL_SCALE_COSINE))


def safe_items(rankings):
    """내부 순위 결과를 외부 안전 필드만 가진 값으로 바꾼다. raw cosine은 넘기지 않는다."""
    return tuple(SafeRecommendationItem(row.rank, row.music_id, row.audio_revision,
                                        provisional_music_similarity(row.raw_cosine)) for row in rankings)
