"""공통 오류 본문·ApiError 인자·의존성 테스트. HTTP 동작은 test_http_common.py에 있다."""

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.dependencies import get_model_runtime
from app.api.errors import ApiError
from app.api.schemas.errors import ErrorResponse

# 테스트 전용 값이다. 확정된 오류 code가 아니다.
TEST_CODE = "TEST_ONLY_CODE"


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
        {"retry_after": 1},
        {"extra": {"code": "X"}},
        {"extra": {"reason": "X"}},
        {"reason": ""},
        {"reason": 1},
        {"extra": ["x"]},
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


def test_get_model_runtime_returns_lifespan_runtime():
    app = FastAPI()
    runtime = object()
    app.state.model_runtime = runtime

    @app.get("/runtime")
    def read_runtime(value=Depends(get_model_runtime)):
        return {"same": value is runtime}

    assert TestClient(app).get("/runtime").json() == {"same": True}
