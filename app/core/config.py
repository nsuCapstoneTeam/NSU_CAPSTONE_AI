import math
import os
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
