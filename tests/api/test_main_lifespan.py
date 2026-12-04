"""FastAPI lifespan과 ModelRuntime 연결 테스트. 실제 모델과 DB를 사용하지 않는다."""

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.api.routes import health
from app.inference.model_runtime import ModelRuntime, ModelState
from tests.helpers.model_runtime import (
    join_loader_threads,
    make_fake_wrapper,
    patch_identity_checks,
    wait_until,
)


FAST_RESPONSE_SECONDS = 1.0


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch):
    for name in (
        "AI_MODEL_PRELOAD",
        "AI_TORCH_NUM_THREADS",
        "AI_INFERENCE_LOCK_TIMEOUT_SECONDS",
        "AI_MODEL_LOAD_FAILURE_EXIT",
    ):
        monkeypatch.delenv(name, raising=False)
    patch_identity_checks(monkeypatch)
    monkeypatch.setattr(health, "check_database", lambda: "0.8.0")
    yield
    join_loader_threads()


@pytest.fixture
def fake_runtime(tmp_path, monkeypatch):
    """lifespan이 만드는 ModelRuntime에 fake 모델 로더만 주입한다."""
    wrapper, recorder = make_fake_wrapper(tmp_path)
    control = {"release": threading.Event(), "loads": 0, "runtimes": []}

    def loader():
        control["loads"] += 1
        control["release"].wait(10)
        return wrapper

    def factory(settings):
        runtime = ModelRuntime(
            settings,
            model_loader=loader,
            request_process_shutdown=lambda: pytest.fail("unexpected shutdown request"),
            exit_process=lambda code: pytest.fail("unexpected process exit"),
        )
        control["runtimes"].append(runtime)
        return runtime

    monkeypatch.setattr(main_module, "ModelRuntime", factory)
    control["recorder"] = recorder
    return control


def timed_get(client, path):
    started = time.monotonic()
    response = client.get(path)
    return response, time.monotonic() - started


def test_health_responds_during_load_and_while_inference_holds_guard(fake_runtime):
    with TestClient(main_module.app) as client:
        runtime = client.app.state.model_runtime
        assert runtime.state is ModelState.LOADING

        response, elapsed = timed_get(client, "/health/live")
        assert response.status_code == 200 and response.json() == {"status": "ok"}
        assert elapsed < FAST_RESPONSE_SECONDS

        fake_runtime["release"].set()
        assert wait_until(lambda: runtime.state is ModelState.READY)

        recorder = fake_runtime["recorder"]
        recorder.block = threading.Event()
        with ThreadPoolExecutor(max_workers=1) as pool:
            inference = pool.submit(runtime.text_generator().generate, "calm piano")
            try:
                assert recorder.entered.wait(5)
                assert runtime._inference_guard._lock.locked()

                live, live_elapsed = timed_get(client, "/health/live")
                ready, ready_elapsed = timed_get(client, "/health/ready")
            finally:
                recorder.block.set()
            inference.result(timeout=5)

        assert live_elapsed < FAST_RESPONSE_SECONDS
        assert ready_elapsed < FAST_RESPONSE_SECONDS
        assert live.status_code == 200 and live.json() == {"status": "ok"}
        assert ready.status_code == 200
        assert ready.json() == {"status": "ok", "database": "ok", "pgvector": "0.8.0"}

    assert runtime.state is ModelState.SHUTTING_DOWN
    assert fake_runtime["loads"] == 1


def test_shutdown_during_load_does_not_become_ready(fake_runtime):
    with TestClient(main_module.app) as client:
        runtime = client.app.state.model_runtime
        assert runtime.state is ModelState.LOADING
    fake_runtime["release"].set()
    join_loader_threads()
    assert runtime.state is ModelState.SHUTTING_DOWN


def test_preload_false_stays_not_started_with_warning(fake_runtime, monkeypatch, caplog):
    monkeypatch.setenv("AI_MODEL_PRELOAD", "false")
    with caplog.at_level(logging.WARNING, logger="app.main"):
        with TestClient(main_module.app) as client:
            runtime = client.app.state.model_runtime
            assert runtime.state is ModelState.NOT_STARTED
            response = client.get("/health/ready")
            assert response.status_code == 200
    assert fake_runtime["loads"] == 0
    assert "AI_MODEL_PRELOAD=false" in caplog.text


def test_invalid_setting_rejects_startup(fake_runtime, monkeypatch):
    monkeypatch.setenv("AI_TORCH_NUM_THREADS", "0")
    with pytest.raises(ValueError, match="AI_TORCH_NUM_THREADS"):
        with TestClient(main_module.app):
            pass
    assert fake_runtime["runtimes"] == []
