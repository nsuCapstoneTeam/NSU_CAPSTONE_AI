"""Audio 등록(PUT)·상태 조회(GET) route 테스트. 공통 middleware·오류 handler를 함께 쓴다.

등록 서비스와 상태 조회는 fake로 바꾼다. 실제 모델·DB 검증이 아니다.
"""

import asyncio
import hashlib
import io
import json
from datetime import datetime, timezone
from uuid import UUID

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.auth import ServiceAuthMiddleware
from app.api.body_limit import BodyLimitMiddleware
from app.api.errors import register_error_handlers
from app.api.request_id import RequestIdMiddleware
from app.api.routes import audio_embeddings as route
from app.core.config import HttpSettings
from app.embedding import registration_service as service_module
from app.embedding.registration_service import (
    AudioRegistrationService, RegistrationFailureKind, RegistrationOutcome, RegistrationRejected,
    RegistrationResult,
)
from app.inference.model_runtime import ModelRuntime
from app.repository.audio_processing_repository import AudioProcessingStatus
from app.repository.embedding_repository import EmbeddingConflict, EmbeddingSaveResult
from tests.helpers.model_runtime import runtime_settings
from tests.helpers.mp3_frames import mp3_stream

TOKEN = 'test-only.' + 'b' * 86  # 테스트 전용 96자 b64token. 실제 비밀이 아니다.
MUSIC_ID = '01936f3e-8b2a-7c4d-9e5f-0123456789ab'
AUDIO = mp3_stream(20, vbr=False)
SHA = hashlib.sha256(AUDIO).hexdigest()
PROFILE = 'c' * 64
PATH = f'/internal/v1/audio-embeddings/{MUSIC_ID}'
K = RegistrationFailureKind


class FakeService:
    upload_limit_enabled = False
    max_upload_bytes = 10 * 1024 * 1024  # upload_limit_enabled=True일 때만 route가 읽는다.

    def __init__(self):
        self.calls = []
        self.outcome = None

    def register(self, music_id, audio_revision, source_sha256, upload):
        self.calls.append((music_id, audio_revision, source_sha256, upload.read()))
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def saved(created):
    return RegistrationResult(RegistrationOutcome.CREATED if created else RegistrationOutcome.REUSED,
                              EmbeddingSaveResult('id', MUSIC_ID, 7, PROFILE, created, SHA, 1024))


def make_app(service=None, settings=None):
    app = FastAPI()
    app.state.http_settings = settings if settings is not None else HttpSettings()
    if service is not None:
        app.state.audio_registration_service = service
    register_error_handlers(app)
    app.add_middleware(BodyLimitMiddleware, limits={})
    app.add_middleware(ServiceAuthMiddleware)
    app.add_middleware(RequestIdMiddleware)
    app.include_router(route.router)
    return app


def client(app):
    return TestClient(app, raise_server_exceptions=False)


def put(app, *, revision='7', sha=SHA, content=AUDIO, music_id=MUSIC_ID, extra=None, files=None, data=None):
    form = data if data is not None else {'audioRevision': revision, 'sourceSha256': sha}
    upload = files if files is not None else {'file': ('audio.mp3', content, 'audio/mpeg')}
    return client(app).put(f'/internal/v1/audio-embeddings/{music_id}', data=form, files=upload,
                           headers=extra or {})


def assert_error(response, status, code, retryable, *, reason=None, retry_after=False):
    assert response.status_code == status, response.text
    body = response.json()
    assert body['code'] == code and body['retryable'] is retryable
    assert body['requestId'] == response.headers['x-request-id']
    assert body.get('reason') == reason
    assert ('retry-after' in response.headers) is retry_after
    if retry_after:
        assert response.headers['retry-after'] == '1'
    assert '/secret' not in response.text


# ---------------------------------------------------------------- PUT

@pytest.mark.parametrize('created,status', [(True, 201), (False, 200)])
def test_register_returns_201_for_new_and_200_for_reuse(created, status):
    service = FakeService()
    service.outcome = saved(created)
    response = put(make_app(service))
    assert response.status_code == status
    assert response.json() == {'musicId': MUSIC_ID, 'audioRevision': 7, 'sourceSha256': SHA,
                               'generationProfileSha256': PROFILE, 'state': 'ready'}
    assert service.calls == [(MUSIC_ID, 7, SHA, AUDIO)]


def test_invalid_music_id_is_422_before_reading_body():
    service = FakeService()
    response = put(make_app(service), music_id='01936F3E-8B2A-7C4D-9E5F-0123456789AB')
    assert_error(response, 422, 'INVALID_MUSIC_ID', False)
    assert service.calls == []


@pytest.mark.parametrize('kwargs', [
    {'revision': '0'}, {'revision': '07'}, {'revision': '-1'}, {'revision': '1.0'}, {'revision': 'x'},
    {'revision': '9223372036854775808'}, {'sha': 'A' * 64}, {'sha': 'a' * 63},
    {'data': {'sourceSha256': SHA}},  # audioRevision 누락
    {'data': {'audioRevision': '7'}},  # sourceSha256 누락
    {'files': {'audio': ('audio.mp3', AUDIO, 'audio/mpeg')}},  # 예전 제안 이름. 019 1-1은 'file'
    {'data': {'audioRevision': '7', 'sourceSha256': SHA, 'file': 'not-a-file'}, 'files': {}},
])
def test_malformed_registration_request_is_400(kwargs):
    service = FakeService()
    response = put(make_app(service), **kwargs)
    assert_error(response, 400, 'INVALID_AUDIO_REQUEST', False)
    assert service.calls == []


def test_non_multipart_request_is_400():
    service = FakeService()
    response = client(make_app(service)).put(PATH, json={'audioRevision': '7'})
    assert_error(response, 400, 'INVALID_AUDIO_REQUEST', False)
    assert service.calls == []


_PART = b'Content-Disposition: form-data; name="audioRevision"\r\n\r\n7\r\n'


@pytest.mark.parametrize('content_type,body', [
    # 선언한 boundary와 본문의 boundary가 다르다.
    ('multipart/form-data; boundary=b', b'--x\r\n' + _PART + b'--x--\r\n'),
    # part header에 ':'가 없다.
    ('multipart/form-data; boundary=b', b'--b\r\nContent-Disposition form-data\r\n\r\n7\r\n--b--\r\n'),
    # boundary 파라미터가 없다.
    ('multipart/form-data', b'--b\r\n' + _PART + b'--b--\r\n'),
    # part header 이름에 제어문자가 있다.
    ('multipart/form-data; boundary=b',
     b'--b\r\nContent-\x01Disposition: form-data; name="audioRevision"\r\n\r\n7\r\n--b--\r\n'),
])
def test_broken_multipart_is_400(content_type, body):
    service = FakeService()
    response = client(make_app(service)).put(PATH, content=body, headers={'content-type': content_type})
    assert_error(response, 400, 'INVALID_AUDIO_REQUEST', False)
    assert service.calls == []


def test_multipart_parser_error_from_form_is_400(monkeypatch):
    # 오래된 Starlette는 python-multipart의 파서 오류를 그대로 올릴 수 있다. route가 400으로 바꾸는지 본다.
    from python_multipart.exceptions import FormParserError
    from starlette.requests import Request

    async def raise_parser_error():
        raise FormParserError('broken multipart')

    monkeypatch.setattr(Request, 'form', lambda self, **kwargs: raise_parser_error())
    service = FakeService()
    assert_error(put(make_app(service)), 400, 'INVALID_AUDIO_REQUEST', False)
    assert service.calls == []


def test_duplicate_file_part_is_400():
    service = FakeService()
    response = client(make_app(service)).put(PATH, data={'audioRevision': '7', 'sourceSha256': SHA}, files=[
        ('file', ('a.mp3', AUDIO, 'audio/mpeg')), ('file', ('b.mp3', AUDIO, 'audio/mpeg'))])
    assert_error(response, 400, 'INVALID_AUDIO_REQUEST', False)
    assert service.calls == []


@pytest.mark.parametrize('kind,reason,status,code,retryable,external_reason,retry_after', [
    (K.INVALID_AUDIO, 'audio_format_not_allowed', 422, 'INVALID_AUDIO_INPUT', False, 'unsupported_format', False),
    (K.INVALID_AUDIO, 'audio_format_not_recognised', 422, 'INVALID_AUDIO_INPUT', False, 'unsupported_format',
     False),
    (K.INVALID_AUDIO, 'audio_file_malformed', 422, 'INVALID_AUDIO_INPUT', False, 'audio_decode_failed', False),
    (K.INVALID_AUDIO, 'audio_duration_above_maximum', 422, 'INVALID_AUDIO_INPUT', False,
     'audio_duration_above_maximum', False),
    (K.DECODER_LIMITATION, 'vbr_mp3_without_header_decoded_short', 500, 'AUDIO_DECODER_UNSUPPORTED', False, None,
     False),
    (K.PROCESSING, 'audio_processing_in_progress', 409, 'AUDIO_PROCESSING', False, None, False),
    (K.PROCESSING, 'attempt_no_longer_processing', 409, 'AUDIO_PROCESSING', False, None, False),
    (K.REVISION_SOURCE_CONFLICT, 'audio_revision_has_different_source', 409, 'REVISION_SOURCE_CONFLICT', False,
     None, False),
    (K.DELETED, 'audio_revision_deleted', 409, 'AUDIO_DELETED', False, None, False),
    (K.SOURCE_SHA_MISMATCH, 'source_sha256_mismatch', 422, 'SOURCE_SHA_MISMATCH', False, None, False),
    (K.REGISTRATION_BUSY, 'registration_in_progress', 429, 'REGISTRATION_BUSY', True, None, True),
    (K.INFERENCE_BUSY, 'inference_busy', 429, 'INFERENCE_BUSY', True, None, True),
    (K.MODEL_NOT_READY, 'model_not_ready', 503, 'MODEL_NOT_READY', True, None, True),
    (K.DATABASE_UNAVAILABLE, 'database_unavailable', 503, 'DATABASE_UNAVAILABLE', True, None, True),
    (K.DECODE_UNDETERMINED, 'decoded_length_below_frame_length', 500, 'AUDIO_DECODE_UNDETERMINED', False, None,
     False),
    (K.SERVER_ERROR, 'server_os_error', 500, 'AUDIO_SERVER_ERROR', True, None, False),
    (K.FAILED, 'audio_generation_failed', 500, 'AUDIO_SERVER_ERROR', True, None, False),
])
def test_registration_rejections_map_to_contract(kind, reason, status, code, retryable, external_reason,
                                                 retry_after):
    service = FakeService()
    service.outcome = RegistrationRejected(kind, reason)
    assert_error(put(make_app(service)), status, code, retryable, reason=external_reason, retry_after=retry_after)


def test_upload_too_large_is_413_only_when_limit_enabled():
    service = FakeService()
    service.upload_limit_enabled = True
    service.outcome = RegistrationRejected(K.UPLOAD_TOO_LARGE, 'audio_upload_too_large')
    assert_error(put(make_app(service)), 413, 'AUDIO_UPLOAD_TOO_LARGE', False)


def test_missing_token_is_401_before_body_is_read_or_service_called():
    """인증을 켜고 토큰 없이 10MiB multipart를 보내면 본문을 읽지 않고 401이다."""
    service = FakeService()
    app = make_app(service, HttpSettings(service_auth_enabled=True, service_token=TOKEN))
    consumed = []

    def body():
        consumed.append(True)
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="a.mp3"\r\n\r\n'
        for _ in range(10):
            consumed.append(True)
            yield b'\0' * (1024 * 1024)
        yield b'\r\n--b--\r\n'

    response = client(app).put(PATH, content=body(), headers={'content-type': 'multipart/form-data; boundary=b'})
    assert_error(response, 401, 'UNAUTHORIZED', False)
    assert service.calls == []
    assert len(consumed) <= 1  # 첫 chunk 이상은 읽지 않는다(전송 계층 선읽기 1회 허용).
    assert getattr(app.state, 'audio_registration_service') is service


def test_valid_token_reaches_registration():
    service = FakeService()
    service.outcome = saved(True)
    app = make_app(service, HttpSettings(service_auth_enabled=True, service_token=TOKEN))
    assert put(app, extra={'Authorization': f'Bearer {TOKEN}'}).status_code == 201


# ---------------------------------------------------------------- 실제 등록 서비스(저장 경로는 fake)

class RecordingStorage:
    calls = []

    def __init__(self, generator=None, repository=None):
        pass

    def store(self, music_id, audio_path, *, audio_revision, stale_before=None, classify_failure=None):
        with open(audio_path, 'rb') as source:
            RecordingStorage.calls.append(source.read())
        return EmbeddingSaveResult('id', music_id, audio_revision, PROFILE, True, SHA, 1024)


@pytest.fixture
def real_service(monkeypatch, tmp_path):
    RecordingStorage.calls = []
    monkeypatch.setattr(service_module, 'AudioEmbeddingStorage', RecordingStorage)
    runtime = ModelRuntime(runtime_settings())
    monkeypatch.setattr(runtime, 'audio_generator', lambda: object())
    temp_dir = tmp_path / 'uploads'
    temp_dir.mkdir()
    return AudioRegistrationService(runtime, temp_dir=temp_dir, max_upload_bytes=None), temp_dir


def test_real_service_registers_and_cleans_temp_file(real_service):
    service, temp_dir = real_service
    assert put(make_app(service)).status_code == 201
    assert RecordingStorage.calls == [AUDIO]
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize('content', [b'RIFF' + bytes(4000), b'not audio' * 400])
def test_real_service_rejects_non_mp3_before_decode(real_service, content):
    service, temp_dir = real_service
    response = put(make_app(service), content=content, sha=hashlib.sha256(content).hexdigest())
    assert_error(response, 422, 'INVALID_AUDIO_INPUT', False, reason='unsupported_format')
    assert RecordingStorage.calls == []
    assert list(temp_dir.iterdir()) == []


def test_real_service_empty_upload_is_audio_file_empty(real_service):
    service, temp_dir = real_service
    response = put(make_app(service), content=b'', sha=hashlib.sha256(b'').hexdigest())
    assert_error(response, 422, 'INVALID_AUDIO_INPUT', False, reason='audio_file_empty')
    assert RecordingStorage.calls == []
    assert list(temp_dir.iterdir()) == []


def test_real_service_sha_mismatch(real_service):
    service, temp_dir = real_service
    assert_error(put(make_app(service), sha='0' * 64), 422, 'SOURCE_SHA_MISMATCH', False)
    assert list(temp_dir.iterdir()) == []


# ---------------------------------------------------------------- 수신 중 업로드 상한

LIMIT = len(AUDIO)
BOUNDARY = 'limit-boundary'
# 상한 + multipart 여유분보다 큰 파일. 16KiB chunk로 여러 번에 나눠 보낸다.
BIG = bytes(LIMIT + route._MULTIPART_OVERHEAD_BYTES + 100_000)
CHUNK = 16 * 1024


def multipart_body(content):
    sha = hashlib.sha256(content).hexdigest()
    head = (f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="audioRevision"\r\n\r\n7\r\n'
            f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="sourceSha256"\r\n\r\n{sha}\r\n'
            f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="a.mp3"\r\n'
            'Content-Type: audio/mpeg\r\n\r\n').encode()
    return head + content + f'\r\n--{BOUNDARY}--\r\n'.encode()


def send_chunks(app, body, *, content_length='actual'):
    """본문을 CHUNK 단위로 ASGI app에 보낸다. content_length=None이면 header 없이(chunked) 보낸다.

    Returns: (status, 응답 JSON, app이 받아 간 chunk 수, 전체 chunk 수)
    """
    chunks = [body[i:i + CHUNK] for i in range(0, len(body), CHUNK)]
    given = 0

    async def receive():
        nonlocal given
        if given < len(chunks):
            given += 1
            return {'type': 'http.request', 'body': chunks[given - 1], 'more_body': given < len(chunks)}
        return {'type': 'http.disconnect'}

    messages = []

    async def send(message):
        messages.append(message)

    headers = [(b'content-type', f'multipart/form-data; boundary={BOUNDARY}'.encode())]
    if content_length is not None:
        value = str(len(body)) if content_length == 'actual' else content_length
        headers.append((b'content-length', value.encode()))
    scope = {'type': 'http', 'method': 'PUT', 'path': PATH, 'raw_path': PATH.encode(), 'headers': headers,
             'query_string': b'', 'root_path': '', 'scheme': 'http', 'server': ('t', 80), 'client': ('c', 1),
             'http_version': '1.1', 'asgi': {'version': '3.0'}}
    asyncio.run(app(scope, receive, send))
    status = next(m['status'] for m in messages if m['type'] == 'http.response.start')
    payload = b''.join(m.get('body', b'') for m in messages if m['type'] == 'http.response.body')
    return status, json.loads(payload), given, len(chunks)


def assert_too_large(status, body):
    assert status == 413
    assert (body['code'], body['retryable']) == ('AUDIO_UPLOAD_TOO_LARGE', False)


@pytest.fixture
def limited_service(monkeypatch, tmp_path):
    """상한 LIMIT을 켠 실제 등록 서비스. register 호출을 기록한다."""
    RecordingStorage.calls = []
    monkeypatch.setattr(service_module, 'AudioEmbeddingStorage', RecordingStorage)
    runtime = ModelRuntime(runtime_settings())
    monkeypatch.setattr(runtime, 'audio_generator', lambda: object())
    temp_dir = tmp_path / 'uploads'
    temp_dir.mkdir()
    service = AudioRegistrationService(runtime, temp_dir=temp_dir, max_upload_bytes=LIMIT)
    calls = []
    original = service.register

    def register(music_id, audio_revision, source_sha256, upload):
        calls.append(audio_revision)
        return original(music_id, audio_revision, source_sha256, upload)

    monkeypatch.setattr(service, 'register', register)
    return service, temp_dir, calls


@pytest.fixture
def spooled_files(monkeypatch):
    """Starlette가 multipart 파일 part용으로 만든 임시 파일을 기록한다."""
    import starlette.formparsers as formparsers

    created = []

    class Recording(formparsers.SpooledTemporaryFile):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            created.append(self)

    monkeypatch.setattr(formparsers, 'SpooledTemporaryFile', Recording)
    return created


def test_limit_rejects_large_content_length_before_reading_body(limited_service):
    service, temp_dir, calls = limited_service
    status, body, given, total = send_chunks(make_app(service), multipart_body(BIG))
    assert_too_large(status, body)
    assert given <= 1 < total
    assert calls == []
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize('content_length', [None, '100'])  # 없음(chunked), 실제보다 작게 적음
def test_limit_stops_reading_body_once_exceeded(limited_service, spooled_files, content_length):
    service, temp_dir, calls = limited_service
    status, body, given, total = send_chunks(make_app(service), multipart_body(BIG), content_length=content_length)
    assert_too_large(status, body)
    # 기준(상한 + 여유분)을 처음 넘긴 chunk까지만 받는다.
    assert given == (LIMIT + route._MULTIPART_OVERHEAD_BYTES) // CHUNK + 1 < total
    assert calls == []
    assert spooled_files and all(file.closed for file in spooled_files)
    assert list(temp_dir.iterdir()) == []


@pytest.mark.parametrize('content_length', ['actual', None])
def test_large_body_reaches_service_when_limit_disabled(content_length):
    service = FakeService()
    service.outcome = saved(True)
    status, _, given, total = send_chunks(make_app(service), multipart_body(BIG), content_length=content_length)
    assert status == 201
    assert given == total
    assert [len(call[3]) for call in service.calls] == [len(BIG)]


def test_overage_within_multipart_margin_is_rejected_by_service(limited_service):
    service, temp_dir, calls = limited_service
    content = AUDIO + b'\x00' * 10  # 상한 < 파일 <= 상한 + 여유분
    assert_error(put(make_app(service), content=content, sha=hashlib.sha256(content).hexdigest()),
                 413, 'AUDIO_UPLOAD_TOO_LARGE', False)
    assert calls == [7]
    assert RecordingStorage.calls == []
    assert list(temp_dir.iterdir()) == []


def test_file_at_limit_is_registered_when_limit_enabled(limited_service):
    service, temp_dir, calls = limited_service
    assert put(make_app(service)).status_code == 201
    assert calls == [7] and RecordingStorage.calls == [AUDIO]
    assert list(temp_dir.iterdir()) == []


# ---------------------------------------------------------------- 서비스 생성 설정

def test_service_is_created_once_from_settings(monkeypatch, tmp_path):
    temp_dir = tmp_path / 'uploads'
    temp_dir.mkdir()
    monkeypatch.setenv('AI_AUDIO_UPLOAD_TEMP_DIR', str(temp_dir))
    monkeypatch.delenv('AI_AUDIO_UPLOAD_LIMIT_ENABLED', raising=False)
    cleaned = []
    monkeypatch.setattr(AudioRegistrationService, 'cleanup_orphaned_temp_files', lambda self: cleaned.append(1))
    app = make_app()
    app.state.model_runtime = ModelRuntime(runtime_settings())
    first = route.registration_service(app)
    assert route.registration_service(app) is first
    assert first.upload_limit_enabled is False and cleaned == [1]


@pytest.mark.parametrize('env', [
    {},  # 임시 디렉터리 필수
    {'AI_AUDIO_UPLOAD_LIMIT_ENABLED': 'true'},  # 상한 값 필수
    {'AI_AUDIO_UPLOAD_LIMIT_ENABLED': 'yes'},
])
def test_invalid_upload_settings_fail_without_registration(monkeypatch, tmp_path, env):
    for name in ('AI_AUDIO_UPLOAD_TEMP_DIR', 'AI_AUDIO_UPLOAD_LIMIT_ENABLED', 'AI_AUDIO_UPLOAD_MAX_BYTES'):
        monkeypatch.delenv(name, raising=False)
    if env:
        monkeypatch.setenv('AI_AUDIO_UPLOAD_TEMP_DIR', str(tmp_path))
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    app = make_app()
    app.state.model_runtime = ModelRuntime(runtime_settings())
    assert_error(put(app), 500, 'INTERNAL_ERROR', False)


def test_limit_enabled_settings(monkeypatch, tmp_path):
    monkeypatch.setenv('AI_AUDIO_UPLOAD_TEMP_DIR', str(tmp_path))
    monkeypatch.setenv('AI_AUDIO_UPLOAD_LIMIT_ENABLED', 'true')
    monkeypatch.setenv('AI_AUDIO_UPLOAD_MAX_BYTES', '10485760')
    assert route.AudioUploadSettings.from_environment().max_upload_bytes == 10485760


# ---------------------------------------------------------------- GET

def status(state, kind=None, reason=None, source=SHA):
    started = datetime(2026, 12, 7, 1, 0, tzinfo=timezone.utc)
    finished = None if state == 'processing' else datetime(2026, 12, 7, 1, 0, 10, tzinfo=timezone.utc)
    return AudioProcessingStatus(MUSIC_ID, 7, source, PROFILE, state, UUID(int=1), started, finished, kind, reason)


def get(app, query=f'?audioRevision=7&generationProfileSha256={PROFILE}', music_id=MUSIC_ID):
    return client(app).get(f'/internal/v1/audio-embeddings/{music_id}{query}')


@pytest.fixture
def lookup(monkeypatch):
    holder = {'value': None, 'calls': []}

    def read(music_id, revision, profile):
        holder['calls'].append((music_id, revision, profile))
        if isinstance(holder['value'], BaseException):
            raise holder['value']
        return holder['value']

    monkeypatch.setattr(route, '_read_status', read)
    return holder


def test_status_ready(lookup):
    lookup['value'] = status('ready')
    response = get(make_app())
    assert response.status_code == 200
    assert response.json() == {
        'musicId': MUSIC_ID, 'audioRevision': 7, 'generationProfileSha256': PROFILE, 'sourceSha256': SHA,
        'state': 'ready', 'startedAt': '2026-12-07T01:00:00Z', 'finishedAt': '2026-12-07T01:00:10Z',
        'failure': None, 'retryable': None}
    assert lookup['calls'] == [(MUSIC_ID, 7, PROFILE)]


def test_status_processing_and_deleted(lookup):
    lookup['value'] = status('processing')
    assert get(make_app()).json()['state'] == 'processing'
    lookup['value'] = AudioProcessingStatus(MUSIC_ID, 7, None, PROFILE, 'deleted', None, None, None, None, None)
    body = get(make_app()).json()
    assert (body['state'], body['sourceSha256'], body['failure'], body['retryable']) == ('deleted', None, None, None)


@pytest.mark.parametrize('kind,reason,external,retryable', [
    ('transient', 'vbr_mp3_without_header_decoded_short', 'vbr_mp3_without_header_decoded_short', False),
    ('input', 'audio_format_not_recognised', 'unsupported_format', False),
    ('input', 'audio_file_malformed', 'audio_decode_failed', False),
    ('input', 'audio_duration_below_minimum', 'audio_duration_below_minimum', False),
    ('transient', 'audio_decode_or_preprocessing_failed', 'audio_decode_or_preprocessing_failed', False),
    ('transient', 'decoded_length_below_frame_length', 'decoded_length_below_frame_length', False),
    ('transient', 'unclassified_failure', 'unclassified_failure', False),
    ('transient', 'server_memory_exhausted', 'server_memory_exhausted', True),
    ('transient', 'stale_takeover', 'stale_takeover', True),
])
def test_status_failed_uses_stored_reason_for_retryable(lookup, kind, reason, external, retryable):
    lookup['value'] = status('failed', kind, reason)
    body = get(make_app()).json()
    assert body['state'] == 'failed'
    assert body['failure'] == {'kind': kind, 'reason': external}
    assert body['retryable'] is retryable


@pytest.mark.parametrize('query', [
    '', '?audioRevision=7', f'?generationProfileSha256={PROFILE}',  # 둘 다 필수(목록 조회 없음)
    f'?audioRevision=07&generationProfileSha256={PROFILE}', '?audioRevision=7&generationProfileSha256=xyz',
    f'?audioRevision=7&audioRevision=8&generationProfileSha256={PROFILE}',
])
def test_status_requires_revision_and_profile(lookup, query):
    assert_error(get(make_app(), query), 400, 'INVALID_AUDIO_REQUEST', False)
    assert lookup['calls'] == []


def test_status_invalid_music_id_is_422(lookup):
    assert_error(get(make_app(), music_id='music-1'), 422, 'INVALID_MUSIC_ID', False)
    assert lookup['calls'] == []


def test_status_not_found_is_404(lookup):
    assert_error(get(make_app()), 404, 'AUDIO_NOT_FOUND', False)


def test_status_database_unavailable_is_503(lookup):
    lookup['value'] = psycopg.OperationalError('connection to /secret/host failed')
    assert_error(get(make_app()), 503, 'DATABASE_UNAVAILABLE', True, retry_after=True)


def test_status_inconsistent_state_is_server_error(lookup):
    lookup['value'] = EmbeddingConflict('ready_embedding_missing')
    assert_error(get(make_app()), 500, 'AUDIO_SERVER_ERROR', True)
