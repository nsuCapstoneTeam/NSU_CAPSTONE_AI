"""Audio 등록·상태 조회의 내부 분류를 외부 HTTP 응답 값으로 바꾸는 순수 함수.

근거: 서버 협의 019 1-1과 Audio 오류 표(Accepted), code 이름은 024(Proposed)를 따른다.
PROPOSED라고 적은 줄은 019에서 아직 합의되지 않은 값이다. Main 결정으로 구현했으며 계약이 확정되면 바꿀 수 있다.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.embedding.registration_service import RegistrationFailureKind, RegistrationRejected


@dataclass(frozen=True)
class AudioErrorSpec:
    status_code: int
    code: str
    retryable: bool
    message: str
    reason: str | None = None
    retry_after: bool = False


# 019 1-1: 입력 거절 reason은 다음 다섯 값만 외부로 보낸다.
EXTERNAL_INPUT_REASONS = frozenset({
    'unsupported_format', 'audio_decode_failed', 'audio_duration_below_minimum',
    'audio_duration_above_maximum', 'audio_file_empty',
})

# 입증된 입력 오류의 내부 reason → 외부 reason
_INPUT_REASON_MAP = {
    'audio_format_not_allowed': 'unsupported_format',  # decode 전 허용 형식 검사
    'audio_format_not_recognised': 'unsupported_format',  # libsndfile 1
    'audio_encoding_unsupported': 'unsupported_format',  # libsndfile 4
    'audio_file_malformed': 'audio_decode_failed',  # libsndfile 3
    'audio_decode_or_preprocessing_failed': 'audio_decode_failed',  # 입증된 input 기록(과거 데이터 포함)
    'audio_duration_below_minimum': 'audio_duration_below_minimum',
    'audio_duration_above_maximum': 'audio_duration_above_maximum',
    'audio_file_empty': 'audio_file_empty',
}

# 상태 조회의 retryable은 저장된 failure_reason으로만 판정한다. failure_kind가 transient라는 이유로 true가 되지 않는다.
# PROPOSED(019 §2 "상태 응답"): reason별 값은 Main 결정이다.
NOT_RETRYABLE_STATUS_REASONS = frozenset({
    *_INPUT_REASON_MAP,
    'vbr_mp3_without_header_decoded_short', 'decoded_length_below_frame_length', 'unclassified_failure',
})
RETRYABLE_STATUS_REASONS = frozenset({
    'audio_generation_failed', 'audio_storage_failed', 'audio_embedding_failed', 'decoder_system_error',
    'server_memory_exhausted', 'server_os_error', 'stale_takeover', 'audio_source_changed',
})


def external_input_reason(internal_reason: str) -> str:
    """입증된 입력 오류의 내부 reason을 019의 다섯 값 중 하나로 바꾼다."""
    return _INPUT_REASON_MAP.get(internal_reason, 'audio_decode_failed')


def status_retryable(reason: str | None) -> bool:
    """모르는 reason은 재시도를 권하지 않는다."""
    return reason in RETRYABLE_STATUS_REASONS


def external_failure(kind: str | None, reason: str | None) -> dict | None:
    """상태 조회 failure 본문. input이면 외부 reason 다섯 값으로, 그 밖은 저장 reason 그대로(PROPOSED)."""
    if kind is None:
        return None
    return {'kind': kind, 'reason': external_input_reason(reason) if kind == 'input' else reason}


def registration_error(rejected: RegistrationRejected, *, upload_limit_enabled: bool) -> AudioErrorSpec:
    """등록 실패를 외부 오류로 바꾼다."""
    kind = rejected.kind
    if kind is RegistrationFailureKind.INVALID_AUDIO:
        # 019 1-1 Accepted
        return AudioErrorSpec(422, 'INVALID_AUDIO_INPUT', False, 'The audio file was rejected.',
                              reason=external_input_reason(rejected.reason))
    if kind is RegistrationFailureKind.DECODER_LIMITATION:
        # 019 Audio 오류 표 Accepted. reason 없음.
        return AudioErrorSpec(500, 'AUDIO_DECODER_UNSUPPORTED', False,
                              'The audio decoder does not support this input.')
    if kind is RegistrationFailureKind.PROCESSING:
        return AudioErrorSpec(409, 'AUDIO_PROCESSING', False, 'The audio revision is being processed.')
    if kind is RegistrationFailureKind.REVISION_SOURCE_CONFLICT:
        return AudioErrorSpec(409, 'REVISION_SOURCE_CONFLICT', False,
                              'The revision is associated with a different source.')
    if kind is RegistrationFailureKind.DELETED:
        return AudioErrorSpec(409, 'AUDIO_DELETED', False, 'The audio revision was deleted.')
    if kind is RegistrationFailureKind.SOURCE_SHA_MISMATCH:
        return AudioErrorSpec(422, 'SOURCE_SHA_MISMATCH', False, 'The source SHA-256 does not match the file.')
    if kind in (RegistrationFailureKind.REGISTRATION_BUSY, RegistrationFailureKind.INFERENCE_BUSY):
        # 019 1-1: 429와 Retry-After. code는 024(PROPOSED).
        return AudioErrorSpec(429, kind.value, True, 'The audio registration is busy.', retry_after=True)
    if kind in (RegistrationFailureKind.MODEL_NOT_READY, RegistrationFailureKind.DATABASE_UNAVAILABLE):
        # 019 1-1: 503과 Retry-After. code는 024(PROPOSED).
        return AudioErrorSpec(503, kind.value, True, 'The audio registration is unavailable.', retry_after=True)
    if kind is RegistrationFailureKind.INVALID_REQUEST:
        # PROPOSED(019 §2 "요청 형식 오류"). musicId 형식 오류는 015대로 422.
        if rejected.reason == 'invalid_music_id':
            return invalid_music_id()
        return invalid_request()
    if kind is RegistrationFailureKind.UPLOAD_TOO_LARGE and upload_limit_enabled:
        # PROPOSED(019 조건부): 설정으로 켰을 때만 상한을 둔다.
        return AudioErrorSpec(413, 'AUDIO_UPLOAD_TOO_LARGE', False, 'The audio file is too large.')
    if kind is RegistrationFailureKind.DECODE_UNDETERMINED:
        # PROPOSED
        return AudioErrorSpec(500, 'AUDIO_DECODE_UNDETERMINED', False, 'The audio could not be decoded.')
    # SERVER_ERROR·FAILED, 그리고 상한을 끈 상태에서 나올 수 없는 UPLOAD_TOO_LARGE. PROPOSED
    return server_error()


def invalid_request() -> AudioErrorSpec:
    # PROPOSED(019 §2 "요청 형식 오류")
    return AudioErrorSpec(400, 'INVALID_AUDIO_REQUEST', False, 'The audio request is invalid.')


def invalid_music_id() -> AudioErrorSpec:
    # 015: musicId 형식 오류는 422. code는 024(PROPOSED).
    return AudioErrorSpec(422, 'INVALID_MUSIC_ID', False, 'The musicId is invalid.')


def not_found() -> AudioErrorSpec:
    # PROPOSED(019 C4 미확정): 재등록 허용 여부는 말하지 않는다.
    return AudioErrorSpec(404, 'AUDIO_NOT_FOUND', False, 'No audio embedding status was found.')


def database_unavailable() -> AudioErrorSpec:
    return AudioErrorSpec(503, 'DATABASE_UNAVAILABLE', True, 'The audio registration is unavailable.',
                          retry_after=True)


def server_error() -> AudioErrorSpec:
    # PROPOSED
    return AudioErrorSpec(500, 'AUDIO_SERVER_ERROR', True, 'The audio request failed.')
