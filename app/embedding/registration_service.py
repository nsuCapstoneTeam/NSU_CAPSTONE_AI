"""업로드된 Audio 1건을 기존 저장 경로로 등록하고 결과를 내부 타입으로 분류한다.

HTTP status·오류 code·응답 필드는 서버 협의 019가 정하기 전까지 이 모듈에서 정하지 않는다.
업로드 크기 상한은 호출자가 명시적으로 주입하며 계약값으로 두지 않는다. 지원 형식(013)도 정하지 않는다.
경로는 DB·로그·오류 메시지에 남기지 않는다.
모든 함수는 동기 함수이므로 async 엔드포인트에서 직접 호출하지 않는다.
"""

from __future__ import annotations

import enum
import hashlib
import logging
import os
import re
import stat
import tempfile
import threading
import time
from dataclasses import dataclass

try:
    import fcntl
except ImportError:  # Windows 개발 환경. 운영 runtime(Linux)에서는 항상 있다.
    fcntl = None

import psycopg

from app.embedding.audio_embedding import (
    MIN_AUDIO_DURATION_SECONDS, AudioEmbeddingError, AudioEmbeddingResult,
)
from app.embedding.mp3_frame_probe import probe_mp3_frames
from app.embedding.storage import AudioEmbeddingStorage
from app.inference.model_runtime import InferenceBusy, ModelNotReady, RegistrationBusy
from app.repository.audio_lifecycle_repository import AudioDeleted
from app.repository.audio_processing_repository import AttemptNoLongerProcessing, ProcessingInProgress
from app.repository.embedding_repository import (
    EmbeddingConflict, EmbeddingSaveResult, validate_audio_revision,
)


logger = logging.getLogger(__name__)

# 서버 협의 015: 소문자 하이픈 UUIDv7. \Z로 끝 뒤 개행도 거절한다.
MUSIC_ID_PATTERN = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z')
# DB와 생성기가 쓰는 SHA-256 표기(소문자 64자리 hex)와 같다.
_SHA256_PATTERN = re.compile(r'[0-9a-f]{64}\Z')
# 생성 결과 metadata 가운데 로컬 경로를 담는 key. 벡터·profile identity에는 포함되지 않는다.
_PATH_METADATA_KEYS = ('source_path', 'checkpoint_path')
# libsndfile 공개 오류 번호 가운데 입력 파일 자체가 원인임을 나타내는 것만 입력 문제로 본다.
# (SF_ERR_UNRECOGNISED_FORMAT=1, SF_ERR_MALFORMED_FILE=3, SF_ERR_UNSUPPORTED_ENCODING=4)
_LIBSNDFILE_INPUT_ERRORS = {
    1: 'audio_format_not_recognised',
    3: 'audio_file_malformed',
    4: 'audio_encoding_unsupported',
}
# SF_ERR_SYSTEM: 파일 시스템 등 서버 쪽 오류.
_LIBSNDFILE_SYSTEM_ERROR = 2
# 경로나 원문 예외가 섞이지 않은 것으로 확인된 사유 code만 그대로 전달한다.
_KNOWN_FAILURE_REASONS = frozenset({
    'audio_source_changed', 'audio_embedding_failed',
    'audio_projection_dimension_unavailable', 'embedding_dimension_mismatch',
    'audio_checkpoint_revision_mismatch', 'audio_checkpoint_file_unavailable',
    'audio_checkpoint_sha256_mismatch', 'pinned_msclap_audio_encoder_unavailable',
    'audio_generation_profile_changed', 'stored_embedding_identity_mismatch',
    'embedding_identity_has_different_vector_or_profile',
})
_COPY_BUFFER_BYTES = 1024 * 1024
TEMP_FILE_PREFIX = 'audio-registration-'
# 이 시각 이후에 수정된 파일은 이 프로세스 또는 살아 있는 다른 프로세스의 것일 수 있어 정리하지 않는다.
_PROCESS_STARTED_AT = time.time()
# 이 프로세스가 현재 처리 중인 임시 파일 이름.
_active_temp_files: set[str] = set()
_active_temp_files_lock = threading.Lock()


class RegistrationOutcome(str, enum.Enum):
    CREATED = 'CREATED'
    REUSED = 'REUSED'


class RegistrationFailureKind(str, enum.Enum):
    """내부 분류다. HTTP status·wire code와의 대응은 019 확정 후 API 계층에서 정한다."""
    INVALID_REQUEST = 'INVALID_REQUEST'
    UPLOAD_TOO_LARGE = 'UPLOAD_TOO_LARGE'
    SOURCE_SHA_MISMATCH = 'SOURCE_SHA_MISMATCH'
    REGISTRATION_BUSY = 'REGISTRATION_BUSY'
    INFERENCE_BUSY = 'INFERENCE_BUSY'
    MODEL_NOT_READY = 'MODEL_NOT_READY'
    PROCESSING = 'PROCESSING'
    DELETED = 'DELETED'
    REVISION_SOURCE_CONFLICT = 'REVISION_SOURCE_CONFLICT'
    # 원인이 입력 파일임을 입증한 경우만 쓴다.
    INVALID_AUDIO = 'INVALID_AUDIO'
    # Xing/Info/VBRI 없는 VBR MP3를 현재 decoder가 프레임 기준 길이보다 짧게 읽은 경우.
    DECODER_LIMITATION = 'DECODER_LIMITATION'
    # decode에 실패했지만 입력 문제인지 서버 문제인지 입증하지 못한 경우.
    DECODE_UNDETERMINED = 'DECODE_UNDETERMINED'
    # 메모리 부족·디스크·OS 오류처럼 서버 쪽 자원 문제.
    SERVER_ERROR = 'SERVER_ERROR'
    # DB에 연결하지 못했거나 연결이 끊겼다.
    DATABASE_UNAVAILABLE = 'DATABASE_UNAVAILABLE'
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
    if not isinstance(music_id, str) or not MUSIC_ID_PATTERN.match(music_id):
        raise RegistrationRejected(RegistrationFailureKind.INVALID_REQUEST, 'invalid_music_id')
    try:
        validate_audio_revision(audio_revision)
    except ValueError:
        raise RegistrationRejected(RegistrationFailureKind.INVALID_REQUEST, 'invalid_audio_revision') from None
    if not isinstance(source_sha256, str) or not _SHA256_PATTERN.match(source_sha256):
        raise RegistrationRejected(RegistrationFailureKind.INVALID_REQUEST, 'invalid_source_sha256')


def _exception_chain(error):
    seen = set()
    pending = [error]
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending.extend((current.__cause__, current.__context__))


def _libsndfile_error_code(error):
    try:
        from soundfile import LibsndfileError
    except ImportError:
        return None
    for item in _exception_chain(error):
        if isinstance(item, LibsndfileError):
            return item.code
    return None


def _classify_short_decode(mp3_info):
    """decode 결과가 56초 미만일 때, 프레임 기준 길이와 비교해 입력 문제로 확정할 수 있는지 본다."""
    if mp3_info is None or mp3_info.total_samples < MIN_AUDIO_DURATION_SECONDS * mp3_info.sample_rate:
        return RegistrationRejected(RegistrationFailureKind.INVALID_AUDIO, 'audio_duration_below_minimum')
    if not mp3_info.has_vbr_header and mp3_info.variable_bitrate:
        return RegistrationRejected(RegistrationFailureKind.DECODER_LIMITATION,
                                    'vbr_mp3_without_header_decoded_short')
    # 프레임 기준으로는 충분히 긴데 다른 이유로 짧게 읽혔다. 원인을 입증하지 못했다.
    return RegistrationRejected(RegistrationFailureKind.DECODE_UNDETERMINED, 'decoded_length_below_frame_length')


def _classify(error: Exception, mp3_info=None) -> RegistrationRejected:
    if isinstance(error, RegistrationBusy):
        return RegistrationRejected(RegistrationFailureKind.REGISTRATION_BUSY, 'registration_in_progress')
    if isinstance(error, InferenceBusy):
        return RegistrationRejected(RegistrationFailureKind.INFERENCE_BUSY, 'inference_busy')
    if isinstance(error, ModelNotReady):
        return RegistrationRejected(RegistrationFailureKind.MODEL_NOT_READY, 'model_not_ready')
    if isinstance(error, ProcessingInProgress):
        return RegistrationRejected(RegistrationFailureKind.PROCESSING, 'audio_processing_in_progress')
    if isinstance(error, AttemptNoLongerProcessing):
        # 다른 작업이 처리 소유권을 넘겨받았다.
        return RegistrationRejected(RegistrationFailureKind.PROCESSING, 'attempt_no_longer_processing')
    if isinstance(error, AudioDeleted):
        return RegistrationRejected(RegistrationFailureKind.DELETED, 'audio_revision_deleted')
    if isinstance(error, EmbeddingConflict) and str(error) == 'audio_revision_has_different_source':
        return RegistrationRejected(RegistrationFailureKind.REVISION_SOURCE_CONFLICT,
                                    'audio_revision_has_different_source')
    chain = list(_exception_chain(error))
    if any(isinstance(item, psycopg.OperationalError) for item in chain):
        return RegistrationRejected(RegistrationFailureKind.DATABASE_UNAVAILABLE, 'database_unavailable')
    if any(isinstance(item, MemoryError) for item in chain):
        return RegistrationRejected(RegistrationFailureKind.SERVER_ERROR, 'server_memory_exhausted')
    if any(isinstance(item, OSError) for item in chain):
        return RegistrationRejected(RegistrationFailureKind.SERVER_ERROR, 'server_os_error')
    if isinstance(error, AudioEmbeddingError):
        if error.reason in ('audio_file_empty', 'audio_duration_above_maximum'):
            return RegistrationRejected(RegistrationFailureKind.INVALID_AUDIO, error.reason)
        if error.reason == 'audio_duration_below_minimum':
            return _classify_short_decode(mp3_info)
        if error.reason == 'audio_decode_or_preprocessing_failed':
            code = _libsndfile_error_code(error)
            if code in _LIBSNDFILE_INPUT_ERRORS:
                return RegistrationRejected(RegistrationFailureKind.INVALID_AUDIO, _LIBSNDFILE_INPUT_ERRORS[code])
            if code == _LIBSNDFILE_SYSTEM_ERROR:
                return RegistrationRejected(RegistrationFailureKind.SERVER_ERROR, 'decoder_system_error')
            return RegistrationRejected(RegistrationFailureKind.DECODE_UNDETERMINED, error.reason)
        if error.reason in ('audio_file_missing', 'audio_file_unreadable'):
            # 서비스가 만든 임시 파일을 읽지 못했다.
            return RegistrationRejected(RegistrationFailureKind.SERVER_ERROR, error.reason)
        reason = error.reason if error.reason in _KNOWN_FAILURE_REASONS else 'audio_generation_failed'
        return RegistrationRejected(RegistrationFailureKind.FAILED, reason)
    if isinstance(error, EmbeddingConflict) and str(error) in _KNOWN_FAILURE_REASONS:
        return RegistrationRejected(RegistrationFailureKind.FAILED, str(error))
    return RegistrationRejected(RegistrationFailureKind.FAILED, 'audio_registration_failed')


# attempt failure_reason에 그대로 기록하는 서비스 세부 사유. 상태 조회(get_status)도 같은 값을 허용한다.
_ATTEMPT_DETAIL_REASONS = frozenset({
    'vbr_mp3_without_header_decoded_short', 'decoded_length_below_frame_length',
    'audio_format_not_recognised', 'audio_file_malformed', 'audio_encoding_unsupported',
    'decoder_system_error', 'server_memory_exhausted', 'server_os_error',
    'audio_duration_below_minimum', 'audio_duration_above_maximum', 'audio_file_empty',
    'audio_decode_or_preprocessing_failed',
})


def _attempt_failure(mp3_info):
    """storage가 최초 fail()에 기록할 (kind, reason)을 서비스 분류에 맞춘다.

    입증된 입력 문제만 'input'으로 남긴다. decoder 한계·판정 불가·서버 장애는 'transient'다.
    reason은 서비스 세부 사유를 그대로 남겨 상태 조회에서도 원인을 구분할 수 있게 한다.
    """
    def classify(error, kind, reason):
        rejected = _classify(error, mp3_info)
        # failure_kind는 재시도 가능 여부가 아니라 "입력 탓으로 입증됐는지"만 뜻한다.
        kind = 'input' if rejected.kind is RegistrationFailureKind.INVALID_AUDIO else 'transient'
        if rejected.reason in _ATTEMPT_DETAIL_REASONS:
            return kind, rejected.reason
        if reason in ('audio_duration_below_minimum', 'audio_duration_above_maximum', 'audio_file_empty'):
            # 입력 사유 code였지만 서버 장애 등으로 입력 문제가 입증되지 않았다.
            return kind, 'audio_generation_failed'
        return kind, reason
    return classify


def _lock_exclusive(descriptor):
    if fcntl is not None:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)


class AudioRegistrationService:
    """업로드 임시 저장 → SHA-256 검증 → 등록 slot → 기존 저장 경로 → 결과 분류 → 임시 파일 정리.

    temp_dir는 등록 임시 파일 전용 디렉터리, max_upload_bytes는 호출자가 정한 상한이다.
    둘 다 기본값이 없다. max_upload_bytes=None은 크기로 거절하지 않는다는 명시적 선택이다.
    """

    def __init__(self, runtime, *, temp_dir, max_upload_bytes, repository=None):
        if max_upload_bytes is not None and (type(max_upload_bytes) is not int or max_upload_bytes < 1):
            raise ValueError('max_upload_bytes must be None or a positive integer')
        if temp_dir is None or not os.path.isdir(temp_dir):
            raise ValueError('temp_dir must be an existing directory')
        self._runtime = runtime
        self._repository = repository
        self._temp_dir = os.fspath(temp_dir)
        self._max_upload_bytes = max_upload_bytes

    @property
    def upload_limit_enabled(self) -> bool:
        return self._max_upload_bytes is not None

    @property
    def max_upload_bytes(self) -> int | None:
        return self._max_upload_bytes

    def register(self, music_id, audio_revision, source_sha256, upload) -> RegistrationResult:
        """upload는 읽기 가능한 binary file 객체다."""
        _validate_request(music_id, audio_revision, source_sha256)
        try:
            descriptor, path = tempfile.mkstemp(prefix=TEMP_FILE_PREFIX, dir=self._temp_dir)
        except Exception as error:
            raise self._rejected(_classify_local(error, 'audio_upload_write_failed'),
                                 music_id, audio_revision) from None
        name = os.path.basename(path)
        closed = False
        try:
            # 처리 중에는 lock을 유지해 다른 프로세스의 정리 대상에서 빠진다.
            try:
                _lock_exclusive(descriptor)
            except OSError as error:
                raise _classify_local(error, 'audio_upload_write_failed') from None
            with _active_temp_files_lock:
                _active_temp_files.add(name)
            return self._register_file(descriptor, path, music_id, audio_revision, source_sha256, upload)
        except RegistrationRejected as rejected:
            raise self._rejected(rejected, music_id, audio_revision) from None
        finally:
            if fcntl is None:
                # lock이 없는 플랫폼(Windows)은 열린 파일을 지울 수 없으므로 먼저 닫는다.
                os.close(descriptor)
                closed = True
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError as error:
                # 정리 실패도 경로 없이 남긴다. 원래 결과·예외는 바꾸지 않는다.
                logger.error('Audio registration temp file cleanup failed: %s', type(error).__name__)
            with _active_temp_files_lock:
                _active_temp_files.discard(name)
            if not closed:
                # 파일을 지운 뒤에 닫아 lock을 푼다.
                os.close(descriptor)

    @staticmethod
    def _rejected(rejected, music_id, audio_revision):
        logger.info('Audio registration rejected: music_id=%s audio_revision=%s kind=%s reason=%s',
                    music_id, audio_revision, rejected.kind.value, rejected.reason)
        return rejected

    def _register_file(self, descriptor, path, music_id, audio_revision, source_sha256, upload):
        digest = hashlib.sha256()
        total = 0
        with os.fdopen(descriptor, 'wb', closefd=False) as target:
            while True:
                try:
                    # 상한을 1 byte라도 넘는지 알 수 있을 만큼만 읽는다.
                    size = (_COPY_BUFFER_BYTES if self._max_upload_bytes is None
                            else min(_COPY_BUFFER_BYTES, self._max_upload_bytes - total + 1))
                    chunk = upload.read(size)
                except Exception as error:
                    raise _classify_local(error, 'audio_upload_read_failed') from None
                if not chunk:
                    break
                total += len(chunk)
                if self._max_upload_bytes is not None and total > self._max_upload_bytes:
                    raise RegistrationRejected(RegistrationFailureKind.UPLOAD_TOO_LARGE, 'audio_upload_too_large')
                digest.update(chunk)
                try:
                    target.write(chunk)
                except Exception as error:
                    raise _classify_local(error, 'audio_upload_write_failed') from None
            try:
                target.flush()
            except Exception as error:
                raise _classify_local(error, 'audio_upload_write_failed') from None
        if digest.hexdigest() != source_sha256:
            raise RegistrationRejected(RegistrationFailureKind.SOURCE_SHA_MISMATCH, 'source_sha256_mismatch')
        if total == 0:
            # SHA가 맞는 빈 파일은 형식 검사 전에 019의 audio_file_empty로 거절한다.
            raise RegistrationRejected(RegistrationFailureKind.INVALID_AUDIO, 'audio_file_empty')
        mp3_info = self._probe_mp3(path)
        if mp3_info is None:
            # 019 1-1: decode 전에 파일 내용으로 허용 형식(MPEG-1·2·2.5 Layer III, ID3v2·ID3v1 허용)을 검사한다.
            raise RegistrationRejected(RegistrationFailureKind.INVALID_AUDIO, 'audio_format_not_allowed')
        return self._store(music_id, audio_revision, path, mp3_info)

    @staticmethod
    def _probe_mp3(path):
        try:
            with open(path, 'rb') as source:
                return probe_mp3_frames(source.read())
        except Exception as error:
            # 서비스가 만든 임시 파일을 읽지 못한 것은 입력 탓이 아니다.
            raise _classify_local(error, 'audio_format_probe_failed') from None

    def _store(self, music_id, audio_revision, path, mp3_info) -> RegistrationResult:
        try:
            # 획득 순서는 ADR-0011대로 slot → (storage 내부) 추론 guard다.
            with self._runtime.registration_slot():
                generator = _PathlessAudioGenerator(self._runtime.audio_generator())
                storage = AudioEmbeddingStorage(generator=generator, repository=self._repository)
                saved = storage.store(music_id, path, audio_revision=audio_revision,
                                      classify_failure=_attempt_failure(mp3_info))
        except Exception as error:
            rejected = _classify(error, mp3_info)
            if rejected.reason in ('audio_generation_failed', 'audio_registration_failed'):
                logger.warning('Unclassified audio registration failure: %s', type(error).__name__)
            # 원문 예외에는 경로가 들어갈 수 있으므로 연결하지 않는다.
            raise rejected from None
        outcome = RegistrationOutcome.CREATED if saved.created else RegistrationOutcome.REUSED
        return RegistrationResult(outcome, saved)

    def cleanup_orphaned_temp_files(self) -> int:
        """강제 종료로 남은 이 디렉터리의 등록 임시 파일만 지우고 지운 개수를 반환한다.

        다음을 모두 만족하는 파일만 지운다.
        - 이름이 TEMP_FILE_PREFIX로 시작하는 일반 파일(symlink·디렉터리 제외)
        - 이 프로세스가 처리 중인 파일이 아님
        - 마지막 수정 시각이 이 프로세스 시작 이전
        - 배타 lock을 즉시 얻을 수 있음(처리 중인 프로세스는 lock을 쥐고 있고, 죽으면 OS가 lock을 푼다)
        lock을 지원하지 않는 플랫폼에서는 안전을 입증할 수 없으므로 아무것도 지우지 않는다.
        """
        if fcntl is None:
            return 0
        removed = 0
        try:
            entries = list(os.scandir(self._temp_dir))
        except OSError as error:
            logger.error('Audio registration temp directory scan failed: %s', type(error).__name__)
            return 0
        for entry in entries:
            if not entry.name.startswith(TEMP_FILE_PREFIX):
                continue
            with _active_temp_files_lock:
                if entry.name in _active_temp_files:
                    continue
            try:
                if self._remove_if_orphaned(entry.path):
                    removed += 1
            except OSError as error:
                logger.warning('Audio registration temp file cleanup skipped: %s', type(error).__name__)
        if removed:
            logger.info('Removed %d orphaned audio registration temp files.', removed)
        return removed

    @staticmethod
    def _remove_if_orphaned(path) -> bool:
        try:
            before = os.lstat(path)
        except FileNotFoundError:
            return False
        if not stat.S_ISREG(before.st_mode) or before.st_mtime >= _PROCESS_STARTED_AT:
            return False
        try:
            descriptor = os.open(path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        except FileNotFoundError:
            return False
        try:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False  # 살아 있는 프로세스가 처리 중이다.
            opened = os.fstat(descriptor)
            current = os.lstat(path)
            # 검사한 파일과 lock을 얻은 파일이 같은 파일인지 확인한다.
            if ((opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
                    or (current.st_dev, current.st_ino) != (before.st_dev, before.st_ino)
                    or current.st_mtime >= _PROCESS_STARTED_AT):
                return False
            os.remove(path)
            return True
        finally:
            os.close(descriptor)


def _classify_local(error, reason):
    """업로드 읽기·쓰기 단계의 예외 분류. 서버 자원 문제만 SERVER_ERROR로 확정한다."""
    if isinstance(error, MemoryError):
        return RegistrationRejected(RegistrationFailureKind.SERVER_ERROR, 'server_memory_exhausted')
    if reason == 'audio_upload_write_failed' and isinstance(error, OSError):
        return RegistrationRejected(RegistrationFailureKind.SERVER_ERROR, reason)
    logger.warning('Audio upload failed: %s', type(error).__name__)
    return RegistrationRejected(RegistrationFailureKind.FAILED, reason)
