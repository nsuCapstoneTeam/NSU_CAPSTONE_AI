"""격리된 PostgreSQL 임시 DB에서 등록 서비스와 기존 저장 경로를 함께 검증한다.

생성기는 synthetic 결과를 내는 fake이며 실제 MSCLAP inference 검증이 아니다.
"""
import hashlib
import io
import os

import pytest

from app.core.database import connect_database
from app.core.migrations import apply_migrations
from app.embedding.audio_embedding import AudioEmbeddingError, AudioEmbeddingResult
from app.embedding.registration_service import (
    AudioRegistrationService, RegistrationFailureKind, RegistrationOutcome, RegistrationRejected,
)
from app.inference.model_runtime import ModelRuntime
from app.repository.audio_lifecycle_repository import AudioLifecycleRepository
from app.repository.audio_processing_repository import AudioProcessingRepository
from app.repository.embedding_repository import prepare_embedding
from tests.helpers.model_runtime import runtime_settings
from test_audio_identity_migrations import migration_database  # noqa: F401
from test_embedding_storage import make_result

pytestmark = pytest.mark.skipif(os.environ.get('RUN_IDENTITY_MIGRATION_TESTS') != '1',
                                reason='Explicit isolated migration database opt-in required')

MUSIC_ID = '01936f3e-8b2a-7c4d-9e5f-0123456789ab'


class SyntheticGenerator:
    """업로드 bytes의 SHA를 source로 쓰는 고정 synthetic 결과를 낸다."""

    def __init__(self):
        self.error = None
        self.generate_calls = 0

    def generation_profile(self, audio_path):
        return prepare_embedding(make_result())[1]

    def generate(self, audio_path, *, expected_sha256=None):
        self.generate_calls += 1
        if self.error is not None:
            raise self.error
        with open(audio_path, 'rb') as source:
            sha = hashlib.sha256(source.read()).hexdigest()
        assert sha == expected_sha256
        result = make_result()
        result.metadata.update({'source_sha256': sha, 'source_path': str(audio_path),
                                'checkpoint_path': '/models/checkpoint.pt'})
        return AudioEmbeddingResult(result.vector, result.metadata)


@pytest.fixture
def setup(migration_database, monkeypatch, tmp_path):
    apply_migrations()
    generator = SyntheticGenerator()
    runtime = ModelRuntime(runtime_settings())
    monkeypatch.setattr(runtime, 'audio_generator', lambda: generator)
    temp_dir = tmp_path / 'uploads'
    temp_dir.mkdir()
    return (AudioRegistrationService(runtime, temp_dir=temp_dir, max_upload_bytes=1024 * 1024),
            generator, temp_dir)


def register(service, content, revision=1):
    return service.register(MUSIC_ID, revision, hashlib.sha256(content).hexdigest(), io.BytesIO(content))


def test_create_then_reuse_without_paths_in_database(setup):
    service, generator, temp_dir = setup
    first = register(service, b'audio-a')
    second = register(service, b'audio-a')
    assert first.outcome is RegistrationOutcome.CREATED
    assert second.outcome is RegistrationOutcome.REUSED
    assert second.saved.id == first.saved.id
    assert generator.generate_calls == 1
    with connect_database() as connection:
        metadata, = connection.execute(
            'SELECT metadata FROM ai_embeddings.audio_embeddings WHERE music_id=%s', (MUSIC_ID,)).fetchone()
        assert 'source_path' not in metadata and 'checkpoint_path' not in metadata
        assert str(temp_dir) not in str(metadata)
        status = AudioProcessingRepository().get_status(
            connection, MUSIC_ID, 1, first.saved.generation_profile_sha256)
    assert status.state == 'ready'
    assert list(temp_dir.iterdir()) == []


def test_same_revision_with_different_source_conflicts(setup):
    service, _, temp_dir = setup
    register(service, b'audio-a')
    with pytest.raises(RegistrationRejected) as caught:
        register(service, b'audio-b')
    assert caught.value.kind is RegistrationFailureKind.REVISION_SOURCE_CONFLICT
    assert register(service, b'audio-b', revision=2).outcome is RegistrationOutcome.CREATED
    assert list(temp_dir.iterdir()) == []


def test_deleted_revision_cannot_be_registered_again(setup):
    service, generator, temp_dir = setup
    register(service, b'audio-a')
    with connect_database() as connection:
        AudioLifecycleRepository().delete_through(connection, MUSIC_ID, 1)
    for content in (b'audio-a', b'audio-b'):
        with pytest.raises(RegistrationRejected) as caught:
            register(service, content)
        assert caught.value.kind is RegistrationFailureKind.DELETED
    assert generator.generate_calls == 1
    assert list(temp_dir.iterdir()) == []


def test_input_rejection_is_recorded_as_failed_input(setup):
    service, generator, temp_dir = setup
    generator.error = AudioEmbeddingError('audio_duration_below_minimum', '/secret/upload')
    with pytest.raises(RegistrationRejected) as caught:
        register(service, b'short-audio')
    assert caught.value.kind is RegistrationFailureKind.INVALID_AUDIO
    assert caught.value.reason == 'audio_duration_below_minimum'
    with connect_database() as connection:
        profile_sha, = connection.execute(
            'SELECT generation_profile_sha256 FROM ai_embeddings.audio_processing_attempts WHERE music_id=%s',
            (MUSIC_ID,)).fetchone()
        status = AudioProcessingRepository().get_status(connection, MUSIC_ID, 1, profile_sha)
    assert (status.state, status.failure_kind, status.failure_reason) == (
        'failed', 'input', 'audio_duration_below_minimum')
    assert list(temp_dir.iterdir()) == []


class RealDecoderGenerator:
    """실제 AudioEmbeddingGenerator.generate의 decode 단계까지만 쓴다.

    아래 입력은 모두 decode·길이 검사에서 실패하므로 MSCLAP 모델을 로드하지 않는다.
    """

    def generation_profile(self, audio_path):
        return prepare_embedding(make_result())[1]

    def generate(self, audio_path, *, expected_sha256=None):
        from app.embedding.audio_embedding import AudioEmbeddingGenerator
        return AudioEmbeddingGenerator().generate(audio_path, expected_sha256=expected_sha256)


@pytest.fixture
def real_decoder(migration_database, monkeypatch, tmp_path):
    apply_migrations()
    runtime = ModelRuntime(runtime_settings())
    monkeypatch.setattr(runtime, 'audio_generator', lambda: RealDecoderGenerator())
    temp_dir = tmp_path / 'uploads'
    temp_dir.mkdir()
    return AudioRegistrationService(runtime, temp_dir=temp_dir, max_upload_bytes=4 * 1024 * 1024), temp_dir


def attempt_failure(revision):
    with connect_database() as connection:
        return connection.execute(
            'SELECT state, failure_kind, failure_reason FROM ai_embeddings.audio_processing_attempts '
            'WHERE music_id=%s AND audio_revision=%s', (MUSIC_ID, revision)).fetchone()


def encode_vbr_mp3_without_xing(tmp_path):
    import shutil
    import subprocess
    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg is None:
        pytest.skip('ffmpeg not available')
    path = tmp_path / 'noxing.mp3'
    subprocess.run([ffmpeg, '-loglevel', 'error', '-f', 'lavfi', '-i', 'anoisesrc=d=58:c=pink:a=0.3:seed=7',
                    '-ac', '2', '-ar', '44100', '-c:a', 'libmp3lame', '-q:a', '2', '-write_xing', '0',
                    '-f', 'mp3', str(path)], check=True)
    return path.read_bytes()


def test_unrecognised_format_from_real_decoder_is_invalid_audio(real_decoder):
    service, temp_dir = real_decoder
    with pytest.raises(RegistrationRejected) as caught:
        register(service, b'not an audio file' * 100)
    assert (caught.value.kind, caught.value.reason) == (
        RegistrationFailureKind.INVALID_AUDIO, 'audio_format_not_recognised')
    # 기존 storage의 attempt 기록은 바꾸지 않았다.
    assert attempt_failure(1) == ('failed', 'transient', 'audio_decode_or_preprocessing_failed')
    assert list(temp_dir.iterdir()) == []


def test_vbr_mp3_without_xing_is_decoder_limitation(real_decoder, tmp_path):
    service, temp_dir = real_decoder
    content = encode_vbr_mp3_without_xing(tmp_path)
    with pytest.raises(RegistrationRejected) as caught:
        register(service, content)
    assert (caught.value.kind, caught.value.reason) == (
        RegistrationFailureKind.DECODER_LIMITATION, 'vbr_mp3_without_header_decoded_short')
    # 알려진 한계: 기존 storage는 길이 미달을 input으로 기록한다(storage 미변경).
    assert attempt_failure(1) == ('failed', 'input', 'audio_duration_below_minimum')
    assert list(temp_dir.iterdir()) == []
