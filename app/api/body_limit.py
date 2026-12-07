"""경로별 요청 본문 크기 제한 ASGI middleware (017 후속, 미Accepted).

- `AI_REQUEST_BODY_LIMIT_ENABLED=true`일 때만 적용한다(기본 꺼짐).
- `Content-Length`가 한도를 넘으면 본문을 읽지 않고 413 `REQUEST_TOO_LARGE`를 낸다.
- `Content-Length`가 없거나(chunked) 작게 적혀 있어도 실제로 읽은 byte가 한도를 넘으면 413이다.
- 한도 안의 본문은 끝까지 읽은 뒤 그대로 다시 전달한다(한도 크기만큼만 메모리에 둔다).
- 한도는 경로별로 준다. 큰 업로드를 받는 다른 API에 같은 한도를 걸지 않기 위해서다.
"""

from app.api.errors import error_response


class BodyLimitMiddleware:
    def __init__(self, app, limits):
        self.app = app
        # {경로: 최대 byte}
        self.limits = dict(limits)

    async def __call__(self, scope, receive, send):
        limit = self.limits.get(scope.get("path")) if scope["type"] == "http" else None
        settings = getattr(scope["app"].state, "http_settings", None) if limit is not None else None
        if limit is None or settings is None or not settings.request_body_limit_enabled:
            await self.app(scope, receive, send)
            return

        if _declared_length(scope.get("headers", []), limit):
            await self._reject(scope, receive, send)
            return
        chunks = []
        size = 0
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body = message.get("body", b"")
            size += len(body)
            if size > limit:
                await self._reject(scope, receive, send)
                return
            chunks.append(body)
            if not message.get("more_body", False):
                break

        replayed = False

        async def replay():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": b"".join(chunks), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)

    @staticmethod
    async def _reject(scope, receive, send):
        request_id = scope.get("state", {}).get("request_id") or "-"
        response = error_response(request_id=request_id, status_code=413, code="REQUEST_TOO_LARGE",
                                  message="request body is too large", retryable=False)
        response.headers["Connection"] = "close"
        await response(scope, receive, send)


def _declared_length(headers, limit):
    """Content-Length가 한도를 넘으면 True. 형식이 잘못된 값은 실제 읽은 byte로 판정한다."""
    for name, value in headers:
        if name.lower() == b"content-length":
            try:
                return int(value) > limit
            except ValueError:
                return False
    return False
