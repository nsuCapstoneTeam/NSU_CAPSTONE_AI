"""공통 HTTP 기반: 요청 ID, 서비스 토큰, 본문 크기, 오류 매핑, 400/422 구분. 실제 모델·DB를 쓰지 않는다."""

import logging
import uuid

import psycopg
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, StrictStr

from app.api.auth import ServiceAuthMiddleware
from app.api.body_limit import BodyLimitMiddleware
from app.api.errors import AiTimeout, ApiError, register_error_handlers, validation_error_code
from app.api.request_id import RequestIdMiddleware, current_request_id
from app.core.config import HttpSettings
from app.core.exceptions import DatabaseNotReady
from app.inference.model_runtime import InferenceBusy, ModelNotReady

# 테스트 전용 토큰이다(96자 b64token). 실제 비밀이 아니다.
TOKEN = "test-only." + "a" * 86
LIMIT = 1024
VALID_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"


class Item(BaseModel):
    name: StrictStr
    count: int


class Body(BaseModel):
    title: StrictStr
    items: list[Item]


def make_app(settings=None, calls=None, limits=None):
    calls = calls if calls is not None else []
    app = FastAPI()
    app.state.http_settings = settings if settings is not None else HttpSettings()
    register_error_handlers(app)
    app.add_middleware(BodyLimitMiddleware, limits=limits if limits is not None else {"/internal/v1/echo": LIMIT})
    app.add_middleware(ServiceAuthMiddleware)
    app.add_middleware(RequestIdMiddleware)

    @app.post("/internal/v1/echo")
    @validation_error_code(lambda errors: "TEST_ONLY_INVALID")
    def echo(body: Body):
        calls.append(("echo", current_request_id()))
        return {"title": body.title}

    @app.post("/internal/v1/no-resolver")
    def no_resolver(body: Body):
        calls.append("no-resolver")
        return {}

    failures = {
        "model": ModelNotReady("x"), "busy": InferenceBusy("x"), "db": DatabaseNotReady("database_unavailable"),
        "pg": psycopg.OperationalError("connection to host secret-host failed"), "timeout": AiTimeout("x"),
        "boom": RuntimeError("/private/path leaked"),
    }

    @app.get("/internal/v1/fail/{kind}")
    def fail(kind: str):
        calls.append(kind)
        raise failures[kind]

    @app.get("/health/probe")
    def probe():
        calls.append("health")
        return {"status": "ok"}

    return app, calls


def client_for(app):
    return TestClient(app, raise_server_exceptions=False)


def assert_error(response, status, code, retryable, retry_after=None):
    assert response.status_code == status
    body = response.json()
    assert body["code"] == code
    assert body["retryable"] is retryable
    assert isinstance(body["message"], str)
    assert body["requestId"] == response.headers["X-Request-Id"]
    assert response.headers.get("Retry-After") == retry_after
    return body


# ---------------------------------------------------------------- 요청 ID

def test_valid_request_id_is_kept_in_header_body_and_handler():
    app, calls = make_app()
    response = client_for(app).get("/internal/v1/fail/model", headers={"X-Request-Id": VALID_ID})
    body = assert_error(response, 503, "MODEL_NOT_READY", True, "1")
    assert body["requestId"] == VALID_ID
    response = client_for(app).post("/internal/v1/echo", json={"title": "t", "items": []},
                                    headers={"X-Request-Id": VALID_ID.upper()})
    assert response.headers["X-Request-Id"] == VALID_ID.upper()
    assert calls[-1] == ("echo", VALID_ID.upper())


@pytest.mark.parametrize("header", [None, "", "not-a-uuid", VALID_ID + "\n", VALID_ID.replace("-", ""),
                                    "{" + VALID_ID + "}", "é" * 3])
def test_missing_or_invalid_request_id_is_generated_not_rejected(header, caplog):
    app, _ = make_app()
    headers = {} if header is None else {"X-Request-Id": header.encode("utf-8") if header == "é" * 3 else header}
    caplog.set_level(logging.INFO)
    response = client_for(app).get("/health/probe", headers=headers)
    assert response.status_code == 200
    generated = response.headers["X-Request-Id"]
    assert str(uuid.UUID(generated)) == generated
    assert generated != header
    # 잘못된 외부 값의 원문은 로그에 남지 않는다.
    if header:
        assert header not in caplog.text


def test_duplicate_request_id_headers_are_not_trusted():
    app, _ = make_app()
    response = client_for(app).get("/health/probe",
                                   headers=[("X-Request-Id", VALID_ID), ("X-Request-Id", VALID_ID)])
    assert response.headers["X-Request-Id"] != VALID_ID


def test_unexpected_error_still_carries_request_id_and_hides_detail(caplog):
    app, _ = make_app()
    response = client_for(app).get("/internal/v1/fail/boom", headers={"X-Request-Id": VALID_ID})
    body = assert_error(response, 500, "INTERNAL_ERROR", False)
    assert body["requestId"] == VALID_ID
    assert "/private/path" not in response.text
    assert VALID_ID in caplog.text


# ---------------------------------------------------------------- 오류 매핑

@pytest.mark.parametrize("kind,status,code,retryable,retry_after", [
    ("model", 503, "MODEL_NOT_READY", True, "1"),
    ("busy", 429, "INFERENCE_BUSY", True, "1"),
    ("db", 503, "DATABASE_UNAVAILABLE", True, "1"),
    ("pg", 503, "DATABASE_UNAVAILABLE", True, "1"),
    ("timeout", 504, "AI_TIMEOUT", False, None),
    ("boom", 500, "INTERNAL_ERROR", False, None),
])
def test_common_exception_mapping(kind, status, code, retryable, retry_after):
    app, _ = make_app()
    response = client_for(app).get(f"/internal/v1/fail/{kind}")
    assert_error(response, status, code, retryable, retry_after)
    assert "secret-host" not in response.text


def test_retry_after_uses_setting():
    app, _ = make_app(HttpSettings(retry_after_seconds=7))
    assert client_for(app).get("/internal/v1/fail/busy").headers["Retry-After"] == "7"


def test_api_error_extra_fields_are_added_to_body():
    app = FastAPI()
    app.state.http_settings = HttpSettings()
    register_error_handlers(app)
    app.add_middleware(RequestIdMiddleware)

    @app.get("/x")
    def x():
        raise ApiError(status_code=422, code="TEST_ONLY", message="m", retryable=False,
                       extra={"invalidCandidates": [], "invalidCandidateCount": 0})

    @app.get("/reason")
    def with_reason():
        raise ApiError(status_code=422, code="TEST_ONLY", message="m", retryable=False, reason="TEST_REASON")

    @app.get("/busy")
    def busy():
        raise ApiError(status_code=429, code="TEST_ONLY", message="m", retryable=True, retry_after=True)

    client = client_for(app)
    body = client.get("/x").json()
    assert body["invalidCandidates"] == [] and body["invalidCandidateCount"] == 0
    assert "reason" not in body
    assert client.get("/reason").json()["reason"] == "TEST_REASON"
    assert client.get("/busy").headers["Retry-After"] == "1"
    assert "Retry-After" not in client.get("/reason").headers


# ---------------------------------------------------------------- 400 / 422

@pytest.mark.parametrize("content,headers", [
    (b'{"title": "t", "items": [', {"Content-Type": "application/json"}),  # JSON 문법
    (b'{"items": []}', {"Content-Type": "application/json"}),  # 최상위 필수 필드 누락
    (b'{"title": "t", "items": [{"name": "n"}]}', {"Content-Type": "application/json"}),  # 중첩 필수 필드 누락
    (b'[]', {"Content-Type": "application/json"}),  # 본문이 객체가 아님
    (b'', {"Content-Type": "application/json"}),  # 본문 없음
    (b'title=t', {"Content-Type": "application/x-www-form-urlencoded"}),
])
def test_structural_errors_are_400(content, headers):
    app, calls = make_app()
    response = client_for(app).post("/internal/v1/echo", content=content, headers=headers)
    assert_error(response, 400, "INVALID_REQUEST_BODY", False)
    assert calls == []


@pytest.mark.parametrize("payload", [
    {"title": 1, "items": []},
    {"title": "t", "items": [{"name": "n", "count": "many"}]},
    {"title": "t", "items": "not-a-list"},
])
def test_content_errors_are_422_with_route_code(payload):
    app, calls = make_app()
    response = client_for(app).post("/internal/v1/echo", json=payload)
    assert_error(response, 422, "TEST_ONLY_INVALID", False)
    assert calls == []


def test_route_without_422_code_resolver_is_internal_error():
    app, calls = make_app()
    response = client_for(app).post("/internal/v1/no-resolver", json={"title": 1, "items": []})
    assert_error(response, 500, "INTERNAL_ERROR", False)
    assert calls == []


# ---------------------------------------------------------------- 인증

def auth_settings(**kwargs):
    return HttpSettings(service_auth_enabled=True, service_token=TOKEN, **kwargs)


@pytest.mark.parametrize("authorization", [
    None, "", "Bearer", "Bearer ", "Basic " + TOKEN, "Bearer " + TOKEN[:-1], "Bearer " + TOKEN + "x",
    "Bearer  " + TOKEN, "bearer" + TOKEN, "Bearer " + TOKEN + " extra",
])
def test_auth_failures_are_401_before_body_validation_and_handlers(authorization):
    app, calls = make_app(auth_settings(request_body_limit_enabled=True))
    headers = {} if authorization is None else {"Authorization": authorization}
    client = client_for(app)
    for kwargs in ({"json": {"title": 1}},  # 422/400 대상
                   {"content": b"x" * (LIMIT + 1), "headers": {"Content-Type": "application/json"}}):  # 413 대상
        kwargs.setdefault("headers", {}).update(headers)
        response = client.post("/internal/v1/echo", **kwargs)
        assert_error(response, 401, "UNAUTHORIZED", False)
        assert response.headers["WWW-Authenticate"] == "Bearer"
        assert TOKEN not in response.text
    assert client.get("/internal/v1/fail/model", headers=headers).status_code == 401
    assert calls == []


def test_auth_does_not_read_body_when_rejecting():
    app, _ = make_app(auth_settings())
    received = []

    async def receive():
        received.append(True)
        return {"type": "http.request", "body": b"{}", "more_body": False}

    sent = []

    async def send(message):
        sent.append(message)

    import asyncio
    scope = {"type": "http", "method": "POST", "path": "/internal/v1/echo", "headers": [], "app": app,
             "query_string": b"", "root_path": "", "scheme": "http", "server": ("t", 80), "client": ("c", 1)}
    asyncio.run(RequestIdMiddleware(ServiceAuthMiddleware(lambda *a: pytest.fail("reached app")))(scope, receive, send))
    assert sent[0]["status"] == 401
    assert received == []


def test_valid_token_reaches_route_and_health_needs_no_token():
    app, calls = make_app(auth_settings())
    client = client_for(app)
    response = client.post("/internal/v1/echo", json={"title": "t", "items": []},
                           headers={"Authorization": "Bearer " + TOKEN})
    assert response.status_code == 200
    assert client.get("/health/probe").status_code == 200
    assert [c if isinstance(c, str) else c[0] for c in calls] == ["echo", "health"]


def test_auth_disabled_by_default_passes_without_token():
    app, calls = make_app()
    assert client_for(app).post("/internal/v1/echo", json={"title": "t", "items": []}).status_code == 200


def test_missing_http_settings_fails_closed_for_protected_paths():
    app, calls = make_app()
    del app.state.http_settings
    client = client_for(app)
    assert client.post("/internal/v1/echo", json={"title": "t", "items": []}).status_code == 500
    assert client.get("/health/probe").status_code == 200
    assert calls == ["health"]


@pytest.mark.parametrize("token", [None, "", "a" * 95, "a" * 513, "a" * 95 + "!", "=" + "a" * 100,
                                   "a" * 96 + " ", "가" * 100])
def test_auth_enabled_with_invalid_token_refuses_to_start(token):
    with pytest.raises(ValueError) as caught:
        HttpSettings(service_auth_enabled=True, service_token=token)
    if token:
        assert token not in str(caught.value)


def test_auth_settings_accept_b64token_bounds_and_hide_token():
    for token in ("a" * 96, "A0._~+/-" * 64, "a" * 510 + "=="):
        settings = HttpSettings(service_auth_enabled=True, service_token=token)
        assert token not in repr(settings)


def test_http_settings_from_environment(monkeypatch):
    for name in ("AI_SERVICE_AUTH_ENABLED", "AI_SERVICE_TOKEN", "AI_REQUEST_BODY_LIMIT_ENABLED",
                 "AI_RETRY_AFTER_SECONDS"):
        monkeypatch.delenv(name, raising=False)
    settings = HttpSettings.from_environment()
    assert (settings.service_auth_enabled, settings.request_body_limit_enabled, settings.retry_after_seconds) \
        == (False, False, 1)
    monkeypatch.setenv("AI_SERVICE_AUTH_ENABLED", "true")
    with pytest.raises(ValueError):
        HttpSettings.from_environment()
    monkeypatch.setenv("AI_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("AI_REQUEST_BODY_LIMIT_ENABLED", "true")
    monkeypatch.setenv("AI_RETRY_AFTER_SECONDS", "3")
    settings = HttpSettings.from_environment()
    assert (settings.service_auth_enabled, settings.request_body_limit_enabled, settings.retry_after_seconds) \
        == (True, True, 3)
    for bad in ("0", "-1", "1.5", "x"):
        monkeypatch.setenv("AI_RETRY_AFTER_SECONDS", bad)
        with pytest.raises(ValueError):
            HttpSettings.from_environment()
    monkeypatch.setenv("AI_RETRY_AFTER_SECONDS", "1")
    monkeypatch.setenv("AI_SERVICE_AUTH_ENABLED", "yes")
    with pytest.raises(ValueError):
        HttpSettings.from_environment()


# ---------------------------------------------------------------- 본문 크기

def padded(size):
    """정확히 size byte인 유효 JSON 본문."""
    base = b'{"title": "", "items": []}'
    return base.replace(b'""', b'"' + b"a" * (size - len(base)) + b'"')


def test_body_limit_boundary_with_content_length():
    app, calls = make_app(HttpSettings(request_body_limit_enabled=True))
    client = client_for(app)
    headers = {"Content-Type": "application/json"}
    assert client.post("/internal/v1/echo", content=padded(LIMIT), headers=headers).status_code == 200
    response = client.post("/internal/v1/echo", content=padded(LIMIT + 1), headers=headers)
    assert_error(response, 413, "REQUEST_TOO_LARGE", False)
    assert len(calls) == 1


def test_body_limit_rejects_chunked_body_by_bytes_read():
    app, calls = make_app(HttpSettings(request_body_limit_enabled=True))
    client = client_for(app)

    def chunks(size):
        body = padded(size)
        for start in range(0, len(body), 100):
            yield body[start:start + 100]

    headers = {"Content-Type": "application/json"}
    ok = client.post("/internal/v1/echo", content=chunks(LIMIT), headers=headers)
    assert ok.status_code == 200
    assert "content-length" not in {k.lower() for k in ok.request.headers}
    response = client.post("/internal/v1/echo", content=chunks(LIMIT + 1), headers=headers)
    assert_error(response, 413, "REQUEST_TOO_LARGE", False)
    assert len(calls) == 1


def test_body_limit_ignores_understated_content_length():
    app, calls = make_app(HttpSettings(request_body_limit_enabled=True))
    sent = []

    async def send(message):
        sent.append(message)

    body = padded(LIMIT + 1)
    messages = [{"type": "http.request", "body": body[:600], "more_body": True},
                {"type": "http.request", "body": body[600:], "more_body": False}]

    async def receive():
        return messages.pop(0)

    import asyncio
    scope = {"type": "http", "method": "POST", "path": "/internal/v1/echo", "app": app,
             "headers": [(b"content-length", b"10")], "state": {"request_id": VALID_ID}}
    asyncio.run(BodyLimitMiddleware(lambda *a: pytest.fail("reached app"), {"/internal/v1/echo": LIMIT})(
        scope, receive, send))
    assert sent[0]["status"] == 413


def test_body_limit_disabled_by_default_and_only_for_configured_paths():
    app, calls = make_app()
    big = padded(LIMIT * 4)
    headers = {"Content-Type": "application/json"}
    assert client_for(app).post("/internal/v1/echo", content=big, headers=headers).status_code == 200
    app, calls = make_app(HttpSettings(request_body_limit_enabled=True), limits={})
    assert client_for(app).post("/internal/v1/echo", content=big, headers=headers).status_code == 200
