"""업무 엔드포인트가 공유하는 FastAPI 의존성."""

from fastapi import Request

from app.inference.model_runtime import ModelRuntime


def get_model_runtime(request: Request) -> ModelRuntime:
    """lifespan이 만든 프로세스당 ModelRuntime 1개를 돌려준다. 새로 만들지 않는다."""
    return request.app.state.model_runtime
