"""업무 엔드포인트가 공유하는 FastAPI 의존성."""

from collections.abc import Iterator

from fastapi import Request

from app.core.database import connect_database
from app.inference.model_runtime import ModelRuntime


def get_model_runtime(request: Request) -> ModelRuntime:
    """lifespan이 만든 프로세스당 ModelRuntime 1개를 돌려준다. 새로 만들지 않는다."""
    return request.app.state.model_runtime


def get_database_connection() -> Iterator:
    """요청 하나에 DB 연결 하나를 열고 요청이 끝나면 닫는다."""
    with connect_database() as connection:
        yield connection
