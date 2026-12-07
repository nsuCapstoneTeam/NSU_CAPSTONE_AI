"""업무 API 예외를 010 공통 오류 본문으로 바꾸는 handler.

BLOCKED(서버 협의 010·017 미정):
- 오류 code 목록: code 상수를 정의하지 않는다. 호출자가 확정된 code만 넘긴다.
- 내부 예외의 status 매핑: ModelNotReady→503, 요청 validation→422 등은 code가 정해지기 전까지 등록하지 않는다.
- X-Request-Id 누락 처리: requestId를 생성하지 않고, 검증되지 않은 header 값도 그대로 반영하지 않는다.
  request.state.request_id를 설정하는 주체가 정해지기 전에는 오류 본문을 만들지 않는다.
"""

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.schemas.errors import ErrorResponse


class ApiError(Exception):
    """확정된 status·code로만 만드는 업무 API 오류."""

    def __init__(self, *, status_code: int, code: str, message: str, retryable: bool):
        if type(status_code) is not int or not 400 <= status_code <= 599:
            raise ValueError("status_code must be an HTTP error status")
        if not isinstance(code, str) or not code.strip():
            raise ValueError("code must be a nonblank string")
        if not isinstance(message, str):
            raise ValueError("message must be a string")
        if type(retryable) is not bool:
            raise ValueError("retryable must be a bool")
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retryable = retryable


class RequestIdUnavailable(RuntimeError):
    """requestId 출처가 정해지지 않아 010 오류 본문을 만들 수 없다(BLOCKED)."""


def _request_id(request: Request) -> str:
    request_id = getattr(request.state, "request_id", None)
    if not isinstance(request_id, str) or not request_id:
        raise RequestIdUnavailable("request_id_unavailable")
    return request_id


async def _handle_api_error(request: Request, error: ApiError) -> JSONResponse:
    body = ErrorResponse(
        code=error.code,
        message=error.message,
        retryable=error.retryable,
        requestId=_request_id(request),
    )
    return JSONResponse(status_code=error.status_code, content=body.model_dump())


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _handle_api_error)
