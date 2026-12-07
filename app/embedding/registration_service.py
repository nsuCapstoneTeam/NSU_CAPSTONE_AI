"""업로드된 Audio 1건을 기존 저장 경로로 등록하고 결과를 내부 타입으로 분류한다.

HTTP status·오류 code·응답 필드는 서버 협의 019가 정하기 전까지 이 모듈에서 정하지 않는다.
업로드 크기 상한과 지원 형식(013)도 정하지 않는다. 경로는 DB·로그·오류 메시지에 남기지 않는다.
모든 함수는 동기 함수이므로 async 엔드포인트에서 직접 호출하지 않는다.
"""

from __future__ import annotations

import enum
import hashlib
import logging
import os
import re
import tempfile
from dataclasses import dataclass

from app.embedding.audio_embedding import AudioEmbeddingError, AudioEmbeddingResult
from app.embedding.storage import AudioEmbeddingStorage
from app.inference.model_runtime import InferenceBusy, ModelNotReady, RegistrationBusy
from app.repository.audio_lifecycle_repository import AudioDeleted
from app.repository.audio_processing_repository import AttemptNoLongerProcessing, ProcessingInProgress
from app.repository.embedding_repository import (
    EmbeddingConflict, EmbeddingSaveResult, validate_audio_revision,
)


logger = logging.getLogger(__name__)

# 서버 협의 015: 소문자 하이픈 UUIDv7. \Z로 끝 뒤 개행도 거절한다.
_MUSIC_ID_PATTERN = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z')
# DB와 생성기가 쓰는 SHA-256 표기(소문자 64자리 hex)와 같다.
_SHA256_PATTERN = re.compile(r'[0-9a-f]{64}\Z')
# 생성 결과 metadata 가운데 로컬 경로를 담는 key. 벡터·profile identity에는 포함되지 않는다.
_PATH_METADATA_KEYS = ('source_path', 'checkpoint_path')
# 기존 저장 경로가 'input'으로 기록하는 사유와 같다.
_INPUT_REJECTION_REASONS = frozenset({
    'audio_duration_below_minimum', 'audio_duration_above_maximum', 'audio_file_empty',
})
# 경로나 원문 예외가 섞이지 않은 것으로 확인된 사유 code만 그대로 전달한다.
_KNOWN_FAILURE_REASONS = frozenset({
    'audio_file_missing', 'audio_file_unreadable', 'audio_source_changed',
    'audio_embedding_failed', 'audio_decode_or_preprocessing_failed',
    'audio_projection_dimension_unavailable', 'embedding_dimension_mismatch',
    'audio_checkpoint_revision_mismatch', 'audio_checkpoint_file_unavailable',
    'audio_checkpoint_sha256_mismatch', 'pinned_msclap_audio_encoder_unavailable',
    'audio_generation_profile_changed', 'stored_embedding_identity_mismatch',
    'embedding_identity_has_different_vector_or_profile', 'attempt_no_longer_processing',
})
_COPY_BUFFER_BYTES = 1024 * 1024


class RegistrationOutcome(str, enum.Enum):
    CREATED = 'CREATED'
    REUSED = 'REUSED'


class RegistrationFailureKind(str, enum.Enum):
    """내부 분류다. HTTP status·wire code와의 대응은 019 확정 후 API 계층에서 정한다."""
    INVALID_REQUEST = 'INVALID_REQUEST'
    SOURCE_SHA_MISMATCH = 'SOURCE_SHA_MISMATCH'
    REGISTRATION_BUSY = 'REGISTRATION_BUSY'
    INFERENCE_BUSY = 'INFERENCE_BUSY'
    MODEL_NOT_READY = 'MODEL_NOT_READY'
    PROCESSING = 'PROCESSING'
    DELETED = 'DELETED'
    REVISION_SOURCE_CONFLICT = 'REVISION_SOURCE_CONFLICT'
    INVALID_AUDIO = 'INVALID_AUDIO'
    FAILED = 'FAILED'


@dataclass(frozen=True)
class RegistrationResult:
    outcome: RegistrationOutcome
    saved: EmbeddingSaveResult


class RegistrationRejected(Exception):
    """등록 실패. 메시지에는 분류와 사유 code만 담고 경로·원문 예외는 담지 않는다."""

    def __init__(self, kind: RegistrationFailureKind, reason: str):
        self.kind = kind
        self.reason = reason
        super().__init__(f'{kind.value}: {reason}')


class _PathlessAudioGenerator:
    """생성 결과에서 로컬 경로 key만 뺀다. 벡터와 generation profile은 그대로 둔다."""

    def __init__(self, generator):
        self._generator = generator

    def generation_profile(self, audio_path):
        return self._generator.generation_profile(audio_path)

    def generate(self, audio_path, *, expected_sha256=None):
        result = self._generator.generate(audio_path, expected_sha256=expected_sha256)
        metadata = {key: value for key, value in result.metadata.items()
                    if key not in _PATH_METADATA_KEYS}
        return AudioEmbeddingResult(vector=result.vector, metadata=metadata)


def _validate_request(music_id, audio_revision, source_sha256):
    if not isinstance(music_id, str) or not _MUSIC_ID_PATTERN.match(music_id):
        raise RegistrationRejected(RegistrationFailureKind.INVALID_REQUEST, 'invalid_music_id')
    try:
        validate_audio_revision(audio_revision)
    except ValueError:
        raise RegistrationRejected(RegistrationFailureKind.INVALID_REQUEST, 'invalid_audio_revision') from None
    if not isinstance(source_sha256, str) or not _SHA256_PATTERN.match(source_sha256):
        raise RegistrationRejected(RegistrationFailureKind.INVALID_REQUEST, 'invalid_source_sha256')


def _classify(error: Exception) -> RegistrationRejected:
    if isinstance(error, RegistrationBusy):
        return RegistrationRejected(RegistrationFailureKind.REGISTRATION_BUSY, 'registration_in_progress')
    if isinstance(error, InferenceBusy):
        return RegistrationRejected(RegistrationFailureKind.INFERENCE_BUSY, 'inference_busy')
    if isinstance(error, ModelNotReady):
        return RegistrationRejected(RegistrationFailureKind.MODEL_NOT_READY, 'model_not_ready')
    if isinstance(error, ProcessingInProgress):
        return RegistrationRejected(RegistrationFailureKind.PROCESSING, 'audio_processing_in_progress')
    if isinstance(error, AudioDeleted):
        return RegistrationRejected(RegistrationFailureKind.DELETED, 'audio_revision_deleted')
    if isinstance(error, AttemptNoLongerProcessing):
        return RegistrationRejected(RegistrationFailureKind.FAILED, 'attempt_no_longer_processing')
    if isinstance(error, EmbeddingConflict) and str(error) == 'audio_revision_has_different_source':
        return RegistrationRejected(RegistrationFailureKind.REVISION_SOURCE_CONFLICT,
                                    'audio_revision_has_different_source')
    if isinstance(error, AudioEmbeddingError):
        if error.reason in _INPUT_REJECTION_REASONS:
            return RegistrationRejected(RegistrationFailureKind.INVALID_AUDIO, error.reason)
        reason = error.reason if error.reason in _KNOWN_FAILURE_REASONS else 'audio_generation_failed'
        return RegistrationRejected(RegistrationFailureKind.FAILED, reason)
    if isinstance(error, EmbeddingConflict) and str(error) in _KNOWN_FAILURE_REASONS:
        return RegistrationRejected(RegistrationFailureKind.FAILED, str(error))
    return RegistrationRejected(RegistrationFailureKind.FAILED, 'audio_registration_failed')


class AudioRegistrationService:
    """업로드 임시 저장 → SHA-256 검증 → 등록 slot → 기존 저장 경로 → 결과 분류 → 임시 파일 정리."""

    def __init__(self, runtime, *, repository=None, temp_dir=None):
        self._runtime = runtime
        self._repository = repository
        self._temp_dir = temp_dir

    def register(self, music_id, audio_revision, source_sha256, upload) -> RegistrationResult:
        """upload는 읽기 가능한 binary file 객체다. 크기 상한은 호출자(API 계층)의 몫이다."""
        _validate_request(music_id, audio_revision, source_sha256)
        descriptor, path = tempfile.mkstemp(prefix='audio-registration-', dir=self._temp_dir)
        try:
            try:
                with os.fdopen(descriptor, 'wb') as target:
                    digest = hashlib.sha256()
                    while chunk := upload.read(_COPY_BUFFER_BYTES):
                        digest.update(chunk)
                        target.write(chunk)
            except Exception as error:
                logger.warning('Audio upload could not be written: %s', type(error).__name__)
                raise RegistrationRejected(RegistrationFailureKind.FAILED, 'audio_upload_failed') from None
            if digest.hexdigest() != source_sha256:
                raise RegistrationRejected(RegistrationFailureKind.SOURCE_SHA_MISMATCH, 'source_sha256_mismatch')
            return self._store(music_id, audio_revision, path)
        except RegistrationRejected as rejected:
            logger.info('Audio registration rejected: music_id=%s audio_revision=%s kind=%s reason=%s',
                        music_id, audio_revision, rejected.kind.value, rejected.reason)
            raise
        finally:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError as error:
                # 정리 실패도 경로 없이 남긴다. 원래 결과·예외는 바꾸지 않는다.
                logger.error('Audio registration temp file cleanup failed: %s', type(error).__name__)

    def _store(self, music_id, audio_revision, path) -> RegistrationResult:
        try:
            # 획득 순서는 ADR-0011대로 slot → (storage 내부) 추론 guard다.
            with self._runtime.registration_slot():
                generator = _PathlessAudioGenerator(self._runtime.audio_generator())
                storage = AudioEmbeddingStorage(generator=generator, repository=self._repository)
                saved = storage.store(music_id, path, audio_revision=audio_revision)
        except Exception as error:
            rejected = _classify(error)
            if rejected.reason in ('audio_generation_failed', 'audio_registration_failed'):
                logger.warning('Unclassified audio registration failure: %s', type(error).__name__)
            # 원문 예외에는 경로가 들어갈 수 있으므로 연결하지 않는다.
            raise rejected from None
        outcome = RegistrationOutcome.CREATED if saved.created else RegistrationOutcome.REUSED
        return RegistrationResult(outcome, saved)
