"""app/main.py의 실제 app에 추천 검색과 Audio 등록 router가 함께 등록된 상태를 확인한다.

실제 MSCLAP·PostgreSQL을 쓰지 않는다. 모델·DB·등록 서비스는 호출되면 기록만 하는 fake다.
"""

import asyncio

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.api.auth import ServiceAuthMiddleware
from app.api.body_limit import BodyLimitMiddleware
from app.api.request_id import RequestIdMiddleware
from app.api.routes import audio_embeddings
from app.core.config import HttpSettings, RecommendationSettings
from app.matching import candidate_search

RECOMMEND = "/internal/v1/recommendations/search"
AUDIO = "/internal/v1/audio-embeddings/01890a5d-ac96-774b-8cce-000000000001"
# 테스트 전용 토큰(96자 b64token). 실제 비밀이 아니다.
TOKEN = "test-only." + "c" * 86


class Runtime:
    def __init__(self, calls):
        self.calls = calls

    def __getattr__(self, name):
        self.calls.append(("model", name))
        raise AssertionError(f"model runtime used: {name}")


@pytest.fixture
def calls(monkeypatch):
    recorded = []

    def forbidden(name):
        def call(*args, **kwargs):
            recorded.append(name)
            raise AssertionError(f"{name} called")
        return call

    monkeypatch.setattr(candidate_search, "connect_database", forbidden("recommendation_db"))
    monkeypatch.setattr(audio_embeddings, "connect_database", forbidden("audio_db"))
    monkeypatch.setattr(audio_embeddings, "registration_service", forbidden("registration_service"))
    state = main_module.app.state
    monkeypatch.setattr(state, "model_runtime", Runtime(recorded), raising=False)
    monkeypatch.setattr(state, "http_settings",
                        HttpSettings(service_auth_enabled=True, service_token=TOKEN), raising=False)
    monkeypatch.setattr(state, "recommendation_settings", RecommendationSettings(), raising=False)
    return recorded


def test_both_business_routes_are_registered():
    # 설치된 FastAPI는 include한 router를 감싸 app.routes에 펼치지 않으므로 생성된 schema로 확인한다.
    paths = main_module.app.openapi()["paths"]
    assert set(paths[RECOMMEND]) == {"post"}
    assert set(paths["/internal/v1/audio-embeddings/{musicId}"]) == {"put", "get"}


def test_middleware_registered_once_in_order_with_recommendation_only_body_limit():
    middleware = main_module.app.user_middleware
    assert len(middleware) == 3
    # 마지막에 추가한 middleware가 목록 앞(가장 바깥)에 온다: 요청 ID → 인증 → 본문 크기.
    assert [m.cls for m in middleware] == [RequestIdMiddleware, ServiceAuthMiddleware, BodyLimitMiddleware]
    assert main_module.BODY_LIMITS == {RECOMMEND: 1024 * 1024}


@pytest.mark.parametrize("method,path,kwargs", [
    ("POST", RECOMMEND, {"json": {"canonicalText": "calm piano", "candidates": []}}),
    ("PUT", AUDIO, {"data": {"audioRevision": "1"}, "files": {"file": ("a.mp3", b"x" * 1024, "audio/mpeg")}}),
    ("GET", AUDIO + "?audioRevision=1", {}),
])
@pytest.mark.parametrize("authorization", [None, "Bearer wrong-token", "Basic " + TOKEN])
def test_both_routes_return_401_without_valid_token(calls, method, path, kwargs, authorization):
    headers = {} if authorization is None else {"Authorization": authorization}
    client = TestClient(main_module.app, raise_server_exceptions=False)
    response = client.request(method, path, headers=headers, **kwargs)
    assert response.status_code == 401, response.text
    body = response.json()
    assert (body["code"], body["retryable"]) == ("UNAUTHORIZED", False)
    assert body["requestId"] == response.headers["X-Request-Id"]
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert TOKEN not in response.text
    assert calls == []


@pytest.mark.parametrize("method,path", [("POST", RECOMMEND), ("PUT", AUDIO)])
def test_401_does_not_read_body_through_real_app(calls, method, path):
    received, sent = [], []

    async def receive():
        received.append(True)
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(),
             "headers": [(b"content-length", b"2")], "query_string": b"", "root_path": "",
             "scheme": "http", "server": ("t", 80), "client": ("c", 1),
             "http_version": "1.1", "asgi": {"version": "3.0"}}
    asyncio.run(main_module.app(scope, receive, send))
    assert sent[0]["status"] == 401
    assert received == []
    assert calls == []
