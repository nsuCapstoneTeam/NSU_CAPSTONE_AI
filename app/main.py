import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.auth import ServiceAuthMiddleware
from app.api.body_limit import BodyLimitMiddleware
from app.api.errors import register_error_handlers
from app.api.request_id import RequestIdMiddleware
from app.api.routes.audio_embeddings import router as audio_embeddings_router
from app.api.routes.health import router as health_router
from app.api.routes.recommendations import router as recommendations_router
from app.core.config import HttpSettings, ModelRuntimeSettings, RecommendationSettings
from app.inference.model_runtime import ModelRuntime


logger = logging.getLogger(__name__)

# 경로별 요청 본문 한도(byte). AI_REQUEST_BODY_LIMIT_ENABLED=true일 때만 적용한다.
BODY_LIMITS = {
    # 017 후속(미Accepted) 1MiB. 외부 활성화는 기본 꺼짐.
    "/internal/v1/recommendations/search": 1024 * 1024,
}


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 잘못된 설정은 여기서 예외가 되어 서버 시작을 거부한다.
    app.state.http_settings = HttpSettings.from_environment()
    app.state.recommendation_settings = RecommendationSettings.from_environment()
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

register_error_handlers(app)
# 나중에 추가한 middleware가 바깥에서 먼저 실행된다: 요청 ID → 인증 → 본문 크기 → router·schema.
app.add_middleware(BodyLimitMiddleware, limits=BODY_LIMITS)
app.add_middleware(ServiceAuthMiddleware)
app.add_middleware(RequestIdMiddleware)

app.include_router(health_router)
app.include_router(recommendations_router)
app.include_router(audio_embeddings_router)
