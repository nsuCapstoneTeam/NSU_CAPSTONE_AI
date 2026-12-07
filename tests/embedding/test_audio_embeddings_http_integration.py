"""실제 uvicorn HTTP 서버 + 격리된 PostgreSQL 임시 DB로 Audio 등록·상태 조회 API를 검증한다.

앱은 app.main.app(공통 middleware·오류 handler 포함)을 그대로 띄운다. 생성기는 synthetic 결과를 내는
fake이며 실제 MSCLAP inference 검증이 아니다.
"""
import hashlib
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from app.core.database import connect_database
from app.core.migrations import apply_migrations
from app.embedding.audio_embedding import AudioEmbeddingError
from app.inference.model_runtime import ModelRuntime
from app.main import app
from app.repository.audio_lifecycle_repository import AudioLifecycleRepository
from test_audio_identity_migrations import migration_database  # noqa: F401
from test_registration_service_integration import (
    MUSIC_ID, SyntheticGenerator, attempts_of, embedding_count, take_over_current_attempt,
)
from tests.helpers.mp3_frames import mp3_stream

pytestmark = pytest.mark.skipif(__import__('os').environ.get('RUN_IDENTITY_MIGRATION_TESTS') != '1',
                                reason='Explicit isolated migration database opt-in required')

TOKEN = 'test-only.' + 'c' * 86  # 테스트 전용 96자 b64token. 실제 비밀이 아니다.
AUTH = {'Authorization': f'Bearer {TOKEN}'}
AUDIO_A = mp3_stream(20, vbr=False)
AUDIO_B = mp3_stream(21, vbr=False)
VBR_LONG = mp3_stream(2200, vbr=True)  # 프레임 기준 56초 이상인 Xing 없는 VBR


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


@pytest.fixture
def server(migration_database, monkeypatch, tmp_path):
    apply_migrations()
    temp_dir = tmp_path / 'uploads'
    temp_dir.mkdir()
    for name, value in {'AI_MODEL_PRELOAD': 'false', 'AI_SERVICE_AUTH_ENABLED': 'true', 'AI_SERVICE_TOKEN': TOKEN,
                        'AI_AUDIO_UPLOAD_TEMP_DIR': str(temp_dir), 'AI_AUDIO_UPLOAD_LIMIT_ENABLED': 'false'}.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv('AI_RETRY_AFTER_SECONDS', raising=False)
    generator = SyntheticGenerator()
    monkeypatch.setattr(ModelRuntime, 'audio_generator', lambda self: generator)
    port = free_port()
    instance = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='warning'))
    thread = threading.Thread(target=instance.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not instance.started:
        assert time.monotonic() < deadline and thread.is_alive(), 'uvicorn did not start'
        time.sleep(0.05)
    try:
        with httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=30) as http:
            yield http, generator, temp_dir
    finally:
        instance.should_exit = True
        thread.join(timeout=20)
        if hasattr(app.state, 'audio_registration_service'):
            del app.state.audio_registration_service


PATH = f'/internal/v1/audio-embeddings/{MUSIC_ID}'


def put(http, content, revision=1, sha=None, headers=AUTH):
    return http.put(PATH, headers=headers,
                    data={'audioRevision': str(revision), 'sourceSha256': sha or hashlib.sha256(content).hexdigest()},
                    files={'file': ('audio.mp3', content, 'audio/mpeg')})


def get(http, profile, revision=1):
    return http.get(PATH, headers=AUTH, params={'audioRevision': revision, 'generationProfileSha256': profile})


def stored_profile():
    with connect_database() as connection:
        return connection.execute('SELECT generation_profile_sha256 FROM ai_embeddings.audio_processing_attempts '
                                  'WHERE music_id=%s LIMIT 1', (MUSIC_ID,)).fetchone()[0]


def assert_error(response, status, code, retryable, reason=None, retry_after=False):
    assert response.status_code == status, response.text
    body = response.json()
    assert (body['code'], body['retryable'], body.get('reason')) == (code, retryable, reason)
    assert body['requestId'] == response.headers['x-request-id']
    assert (response.headers.get('retry-after') == '1') is retry_after
    assert '/secret' not in response.text and 'uploads' not in response.text


def test_put_creates_then_reuses_and_get_is_ready(server):
    http, generator, temp_dir = server
    first = put(http, AUDIO_A)
    assert first.status_code == 201, first.text
    body = first.json()
    assert (body['musicId'], body['audioRevision'], body['state']) == (MUSIC_ID, 1, 'ready')
    assert body['sourceSha256'] == hashlib.sha256(AUDIO_A).hexdigest()
    second = put(http, AUDIO_A)
    assert second.status_code == 200 and second.json() == body
    assert generator.generate_calls == 1
    status = get(http, body['generationProfileSha256'])
    assert status.status_code == 200
    assert (status.json()['state'], status.json()['failure'], status.json()['retryable']) == ('ready', None, None)
    assert list(temp_dir.iterdir()) == []


def test_conflicts_and_mismatch(server):
    http, _, temp_dir = server
    assert put(http, AUDIO_A).status_code == 201
    assert_error(put(http, AUDIO_B), 409, 'REVISION_SOURCE_CONFLICT', False)
    assert_error(put(http, AUDIO_B, revision=2, sha='0' * 64), 422, 'SOURCE_SHA_MISMATCH', False)
    with connect_database() as connection:
        AudioLifecycleRepository().delete_through(connection, MUSIC_ID, 1)
    assert_error(put(http, AUDIO_A), 409, 'AUDIO_DELETED', False)
    assert list(temp_dir.iterdir()) == []


def test_non_mp3_is_rejected_before_decode_without_attempt(server):
    http, generator, temp_dir = server
    content = b'RIFF' + bytes(4000)
    assert_error(put(http, content), 422, 'INVALID_AUDIO_INPUT', False, reason='unsupported_format')
    assert generator.generate_calls == 0 and attempts_of() == []
    assert list(temp_dir.iterdir()) == []


def test_input_failure_and_get_failed_not_retryable(server):
    http, generator, temp_dir = server
    generator.error = AudioEmbeddingError('audio_duration_below_minimum', '/secret/upload')
    assert_error(put(http, AUDIO_A), 422, 'INVALID_AUDIO_INPUT', False, reason='audio_duration_below_minimum')
    body = get(http, stored_profile()).json()
    assert (body['state'], body['failure'], body['retryable']) == (
        'failed', {'kind': 'input', 'reason': 'audio_duration_below_minimum'}, False)
    assert list(temp_dir.iterdir()) == []


def test_decoder_limitation_is_500_and_not_retryable(server):
    http, generator, temp_dir = server
    generator.error = AudioEmbeddingError('audio_duration_below_minimum', '/secret/upload')
    assert_error(put(http, VBR_LONG), 500, 'AUDIO_DECODER_UNSUPPORTED', False)
    body = get(http, stored_profile()).json()
    assert (body['state'], body['failure'], body['retryable']) == (
        'failed', {'kind': 'transient', 'reason': 'vbr_mp3_without_header_decoded_short'}, False)
    assert embedding_count() == 0
    assert list(temp_dir.iterdir()) == []


def test_ownership_change_is_409_processing_and_get_processing(server):
    http, generator, temp_dir = server
    generator.hook = lambda: take_over_current_attempt(AUDIO_A)
    assert_error(put(http, AUDIO_A), 409, 'AUDIO_PROCESSING', False)
    assert attempts_of() == [('failed', 'transient', 'stale_takeover'), ('processing', None, None)]
    body = get(http, stored_profile()).json()
    assert (body['state'], body['failure'], body['retryable']) == ('processing', None, None)
    # 다른 소유자의 processing이 있는 동안 같은 요청은 409다.
    generator.hook = None
    assert_error(put(http, AUDIO_A), 409, 'AUDIO_PROCESSING', False)
    assert embedding_count() == 0
    assert list(temp_dir.iterdir()) == []


def test_concurrent_registration_gets_429_with_retry_after(server):
    http, generator, temp_dir = server
    entered, release = threading.Event(), threading.Event()

    def hold():
        entered.set()
        assert release.wait(20)

    generator.hook = hold
    results = {}
    worker = threading.Thread(target=lambda: results.setdefault('first', put(http, AUDIO_A)))
    worker.start()
    assert entered.wait(20)
    try:
        assert_error(put(http, AUDIO_B, revision=2), 429, 'REGISTRATION_BUSY', True, retry_after=True)
    finally:
        release.set()
        worker.join(20)
    assert results['first'].status_code == 201
    assert list(temp_dir.iterdir()) == []


def test_missing_token_is_401_before_parsing(server):
    http, generator, temp_dir = server
    content = b'\0' * (10 * 1024 * 1024)
    response = put(http, content, headers={})
    assert_error(response, 401, 'UNAUTHORIZED', False)
    assert generator.generate_calls == 0 and attempts_of() == []
    # 인증 실패는 route에 도달하지 않아 등록 서비스도 만들지 않는다.
    assert not hasattr(app.state, 'audio_registration_service')
    assert list(temp_dir.iterdir()) == []


def test_get_not_found_and_database_unavailable(server, monkeypatch):
    http, _, _ = server
    assert_error(get(http, 'a' * 64), 404, 'AUDIO_NOT_FOUND', False)
    monkeypatch.setenv('DB_HOST', '127.0.0.1')
    monkeypatch.setenv('DB_PORT', '1')
    assert_error(get(http, 'a' * 64), 503, 'DATABASE_UNAVAILABLE', True, retry_after=True)
    assert_error(put(http, AUDIO_A), 503, 'DATABASE_UNAVAILABLE', True, retry_after=True)
