"""Audio 등록·상태 조회의 외부 응답 매핑(순수 함수) 테스트. HTTP·DB·모델을 쓰지 않는다."""
import inspect
import re

import pytest

from app.api import audio_registration_mapping as mapping
from app.embedding.registration_service import RegistrationFailureKind, RegistrationRejected
from app.repository.audio_processing_repository import AudioProcessingRepository


def status_lookup_reasons():
    """get_status가 그대로 돌려주는 저장 reason 전체(그 밖은 unclassified_failure)."""
    source = inspect.getsource(AudioProcessingRepository.get_status)
    block = source[source.index("if reason is not None and reason not in ("):source.index("reason = 'unclassified_failure'")]
    return set(re.findall(r"'([a-z0-9_]+)'", block)) | {'unclassified_failure'}


def test_every_status_reason_has_exactly_one_retryable_decision():
    reasons = status_lookup_reasons()
    assert len(reasons) >= 18  # 추출이 비어 통과하는 것을 막는다
    assert not mapping.RETRYABLE_STATUS_REASONS & mapping.NOT_RETRYABLE_STATUS_REASONS
    undecided = reasons - mapping.RETRYABLE_STATUS_REASONS - mapping.NOT_RETRYABLE_STATUS_REASONS
    assert undecided == set()


@pytest.mark.parametrize('reason', [
    'audio_duration_below_minimum', 'audio_duration_above_maximum', 'audio_file_empty',
    'audio_format_not_recognised', 'audio_file_malformed', 'audio_encoding_unsupported',
    'audio_decode_or_preprocessing_failed', 'vbr_mp3_without_header_decoded_short',
    'decoded_length_below_frame_length', 'unclassified_failure', 'unknown_future_reason', None,
])
def test_not_retryable_status_reasons(reason):
    # transient로 저장됐다는 이유만으로 true가 되지 않는다. 모르는 reason은 false다.
    assert mapping.status_retryable(reason) is False


@pytest.mark.parametrize('reason', sorted(mapping.RETRYABLE_STATUS_REASONS))
def test_retryable_status_reasons(reason):
    assert mapping.status_retryable(reason) is True


@pytest.mark.parametrize('internal,external', [
    ('audio_format_not_allowed', 'unsupported_format'),
    ('audio_format_not_recognised', 'unsupported_format'),
    ('audio_encoding_unsupported', 'unsupported_format'),
    ('audio_file_malformed', 'audio_decode_failed'),
    ('audio_decode_or_preprocessing_failed', 'audio_decode_failed'),
    ('audio_duration_below_minimum', 'audio_duration_below_minimum'),
    ('audio_duration_above_maximum', 'audio_duration_above_maximum'),
    ('audio_file_empty', 'audio_file_empty'),
])
def test_input_reasons_map_to_019_values(internal, external):
    assert mapping.external_input_reason(internal) == external
    assert external in mapping.EXTERNAL_INPUT_REASONS


def test_status_failure_body():
    assert mapping.external_failure(None, None) is None
    assert mapping.external_failure('input', 'audio_format_not_recognised') == {
        'kind': 'input', 'reason': 'unsupported_format'}
    # decoder 한계는 input이 아니고 저장 reason을 그대로 보낸다.
    assert mapping.external_failure('transient', 'vbr_mp3_without_header_decoded_short') == {
        'kind': 'transient', 'reason': 'vbr_mp3_without_header_decoded_short'}


def spec(kind, reason='x', enabled=False):
    return mapping.registration_error(RegistrationRejected(kind, reason), upload_limit_enabled=enabled)


K = RegistrationFailureKind


@pytest.mark.parametrize('kind,reason,status,code,retryable,external_reason,retry_after', [
    (K.INVALID_AUDIO, 'audio_format_not_allowed', 422, 'INVALID_AUDIO_INPUT', False, 'unsupported_format', False),
    (K.INVALID_AUDIO, 'audio_file_malformed', 422, 'INVALID_AUDIO_INPUT', False, 'audio_decode_failed', False),
    (K.INVALID_AUDIO, 'audio_duration_below_minimum', 422, 'INVALID_AUDIO_INPUT', False,
     'audio_duration_below_minimum', False),
    (K.DECODER_LIMITATION, 'vbr_mp3_without_header_decoded_short', 500, 'AUDIO_DECODER_UNSUPPORTED', False, None,
     False),
    (K.PROCESSING, 'audio_processing_in_progress', 409, 'AUDIO_PROCESSING', False, None, False),
    (K.PROCESSING, 'attempt_no_longer_processing', 409, 'AUDIO_PROCESSING', False, None, False),
    (K.REVISION_SOURCE_CONFLICT, 'x', 409, 'REVISION_SOURCE_CONFLICT', False, None, False),
    (K.DELETED, 'x', 409, 'AUDIO_DELETED', False, None, False),
    (K.SOURCE_SHA_MISMATCH, 'x', 422, 'SOURCE_SHA_MISMATCH', False, None, False),
    (K.REGISTRATION_BUSY, 'x', 429, 'REGISTRATION_BUSY', True, None, True),
    (K.INFERENCE_BUSY, 'x', 429, 'INFERENCE_BUSY', True, None, True),
    (K.MODEL_NOT_READY, 'x', 503, 'MODEL_NOT_READY', True, None, True),
    (K.DATABASE_UNAVAILABLE, 'x', 503, 'DATABASE_UNAVAILABLE', True, None, True),
    (K.INVALID_REQUEST, 'invalid_music_id', 422, 'INVALID_MUSIC_ID', False, None, False),
    (K.INVALID_REQUEST, 'invalid_audio_revision', 400, 'INVALID_AUDIO_REQUEST', False, None, False),
    (K.DECODE_UNDETERMINED, 'x', 500, 'AUDIO_DECODE_UNDETERMINED', False, None, False),
    (K.SERVER_ERROR, 'x', 500, 'AUDIO_SERVER_ERROR', True, None, False),
    (K.FAILED, 'x', 500, 'AUDIO_SERVER_ERROR', True, None, False),
])
def test_registration_error_table(kind, reason, status, code, retryable, external_reason, retry_after):
    result = spec(kind, reason)
    assert (result.status_code, result.code, result.retryable, result.reason, result.retry_after) == (
        status, code, retryable, external_reason, retry_after)


def test_every_failure_kind_is_mapped():
    for kind in RegistrationFailureKind:
        assert spec(kind).status_code >= 400


def test_upload_too_large_is_413_only_when_enabled():
    enabled = spec(K.UPLOAD_TOO_LARGE, 'audio_upload_too_large', enabled=True)
    assert (enabled.status_code, enabled.code, enabled.retryable) == (413, 'AUDIO_UPLOAD_TOO_LARGE', False)
    # 꺼져 있으면 서비스가 크기로 거절하지 않으므로 나올 수 없다. 나오면 413·400으로 바꾸지 않는다.
    disabled = spec(K.UPLOAD_TOO_LARGE, 'audio_upload_too_large', enabled=False)
    assert disabled.status_code == 500


def test_decoder_limitation_is_never_input_rejection():
    result = spec(K.DECODER_LIMITATION, 'vbr_mp3_without_header_decoded_short')
    assert result.code != 'INVALID_AUDIO_INPUT' and result.retryable is False and result.reason is None
