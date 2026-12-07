"""서비스 토큰 인증 ASGI middleware (023 Proposed).

- 대상: `/internal/v1/**`. `/health/*`는 제외한다.
- `AI_SERVICE_AUTH_ENABLED=true`이면 `Authorization: Bearer <token>`을 `hmac.compare_digest`로 비교한다.
- 없음·형식 위반·불일치는 모두 401 `UNAUTHORIZED`(retryable=false)이며, 본문을 읽지 않고
  route·schema 검증·모델·DB에 도달하지 않는다.
- 토큰은 로그·응답에 넣지 않는다.
"""

import hmac
import logging

from app.api.errors import error_response

PROTECTED_PREFIX = "/internal/v1"
logger = logging.getLogger(__name__)


def is_protected_path(path: str) -> bool:
    return path == PROTECTED_PREFIX or path.startswith(PROTECTED_PREFIX + "/")


def _bearer_token(headers):
    values = [value for name, value in headers if name.lower() == b"authorization"]
    if len(values) != 1:
        return None
    try:
        value = values[0].decode("ascii")
    except UnicodeDecodeError:
        return None
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer" or not token or " " in token:
        return None
    return token


class ServiceAuthMiddleware:
    """설정은 lifespan이 만든 `app.state.http_settings`에서 읽는다. 설정이 없으면 막는다(fail closed)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not is_protected_path(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        settings = getattr(scope["app"].state, "http_settings", None)
        request_id = scope.get("state", {}).get("request_id")
        if settings is None or not request_id:
            logger.error("http settings or request id unavailable; rejecting protected request")
            response = error_response(request_id=request_id or "-", status_code=500, code="INTERNAL_ERROR",
                                      message="internal error", retryable=False)
            await response(scope, receive, send)
            return
        if settings.service_auth_enabled:
            token = _bearer_token(scope.get("headers", []))
            expected = settings.service_token
            if token is None or not hmac.compare_digest(token.encode("ascii"), expected.encode("ascii")):
                logger.info("service authentication failed request_id=%s", request_id)
                response = error_response(request_id=request_id, status_code=401, code="UNAUTHORIZED",
                                          message="authentication required", retryable=False)
                response.headers["WWW-Authenticate"] = "Bearer"
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
