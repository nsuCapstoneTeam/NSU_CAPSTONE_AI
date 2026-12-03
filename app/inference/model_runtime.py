"""프로세스당 MSCLAP 모델 1개를 소유하고 Text·Audio 추론을 하나의 guard로 직렬화한다.

ADR-0011과 docs/guides/MODEL_RUNTIME.md에 설계와 사용 규칙을 기록한다.
runtime API는 모두 동기 함수이므로 async 엔드포인트에서 직접 호출하지 않는다.
"""

from __future__ import annotations

import enum
import logging
import os
import random
import signal
import sys
import threading
from contextlib import contextmanager
from typing import Any, Callable

from app.embedding.audio_embedding import AudioEmbeddingGenerator
from app.embedding.text_embedding import (
    TextEmbeddingError,
    TextEmbeddingGenerator,
    load_pinned_msclap_model,
)


logger = logging.getLogger(__name__)

FAILURE_EXIT_CODE = 1
# 정상 종료(uvicorn graceful shutdown)가 이 시간 안에 끝나지 않으면 강제 종료한다.
FAILURE_EXIT_GRACE_SECONDS = 10.0


class ModelState(str, enum.Enum):
    NOT_STARTED = "NOT_STARTED"
    LOADING = "LOADING"
    READY = "READY"
    FAILED = "FAILED"
    SHUTTING_DOWN = "SHUTTING_DOWN"


class ModelNotReady(RuntimeError):
    """모델이 READY가 아니어서 추론을 시작할 수 없다. 대기하지 않고 즉시 발생한다."""


class InferenceBusy(RuntimeError):
    """설정된 대기 상한 안에 추론 guard를 얻지 못했다."""


class RegistrationBusy(RuntimeError):
    """다른 등록이 진행 중이어서 등록 slot을 얻지 못했다."""


class InferenceGuardReentry(RuntimeError):
    """같은 스레드가 이미 잡은 추론 guard를 다시 잡으려 했다(Deadlock 방지용 내부 오류)."""


class InferenceGuard:
    """Text·Audio가 공유하는 비재진입 추론 lock이다.

    이미 시작된 torch 호출은 취소할 수 없으므로 대기 상한은 guard를 얻기 전 대기에만 적용된다.
    """

    def __init__(self, *, timeout_seconds: float | None, is_ready: Callable[[], bool]):
        self._lock = threading.Lock()
        self._owner: int | None = None
        self._timeout_seconds = timeout_seconds
        self._is_ready = is_ready

    def __enter__(self):
        if not self._is_ready():
            raise ModelNotReady("model is not ready")
        current = threading.get_ident()
        if self._owner == current:
            raise InferenceGuardReentry("inference guard is already held by this thread")
        if self._timeout_seconds is None:
            acquired = self._lock.acquire()
        else:
            acquired = self._lock.acquire(timeout=self._timeout_seconds)
        if not acquired:
            raise InferenceBusy("inference guard wait limit exceeded")
        if not self._is_ready():
            # 기다리는 동안 shutdown이 시작됐으면 새 추론을 시작하지 않는다.
            self._lock.release()
            raise ModelNotReady("model is not ready")
        self._owner = current
        return self

    def __exit__(self, exc_type, exc, traceback):
        self._owner = None
        self._lock.release()
        return False


def _flush_logs():
    for handler in logging.getLogger().handlers:
        try:
            handler.flush()
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:
            pass


def _exit_process(code: int):
    """정상 종료 경로를 거친 뒤 non-zero 종료 코드를 보장하기 위한 마지막 단계다."""
    _flush_logs()
    os._exit(code)


def _describe_failure(error: BaseException) -> str:
    # 경로·비밀값이 섞일 수 있는 임의 예외 메시지는 남기지 않는다.
    if isinstance(error, TextEmbeddingError):
        return f"{type(error).__name__}: {error}"
    return type(error).__name__


class ModelRuntime:
    """MSCLAP 모델 1개의 생명주기와 추론 guard, 등록 slot을 소유한다."""

    def __init__(
        self,
        settings,
        *,
        model_loader: Callable[[], Any] = load_pinned_msclap_model,
        text_generator_factory: Callable[..., Any] = TextEmbeddingGenerator,
        audio_generator_factory: Callable[..., Any] = AudioEmbeddingGenerator,
        request_process_shutdown: Callable[[], None] | None = None,
        exit_process: Callable[[int], None] = _exit_process,
    ):
        self._settings = settings
        self._model_loader = model_loader
        self._text_generator_factory = text_generator_factory
        self._audio_generator_factory = audio_generator_factory
        self._exit_process = exit_process
        self._request_process_shutdown = (
            request_process_shutdown
            if request_process_shutdown is not None
            else self._request_graceful_process_shutdown
        )
        self._state_lock = threading.Lock()
        self._state = ModelState.NOT_STARTED
        self._text_generator = None
        self._audio_generator = None
        self._failure_exit_requested = False
        self._inference_guard = InferenceGuard(
            timeout_seconds=settings.inference_lock_timeout_seconds,
            is_ready=lambda: self._state is ModelState.READY,
        )
        self._registration_slot = threading.BoundedSemaphore(1)

    @property
    def state(self) -> ModelState:
        return self._state

    def start(self) -> None:
        """NOT_STARTED일 때만 로더 스레드 1개를 시작한다. 그 밖의 상태에서는 아무것도 하지 않는다."""
        with self._state_lock:
            if self._state is not ModelState.NOT_STARTED:
                return
            self._state = ModelState.LOADING
            loader = threading.Thread(target=self._load, name="msclap-model-loader", daemon=True)
        loader.start()

    def shutdown(self) -> None:
        """상태만 SHUTTING_DOWN으로 바꾸고 반환한다. 진행 중 추론은 끝까지 실행된다."""
        with self._state_lock:
            self._state = ModelState.SHUTTING_DOWN
            self._text_generator = None
            self._audio_generator = None
            failure_exit_requested = self._failure_exit_requested
        if failure_exit_requested:
            # uvicorn graceful shutdown의 마지막 단계(lifespan 종료)에서 non-zero 종료 코드를 보장한다.
            logger.error("Exiting after unrecoverable MSCLAP model load failure.")
            self._exit_process(FAILURE_EXIT_CODE)

    def text_generator(self):
        with self._state_lock:
            if self._state is not ModelState.READY:
                raise ModelNotReady("model is not ready")
            return self._text_generator

    def audio_generator(self):
        with self._state_lock:
            if self._state is not ModelState.READY:
                raise ModelNotReady("model is not ready")
            return self._audio_generator

    @contextmanager
    def registration_slot(self):
        """동시 등록 1건을 즉시 판정한다. 획득 순서는 slot → 추론 guard로만 한다."""
        if not self._registration_slot.acquire(blocking=False):
            raise RegistrationBusy("another registration is in progress")
        try:
            yield
        finally:
            self._registration_slot.release()

    def _load(self) -> None:
        try:
            import torch

            if self._settings.torch_num_threads is not None:
                torch.set_num_threads(self._settings.torch_num_threads)
            python_random_state = random.getstate()
            try:
                # Audio 기본 로드 경로와 같이 로드가 전역 RNG 상태를 바꾸지 않게 한다.
                with torch.random.fork_rng(devices=[]):
                    wrapper = self._model_loader()
                    text_generator = self._text_generator_factory(
                        model=wrapper, inference_guard=self._inference_guard
                    )
                    audio_generator = self._audio_generator_factory(
                        model=wrapper.model, inference_guard=self._inference_guard
                    )
            finally:
                random.setstate(python_random_state)
        except Exception as error:
            self._handle_load_failure(error)
            return

        with self._state_lock:
            if self._state is not ModelState.LOADING:
                # 로드 중 shutdown이 시작됐으면 READY로 바꾸지 않고 참조를 버린다.
                logger.info("Discarding MSCLAP model loaded after shutdown started.")
                return
            self._text_generator = text_generator
            self._audio_generator = audio_generator
            self._state = ModelState.READY
        logger.info("MSCLAP model runtime is ready.")

    def _handle_load_failure(self, error: Exception) -> None:
        with self._state_lock:
            if self._state is not ModelState.LOADING:
                logger.info("MSCLAP model load ended during shutdown: %s", _describe_failure(error))
                return
            self._state = ModelState.FAILED
            exit_on_failure = self._settings.load_failure_exit
            self._failure_exit_requested = exit_on_failure
        logger.error("MSCLAP model load failed: %s", _describe_failure(error))
        if not exit_on_failure:
            logger.warning("AI_MODEL_LOAD_FAILURE_EXIT=false: keeping the process alive in FAILED state.")
            _flush_logs()
            return
        logger.error("Requesting graceful process shutdown after model load failure.")
        _flush_logs()
        self._request_process_shutdown()

    def _request_graceful_process_shutdown(self) -> None:
        """uvicorn이 처리하는 SIGTERM으로 graceful shutdown을 유도하고 제한 시간 뒤 강제 종료한다."""
        watchdog = threading.Timer(
            FAILURE_EXIT_GRACE_SECONDS, self._exit_process, args=(FAILURE_EXIT_CODE,)
        )
        watchdog.daemon = True
        watchdog.start()
        os.kill(os.getpid(), signal.SIGTERM)
