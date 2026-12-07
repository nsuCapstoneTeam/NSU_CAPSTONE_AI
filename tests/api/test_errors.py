"""W0 공통 오류 본문·handler·의존성 테스트. 실제 모델과 DB를 사용하지 않는다."""

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient
from pydantic import ValidationError

import app.api.dependencies as dependencies
import app.api.errors as errors
from app.api.dependencies import get_database_connection, get_model_runtime
from app.api.errors import ApiError, RequestIdUnavailable, register_error_handlers
from app.api.schemas.errors import ErrorResponse

# 테스트 전용 값이다. 확정된 오류 code가 아니다.
TEST_CODE = "TEST_ONLY_CODE"


def _app(request_id=None):
    app = FastAPI()
    register_error_handlers(app)

    if request_id is not None:
        @app.middleware("http")
        async def set_request_id(request: Request, call_next):
            request.state.request_id = request_id
            return await call_next(request)

    @app.get("/fail")
    def fail():
        raise ApiError(status_code=503, code=TEST_CODE, message="diagnostic", retryable=True)

    return app


def test_api_error_renders_common_error_body():
    response = TestClient(_app(request_id="req-1")).get("/fail")

    assert response.status_code == 503
    assert response.json() == {
        "code": TEST_CODE,
        "message": "diagnostic",
        "retryable": True,
        "requestId": "req-1",
    }


def test_missing_request_id_does_not_produce_error_body():
    # requestId 출처는 BLOCKED이므로 header 값을 쓰거나 값을 만들지 않는다.
    client = TestClient(_app(), raise_server_exceptions=False)
    response = client.get("/fail", headers={"X-Request-Id": "from-header"})

    assert response.status_code == 500
    assert "from-header" not in response.text
    with pytest.raises(RequestIdUnavailable):
        TestClient(_app()).get("/fail")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"status_code": 200},
        {"status_code": 600},
        {"status_code": "503"},
        {"status_code": True},
        {"code": ""},
        {"code": "  "},
        {"code": None},
        {"message": None},
        {"retryable": 1},
        {"retryable": None},
    ],
)
def test_api_error_rejects_invalid_arguments(kwargs):
    values = {"status_code": 503, "code": TEST_CODE, "message": "m", "retryable": False}
    values.update(kwargs)
    with pytest.raises(ValueError):
        ApiError(**values)


def test_error_response_requires_every_field_with_strict_types():
    valid = {"code": "c", "message": "m", "retryable": False, "requestId": "r"}
    assert ErrorResponse(**valid).model_dump() == valid
    for key in valid:
        with pytest.raises(ValidationError):
            ErrorResponse(**{k: v for k, v in valid.items() if k != key})
    with pytest.raises(ValidationError):
        ErrorResponse(**{**valid, "retryable": "false"})
    with pytest.raises(ValidationError):
        ErrorResponse(**{**valid, "extra": 1})


def test_error_module_defines_no_error_code_or_status_mapping():
    # 010 code 목록과 status 분류는 미정이므로 상수·매핑을 두지 않는다.
    names = [name for name in vars(errors) if name.isupper()]
    assert names == []
    app = FastAPI()
    before = set(app.exception_handlers)
    register_error_handlers(app)
    assert set(app.exception_handlers) - before == {ApiError}


def test_get_model_runtime_returns_lifespan_runtime():
    app = FastAPI()
    runtime = object()
    app.state.model_runtime = runtime

    @app.get("/runtime")
    def read_runtime(value=Depends(get_model_runtime)):
        return {"same": value is runtime}

    assert TestClient(app).get("/runtime").json() == {"same": True}


def test_get_database_connection_closes_after_request(monkeypatch):
    events = []

    class FakeConnection:
        def __enter__(self):
            events.append("open")
            return self

        def __exit__(self, *args):
            events.append("close")
            return False

    monkeypatch.setattr(dependencies, "connect_database", FakeConnection)
    app = FastAPI()

    @app.get("/db")
    def read_db(connection=Depends(get_database_connection)):
        events.append("use")
        return {"ok": isinstance(connection, FakeConnection)}

    assert TestClient(app).get("/db").json() == {"ok": True}
    assert events == ["open", "use", "close"]
