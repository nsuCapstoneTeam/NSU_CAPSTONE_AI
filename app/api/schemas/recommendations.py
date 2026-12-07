"""POST /internal/v1/recommendations/search 요청·응답 schema(서버 협의 015·017, 오류는 017 후속 Proposed).

형식 검증만 한다. 빈 후보·후보 상한(설정값)은 route가 검사한다.
"""

import math
import re

from pydantic import BaseModel, Field, StrictInt, StrictStr, field_validator, model_validator
from pydantic_core import PydanticCustomError

# 015: Spring이 발급하는 소문자 hyphen UUIDv7. fullmatch로 끝의 개행도 거부한다.
_MUSIC_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
# 017: ASCII 영문자, 공백, &, 쉼표, hyphen만 허용하고 공백이 아닌 문자가 하나 이상 있어야 한다.
# 겹치는 반복이 없는 단일 문자 집합만 쓴다. 공백 아닌 문자 조건은 따로 검사해 선형 시간을 유지한다.
_CANONICAL_TEXT = re.compile(r"[A-Za-z &,\-]+")
# 017: resultVersion 형식. 현재 발급값은 app.matching.music_similarity.RESULT_VERSION(시연 한정)이다.
_RESULT_VERSION = re.compile(r"[A-Za-z0-9._-]{1,64}")
_MAX_AUDIO_REVISION = 9223372036854775807
_MAX_RESULTS = 100


def _music_id(value: str) -> str:
    if not _MUSIC_ID.fullmatch(value):
        raise ValueError("musicId must be a lowercase hyphenated UUIDv7 string")
    return value


class RecommendationCandidate(BaseModel):
    musicId: StrictStr
    audioRevision: StrictInt = Field(ge=1, le=_MAX_AUDIO_REVISION)

    @field_validator("musicId")
    @classmethod
    def _check_music_id(cls, value: str) -> str:
        return _music_id(value)


class RecommendationSearchRequest(BaseModel):
    """canonicalText는 번역·문구 수정 없이 그대로 Text Embedding 입력이 된다.

    GPT-2 77 토큰 상한은 tokenizer가 필요하므로 Text Embedding 생성 단계에서 truncation 없이 검사한다.
    """

    canonicalText: StrictStr
    candidates: list[RecommendationCandidate]

    @field_validator("canonicalText")
    @classmethod
    def _check_canonical_text(cls, value: str) -> str:
        if not _CANONICAL_TEXT.fullmatch(value) or not value.strip(" "):
            raise ValueError("canonicalText contains characters outside the agreed set")
        return value

    @model_validator(mode="after")
    def _reject_duplicate_music_id(self):
        # 다른 audioRevision이어도 같은 musicId는 중복이다. 임의로 제거하지 않고 요청 전체를 거부한다.
        music_ids = [candidate.musicId for candidate in self.candidates]
        if len(set(music_ids)) != len(music_ids):
            # 422 DUPLICATE_CANDIDATE를 다른 형식 오류와 구분하는 전용 error type.
            raise PydanticCustomError("duplicate_candidate", "musicId must not repeat in candidates")
        return self

    def candidate_pairs(self) -> tuple[tuple[str, int], ...]:
        return tuple((candidate.musicId, candidate.audioRevision) for candidate in self.candidates)


class RecommendationResult(BaseModel):
    rank: StrictInt = Field(ge=1, le=_MAX_RESULTS)
    musicId: StrictStr
    audioRevision: StrictInt = Field(ge=1, le=_MAX_AUDIO_REVISION)
    musicSimilarity: float = Field(ge=0, le=100, allow_inf_nan=False)
    # 상세 기능 제공 전까지 항상 null이며 key는 항상 포함한다.
    details: None

    @field_validator("musicId")
    @classmethod
    def _check_music_id(cls, value: str) -> str:
        return _music_id(value)

    @field_validator("musicSimilarity", mode="before")
    @classmethod
    def _check_number(cls, value):
        if type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError("musicSimilarity must be a finite number")
        return value


class RecommendationSearchResponse(BaseModel):
    resultVersion: StrictStr
    results: list[RecommendationResult] = Field(max_length=_MAX_RESULTS)

    @field_validator("resultVersion")
    @classmethod
    def _check_result_version(cls, value: str) -> str:
        if not _RESULT_VERSION.fullmatch(value):
            raise ValueError("resultVersion format is invalid")
        return value

    @model_validator(mode="after")
    def _check_results(self):
        previous = None
        for expected_rank, result in enumerate(self.results, start=1):
            if result.rank != expected_rank:
                raise ValueError("rank must start at 1 and follow array order")
            if previous is not None and result.musicSimilarity > previous.musicSimilarity:
                raise ValueError("musicSimilarity must not increase along rank order")
            previous = result
        music_ids = [result.musicId for result in self.results]
        if len(set(music_ids)) != len(music_ids):
            raise ValueError("musicId must not repeat in results")
        return self


class InvalidCandidate(BaseModel):
    """422 CANDIDATE_UNUSABLE의 후보별 사유. reason 값은 Proposed다."""

    musicId: StrictStr
    audioRevision: StrictInt
    reason: StrictStr


def build_search_response(items, result_version: str) -> RecommendationSearchResponse:
    """외부 안전 필드(SafeRecommendationItem)만 응답으로 옮긴다. raw cosine과 provenance는 포함하지 않는다."""
    return RecommendationSearchResponse(
        resultVersion=result_version,
        results=[
            RecommendationResult(
                rank=item.rank,
                musicId=item.music_id,
                audioRevision=item.audio_revision,
                musicSimilarity=item.music_similarity,
                details=None,
            )
            for item in items
        ],
    )
