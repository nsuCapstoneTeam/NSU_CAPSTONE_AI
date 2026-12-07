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
from tests.helpers.mp3_frames import mp3_stream
from test_audio_identity_migrations import migration_database  # noqa: F401
from test_embedding_storage import make_result

pytestmark = pytest.mark.skipif(os.environ.get('RUN_IDENTITY_MIGRATION_TESTS') != '1',
                                reason='Explicit isolated migration database opt-in required')

MUSIC_ID = '01936f3e-8b2a-7c4d-9e5f-0123456789ab'
# 허용 형식 사전 검사를 통과하는 서로 다른 synthetic MP3 프레임 열(생성기는 fake라 decode하지 않는다).
AUDIO_A = mp3_stream(20, vbr=False)
AUDIO_B = mp3_stream(21, vbr=False)


class SyntheticGenerator:
    """업로드 bytes의 SHA를 source로 쓰는 고정 synthetic 결과를 낸다."""

    def __init__(self):
        self.error = None
        self.hook = None
        self.generate_calls = 0

    def generation_profile(self, audio_path):
        return prepare_embedding(make_result())[1]

    def generate(self, audio_path, *, expected_sha256=None):
        self.generate_calls += 1
        if self.hook is not None:
            self.hook()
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
    return (AudioRegistrationService(runtime, temp_dir=temp_dir, max_upload_bytes=4 * 1024 * 1024),
            generator, temp_dir)


def register(service, content, revision=1):
    return service.register(MUSIC_ID, revision, hashlib.sha256(content).hexdigest(), io.BytesIO(content))


def test_create_then_reuse_without_paths_in_database(setup):
    service, generator, temp_dir = setup
    first = register(service, AUDIO_A)
    second = register(service, AUDIO_A)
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
    register(service, AUDIO_A)
    with pytest.raises(RegistrationRejected) as caught:
        register(service, AUDIO_B)
    assert caught.value.kind is RegistrationFailureKind.REVISION_SOURCE_CONFLICT
    assert register(service, AUDIO_B, revision=2).outcome is RegistrationOutcome.CREATED
    assert list(temp_dir.iterdir()) == []


def test_deleted_revision_cannot_be_registered_again(setup):
    service, generator, temp_dir = setup
    register(service, AUDIO_A)
    with connect_database() as connection:
        AudioLifecycleRepository().delete_through(connection, MUSIC_ID, 1)
    for content in (AUDIO_A, AUDIO_B):
        with pytest.raises(RegistrationRejected) as caught:
            register(service, content)
        assert caught.value.kind is RegistrationFailureKind.DELETED
    assert generator.generate_calls == 1
    assert list(temp_dir.iterdir()) == []


def test_input_rejection_is_recorded_as_failed_input(setup):
    service, generator, temp_dir = setup
    generator.error = AudioEmbeddingError('audio_duration_below_minimum', '/secret/upload')
    with pytest.raises(RegistrationRejected) as caught:
        register(service, AUDIO_B)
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


def test_unrecognised_format_is_rejected_before_real_decoder(real_decoder):
    """MP3 프레임이 없는 입력은 decoder(libsndfile code 1)까지 가지 않고 허용 형식 검사에서 거절된다(019 1-1).

    decoder의 code 1 → audio_format_not_recognised 분류는 단위 테스트가 계속 검증한다.
    """
    service, temp_dir = real_decoder
    with pytest.raises(RegistrationRejected) as caught:
        register(service, b'not an audio file' * 100)
    assert (caught.value.kind, caught.value.reason) == (
        RegistrationFailureKind.INVALID_AUDIO, 'audio_format_not_allowed')
    assert attempts_of() == []
    assert list(temp_dir.iterdir()) == []


def test_vbr_mp3_without_xing_is_decoder_limitation(real_decoder, tmp_path):
    service, temp_dir = real_decoder
    content = encode_vbr_mp3_without_xing(tmp_path)
    with pytest.raises(RegistrationRejected) as caught:
        register(service, content)
    assert (caught.value.kind, caught.value.reason) == (
        RegistrationFailureKind.DECODER_LIMITATION, 'vbr_mp3_without_header_decoded_short')
    # decoder 한계는 input으로 기록하지 않고 원인을 failure_reason에 남긴다.
    assert attempt_failure(1) == ('failed', 'transient', 'vbr_mp3_without_header_decoded_short')
    assert list(temp_dir.iterdir()) == []


# ---------------------------------------------------------------- 실패 기록 정합성 (W3 3단계)

from tests.helpers.mp3_frames import mp3_stream  # noqa: E402

DECODE = 'audio_decode_or_preprocessing_failed'


def attempts_of(revision=1):
    with connect_database() as connection:
        return connection.execute(
            'SELECT state, failure_kind, failure_reason FROM ai_embeddings.audio_processing_attempts '
            'WHERE music_id=%s AND audio_revision=%s ORDER BY started_at, attempt_id',
            (MUSIC_ID, revision)).fetchall()


def status_of(revision=1):
    """상태 조회 경로(AudioProcessingRepository.get_status)의 반환값."""
    with connect_database() as connection:
        profile_sha, = connection.execute(
            'SELECT generation_profile_sha256 FROM ai_embeddings.audio_processing_attempts '
            'WHERE music_id=%s LIMIT 1', (MUSIC_ID,)).fetchone()
        return AudioProcessingRepository().get_status(connection, MUSIC_ID, revision, profile_sha)


def embedding_count():
    with connect_database() as connection:
        return connection.execute('SELECT count(*) FROM ai_embeddings.audio_embeddings WHERE music_id=%s',
                                  (MUSIC_ID,)).fetchone()[0]


def encode_mp3(tmp_path, seconds, *args, sample_rate=44100):
    import shutil
    import subprocess
    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg is None:
        pytest.skip('ffmpeg not available')
    path = tmp_path / f'encoded-{seconds}-{sample_rate}.mp3'
    subprocess.run([ffmpeg, '-loglevel', 'error', '-y', '-f', 'lavfi', '-i',
                    f'anoisesrc=d={seconds}:c=pink:a=0.3:seed=7', '-ac', '2', '-ar', str(sample_rate),
                    '-c:a', 'libmp3lame', *args, '-f', 'mp3', str(path)], check=True)
    return path.read_bytes()


def encode_aac_m4a(tmp_path):
    """libsndfile이 지원하지 않는 형식(AAC in MP4)."""
    import shutil
    import subprocess
    ffmpeg = shutil.which('ffmpeg')
    if ffmpeg is None:
        pytest.skip('ffmpeg not available')
    path = tmp_path / 'unsupported.m4a'
    subprocess.run([ffmpeg, '-loglevel', 'error', '-y', '-f', 'lavfi', '-i', 'anoisesrc=d=58:c=pink:a=0.3:seed=7',
                    '-c:a', 'aac', '-b:a', '128k', str(path)], check=True)
    return path.read_bytes()


VBR_NO_HEADER = 'vbr_mp3_without_header_decoded_short'


@pytest.mark.parametrize('sample_rate', [44100, 24000, 12000])  # MPEG-1 / MPEG-2 / MPEG-2.5
def test_decoder_limitation_status_is_not_input_and_has_no_embedding(real_decoder, tmp_path, sample_rate):
    service, temp_dir = real_decoder
    content = encode_mp3(tmp_path, 58, '-q:a', '2', '-write_xing', '0', sample_rate=sample_rate)
    with pytest.raises(RegistrationRejected) as caught:
        register(service, content)
    # 서비스 결과 → DB 저장값 → get_status가 같은 원인을 가리킨다.
    assert (caught.value.kind, caught.value.reason) == (RegistrationFailureKind.DECODER_LIMITATION, VBR_NO_HEADER)
    assert attempts_of() == [('failed', 'transient', VBR_NO_HEADER)]
    status = status_of()
    assert (status.state, status.failure_kind, status.failure_reason) == ('failed', 'transient', VBR_NO_HEADER)
    assert embedding_count() == 0
    assert list(temp_dir.iterdir()) == []


def test_really_short_mp3_stays_input(real_decoder, tmp_path):
    service, temp_dir = real_decoder
    with pytest.raises(RegistrationRejected) as caught:
        register(service, encode_mp3(tmp_path, 50, '-b:a', '128k'))
    assert (caught.value.kind, caught.value.reason) == (
        RegistrationFailureKind.INVALID_AUDIO, 'audio_duration_below_minimum')
    status = status_of()
    assert (status.state, status.failure_kind, status.failure_reason) == (
        'failed', 'input', 'audio_duration_below_minimum')
    assert attempts_of() == [('failed', 'input', 'audio_duration_below_minimum')]
    assert embedding_count() == 0
    assert list(temp_dir.iterdir()) == []


def _wav_header(format_tag=1, channels=1):
    import struct
    return (b'RIFF' + struct.pack('<I', 1000) + b'WAVEfmt ' + struct.pack('<I', 16)
            + struct.pack('<HHIIHH', format_tag, channels, 44100, 88200, 2, 16)
            + b'data' + struct.pack('<I', 500) + b'\x01' * 500)


# 허용 형식(MPEG Layer III 프레임 열)이 아닌 입력은 019 1-1에 따라 decode 전에 거절하고 attempt를 남기지 않는다.
@pytest.mark.parametrize('name,make_content', [
    ('arbitrary_bytes', lambda mp3: b'not an audio file' * 100),
    ('aac_in_mp4', None),
    ('mp3_truncated_header', lambda mp3: mp3[:200]),  # 연속 프레임 2개가 들어갈 수 없는 길이
    ('wav_unknown_format_tag', lambda mp3: _wav_header(format_tag=0x1234)),
    ('wav_zero_channels', lambda mp3: _wav_header(channels=0)),
    ('ogg_magic_with_garbage', lambda mp3: b'OggS' + bytes(range(256)) * 8),
])
def test_non_mp3_files_are_rejected_before_decode(real_decoder, tmp_path, name, make_content):
    service, temp_dir = real_decoder
    content = encode_aac_m4a(tmp_path) if make_content is None else make_content(
        encode_mp3(tmp_path, 58, '-b:a', '128k'))
    with pytest.raises(RegistrationRejected) as caught:
        register(service, content)
    assert (caught.value.kind, caught.value.reason) == (
        RegistrationFailureKind.INVALID_AUDIO, 'audio_format_not_allowed'), name
    assert attempts_of() == []
    assert embedding_count() == 0
    assert list(temp_dir.iterdir()) == []


# MP3 프레임 열이지만 손상된 파일은 실제 libsndfile 번호와 그 결과를 그대로 기록한다.
def test_corrupt_mp3_records_actual_decoder_result(real_decoder, tmp_path):
    service, temp_dir = real_decoder
    mp3 = encode_mp3(tmp_path, 58, '-b:a', '128k')
    content = mp3[:5000] + b'\0' * (len(mp3) - 5000)  # libsndfile code 29
    with pytest.raises(RegistrationRejected) as caught:
        register(service, content)
    assert (caught.value.kind, caught.value.reason) == (RegistrationFailureKind.DECODE_UNDETERMINED, DECODE)
    assert attempts_of() == [('failed', 'transient', DECODE)]
    status = status_of()
    assert (status.failure_kind, status.failure_reason) == ('transient', DECODE)
    assert embedding_count() == 0
    assert list(temp_dir.iterdir()) == []


def test_same_decoder_limited_file_registered_again_records_new_transient_attempt(real_decoder, tmp_path):
    service, temp_dir = real_decoder
    content = encode_vbr_mp3_without_xing(tmp_path)
    for _ in range(2):
        with pytest.raises(RegistrationRejected) as caught:
            register(service, content)
        assert caught.value.kind is RegistrationFailureKind.DECODER_LIMITATION
    # 실패 뒤 같은 요청도 기존 acquire대로 새 attempt를 얻어 다시 시도한다.
    assert attempts_of() == [('failed', 'transient', VBR_NO_HEADER)] * 2
    assert embedding_count() == 0
    assert list(temp_dir.iterdir()) == []


def test_retry_after_failure_creates_embedding(setup):
    service, generator, temp_dir = setup
    generator.error = RuntimeError('temporary failure')
    with pytest.raises(RegistrationRejected):
        register(service, AUDIO_A)
    assert embedding_count() == 0
    generator.error = None
    assert register(service, AUDIO_A).outcome is RegistrationOutcome.CREATED
    assert attempts_of() == [('failed', 'transient', 'audio_generation_failed'), ('ready', None, None)]
    status = status_of()
    assert (status.state, status.failure_kind, status.failure_reason) == ('ready', None, None)
    assert embedding_count() == 1
    assert list(temp_dir.iterdir()) == []


def take_over_current_attempt(content):
    """다른 작업자가 stale 판정으로 현재 attempt의 소유권을 가져간다."""
    with connect_database() as connection:
        started, = connection.execute(
            "SELECT started_at FROM ai_embeddings.audio_processing_attempts WHERE state='processing'").fetchone()
        AudioProcessingRepository().acquire(connection, MUSIC_ID, 1, hashlib.sha256(content).hexdigest(),
                                            prepare_embedding(make_result())[1], stale_before=started)


def test_failure_after_stale_takeover_keeps_new_owner(setup):
    service, generator, temp_dir = setup
    content = mp3_stream(2200, vbr=True)  # 프레임 기준 56초 이상인 Xing 없는 VBR
    generator.hook = lambda: take_over_current_attempt(content)
    generator.error = AudioEmbeddingError('audio_duration_below_minimum', '/secret/upload')
    with pytest.raises(RegistrationRejected) as caught:
        register(service, content)
    assert caught.value.kind is RegistrationFailureKind.DECODER_LIMITATION
    # 이전 소유자의 실패 기록은 새 소유자의 processing을 덮어쓰지 않는다.
    assert attempts_of() == [('failed', 'transient', 'stale_takeover'), ('processing', None, None)]
    assert status_of().state == 'processing'
    assert embedding_count() == 0
    assert list(temp_dir.iterdir()) == []


def test_late_completion_after_takeover_is_processing(setup):
    service, generator, temp_dir = setup
    content = AUDIO_A
    generator.hook = lambda: take_over_current_attempt(content)
    with pytest.raises(RegistrationRejected) as caught:
        register(service, content)
    assert (caught.value.kind, caught.value.reason) == (
        RegistrationFailureKind.PROCESSING, 'attempt_no_longer_processing')
    assert attempts_of() == [('failed', 'transient', 'stale_takeover'), ('processing', None, None)]
    assert embedding_count() == 0
    assert list(temp_dir.iterdir()) == []
