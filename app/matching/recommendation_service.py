"""검색 요청을 ModelRuntime Text Embedding과 기존 CandidateSearch로 잇는 내부 서비스.

- 후보 전체 검증, raw cosine 순위, Top100은 CandidateSearch가 그대로 수행한다.
- 빈 후보와 후보 상한은 HTTP 경계에서 422로 거절한다. 내부 호출의 빈 후보도 추론 전에 거부한다.
"""

from app.matching.candidate_search import CandidateSearch
from app.matching.music_similarity import RESULT_VERSION, safe_items


class RecommendationSearchService:
    def __init__(self, runtime, repository=None):
        self._runtime = runtime
        self._repository = repository

    def rank(self, canonical_text, candidates):
        """전체 후보 검증을 통과한 경우에만 raw cosine 내림차순 Top100을 돌려준다.

        모델이 READY가 아니면 ModelNotReady가 즉시 발생하고 DB 연결을 열지 않는다.
        """
        pairs = tuple(candidates)
        if not pairs:
            raise ValueError("empty_candidates")
        music_ids = [pair[0] for pair in pairs]
        if len(set(music_ids)) != len(music_ids):
            raise ValueError("duplicate_music_id")
        # 공유 guard가 주입된 생성기다. 번역·문구 수정 없이 canonicalText를 그대로 넘긴다.
        generator = self._runtime.text_generator()
        return tuple(CandidateSearch(generator, self._repository).search(canonical_text, pairs))

    def search(self, canonical_text, candidates):
        """(resultVersion, 외부 안전 결과)를 돌려준다. 표시 점수는 시연 한정 임시식이다."""
        return RESULT_VERSION, safe_items(self.rank(canonical_text, candidates))
