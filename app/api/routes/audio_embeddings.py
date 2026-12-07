"""Audio Embedding 등록(PUT)·상태 조회(GET) HTTP API. 서버 협의 019 1-1(Accepted)의 형식을 따른다.

- 등록: PUT /internal/v1/audio-embeddings/{musicId}, multipart(audioRevision·file·sourceSha256, PR #335 이름)
- 상태 조회: GET /internal/v1/audio-embeddings/{musicId}?audioRevision=&generationProfileSha256= (둘 다 필수)

이 모듈은 요청 검사, 등록 서비스 호출, 외부 응답 매핑을 한다. 오류 본문·requestId·인증·Retry-After 값은
공통 오류 기반이 처리한다. 등록 서비스는 첫 요청 때 앱의 ModelRuntime과 아래 설정으로 한 번 만든다.

설정(W3, 계약값 아님)
- AI_AUDIO_UPLOAD_TEMP_DIR: 등록 임시 파일 전용 디렉터리. 기본값 없음(필수).
- AI_AUDIO_UPLOAD_LIMIT_ENABLED: 업로드 크기 상한과 외부 413 사용 여부. 기본 false(019 조건부, 계약 확정 전).
  false이면 크기로 거절하지 않으며 Spring의 10MiB 사전 검사에 의존한다.
- AI_AUDIO_UPLOAD_MAX_BYTES: 위 플래그가 true일 때 필수인 상한(byte). 기본값 없음.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone

import psycopg
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from python_multipart.exceptions import FormParserError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException

from app.api import audio_registration_mapping as mapping
from app.api.errors import ApiError
from app.api.schemas.audio_embeddings import AudioRegistrationResponse, AudioStatusResponse
from app.core.database import connect_database
from app.embedding.registration_service import (
    MUSIC_ID_PATTERN, AudioRegistrationService, RegistrationFailureKind, RegistrationOutcome,
    RegistrationRejected,
)
from app.repository.audio_processing_repository import AudioProcessingRepository
from app.repository.embedding_repository import EmbeddingConflict


router = APIRouter(prefix='/internal/v1/audio-embeddings', tags=['audio-embeddings'])

# 015: multipart·query의 audioRevision은 10진수 문자열이다. 범위는 bigint 양수.
_REVISION_PATTERN = re.compile(r'[1-9][0-9]{0,18}\Z')
_MAX_REVISION = 9223372036854775807
_SHA256_PATTERN = re.compile(r'[0-9a-f]{64}\Z')
_FIELD_REVISION = 'audioRevision'
_FIELD_SOURCE_SHA = 'sourceSha256'
_FIELD_FILE = 'file'
_FIELD_PROFILE = 'generationProfileSha256'
# 업로드 상한을 켰을 때 multipart 본문에 허용하는 파일 외 byte(구현 상수, 계약값 아님).
# boundary(RFC 2046 최대 70자) 줄 4개, part header 3개, 짧은 두 필드(audioRevision 최대 19자,
# sourceSha256 64자)는 보통 1KiB 미만이다. filename 등 header 길이 차이를 넉넉히 두어 64KiB로 한다.
# 이 여유분 안에서 파일이 상한을 넘으면 등록 서비스가 실제 파일 byte로 다시 검사해 413으로 거절한다.
_MULTIPART_OVERHEAD_BYTES = 64 * 1024


def _error(spec: mapping.AudioErrorSpec) -> ApiError:
    return ApiError(status_code=spec.status_code, code=spec.code, message=spec.message,
                    retryable=spec.retryable, retry_after=spec.retry_after, reason=spec.reason)


class _UploadBodyTooLarge(Exception):
    """수신 중인 본문이 업로드 상한을 넘었다."""


def _upload_too_large() -> ApiError:
    rejected = RegistrationRejected(RegistrationFailureKind.UPLOAD_TOO_LARGE, 'audio_upload_too_large')
    return _error(mapping.registration_error(rejected, upload_limit_enabled=True))


def _limited_request(request: Request, limit: int) -> Request:
    """form()이 읽는 본문을 limit byte까지만 받는 Request. 넘으면 그 chunk에서 멈춘다.

    Content-Length가 limit보다 크면 본문을 읽기 전에 거절한다. Content-Length가 없거나(chunked)
    실제보다 작게 적혀 있어도 실제로 받은 byte로 같은 기준을 적용한다.
    """
    declared = request.headers.get('content-length')
    if declared is not None and declared.isascii() and declared.isdigit() and int(declared) > limit:
        raise _upload_too_large()
    original = request.receive
    received = 0

    async def receive():
        nonlocal received
        message = await original()
        if message['type'] == 'http.request':
            received += len(message.get('body', b''))
            if received > limit:
                raise _UploadBodyTooLarge
        return message

    return Request(request.scope, receive)


@dataclass(frozen=True)
class AudioUploadSettings:
    temp_dir: str
    max_upload_bytes: int | None

    @classmethod
    def from_environment(cls):
        temp_dir = os.environ.get('AI_AUDIO_UPLOAD_TEMP_DIR')
        if not temp_dir or not os.path.isdir(temp_dir):
            raise ValueError('AI_AUDIO_UPLOAD_TEMP_DIR must name an existing directory')
        enabled = os.environ.get('AI_AUDIO_UPLOAD_LIMIT_ENABLED', 'false').strip().lower()
        if enabled not in ('true', 'false'):
            raise ValueError('AI_AUDIO_UPLOAD_LIMIT_ENABLED must be true or false')
        if enabled == 'false':
            return cls(temp_dir, None)
        raw = os.environ.get('AI_AUDIO_UPLOAD_MAX_BYTES', '').strip()
        if not raw.isdigit() or int(raw) < 1:
            raise ValueError('AI_AUDIO_UPLOAD_MAX_BYTES must be a positive integer when the limit is enabled')
        return cls(temp_dir, int(raw))


def registration_service(app) -> AudioRegistrationService:
    """앱당 등록 서비스 1개. 만들 때 이전 프로세스가 남긴 임시 파일을 정리한다."""
    service = getattr(app.state, 'audio_registration_service', None)
    if service is None:
        settings = AudioUploadSettings.from_environment()
        service = AudioRegistrationService(app.state.model_runtime, temp_dir=settings.temp_dir,
                                           max_upload_bytes=settings.max_upload_bytes)
        service.cleanup_orphaned_temp_files()
        app.state.audio_registration_service = service
    return service


def _parse_revision(value):
    if not isinstance(value, str) or not _REVISION_PATTERN.match(value):
        return None
    revision = int(value)
    return revision if revision <= _MAX_REVISION else None


def _single(values):
    return values[0] if len(values) == 1 else None


def _check_music_id(music_id):
    if not MUSIC_ID_PATTERN.match(music_id):
        raise _error(mapping.invalid_music_id())


def _timestamp(value: datetime | None):
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat().replace('+00:00', 'Z')


@router.put('/{musicId}', status_code=201, response_model=AudioRegistrationResponse)
async def register_audio_embedding(musicId: str, request: Request):
    _check_music_id(musicId)
    if not request.headers.get('content-type', '').lower().startswith('multipart/form-data'):
        raise _error(mapping.invalid_request())
    service = registration_service(request.app)
    source = request
    if service.upload_limit_enabled:
        # 상한을 켜면 multipart를 임시 저장소에 다 받기 전에 크기로 거절한다.
        source = _limited_request(request, service.max_upload_bytes + _MULTIPART_OVERHEAD_BYTES)
    try:
        form = await source.form(max_files=1, max_fields=2)
    except _UploadBodyTooLarge:
        raise _upload_too_large() from None
    except (HTTPException, FormParserError):
        # 깨진 multipart, part 수 초과. 오래된 Starlette는 FormParserError를 그대로 올릴 수 있다.
        raise _error(mapping.invalid_request()) from None
    try:
        revision = _parse_revision(_single(form.getlist(_FIELD_REVISION)))
        source_sha = _single(form.getlist(_FIELD_SOURCE_SHA))
        upload = _single(form.getlist(_FIELD_FILE))
        if (revision is None or not isinstance(source_sha, str) or not _SHA256_PATTERN.match(source_sha)
                or not isinstance(upload, UploadFile)):
            raise _error(mapping.invalid_request())
        try:
            result = await run_in_threadpool(service.register, musicId, revision, source_sha, upload.file)
        except RegistrationRejected as rejected:
            raise _error(mapping.registration_error(
                rejected, upload_limit_enabled=service.upload_limit_enabled)) from None
    finally:
        await form.close()
    saved = result.saved
    body = AudioRegistrationResponse(
        musicId=saved.music_id, audioRevision=saved.audio_revision, sourceSha256=saved.source_sha256,
        generationProfileSha256=saved.generation_profile_sha256, state='ready')
    status = 201 if result.outcome is RegistrationOutcome.CREATED else 200
    return JSONResponse(status_code=status, content=body.model_dump())


def _read_status(music_id, revision, profile):
    with connect_database() as connection:
        return AudioProcessingRepository().get_status(connection, music_id, revision, profile)


@router.get('/{musicId}', response_model=AudioStatusResponse)
async def get_audio_embedding_status(musicId: str, request: Request):
    _check_music_id(musicId)
    query = request.query_params
    revision = _parse_revision(_single(query.getlist(_FIELD_REVISION)))
    profile = _single(query.getlist(_FIELD_PROFILE))
    if revision is None or not isinstance(profile, str) or not _SHA256_PATTERN.match(profile):
        # profile을 생략한 목록 조회는 019에서 시연 이후 항목이다.
        raise _error(mapping.invalid_request())
    try:
        status = await run_in_threadpool(_read_status, musicId, revision, profile)
    except psycopg.OperationalError:
        raise _error(mapping.database_unavailable()) from None
    except EmbeddingConflict:
        # ready attempt만 있고 embedding이 없는 등 저장 상태 불일치. 원문은 남기지 않는다.
        raise _error(mapping.server_error()) from None
    if status is None:
        raise _error(mapping.not_found())
    failed = status.state == 'failed'
    body = AudioStatusResponse(
        musicId=status.music_id, audioRevision=status.audio_revision,
        generationProfileSha256=status.generation_profile_sha256, sourceSha256=status.source_sha256,
        state=status.state, startedAt=_timestamp(status.started_at), finishedAt=_timestamp(status.finished_at),
        failure=mapping.external_failure(status.failure_kind, status.failure_reason) if failed else None,
        retryable=mapping.status_retryable(status.failure_reason) if failed else None)
    return JSONResponse(status_code=200, content=body.model_dump())
