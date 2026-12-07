"""요청 ID ASGI middleware (Slack 합의 12-07).

- `X-Request-Id`가 정상 UUID 표기면 그대로 쓰고, 없거나 잘못됐으면 새 UUID를 만든다. 이 이유로 거절하지 않는다.
- 같은 값을 `request.state.request_id`, 응답 header, 오류 body, 로그 메시지(`request_id=`)에 쓴다.
  요청 처리 중에는 `current_request_id()`로도 읽을 수 있다.
- 잘못된 외부 값의 원문은 저장하거나 로그에 남기지 않는다. 중복 제거 키로 쓰지 않는다.
- `/health/*`도 header만 붙고 동작은 바뀌지 않는다.
"""

import contextvars
import logging
import re
import uuid

HEADER = b"x-request-id"
# 8-4-4-4-12 hex 표기만 정상으로 본다. 대소문자는 받은 그대로 유지한다.
_UUID = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")

_current_request_id = contextvars.ContextVar("request_id", default=None)
logger = logging.getLogger(__name__)


def current_request_id():
    return _current_request_id.get()


def resolve_request_id(raw):
    """(사용할 ID, 외부 값을 그대로 썼는지)를 반환한다. raw는 header bytes 또는 None."""
    if raw is not None:
        try:
            value = raw.decode("ascii")
        except UnicodeDecodeError:
            value = None
        if value is not None and _UUID.fullmatch(value):
            return value, True
    return str(uuid.uuid4()), False


class RequestIdMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        values = [value for name, value in scope.get("headers", []) if name.lower() == HEADER]
        # header가 여러 개면 어느 값도 믿지 않는다.
        request_id, reused = resolve_request_id(values[0] if len(values) == 1 else None)
        if values and not reused:
            # 외부 원문은 남기지 않고 생성 사실만 기록한다.
            logger.info("X-Request-Id was missing a valid UUID; generated request_id=%s", request_id)
        scope.setdefault("state", {})["request_id"] = request_id
        token = _current_request_id.set(request_id)

        async def send_with_header(message):
            if message["type"] == "http.response.start":
                headers = [(name, value) for name, value in message.get("headers", [])
                           if name.lower() != HEADER]
                headers.append((HEADER, request_id.encode("ascii")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_with_header)
        finally:
            _current_request_id.reset(token)
