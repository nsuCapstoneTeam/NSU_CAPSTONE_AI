"""등록 서비스 단위 테스트. Fake 생성기·fake storage만 사용하며 실제 모델·DB 검증이 아니다."""
import hashlib
import io
import logging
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
from test_embedding_storage import make_result


MUSIC_ID = '01936f3e-8b2a-7c4d-9e5f-0123456789ab'
AUDIO = b'fixture-audio-bytes'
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

    def store(self, music_id, audio_path, *, audio_revision, stale_before=None):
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


def register(runtime, temp_dir, *, music_id=MUSIC_ID, revision=3, sha=AUDIO_SHA, upload=None, repository=None):
    service = AudioRegistrationService(runtime, repository=repository, temp_dir=temp_dir)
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
    content = bytes(range(256)) * 9000  # 2 MiB 초과: 복사 buffer보다 크다.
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
    (AudioEmbeddingError('audio_decode_or_preprocessing_failed', SECRET_PATH), 'FAILED',
     'audio_decode_or_preprocessing_failed'),
    (AudioEmbeddingError('audio_source_changed', SECRET_PATH), 'FAILED', 'audio_source_changed'),
    (AudioEmbeddingError(f'model load failed at {SECRET_PATH}', SECRET_PATH), 'FAILED',
     'audio_generation_failed'),
    (EmbeddingConflict('stored_embedding_identity_mismatch'), 'FAILED', 'stored_embedding_identity_mismatch'),
    (EmbeddingConflict(f'unexpected {SECRET_PATH}'), 'FAILED', 'audio_registration_failed'),
    (AttemptNoLongerProcessing('attempt_no_longer_processing'), 'FAILED', 'attempt_no_longer_processing'),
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
    assert caught.value.reason == 'audio_upload_failed'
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
