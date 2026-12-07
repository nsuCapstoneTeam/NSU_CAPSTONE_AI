import math
import os
import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class DatabaseSettings:
    host: str
    port: int
    name: str
    user: str
    # 설정 객체가 로그에 출력되더라도 DB 비밀번호는 노출하지 않는다.
    password: str = field(repr=False)
    connect_timeout: int

    @classmethod
    def from_environment(cls):
        """비밀번호 기본값을 두지 않고 잘못된 접속 설정을 연결 전에 거부한다."""
        password = os.environ["DB_PASSWORD"]
        host = os.environ["DB_HOST"]
        port = int(os.environ.get("DB_PORT", "5432"))
        timeout = int(os.environ.get("DB_CONNECT_TIMEOUT", "3"))

        if not password:
            raise ValueError("DB_PASSWORD가 비어 있습니다.")

        if not host.strip():
            raise ValueError("DB_HOST가 비어 있습니다.")

        if not 1 <= port <= 65535:
            raise ValueError("DB_PORT는 1~65535 사이여야 합니다.")

        if timeout < 1:
            raise ValueError("DB_CONNECT_TIMEOUT은 1 이상이어야 합니다.")

        return cls(
            host=host,
            port=port,
            name=os.environ.get("DB_NAME", "capstone_db"),
            user=os.environ.get("DB_USER", "capstone"),
            password=password,
            connect_timeout=timeout,
        )


def _boolean_environment(name, default):
    value = os.environ.get(name)
    if value is None:
        return default
    normalized = value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise ValueError(f"{name}는 true 또는 false여야 합니다.")


@dataclass(frozen=True)
class ModelRuntimeSettings:
    """프로세스당 MSCLAP 모델 1개를 소유하는 ModelRuntime 설정이다."""

    preload: bool = True
    # None이면 torch.set_num_threads를 호출하지 않아 torch 기본값을 그대로 쓴다.
    torch_num_threads: int | None = None
    # None이면 추론 guard를 무제한으로 기다린다.
    inference_lock_timeout_seconds: float | None = None
    load_failure_exit: bool = True

    @classmethod
    def from_environment(cls):
        """설정되지 않은 값은 기본값을 쓰고, 잘못된 값은 모델 로드 전에 거부한다."""
        threads = os.environ.get("AI_TORCH_NUM_THREADS")
        if threads is not None:
            try:
                threads = int(threads.strip())
            except ValueError:
                raise ValueError("AI_TORCH_NUM_THREADS는 1 이상의 정수여야 합니다.") from None
            if threads < 1:
                raise ValueError("AI_TORCH_NUM_THREADS는 1 이상의 정수여야 합니다.")

        timeout = os.environ.get("AI_INFERENCE_LOCK_TIMEOUT_SECONDS")
        if timeout is not None:
            try:
                timeout = float(timeout.strip())
            except ValueError:
                raise ValueError("AI_INFERENCE_LOCK_TIMEOUT_SECONDS는 0보다 큰 유한한 숫자여야 합니다.") from None
            if not math.isfinite(timeout) or timeout <= 0:
                raise ValueError("AI_INFERENCE_LOCK_TIMEOUT_SECONDS는 0보다 큰 유한한 숫자여야 합니다.")

        return cls(
            preload=_boolean_environment("AI_MODEL_PRELOAD", True),
            torch_num_threads=threads,
            inference_lock_timeout_seconds=timeout,
            load_failure_exit=_boolean_environment("AI_MODEL_LOAD_FAILURE_EXIT", True),
        )


# 023(Proposed) 서비스 토큰: RFC 6750 b64token 문자, 96~512자.
_SERVICE_TOKEN = re.compile(r"[A-Za-z0-9._~+/-]+=*")
_SERVICE_TOKEN_LENGTH = (96, 512)


@dataclass(frozen=True)
class HttpSettings:
    """업무 HTTP API 공통 설정. 잘못된 값은 서버 시작을 거부한다(조용히 끄지 않는다)."""

    service_auth_enabled: bool = False
    # 토큰은 repr·로그·응답에 나오지 않게 한다.
    service_token: str | None = field(default=None, repr=False)
    # 본문 크기 제한(017 후속, 미Accepted)은 외부 활성화를 기본으로 끈다.
    request_body_limit_enabled: bool = False
    # 시연용 임시값이며 계약값이 아니다. 측정 후 조정한다(429·503 Retry-After).
    retry_after_seconds: int = 1

    def __post_init__(self):
        if self.service_auth_enabled:
            token = self.service_token
            if (not isinstance(token, str)
                    or not _SERVICE_TOKEN_LENGTH[0] <= len(token) <= _SERVICE_TOKEN_LENGTH[1]
                    or not _SERVICE_TOKEN.fullmatch(token)):
                # 값 자체는 메시지에 넣지 않는다.
                raise ValueError("AI_SERVICE_TOKEN은 96~512자 b64token이어야 합니다.")
        if type(self.retry_after_seconds) is not int or self.retry_after_seconds < 1:
            raise ValueError("AI_RETRY_AFTER_SECONDS는 1 이상의 정수여야 합니다.")

    @classmethod
    def from_environment(cls):
        retry_after = os.environ.get("AI_RETRY_AFTER_SECONDS")
        if retry_after is None:
            retry_after = 1
        else:
            try:
                retry_after = int(retry_after.strip())
            except ValueError:
                raise ValueError("AI_RETRY_AFTER_SECONDS는 1 이상의 정수여야 합니다.") from None
        return cls(
            service_auth_enabled=_boolean_environment("AI_SERVICE_AUTH_ENABLED", False),
            service_token=os.environ.get("AI_SERVICE_TOKEN") or None,
            request_body_limit_enabled=_boolean_environment("AI_REQUEST_BODY_LIMIT_ENABLED", False),
            retry_after_seconds=retry_after,
        )


@dataclass(frozen=True)
class RecommendationSettings:
    """추천 검색 설정. 후보 상한은 시연 설정값이며 검증된 운영 한계가 아니다(Slack 합의 12-07)."""

    max_candidates: int = 5000

    def __post_init__(self):
        if type(self.max_candidates) is not int or self.max_candidates < 1:
            raise ValueError("AI_RECOMMENDATION_MAX_CANDIDATES는 1 이상의 정수여야 합니다.")

    @classmethod
    def from_environment(cls):
        value = os.environ.get("AI_RECOMMENDATION_MAX_CANDIDATES")
        if value is None:
            return cls()
        try:
            return cls(max_candidates=int(value.strip()))
        except ValueError:
            raise ValueError("AI_RECOMMENDATION_MAX_CANDIDATES는 1 이상의 정수여야 합니다.") from None
