"""업무 API 공통 오류 응답(010 Accepted 본문, status·code는 017 후속·024 Proposed).

- 본문: `code`, `message`, `retryable`, `requestId` 필수. 400·401·413·422는 재시도하지 않는다.
- 429·503은 `Retry-After`를 붙인다. 값은 `AI_RETRY_AFTER_SECONDS`(시연용 임시값, 측정 후 조정)다.
- 요청 ID는 `RequestIdMiddleware`가 채운 `request.state.request_id`를 쓴다.
- 400과 422의 구분(공통): JSON 문법 오류·필수 필드 누락·본문이 객체가 아님은 400,
  나머지 내용 오류는 422다. 422의 code는 route가 `validation_error_code`로 정한다.
- 504 `AI_TIMEOUT`은 매핑만 둔다. AI 내부 요청 시간 한도는 정해지지 않아 `AiTimeout`을 내는 곳이 없다.
"""

import logging

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.request_id import HEADER as REQUEST_ID_HEADER
from app.api.schemas.errors import ErrorResponse
from app.core.exceptions import DatabaseNotReady
from app.inference.model_runtime import InferenceBusy, ModelNotReady

logger = logging.getLogger(__name__)

# 400: 본문 구조 자체가 계약과 다르다. 그 밖의 검증 오류는 422(내용)다.
_STRUCTURAL_ERROR_TYPES = frozenset({"json_invalid", "missing"})
_BODY_ROOT_TYPES = frozenset({"model_attributes_type", "model_type", "dict_type"})


class ApiError(Exception):
    """status·code를 지정해 만드는 업무 API 오류."""

    def __init__(self, *, status_code: int, code: str, message: str, retryable: bool,
                 retry_after: bool = False, reason: str | None = None, extra: dict | None = None):
        if type(status_code) is not int or not 400 <= status_code <= 599:
            raise ValueError("status_code must be an HTTP error status")
        if not isinstance(code, str) or not code.strip():
            raise ValueError("code must be a nonblank string")
        if not isinstance(message, str):
            raise ValueError("message must be a string")
        if type(retryable) is not bool or type(retry_after) is not bool:
            raise ValueError("retryable and retry_after must be bool")
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            raise ValueError("reason must be a nonblank string")
        if extra is not None and (not isinstance(extra, dict)
                                  or set(extra) & (set(ErrorResponse.model_fields) | {"reason"})):
            raise ValueError("extra must not override common error fields")
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after
        # 선택 필드: 값이 있을 때만 본문에 넣는다(예: 422 INVALID_AUDIO_INPUT의 reason).
        self.reason = reason
        self.extra = extra


class AiTimeout(RuntimeError):
    """AI 내부 요청 시간 한도 초과. 한도 값이 정해지지 않아 현재 내는 곳이 없다."""


class RequestIdUnavailable(RuntimeError):
    """RequestIdMiddleware 없이 오류 본문을 만들려 했다(설정 오류)."""


def validation_error_code(resolver):
    """route endpoint에 422 code 결정 함수를 붙인다. resolver(errors) -> code."""

    def decorate(endpoint):
        endpoint.__validation_error_code__ = resolver
        return endpoint

    return decorate


def _request_id(request: Request) -> str:
    request_id = getattr(request.state, "request_id", None)
    if not isinstance(request_id, str) or not request_id:
        raise RequestIdUnavailable("request_id_unavailable")
    return request_id


def _retry_after_seconds(app) -> int:
    settings = getattr(app.state, "http_settings", None)
    if settings is None:
        raise RuntimeError("http_settings_unavailable")
    return settings.retry_after_seconds


def error_response(*, request_id: str, status_code: int, code: str, message: str, retryable: bool,
                   retry_after_seconds: int | None = None, reason: str | None = None,
                   extra: dict | None = None) -> JSONResponse:
    """ASGI middleware와 exception handler가 함께 쓰는 010 오류 응답. 선택 필드는 값이 있을 때만 넣는다."""
    body = ErrorResponse(code=code, message=message, retryable=retryable, requestId=request_id).model_dump()
    if reason is not None:
        body["reason"] = reason
    if extra:
        body.update(extra)
    headers = {REQUEST_ID_HEADER.decode(): request_id}
    if retry_after_seconds is not None:
        headers["Retry-After"] = str(retry_after_seconds)
    return JSONResponse(status_code=status_code, content=body, headers=headers)


def _render(request: Request, error: ApiError) -> JSONResponse:
    request_id = _request_id(request)
    if error.status_code >= 500:
        logger.warning("request failed status=%s code=%s request_id=%s", error.status_code, error.code, request_id)
    return error_response(
        request_id=request_id, status_code=error.status_code, code=error.code, message=error.message,
        retryable=error.retryable, reason=error.reason, extra=error.extra,
        retry_after_seconds=_retry_after_seconds(request.app) if error.retry_after else None)


async def _handle_api_error(request: Request, error: ApiError) -> JSONResponse:
    return _render(request, error)


def is_structural_validation_error(errors) -> bool:
    for error in errors:
        loc = tuple(error.get("loc", ()))
        if error.get("type") in _STRUCTURAL_ERROR_TYPES:
            return True
        if loc == ("body",) and error.get("type") in _BODY_ROOT_TYPES:
            return True
    return False


async def _handle_validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    errors = error.errors()
    if is_structural_validation_error(errors):
        return _render(request, ApiError(status_code=400, code="INVALID_REQUEST_BODY",
                                         message="request body is malformed or missing required fields",
                                         retryable=False))
    route = request.scope.get("route")
    resolver = getattr(getattr(route, "endpoint", None), "__validation_error_code__", None)
    if resolver is None:
        # 422 code를 정하지 않은 route는 설정 오류다. 임의 code를 만들지 않는다.
        logger.error("validation error code resolver missing request_id=%s", _request_id(request))
        return _render(request, _internal_error())
    return _render(request, ApiError(status_code=422, code=resolver(errors),
                                     message="request content is invalid", retryable=False))


def _internal_error() -> ApiError:
    return ApiError(status_code=500, code="INTERNAL_ERROR", message="internal error", retryable=False)


async def _handle_model_not_ready(request: Request, error: ModelNotReady) -> JSONResponse:
    return _render(request, ApiError(status_code=503, code="MODEL_NOT_READY", message="model is not ready",
                                     retryable=True, retry_after=True))


async def _handle_inference_busy(request: Request, error: InferenceBusy) -> JSONResponse:
    return _render(request, ApiError(status_code=429, code="INFERENCE_BUSY", message="inference is busy",
                                     retryable=True, retry_after=True))


async def _handle_database_unavailable(request: Request, error: Exception) -> JSONResponse:
    return _render(request, ApiError(status_code=503, code="DATABASE_UNAVAILABLE",
                                     message="database is temporarily unavailable",
                                     retryable=True, retry_after=True))


async def _handle_ai_timeout(request: Request, error: AiTimeout) -> JSONResponse:
    return _render(request, ApiError(status_code=504, code="AI_TIMEOUT", message="AI request timed out",
                                     retryable=False))


async def _handle_unexpected(request: Request, error: Exception) -> JSONResponse:
    # 예외 원문에는 경로·입력이 들어 있을 수 있어 응답에 넣지 않는다.
    logger.exception("unexpected error request_id=%s", getattr(request.state, "request_id", "-"))
    return _render(request, _internal_error())


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _handle_api_error)
    app.add_exception_handler(RequestValidationError, _handle_validation_error)
    app.add_exception_handler(ModelNotReady, _handle_model_not_ready)
    app.add_exception_handler(InferenceBusy, _handle_inference_busy)
    app.add_exception_handler(DatabaseNotReady, _handle_database_unavailable)
    app.add_exception_handler(psycopg.OperationalError, _handle_database_unavailable)
    app.add_exception_handler(AiTimeout, _handle_ai_timeout)
    app.add_exception_handler(Exception, _handle_unexpected)
