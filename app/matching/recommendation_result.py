"""추천 HTTP 계약과 분리된 내부 결과 검증. 점수 변환과 버전 발급은 수행하지 않는다."""

import json
import math
import re
from dataclasses import dataclass
from uuid import UUID

from app.repository.embedding_repository import (
    CandidateCompatibilityResult,
    CandidateCompatibilityStatus,
    CandidateRankingResult,
    CompatibleCandidate,
    generation_profile_sha256,
    validate_audio_revision,
    validate_music_id,
)


@dataclass(frozen=True)
class GenerationProvenance:
    """실제 generation profile의 불변 snapshot. 경로 등을 포함할 수 있는 내부 전용 정보다."""

    profile_json: str

    def __post_init__(self):
        profile = json.loads(self.profile_json)
        if not isinstance(profile, dict):
            raise ValueError('invalid_generation_profile')
        for key in ('model', 'model_version', 'checkpoint_revision', 'checkpoint_sha256'):
            _version(profile.get(key), key)
        if not re.fullmatch('[0-9a-f]{40}', profile['checkpoint_revision']):
            raise ValueError('invalid_checkpoint_revision')
        if not re.fullmatch('[0-9a-f]{64}', profile['checkpoint_sha256']):
            raise ValueError('invalid_checkpoint_sha256')
        # NaN을 거부하고 caller의 가변 dict와 분리된 canonical snapshot을 보관한다.
        object.__setattr__(self, 'profile_json', json.dumps(
            profile, sort_keys=True, separators=(',', ':'), allow_nan=False))

    @classmethod
    def from_profile(cls, profile):
        return cls(json.dumps(profile, allow_nan=False))

    @property
    def profile_sha256(self):
        return generation_profile_sha256(json.loads(self.profile_json))


@dataclass(frozen=True)
class RecommendationProvenance:
    text_generation: GenerationProvenance
    audio_generations: tuple[GenerationProvenance, ...]
    ranking_version: str | None = None
    transformation_version: str | None = None
    calibration_version: str | None = None
    details_version: str | None = None
    response_contract_version: str | None = None

    @property
    def text_generation_version(self):
        return json.loads(self.text_generation.profile_json).get('generation_version')

    def __post_init__(self):
        if not isinstance(self.text_generation, GenerationProvenance):
            raise TypeError('invalid_text_generation_provenance')
        if not isinstance(self.audio_generations, tuple) or not all(
            isinstance(item, GenerationProvenance) for item in self.audio_generations
        ):
            raise TypeError('audio_generations must be an immutable tuple')
        hashes = [item.profile_sha256 for item in self.audio_generations]
        if len(set(hashes)) != len(hashes):
            raise ValueError('duplicate_audio_generation_provenance')
        _version(self.text_generation_version, 'text_generation_version')
        for key in ('ranking_version', 'transformation_version', 'calibration_version',
                    'details_version', 'response_contract_version'):
            if getattr(self, key) is not None:
                _version(getattr(self, key), key)


@dataclass(frozen=True)
class DisplayScore:
    """호출자가 명시적으로 제공한 exact identity별 반올림하지 않은 표시 점수."""

    candidate: CompatibleCandidate
    music_similarity: float


@dataclass(frozen=True)
class InternalRecommendationItem:
    ranking: CandidateRankingResult
    music_similarity: float


@dataclass(frozen=True)
class SafeRecommendationItem:
    """향후 외부 투영에 사용할 필드만 가진 값. JSON DTO/serializer가 아니다."""

    rank: int
    music_id: str
    audio_revision: int
    music_similarity: float


@dataclass(frozen=True)
class InternalRecommendationResult:
    items: tuple[InternalRecommendationItem, ...]
    provenance: RecommendationProvenance

    def safe_items(self):
        return tuple(SafeRecommendationItem(
            item.ranking.rank, item.ranking.music_id, item.ranking.audio_revision,
            item.music_similarity) for item in self.items)


def _version(value, name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'invalid_{name}')


def _identity(candidate):
    validate_music_id(candidate.music_id)
    validate_audio_revision(candidate.audio_revision)
    if not isinstance(candidate.generation_profile_sha256, str) or not re.fullmatch(
        '[0-9a-f]{64}', candidate.generation_profile_sha256
    ):
        raise ValueError('invalid_generation_profile_sha256')
    return (candidate.music_id, candidate.audio_revision, str(UUID(candidate.embedding_id)),
            candidate.generation_profile_sha256)


def _number(value, lower, upper, name):
    if type(value) not in (int, float) or not math.isfinite(value) or not lower <= value <= upper:
        raise ValueError(f'invalid_{name}')


def assemble_recommendation_result(*, request_candidates, compatibility_results,
                                   ranking_results, display_scores, provenance):
    """전체 후보 검증 성공을 확인한 후 기존 raw cosine 순서와 명시 점수를 결합한다.

    빈 입력/중복의 HTTP 처리 정책을 정하지 않는다. 내부 빈 결과는 허용하며,
    중복 pair는 Repository DUPLICATE 진단과 마찬가지로 조립을 거부한다.
    후보 독립 변환의 올바름과 provenance의 실제 실행 출처는 caller의 책임이다.
    여기서는 해당 요청 안의 identity·순서·단조성·동일 cosine 점수를 검증한다.
    """
    if not isinstance(provenance, RecommendationProvenance):
        raise TypeError('invalid_recommendation_provenance')
    pairs = []
    for pair in request_candidates:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError('invalid_request_candidate')
        validate_music_id(pair[0])
        validate_audio_revision(pair[1])
        pairs.append(tuple(pair))
    if len(set(pairs)) != len(pairs):
        raise ValueError('duplicate_request_candidate')
    if len(compatibility_results) != len(pairs):
        raise ValueError('incomplete_candidate_validation')
    validated = set()
    for ordinal, (pair, diagnostic) in enumerate(zip(pairs, compatibility_results)):
        if not isinstance(diagnostic, CandidateCompatibilityResult):
            raise TypeError('invalid_candidate_compatibility_result')
        validate_music_id(diagnostic.music_id)
        validate_audio_revision(diagnostic.audio_revision)
        if (type(diagnostic.ordinal) is not int or diagnostic.ordinal != ordinal
                or (diagnostic.music_id, diagnostic.audio_revision) != pair):
            raise ValueError('candidate_validation_request_mismatch')
        if (diagnostic.status != CandidateCompatibilityStatus.COMPATIBLE
                or not isinstance(diagnostic.compatible_candidate, CompatibleCandidate)):
            raise ValueError('candidate_validation_failed')
        identity = _identity(diagnostic.compatible_candidate)
        if identity[:2] != pair:
            raise ValueError('validated_candidate_identity_mismatch')
        validated.add(identity)
    profile_hashes = {identity[3] for identity in validated}
    if profile_hashes != {item.profile_sha256 for item in provenance.audio_generations}:
        raise ValueError('audio_generation_provenance_mismatch')

    if len(ranking_results) != min(len(validated), 100):
        raise ValueError('invalid_result_count')
    ranked = []
    seen_pairs = set()
    previous_key = None
    for rank, row in enumerate(ranking_results, start=1):
        if not isinstance(row, CandidateRankingResult):
            raise TypeError('invalid_candidate_ranking_result')
        if type(row.rank) is not int or row.rank != rank:
            raise ValueError('invalid_rank')
        identity = _identity(row)
        if identity not in validated:
            raise ValueError('ranking_identity_not_validated')
        if identity[:2] in seen_pairs:
            raise ValueError('duplicate_ranked_candidate')
        seen_pairs.add(identity[:2])
        _number(row.raw_cosine, -1, 1, 'raw_cosine')
        # 기존 Repository의 PostgreSQL UTF-8 C collation과 UUID 결정 순서를 유지한다.
        key = (-row.raw_cosine, row.music_id.encode('utf-8'), row.audio_revision, UUID(row.embedding_id).int)
        if previous_key is not None and key < previous_key:
            raise ValueError('invalid_raw_cosine_order')
        previous_key = key
        ranked.append((identity, row))

    scores = {}
    for score in display_scores:
        if not isinstance(score, DisplayScore) or not isinstance(score.candidate, CompatibleCandidate):
            raise TypeError('invalid_display_score')
        identity = _identity(score.candidate)
        if identity in scores:
            raise ValueError('duplicate_display_score')
        _number(score.music_similarity, 0, 100, 'music_similarity')
        scores[identity] = score.music_similarity
    if set(scores) != {identity for identity, _ in ranked}:
        raise ValueError('display_score_identity_mismatch')
    items = []
    previous = None
    for identity, row in ranked:
        score = scores[identity]
        if previous is not None:
            if score > previous.music_similarity:
                raise ValueError('nonmonotonic_music_similarity')
            if row.raw_cosine == previous.ranking.raw_cosine and score != previous.music_similarity:
                raise ValueError('same_cosine_requires_same_score')
        item = InternalRecommendationItem(row, score)
        items.append(item)
        previous = item
    return InternalRecommendationResult(tuple(items), provenance)
