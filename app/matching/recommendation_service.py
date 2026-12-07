"""검색 요청을 ModelRuntime Text Embedding과 기존 CandidateSearch로 잇는 내부 서비스.

BLOCKED(사용자·Backend 결정 전):
- musicSimilarity 변환 공식(NSUAI-39)과 resultVersion 발급 규칙: 정상 응답을 만들지 않는다.
- 빈 후보 정책(C8): 추론 전에 거부만 하고 정상 결과로 취급하지 않는다.
- 후보 상한(C14): 검사하지 않는다.
"""

from app.matching.candidate_search import CandidateSearch


class RecommendationSearchBlocked(NotImplementedError):
    """정책이 정해지지 않아 이 요청을 끝까지 처리할 수 없다."""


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
            raise RecommendationSearchBlocked("empty_candidates_policy_blocked")
        music_ids = [pair[0] for pair in pairs]
        if len(set(music_ids)) != len(music_ids):
            raise ValueError("duplicate_music_id")
        # 공유 guard가 주입된 생성기다. 번역·문구 수정 없이 canonicalText를 그대로 넘긴다.
        generator = self._runtime.text_generator()
        return tuple(CandidateSearch(generator, self._repository).search(canonical_text, pairs))
