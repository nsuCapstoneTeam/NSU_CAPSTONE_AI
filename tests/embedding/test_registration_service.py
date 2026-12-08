"""등록 서비스 단위 테스트. Fake 생성기·fake storage만 사용하며 실제 모델·DB 검증이 아니다."""
import hashlib
import io
import logging
import os
import time
from contextlib import contextmanager
from unittest.mock import Mock

import pytest
import torch

from app.embedding import registration_service as service_module
from app.embedding.audio_embedding import AudioEmbeddingError, AudioEmbeddingResult
from app.embedding.registration_service import (
    AudioRegistrationService, RegistrationFailureKind, RegistrationOutcome, RegistrationRejected,
)
from app.inference.model_runtime import InferenceBusy, ModelNotReady, ModelRuntime
from app.repository.audio_lifecycle_repository import AudioDeleted
from app.repository.audio_processing_repository import AttemptNoLongerProcessing, ProcessingInProgress
from app.repository.embedding_repository import EmbeddingConflict, EmbeddingSaveResult, prepare_embedding
from tests.helpers.model_runtime import runtime_settings
from tests.helpers.mp3_frames import mp3_stream
from test_embedding_storage import make_result
from test_mp3_frame_probe import wav_with_mp3_frames


MUSIC_ID = '01936f3e-8b2a-7c4d-9e5f-0123456789ab'
# 허용 형식 사전 검사를 통과하는 짧은 synthetic MPEG-1 Layer III 프레임 열(decode할 수 없다).
AUDIO = mp3_stream(20, vbr=False)
AUDIO_SHA = hashlib.sha256(AUDIO).hexdigest()


def saved(created):
    return EmbeddingSaveResult('id', MUSIC_ID, 3, 'c' * 64, created, AUDIO_SHA, 4)


class FakeStorage:
    """store() 호출 시 임시 파일 상태와 인자를 기록하고 지정된 결과를 낸다."""
    outcome = None
    calls = []

    def __init__(self, generator=None, repository=None):
        self.generator = generator
        self.repository = repository

    def store(self, music_id, audio_path, *, audio_revision, stale_before=None, classify_failure=None):
        with open(audio_path, 'rb') as source:
            content = source.read()
        FakeStorage.calls.append({'music_id': music_id, 'path': audio_path, 'revision': audio_revision,
                                  'content': content, 'generator': self.generator,
                                  'repository': self.repository, 'stale_before': stale_before})
        if isinstance(FakeStorage.outcome, BaseException):
            raise FakeStorage.outcome
        return FakeStorage.outcome


@pytest.fixture
def fake_storage(monkeypatch):
    FakeStorage.calls = []
    FakeStorage.outcome = saved(True)
    monkeypatch.setattr(service_module, 'AudioEmbeddingStorage', FakeStorage)
    return FakeStorage


@pytest.fixture
def runtime(monkeypatch):
    value = ModelRuntime(runtime_settings())
    monkeypatch.setattr(value, 'audio_generator', lambda: Mock(name='audio_generator'))
    return value


@pytest.fixture
def temp_dir(tmp_path):
    path = tmp_path / 'uploads'
    path.mkdir()
    return path


MAX_BYTES = 8 * 1024 * 1024


def register(runtime, temp_dir, *, music_id=MUSIC_ID, revision=3, sha=AUDIO_SHA, upload=None, repository=None,
             content=None, max_upload_bytes=MAX_BYTES):
    service = AudioRegistrationService(runtime, repository=repository, temp_dir=temp_dir,
                                       max_upload_bytes=max_upload_bytes)
    if content is not None:
        upload, sha = io.BytesIO(content), hashlib.sha256(content).hexdigest()
    return service.register(music_id, revision, sha, upload if upload is not None else io.BytesIO(AUDIO))


def test_new_registration_is_created_and_temp_file_removed(runtime, temp_dir, fake_storage):
    repository = Mock()
    result = register(runtime, temp_dir, repository=repository)
    assert result.outcome is RegistrationOutcome.CREATED
    assert result.saved == saved(True)
    call, = fake_storage.calls
    assert call['music_id'] == MUSIC_ID and call['revision'] == 3 and call['content'] == AUDIO
    assert call['repository'] is repository and call['stale_before'] is None
    assert call['path'].startswith(str(temp_dir))
    assert isinstance(call['generator'], service_module._PathlessAudioGenerator)
    assert list(temp_dir.iterdir()) == []


def test_existing_identity_is_reused(runtime, temp_dir, fake_storage):
    fake_storage.outcome = saved(False)
    assert register(runtime, temp_dir).outcome is RegistrationOutcome.REUSED
    assert list(temp_dir.iterdir()) == []


def test_large_upload_is_copied_in_chunks(runtime, temp_dir, fake_storage):
    content = mp3_stream(6000, vbr=False)  # 2 MiB 초과: 복사 buffer보다 크다.
    register(runtime, temp_dir, sha=hashlib.sha256(content).hexdigest(), upload=io.BytesIO(content))
    assert fake_storage.calls[0]['content'] == content


def test_source_sha_mismatch_is_rejected_before_slot(runtime, temp_dir, fake_storage):
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, sha='0' * 64)
    assert caught.value.kind is RegistrationFailureKind.SOURCE_SHA_MISMATCH
    assert caught.value.reason == 'source_sha256_mismatch'
    assert fake_storage.calls == []
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize('field,value,reason', [
    ('music_id', 'music-1', 'invalid_music_id'),
    ('music_id', MUSIC_ID.upper(), 'invalid_music_id'),
    ('music_id', MUSIC_ID + '\n', 'invalid_music_id'),
    ('music_id', '01936f3e-8b2a-4c4d-9e5f-0123456789ab', 'invalid_music_id'),  # UUIDv4
    ('music_id', '01936f3e-8b2a-7c4d-7e5f-0123456789ab', 'invalid_music_id'),  # variant 오류
    ('music_id', None, 'invalid_music_id'),
    ('revision', 0, 'invalid_audio_revision'),
    ('revision', True, 'invalid_audio_revision'),
    ('revision', '3', 'invalid_audio_revision'),
    ('revision', 9223372036854775808, 'invalid_audio_revision'),
    ('sha', AUDIO_SHA.upper(), 'invalid_source_sha256'),
    ('sha', AUDIO_SHA[:-1], 'invalid_source_sha256'),
    ('sha', AUDIO_SHA + '\n', 'invalid_source_sha256'),
    ('sha', None, 'invalid_source_sha256'),
])
def test_invalid_request_is_rejected_before_writing(runtime, temp_dir, fake_storage, field, value, reason):
    upload = Mock()
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, upload=upload, **{field: value})
    assert caught.value.kind is RegistrationFailureKind.INVALID_REQUEST
    assert caught.value.reason == reason
    upload.read.assert_not_called()
    assert fake_storage.calls == []
    assert list(temp_dir.iterdir()) == []


def test_concurrent_registration_is_rejected_immediately(runtime, temp_dir, fake_storage):
    with runtime.registration_slot():
        with pytest.raises(RegistrationRejected) as caught:
            register(runtime, temp_dir)
    assert caught.value.kind is RegistrationFailureKind.REGISTRATION_BUSY
    assert fake_storage.calls == []
    assert list(temp_dir.iterdir()) == []


def test_slot_is_released_after_success_and_failure(runtime, temp_dir, fake_storage):
    register(runtime, temp_dir)
    fake_storage.outcome = ProcessingInProgress('audio_processing_in_progress')
    with pytest.raises(RegistrationRejected):
        register(runtime, temp_dir)
    fake_storage.outcome = saved(False)
    assert register(runtime, temp_dir).outcome is RegistrationOutcome.REUSED


def test_model_not_ready_is_classified(temp_dir, fake_storage):
    runtime = ModelRuntime(runtime_settings())  # NOT_STARTED
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir)
    assert caught.value.kind is RegistrationFailureKind.MODEL_NOT_READY
    assert fake_storage.calls == []
    assert list(temp_dir.iterdir()) == []


SECRET_PATH = '/secret/location/upload.bin'


@pytest.mark.parametrize('error,kind,reason', [
    (ProcessingInProgress('audio_processing_in_progress'), 'PROCESSING', 'audio_processing_in_progress'),
    (AudioDeleted('audio_revision_deleted'), 'DELETED', 'audio_revision_deleted'),
    (EmbeddingConflict('audio_revision_has_different_source'), 'REVISION_SOURCE_CONFLICT',
     'audio_revision_has_different_source'),
    (AudioEmbeddingError('audio_duration_below_minimum', SECRET_PATH), 'INVALID_AUDIO',
     'audio_duration_below_minimum'),
    (AudioEmbeddingError('audio_duration_above_maximum', SECRET_PATH), 'INVALID_AUDIO',
     'audio_duration_above_maximum'),
    (AudioEmbeddingError('audio_file_empty', SECRET_PATH), 'INVALID_AUDIO', 'audio_file_empty'),
    (AudioEmbeddingError('audio_decode_or_preprocessing_failed', SECRET_PATH), 'DECODE_UNDETERMINED',
     'audio_decode_or_preprocessing_failed'),
    (AudioEmbeddingError('audio_file_missing', SECRET_PATH), 'SERVER_ERROR', 'audio_file_missing'),
    (AudioEmbeddingError('audio_file_unreadable', SECRET_PATH), 'SERVER_ERROR', 'audio_file_unreadable'),
    (AudioEmbeddingError('audio_source_changed', SECRET_PATH), 'FAILED', 'audio_source_changed'),
    (AudioEmbeddingError(f'model load failed at {SECRET_PATH}', SECRET_PATH), 'FAILED',
     'audio_generation_failed'),
    (EmbeddingConflict('stored_embedding_identity_mismatch'), 'FAILED', 'stored_embedding_identity_mismatch'),
    (EmbeddingConflict(f'unexpected {SECRET_PATH}'), 'FAILED', 'audio_registration_failed'),
    (AttemptNoLongerProcessing('attempt_no_longer_processing'), 'PROCESSING', 'attempt_no_longer_processing'),
    (MemoryError(), 'SERVER_ERROR', 'server_memory_exhausted'),
    (OSError(28, f'No space left on device: {SECRET_PATH}'), 'SERVER_ERROR', 'server_os_error'),
    (ModelNotReady('model is not ready'), 'MODEL_NOT_READY', 'model_not_ready'),
    (InferenceBusy('inference guard wait limit exceeded'), 'INFERENCE_BUSY', 'inference_busy'),
    (RuntimeError(f'connection to {SECRET_PATH} failed'), 'FAILED', 'audio_registration_failed'),
])
def test_storage_errors_are_classified_without_paths(runtime, temp_dir, fake_storage, caplog, error, kind, reason):
    fake_storage.outcome = error
    caplog.set_level(logging.DEBUG, logger=service_module.__name__)
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir)
    rejected = caught.value
    assert rejected.kind is RegistrationFailureKind(kind)
    assert rejected.reason == reason
    temp_path = fake_storage.calls[0]['path']
    for text in (str(rejected), caplog.text):
        assert SECRET_PATH not in text and temp_path not in text and str(temp_dir) not in text
    # 경로가 담긴 원문 예외를 연결하지 않는다.
    assert rejected.__cause__ is None and rejected.__suppress_context__
    assert list(temp_dir.iterdir()) == []


def test_upload_read_failure_is_classified_and_cleaned(runtime, temp_dir, fake_storage):
    upload = Mock()
    upload.read.side_effect = OSError(f'read failed {SECRET_PATH}')
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, upload=upload)
    assert caught.value.kind is RegistrationFailureKind.FAILED
    assert caught.value.reason == 'audio_upload_read_failed'
    assert SECRET_PATH not in str(caught.value) and caught.value.__cause__ is None
    assert fake_storage.calls == []
    assert list(temp_dir.iterdir()) == []


def test_temp_file_removed_on_unexpected_base_exception(runtime, temp_dir, fake_storage):
    fake_storage.outcome = KeyboardInterrupt()
    with pytest.raises(KeyboardInterrupt):
        register(runtime, temp_dir)
    assert list(temp_dir.iterdir()) == []


def test_stored_metadata_has_no_local_paths(monkeypatch, temp_dir):
    """실제 AudioEmbeddingStorage 경로에서 complete()에 전달되는 결과를 확인한다(DB는 Mock)."""
    original = make_result()
    original.metadata.update({'source_sha256': AUDIO_SHA, 'checkpoint_path': '/models/checkpoint.pt'})
    generator = Mock()
    generator.generation_profile.return_value = prepare_embedding(original)[1]
    generator.generate.return_value = original

    @contextmanager
    def connect():
        yield object()

    monkeypatch.setattr('app.embedding.storage.connect_database', connect)
    attempts = Mock()
    attempts.complete.side_effect = lambda connection, attempt, result: saved(True)
    monkeypatch.setattr('app.embedding.storage.AudioProcessingRepository', lambda repository: attempts)
    runtime = ModelRuntime(runtime_settings())
    monkeypatch.setattr(runtime, 'audio_generator', lambda: generator)

    result = register(runtime, temp_dir)

    assert result.outcome is RegistrationOutcome.CREATED
    stored = attempts.complete.call_args.args[2]
    assert 'source_path' not in stored.metadata and 'checkpoint_path' not in stored.metadata
    assert torch.equal(stored.vector, original.vector)
    assert prepare_embedding(stored)[1] == prepare_embedding(original)[1]
    assert original.metadata['source_path'] == '/test/audio.mp3'  # 원본 결과는 바꾸지 않는다.
    assert generator.generate.call_args.kwargs == {'expected_sha256': AUDIO_SHA}
    assert list(temp_dir.iterdir()) == []


def test_pathless_generator_keeps_profile_and_vector():
    original = make_result()
    inner = Mock()
    inner.generate.return_value = original
    wrapped = service_module._PathlessAudioGenerator(inner)
    assert wrapped.generation_profile('x') is inner.generation_profile.return_value
    stored = wrapped.generate('x', expected_sha256='a' * 64)
    assert isinstance(stored, AudioEmbeddingResult)
    assert stored.vector is original.vector
    assert set(original.metadata) - set(stored.metadata) == {'source_path'}


# ---------------------------------------------------------------- 생성자·크기 상한

@pytest.mark.parametrize('value', [0, -1, True, 1.5, '10'])
def test_max_upload_bytes_must_be_explicit_positive_integer(runtime, temp_dir, value):
    with pytest.raises(ValueError):
        AudioRegistrationService(runtime, temp_dir=temp_dir, max_upload_bytes=value)


def test_limit_and_temp_dir_have_no_defaults(runtime, temp_dir):
    with pytest.raises(TypeError):
        AudioRegistrationService(runtime, temp_dir=temp_dir)
    with pytest.raises(TypeError):
        AudioRegistrationService(runtime, max_upload_bytes=10)
    for value in (None, temp_dir / 'missing'):
        with pytest.raises(ValueError):
            AudioRegistrationService(runtime, temp_dir=value, max_upload_bytes=10)


class CountingReader:
    """읽힌 byte 수를 세는 무한(또는 고정 길이) 입력."""

    def __init__(self, size=None):
        self.size = size
        self.read_bytes = 0

    def read(self, count):
        if self.size is not None:
            count = min(count, self.size - self.read_bytes)
        self.read_bytes += count
        return b'\x01' * count


def test_upload_at_limit_is_accepted(runtime, temp_dir, fake_storage):
    assert register(runtime, temp_dir, max_upload_bytes=len(AUDIO)).outcome is RegistrationOutcome.CREATED
    assert fake_storage.calls[0]['content'] == AUDIO


def test_explicit_none_disables_size_limit(runtime, temp_dir, fake_storage):
    """외부 413이 꺼져 있으면 앱이 None을 명시적으로 넘기고, 크기로는 거절하지 않는다."""
    service = AudioRegistrationService(runtime, temp_dir=temp_dir, max_upload_bytes=None)
    assert service.upload_limit_enabled is False
    content = mp3_stream(6000, vbr=False)
    service.register(MUSIC_ID, 3, hashlib.sha256(content).hexdigest(), io.BytesIO(content))
    assert fake_storage.calls[0]['content'] == content
    assert make_service(runtime, temp_dir).upload_limit_enabled is True


@pytest.mark.parametrize('content', [
    b'not an audio file' * 100,
    b'RIFF' + bytes(1000),  # WAV 형식이라도 허용 형식이 아니다.
    b'OggS' + bytes(range(256)) * 8,
    b'ID3\x04\x00\x00\x00\x00\x00\x10' + bytes(16),  # ID3v2만 있고 프레임이 없다.
])
def test_non_mp3_content_is_rejected_before_storage(runtime, temp_dir, fake_storage, content):
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, content=content)
    assert (caught.value.kind, caught.value.reason) == (RegistrationFailureKind.INVALID_AUDIO,
                                                        'audio_format_not_allowed')
    assert fake_storage.calls == []
    assert list(temp_dir.iterdir()) == []


def test_wav_with_mp3_frames_in_samples_is_rejected_before_storage(runtime, temp_dir, fake_storage, monkeypatch):
    generator_calls = []
    monkeypatch.setattr(runtime, 'audio_generator', lambda: generator_calls.append(True))
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, content=wav_with_mp3_frames(50))
    assert (caught.value.kind, caught.value.reason) == (RegistrationFailureKind.INVALID_AUDIO,
                                                        'audio_format_not_allowed')
    assert generator_calls == []
    assert fake_storage.calls == []
    assert list(temp_dir.iterdir()) == []


def test_empty_upload_with_matching_sha_is_audio_file_empty(runtime, temp_dir, fake_storage, monkeypatch):
    generator_calls = []
    monkeypatch.setattr(runtime, 'audio_generator', lambda: generator_calls.append(True))
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, content=b'')
    assert (caught.value.kind, caught.value.reason) == (RegistrationFailureKind.INVALID_AUDIO, 'audio_file_empty')
    assert generator_calls == []
    assert fake_storage.calls == []
    assert list(temp_dir.iterdir()) == []


def test_empty_upload_with_wrong_sha_stays_sha_mismatch(runtime, temp_dir, fake_storage):
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, sha='0' * 64, upload=io.BytesIO(b''))
    assert (caught.value.kind, caught.value.reason) == (RegistrationFailureKind.SOURCE_SHA_MISMATCH,
                                                        'source_sha256_mismatch')
    assert fake_storage.calls == []
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize('content', [
    mp3_stream(20, vbr=False, id3_bytes=512),  # ID3v2
    mp3_stream(20, vbr=False) + b'TAG' + bytes(125),  # ID3v1
    mp3_stream(20, vbr=True, mpeg1=False),  # MPEG-2
    mp3_stream(20, vbr=True, mpeg1=False, mpeg25=True),  # MPEG-2.5
])
def test_allowed_mp3_layouts_pass_format_check(runtime, temp_dir, fake_storage, content):
    assert register(runtime, temp_dir, content=content).outcome is RegistrationOutcome.CREATED
    assert fake_storage.calls[0]['content'] == content


def test_format_probe_failure_is_server_error(runtime, temp_dir, fake_storage, monkeypatch):
    def broken(data):
        raise MemoryError()
    monkeypatch.setattr(service_module, 'probe_mp3_frames', broken)
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir)
    assert caught.value.kind is RegistrationFailureKind.SERVER_ERROR
    assert fake_storage.calls == []


def test_database_connection_failure_is_database_unavailable(runtime, temp_dir, fake_storage):
    import psycopg
    fake_storage.outcome = psycopg.OperationalError('connection refused at /secret/location')
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir)
    assert (caught.value.kind, caught.value.reason) == (RegistrationFailureKind.DATABASE_UNAVAILABLE,
                                                        'database_unavailable')
    assert 'secret' not in str(caught.value)


@pytest.mark.parametrize('size', [11, 5 * 1024 * 1024, None])
def test_upload_over_limit_stops_immediately_and_cleans(runtime, temp_dir, fake_storage, size):
    reader = CountingReader(size)
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, upload=reader, max_upload_bytes=10)
    assert caught.value.kind is RegistrationFailureKind.UPLOAD_TOO_LARGE
    assert caught.value.reason == 'audio_upload_too_large'
    assert reader.read_bytes == 11  # 상한 + 1 byte에서 읽기를 멈춘다.
    assert fake_storage.calls == []
    assert list(temp_dir.iterdir()) == []


def test_large_limit_reads_in_bounded_chunks(runtime, temp_dir, fake_storage):
    reader = CountingReader(3 * 1024 * 1024)
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, upload=reader, max_upload_bytes=2 * 1024 * 1024)
    assert caught.value.kind is RegistrationFailureKind.UPLOAD_TOO_LARGE
    assert reader.read_bytes == 2 * 1024 * 1024 + 1


def test_write_failure_is_server_error(runtime, temp_dir, fake_storage, monkeypatch):
    real_fdopen = os.fdopen

    class FailingFile:
        def __init__(self, handle):
            self.handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.handle.close()

        def write(self, data):
            raise OSError(28, f'No space left on device: {SECRET_PATH}')

        def flush(self):
            pass

    monkeypatch.setattr(service_module.os, 'fdopen', lambda *a, **k: FailingFile(real_fdopen(*a, **k)))
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir)
    assert caught.value.kind is RegistrationFailureKind.SERVER_ERROR
    assert caught.value.reason == 'audio_upload_write_failed'
    assert SECRET_PATH not in str(caught.value)
    monkeypatch.setattr(service_module.os, 'fdopen', real_fdopen)
    assert list(temp_dir.iterdir()) == []


# ---------------------------------------------------------------- decode 원인 구분

def chained(reason, cause):
    try:
        try:
            raise cause
        except BaseException as original:
            raise AudioEmbeddingError(reason, SECRET_PATH) from original
    except AudioEmbeddingError as error:
        return error


def libsndfile_error(code):
    import soundfile
    return soundfile.LibsndfileError(code, prefix=f"Error opening '{SECRET_PATH}': ")


@pytest.mark.parametrize('make_cause,kind,reason', [
    (lambda: libsndfile_error(1), 'INVALID_AUDIO', 'audio_format_not_recognised'),
    (lambda: libsndfile_error(3), 'INVALID_AUDIO', 'audio_file_malformed'),
    (lambda: libsndfile_error(4), 'INVALID_AUDIO', 'audio_encoding_unsupported'),
    (lambda: libsndfile_error(2), 'SERVER_ERROR', 'decoder_system_error'),
    # 공개 API가 의미를 보장하지 않는 내부 번호는 입력 문제로 확정하지 않는다.
    (lambda: libsndfile_error(7), 'DECODE_UNDETERMINED', 'audio_decode_or_preprocessing_failed'),
    (lambda: libsndfile_error(71), 'DECODE_UNDETERMINED', 'audio_decode_or_preprocessing_failed'),
    (lambda: RuntimeError('decoder crashed'), 'DECODE_UNDETERMINED', 'audio_decode_or_preprocessing_failed'),
    (lambda: ValueError('invalid_decoded_audio_shape'), 'DECODE_UNDETERMINED',
     'audio_decode_or_preprocessing_failed'),
    (lambda: MemoryError(), 'SERVER_ERROR', 'server_memory_exhausted'),
    (lambda: OSError(5, 'Input/output error'), 'SERVER_ERROR', 'server_os_error'),
])
def test_decode_failure_is_input_only_when_proven(runtime, temp_dir, fake_storage, make_cause, kind, reason):
    fake_storage.outcome = chained('audio_decode_or_preprocessing_failed', make_cause())
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir)
    assert (caught.value.kind, caught.value.reason) == (RegistrationFailureKind(kind), reason)
    assert SECRET_PATH not in str(caught.value)
    assert list(temp_dir.iterdir()) == []


def test_memory_error_during_inference_is_server_error(runtime, temp_dir, fake_storage):
    fake_storage.outcome = chained('audio_embedding_failed', MemoryError())
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir)
    assert caught.value.kind is RegistrationFailureKind.SERVER_ERROR


# ---------------------------------------------------------------- Xing 없는 VBR MP3



@pytest.mark.parametrize('content,kind,reason', [
    (mp3_stream(2200, vbr=True), 'DECODER_LIMITATION', 'vbr_mp3_without_header_decoded_short'),
    (mp3_stream(2200, vbr=True, tag='Xing'), 'DECODE_UNDETERMINED', 'decoded_length_below_frame_length'),
    (mp3_stream(2200, vbr=True, tag='VBRI'), 'DECODE_UNDETERMINED', 'decoded_length_below_frame_length'),
    (mp3_stream(2200, vbr=False), 'DECODE_UNDETERMINED', 'decoded_length_below_frame_length'),
    (mp3_stream(1000, vbr=True), 'INVALID_AUDIO', 'audio_duration_below_minimum'),
])
def test_short_decode_uses_frame_length(runtime, temp_dir, fake_storage, content, kind, reason):
    fake_storage.outcome = AudioEmbeddingError('audio_duration_below_minimum', SECRET_PATH)
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, content=content)
    assert (caught.value.kind, caught.value.reason) == (RegistrationFailureKind(kind), reason)
    assert list(temp_dir.iterdir()) == []


def test_frame_boundary_at_56_seconds(runtime, temp_dir, fake_storage):
    # 44.1 kHz MPEG-1: 56초 = 2,469,600 sample = 2,143.75 frame
    fake_storage.outcome = AudioEmbeddingError('audio_duration_below_minimum', SECRET_PATH)
    for frames, kind in ((2143, 'INVALID_AUDIO'), (2144, 'DECODER_LIMITATION')):
        with pytest.raises(RegistrationRejected) as caught:
            register(runtime, temp_dir, content=mp3_stream(frames, vbr=True))
        assert caught.value.kind is RegistrationFailureKind(kind)


# ---------------------------------------------------------------- 강제 종료 잔여 임시 파일 정리

needs_flock = pytest.mark.skipif(os.name == 'nt', reason='flock 기반 정리는 Linux runtime 전용')
OLD = service_module._PROCESS_STARTED_AT - 3600


def make_service(runtime, temp_dir):
    return AudioRegistrationService(runtime, temp_dir=temp_dir, max_upload_bytes=MAX_BYTES)


def leftover(temp_dir, name, mtime=OLD):
    path = temp_dir / name
    path.write_bytes(b'left')
    os.utime(path, (mtime, mtime))
    return path


@needs_flock
def test_cleanup_removes_only_old_unlocked_prefixed_regular_files(runtime, temp_dir, caplog):
    caplog.set_level(logging.DEBUG, logger=service_module.__name__)
    orphan = leftover(temp_dir, 'audio-registration-orphan')
    recent = leftover(temp_dir, 'audio-registration-recent', mtime=time.time())
    other_name = leftover(temp_dir, 'other-file')
    directory = temp_dir / 'audio-registration-dir'
    directory.mkdir()
    os.utime(directory, (OLD, OLD))
    target = leftover(temp_dir, 'symlink-target')
    link = temp_dir / 'audio-registration-link'
    link.symlink_to(target)
    os.utime(link, (OLD, OLD), follow_symlinks=False)

    assert make_service(runtime, temp_dir).cleanup_orphaned_temp_files() == 1
    assert not orphan.exists()
    for kept in (recent, other_name, directory, target, link):
        assert os.path.lexists(kept)
    assert str(temp_dir) not in caplog.text and 'audio-registration-orphan' not in caplog.text


@needs_flock
def test_cleanup_skips_file_locked_by_live_process_and_removes_after_kill(runtime, temp_dir):
    import signal
    import subprocess
    import sys
    path = leftover(temp_dir, 'audio-registration-other-process')
    holder = subprocess.Popen(
        [sys.executable, '-c',
         'import fcntl, os, sys, time\n'
         'fd = os.open(sys.argv[1], os.O_RDONLY)\n'
         'fcntl.flock(fd, fcntl.LOCK_EX)\n'
         'print("locked", flush=True)\n'
         'time.sleep(120)\n', str(path)],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == 'locked'
        service = make_service(runtime, temp_dir)
        assert service.cleanup_orphaned_temp_files() == 0
        assert path.exists()
        holder.send_signal(signal.SIGKILL)  # 강제 종료하면 OS가 lock을 푼다.
        holder.wait(timeout=10)
        assert service.cleanup_orphaned_temp_files() == 1
        assert not path.exists()
    finally:
        holder.kill()
        holder.wait(timeout=10)


@needs_flock
def test_cleanup_never_removes_file_being_processed(runtime, temp_dir, monkeypatch):
    results = []

    class ProbingStorage(FakeStorage):
        def store(self, music_id, audio_path, *, audio_revision, stale_before=None, classify_failure=None):
            # 처리 중 파일을 오래된 것처럼 보이게 만든 뒤 같은 프로세스의 다른 service로 정리한다.
            os.utime(audio_path, (OLD, OLD))
            results.append(make_service(runtime, temp_dir).cleanup_orphaned_temp_files())
            results.append(os.path.exists(audio_path))
            return saved(True)

    monkeypatch.setattr(service_module, 'AudioEmbeddingStorage', ProbingStorage)
    register(runtime, temp_dir)
    assert results == [0, True]
    assert list(temp_dir.iterdir()) == []


@needs_flock
def test_cleanup_skips_active_file_even_when_lock_is_free(runtime, temp_dir, monkeypatch):
    path = leftover(temp_dir, 'audio-registration-active')
    monkeypatch.setattr(service_module, '_active_temp_files', {path.name})
    assert make_service(runtime, temp_dir).cleanup_orphaned_temp_files() == 0
    assert path.exists()


def test_cleanup_is_noop_without_flock(runtime, temp_dir, monkeypatch):
    path = leftover(temp_dir, 'audio-registration-orphan')
    monkeypatch.setattr(service_module, 'fcntl', None)
    assert make_service(runtime, temp_dir).cleanup_orphaned_temp_files() == 0
    assert path.exists()


# ---------------------------------------------------------------- attempt 실패 기록과 서비스 분류의 일치

def storage_recording_failures(monkeypatch, error):
    """실제 AudioEmbeddingStorage 경로에서 최초 fail()에 전달되는 (kind, reason)을 기록한다(DB는 Mock)."""
    generator = Mock()
    generator.generation_profile.return_value = prepare_embedding(make_result())[1]
    generator.generate.side_effect = error

    @contextmanager
    def connect():
        yield object()

    monkeypatch.setattr('app.embedding.storage.connect_database', connect)
    attempts = Mock()
    attempts.acquire.return_value = object()
    monkeypatch.setattr('app.embedding.storage.AudioProcessingRepository', lambda repository: attempts)
    runtime = ModelRuntime(runtime_settings())
    monkeypatch.setattr(runtime, 'audio_generator', lambda: generator)
    return runtime, attempts


SHORT = 'audio_duration_below_minimum'
DECODE = 'audio_decode_or_preprocessing_failed'


@pytest.mark.parametrize('content,make_error,service,attempt', [
    # 실제 56초 미달 MP3(프레임 기준으로도 짧다)
    (mp3_stream(1000, vbr=False), lambda: AudioEmbeddingError(SHORT, SECRET_PATH),
     ('INVALID_AUDIO', SHORT), ('input', SHORT)),
    # 프레임 기준으로도 짧은 CBR 입력
    (AUDIO, lambda: AudioEmbeddingError(SHORT, SECRET_PATH), ('INVALID_AUDIO', SHORT), ('input', SHORT)),
    # Xing 없는 VBR: MPEG-1 / MPEG-2 / MPEG-2.5
    (mp3_stream(2200, vbr=True), lambda: AudioEmbeddingError(SHORT, SECRET_PATH),
     ('DECODER_LIMITATION', 'vbr_mp3_without_header_decoded_short'),
     ('transient', 'vbr_mp3_without_header_decoded_short')),
    (mp3_stream(2200, vbr=True, mpeg1=False), lambda: AudioEmbeddingError(SHORT, SECRET_PATH),
     ('DECODER_LIMITATION', 'vbr_mp3_without_header_decoded_short'),
     ('transient', 'vbr_mp3_without_header_decoded_short')),
    (mp3_stream(1100, vbr=True, mpeg1=False, mpeg25=True), lambda: AudioEmbeddingError(SHORT, SECRET_PATH),
     ('DECODER_LIMITATION', 'vbr_mp3_without_header_decoded_short'),
     ('transient', 'vbr_mp3_without_header_decoded_short')),
    # Xing 있는 VBR, CBR이 프레임보다 짧게 decode됨: 원인 판정 불가
    (mp3_stream(2200, vbr=True, tag='Xing'), lambda: AudioEmbeddingError(SHORT, SECRET_PATH),
     ('DECODE_UNDETERMINED', 'decoded_length_below_frame_length'),
     ('transient', 'decoded_length_below_frame_length')),
    (mp3_stream(2200, vbr=False), lambda: AudioEmbeddingError(SHORT, SECRET_PATH),
     ('DECODE_UNDETERMINED', 'decoded_length_below_frame_length'),
     ('transient', 'decoded_length_below_frame_length')),
    # 손상 파일·비지원 형식(libsndfile 공개 code로 입증)
    (AUDIO, lambda: chained(DECODE, libsndfile_error(3)), ('INVALID_AUDIO', 'audio_file_malformed'), ('input', 'audio_file_malformed')),
    (AUDIO, lambda: chained(DECODE, libsndfile_error(1)),
     ('INVALID_AUDIO', 'audio_format_not_recognised'), ('input', 'audio_format_not_recognised')),
    (AUDIO, lambda: chained(DECODE, libsndfile_error(4)),
     ('INVALID_AUDIO', 'audio_encoding_unsupported'), ('input', 'audio_encoding_unsupported')),
    # 판정 불가 decode 실패
    (AUDIO, lambda: chained(DECODE, libsndfile_error(7)), ('DECODE_UNDETERMINED', DECODE), ('transient', DECODE)),
    (AUDIO, lambda: chained(DECODE, RuntimeError('decoder crashed')),
     ('DECODE_UNDETERMINED', DECODE), ('transient', DECODE)),
    # 서버 장애
    (AUDIO, lambda: chained(DECODE, libsndfile_error(2)), ('SERVER_ERROR', 'decoder_system_error'), ('transient', 'decoder_system_error')),
    (AUDIO, lambda: chained(DECODE, MemoryError()),
     ('SERVER_ERROR', 'server_memory_exhausted'), ('transient', 'server_memory_exhausted')),
    (AUDIO, lambda: chained(DECODE, OSError(28, 'No space left on device')),
     ('SERVER_ERROR', 'server_os_error'), ('transient', 'server_os_error')),
    (AUDIO, lambda: chained('audio_embedding_failed', MemoryError()),
     ('SERVER_ERROR', 'server_memory_exhausted'), ('transient', 'server_memory_exhausted')),
    # 입력 사유 code라도 서버 장애가 원인이면 input으로 기록하지 않는다.
    (AUDIO, lambda: chained(SHORT, MemoryError()),
     ('SERVER_ERROR', 'server_memory_exhausted'), ('transient', 'server_memory_exhausted')),
    # 그 밖의 입증된 입력 오류
    (AUDIO, lambda: AudioEmbeddingError('audio_file_empty', SECRET_PATH),
     ('INVALID_AUDIO', 'audio_file_empty'), ('input', 'audio_file_empty')),
    (AUDIO, lambda: AudioEmbeddingError('audio_duration_above_maximum', SECRET_PATH),
     ('INVALID_AUDIO', 'audio_duration_above_maximum'), ('input', 'audio_duration_above_maximum')),
    (AUDIO, lambda: InferenceBusy(), ('INFERENCE_BUSY', 'inference_busy'), ('transient', 'audio_generation_failed')),
])
def test_first_attempt_failure_matches_service_classification(monkeypatch, temp_dir, content, make_error,
                                                              service, attempt):
    runtime, attempts = storage_recording_failures(monkeypatch, make_error())
    with pytest.raises(RegistrationRejected) as caught:
        register(runtime, temp_dir, content=content)
    assert (caught.value.kind, caught.value.reason) == (RegistrationFailureKind(service[0]), service[1])
    # 최초이자 유일한 fail() 기록이 서비스 분류와 맞아야 한다(input 기록 후 덮어쓰기 금지).
    assert attempts.fail.call_count == 1
    assert attempts.fail.call_args.args[2:] == attempt
    assert attempts.complete.call_count == 0
    assert SECRET_PATH not in str(attempts.fail.call_args)
    assert list(temp_dir.iterdir()) == []


def test_storage_without_classifier_keeps_default_failure_record(monkeypatch, tmp_path):
    """scripts 등 classify_failure를 넘기지 않는 기존 호출자의 기록은 바뀌지 않는다."""
    from app.embedding.storage import AudioEmbeddingStorage
    path = tmp_path / 'audio.mp3'
    path.write_bytes(mp3_stream(2200, vbr=True))
    for error, expected in (
        (AudioEmbeddingError(SHORT, SECRET_PATH), ('input', SHORT)),
        (chained(DECODE, libsndfile_error(3)), ('transient', DECODE)),
        (RuntimeError('boom'), ('transient', 'audio_generation_failed')),
    ):
        _, attempts = storage_recording_failures(monkeypatch, error)
        generator = Mock()
        generator.generation_profile.return_value = prepare_embedding(make_result())[1]
        generator.generate.side_effect = error
        with pytest.raises(type(error)):
            AudioEmbeddingStorage(generator=generator).store(MUSIC_ID, path, audio_revision=1)
        assert attempts.fail.call_args.args[2:] == expected


def test_unproven_input_reason_without_detail_is_not_recorded_as_input():
    """서비스 세부 사유가 없는 서버 쪽 분류에서 storage의 입력 사유 code를 input으로 남기지 않는다."""
    classify = service_module._attempt_failure(None)
    error = chained('audio_file_missing', RuntimeError('x'))
    assert classify(error, 'transient', 'audio_generation_failed') == ('transient', 'audio_generation_failed')
    assert classify(InferenceBusy(), 'input', 'audio_file_empty') == ('transient', 'audio_generation_failed')


def test_attempt_detail_reasons_are_reported_by_status_lookup():
    """기록하는 세부 사유는 모두 get_status가 unclassified_failure로 바꾸지 않고 돌려준다(DB는 Mock)."""
    from app.repository.audio_processing_repository import AudioProcessingRepository
    for reason in sorted(service_module._ATTEMPT_DETAIL_REASONS):
        connection = Mock()
        connection.execute.return_value.fetchone.return_value = (
            AUDIO_SHA, None, 'attempt', 'failed', None, None, 'transient', reason, None)
        status = AudioProcessingRepository(Mock()).get_status(connection, MUSIC_ID, 1, 'c' * 64)
        assert (status.failure_kind, status.failure_reason) == ('transient', reason)
