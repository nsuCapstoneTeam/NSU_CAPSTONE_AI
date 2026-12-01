"""canonicalText와 후보 pair를 전체 후보 검증과 raw cosine 순위로 잇는 내부 검색."""

import re
from uuid import UUID

from app.core.database import connect_database
from app.embedding.text_embedding import TextEmbeddingGenerator
from app.repository.embedding_repository import (
    AudioEmbeddingRepository,
    CandidateCompatibilityResult,
    CandidateCompatibilityStatus,
    CandidateRankingResult,
    CompatibleCandidate,
    EmbeddingConflict,
    prepare_text_embedding,
    validate_audio_revision,
    validate_music_id,
)


class CandidateValidationFailed(ValueError):
    """후보 하나라도 검증에 실패한 요청. 진단은 메시지 대신 내부 속성에만 보존한다."""

    def __init__(self, diagnostics):
        super().__init__('candidate_validation_failed')
        self.diagnostics = tuple(diagnostics)


class CandidateSearch:
    def __init__(self, generator=None, repository=None):
        self.generator = generator if generator is not None else TextEmbeddingGenerator()
        self.repository = repository if repository is not None else AudioEmbeddingRepository()

    def search(self, canonical_text, candidates):
        """모든 후보가 호환될 때만 순위를 반환하고, 아니면 전체 요청을 실패시킨다."""
        _validate_canonical_text(canonical_text)
        pairs = _copy_pairs(candidates)
        # 추론은 오래 걸리므로 결과 구조 검사까지 마친 뒤에만 DB 연결을 연다.
        query = self.generator.generate(canonical_text)
        prepare_text_embedding(query)
        with connect_database() as connection:
            # 진단과 ranking이 같은 snapshot을 보게 한다. snapshot은 첫 후보 검증 SQL에서 생긴다.
            connection.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            diagnostics = self.repository.check_candidate_compatibility(connection, pairs, query)
            selected = _select_all(pairs, diagnostics)
            results = self.repository.rank_candidates(connection, selected, query)
            _validate_ranking(selected, results)
        return results


def _validate_canonical_text(canonical_text):
    # match()와 $는 끝의 개행을 허용하므로 fullmatch를 쓴다.
    if (not isinstance(canonical_text, str) or not canonical_text.strip()
            or not re.fullmatch(r'[A-Za-z &,\-]+', canonical_text)):
        raise ValueError('invalid_canonical_text')


def _copy_pairs(candidates):
    """추론 중 호출자가 입력을 바꿔도 요청이 달라지지 않도록 복사본을 검사해 반환한다."""
    if not isinstance(candidates, (list, tuple)):
        raise TypeError('candidates must be a list or tuple of (music_id, audio_revision) pairs')
    pairs = []
    for candidate in candidates:
        if not isinstance(candidate, (list, tuple)) or len(candidate) != 2:
            raise ValueError('candidate must contain music_id and audio_revision')
        music_id, audio_revision = candidate
        validate_music_id(music_id)
        validate_audio_revision(audio_revision)
        pairs.append((music_id, audio_revision))
    return tuple(pairs)


def _identity(item):
    validate_music_id(item.music_id)
    validate_audio_revision(item.audio_revision)
    if not re.fullmatch('[0-9a-f]{64}', item.generation_profile_sha256):
        raise ValueError('invalid_generation_profile_sha256')
    # UUID 표기(대소문자 등)가 달라도 같은 embedding으로 비교한다.
    return (item.music_id, item.audio_revision, UUID(item.embedding_id),
            item.generation_profile_sha256)


def _select_all(pairs, diagnostics):
    """진단 전체가 요청과 대응하는지 먼저 확인해 내부 불일치와 후보 실패를 구분한다."""
    mismatch = EmbeddingConflict('candidate_diagnostics_mismatch')
    if not isinstance(diagnostics, (list, tuple)) or len(diagnostics) != len(pairs):
        raise mismatch
    selected = []
    embedding_ids = set()
    for ordinal, (pair, diagnostic) in enumerate(zip(pairs, diagnostics)):
        if (not isinstance(diagnostic, CandidateCompatibilityResult)
                or type(diagnostic.ordinal) is not int or diagnostic.ordinal != ordinal
                or type(diagnostic.audio_revision) is not int
                or (diagnostic.music_id, diagnostic.audio_revision) != pair
                or not isinstance(diagnostic.status, CandidateCompatibilityStatus)):
            raise mismatch
        candidate = diagnostic.compatible_candidate
        if diagnostic.status != CandidateCompatibilityStatus.COMPATIBLE:
            if candidate is not None:
                raise mismatch
            continue
        if not isinstance(candidate, CompatibleCandidate):
            raise mismatch
        try:
            music_id, audio_revision, embedding_id, _ = _identity(candidate)
        except (AttributeError, TypeError, ValueError) as error:
            raise mismatch from error
        if (music_id, audio_revision) != pair or embedding_id in embedding_ids:
            raise mismatch
        embedding_ids.add(embedding_id)
        selected.append(candidate)
    if len(selected) != len(pairs):
        raise CandidateValidationFailed(diagnostics)
    return selected


def _validate_ranking(selected, results):
    """보정이나 재정렬 없이, 선택한 identity와 순위 정책을 벗어난 결과를 전체 실패시킨다."""
    mismatch = EmbeddingConflict('candidate_ranking_mismatch')
    if not isinstance(results, (list, tuple)) or len(results) != min(len(selected), 100):
        raise mismatch
    remaining = {_identity(candidate) for candidate in selected}
    previous_key = None
    for rank, row in enumerate(results, start=1):
        if (not isinstance(row, CandidateRankingResult)
                or type(row.rank) is not int or row.rank != rank):
            raise mismatch
        try:
            identity = _identity(row)
            # 한 번 나온 identity를 제거해 미선택과 중복을 함께 거부한다.
            remaining.remove(identity)
        except (AttributeError, KeyError, TypeError, ValueError) as error:
            raise mismatch from error
        # NaN과 무한대도 이 범위 비교를 통과하지 못한다. NaN은 정렬 비교에 쓸 수 없어 먼저 거부한다.
        if type(row.raw_cosine) not in (int, float) or not -1 <= row.raw_cosine <= 1:
            raise ValueError('invalid_database_cosine')
        music_id, audio_revision, embedding_id, _ = identity
        # PostgreSQL의 COLLATE "C"와 같은 UTF-8 byte 순서로 동점을 확인한다.
        key = (-row.raw_cosine, music_id.encode('utf-8'), audio_revision, embedding_id)
        if previous_key is not None and key < previous_key:
            raise mismatch
        previous_key = key
