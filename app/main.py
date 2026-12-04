import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes.health import router as health_router
from app.core.config import ModelRuntimeSettings
from app.inference.model_runtime import ModelRuntime


logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 잘못된 설정은 여기서 예외가 되어 서버 시작을 거부한다.
    settings = ModelRuntimeSettings.from_environment()
    runtime = ModelRuntime(settings)
    app.state.model_runtime = runtime
    if settings.preload:
        # 로드는 백그라운드 스레드에서 진행되므로 Health는 로드 중에도 바로 응답한다.
        runtime.start()
    else:
        logger.warning(
            "AI_MODEL_PRELOAD=false: MSCLAP model is not loaded and the runtime stays NOT_STARTED. "
            "Do not use this setting in operation; /health/ready does not report model readiness."
        )
    try:
        yield
    finally:
        runtime.shutdown()


app = FastAPI(title="NSU AI Server", lifespan=lifespan)

app.include_router(health_router)
