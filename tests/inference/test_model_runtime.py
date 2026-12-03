"""ModelRuntime 생명주기·추론 guard·등록 slot 테스트. fake 모델만 사용한다."""

import gc
import logging
import random
import threading
import time
import wave
import weakref
from concurrent.futures import ThreadPoolExecutor

import pytest
import torch

from app.embedding.audio_embedding import TARGET_SAMPLE_RATE
from app.embedding.text_embedding import TextEmbeddingError
from app.inference.model_runtime import (
    FAILURE_EXIT_CODE,
    InferenceBusy,
    InferenceGuardReentry,
    ModelNotReady,
    ModelRuntime,
    ModelState,
    RegistrationBusy,
)
from tests.helpers.model_runtime import (
    ModelCallRecorder,
    join_loader_threads,
    make_fake_wrapper,
    patch_identity_checks,
    runtime_settings,
    wait_until,
)


@pytest.fixture(autouse=True)
def fake_identity(monkeypatch):
    patch_identity_checks(monkeypatch)
    yield
    join_loader_threads()


@pytest.fixture(scope="module")
def highlight_wav(tmp_path_factory):
    path = tmp_path_factory.mktemp("audio") / "highlight.wav"
    frames = 56 * TARGET_SAMPLE_RATE
    with wave.open(str(path), "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(TARGET_SAMPLE_RATE)
        output.writeframes((1000).to_bytes(2, "little", signed=True) * frames)
    return path


def run_with_timeout(function, timeout=5.0):
    """Deadlock이 생겨도 테스트가 멈추지 않도록 별도 스레드에서 실행한다."""
    outcome = {}

    def target():
        try:
            outcome["value"] = function()
        except BaseException as error:  # noqa: BLE001 - 테스트에서 예외를 그대로 전달한다.
            outcome["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    assert not thread.is_alive(), "call did not finish in time (possible deadlock)"
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def ready_runtime(tmp_path, recorder=None, **settings):
    wrapper, recorder = make_fake_wrapper(tmp_path, recorder)
    runtime = ModelRuntime(
        runtime_settings(**settings),
        model_loader=lambda: wrapper,
        request_process_shutdown=lambda: pytest.fail("unexpected shutdown request"),
        exit_process=lambda code: pytest.fail("unexpected process exit"),
    )
    runtime.start()
    assert wait_until(lambda: runtime.state is ModelState.READY)
    return runtime, recorder


def test_concurrent_and_repeated_start_load_model_once(tmp_path):
    wrapper, _ = make_fake_wrapper(tmp_path)
    calls = []
    release = threading.Event()

    def loader():
        calls.append(threading.get_ident())
        release.wait(5)
        return wrapper

    runtime = ModelRuntime(runtime_settings(), model_loader=loader)
    barrier = threading.Barrier(8)

    def start():
        barrier.wait()
        runtime.start()

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda _: start(), range(8)))
    assert runtime.state is ModelState.LOADING
    release.set()
    assert wait_until(lambda: runtime.state is ModelState.READY)
    runtime.start()
    runtime.start()
    join_loader_threads()
    assert len(calls) == 1


def test_requests_before_start_fail_immediately(tmp_path):
    runtime = ModelRuntime(runtime_settings(), model_loader=lambda: pytest.fail("must not load"))
    assert runtime.state is ModelState.NOT_STARTED
    with pytest.raises(ModelNotReady):
        runtime.text_generator()
    with pytest.raises(ModelNotReady):
        runtime.audio_generator()


def test_shutdown_during_load_discards_model(tmp_path):
    release = threading.Event()
    started = threading.Event()
    references = []

    def loader():
        wrapper, _ = make_fake_wrapper(tmp_path)
        references.append(weakref.ref(wrapper))
        started.set()
        release.wait(5)
        return wrapper

    runtime = ModelRuntime(runtime_settings(), model_loader=loader)
    runtime.start()
    assert started.wait(5)
    runtime.shutdown()
    assert runtime.state is ModelState.SHUTTING_DOWN
    release.set()
    join_loader_threads()

    assert runtime.state is ModelState.SHUTTING_DOWN
    with pytest.raises(ModelNotReady):
        runtime.text_generator()
    runtime.start()
    assert runtime.state is ModelState.SHUTTING_DOWN
    gc.collect()
    assert references[0]() is None


def test_load_failure_without_exit_keeps_failed_and_rejects_without_waiting(tmp_path, caplog):
    shutdown_requests = []
    exits = []
    runtime = ModelRuntime(
        runtime_settings(load_failure_exit=False),
        model_loader=lambda: (_ for _ in ()).throw(OSError("/secret/cache/path missing")),
        request_process_shutdown=lambda: shutdown_requests.append(True),
        exit_process=exits.append,
    )
    with caplog.at_level(logging.INFO, logger="app.inference.model_runtime"):
        runtime.start()
        assert wait_until(lambda: runtime.state is ModelState.FAILED)
        join_loader_threads()

    assert "MSCLAP model load failed: OSError" in caplog.text
    assert "/secret/cache/path" not in caplog.text
    assert shutdown_requests == [] and exits == []

    # guard lock이 다른 곳에 잡혀 있어도 FAILED에서는 기다리지 않고 바로 거부한다.
    guard = runtime._inference_guard
    assert guard._lock.acquire(blocking=False)
    try:
        started = time.monotonic()
        with pytest.raises(ModelNotReady):
            run_with_timeout(runtime.text_generator, timeout=1)
        with pytest.raises(ModelNotReady):
            run_with_timeout(guard.__enter__, timeout=1)
        assert time.monotonic() - started < 1
    finally:
        guard._lock.release()

    runtime.start()
    join_loader_threads()
    assert runtime.state is ModelState.FAILED
    runtime.shutdown()
    assert exits == []


def test_load_failure_with_exit_requests_graceful_shutdown_then_nonzero_exit(tmp_path, caplog):
    events = []
    runtime = ModelRuntime(
        runtime_settings(load_failure_exit=True),
        model_loader=lambda: (_ for _ in ()).throw(TextEmbeddingError("pinned GPT-2 snapshot is unavailable")),
        request_process_shutdown=lambda: events.append("shutdown_requested"),
        exit_process=lambda code: events.append(("exit", code)),
    )
    with caplog.at_level(logging.ERROR, logger="app.inference.model_runtime"):
        runtime.start()
        assert wait_until(lambda: events == ["shutdown_requested"])
        join_loader_threads()
        assert runtime.state is ModelState.FAILED
        assert "pinned GPT-2 snapshot is unavailable" in caplog.text

        # uvicorn graceful shutdown이 lifespan 종료에서 shutdown()을 부르면 non-zero로 끝낸다.
        runtime.shutdown()
    assert events == ["shutdown_requested", ("exit", FAILURE_EXIT_CODE)]
    assert FAILURE_EXIT_CODE != 0


def test_default_shutdown_request_sends_sigterm_and_arms_watchdog(monkeypatch):
    import app.inference.model_runtime as module

    signals = []
    timers = []

    class FakeTimer:
        def __init__(self, interval, function, args):
            timers.append((interval, function, args))
            self.daemon = False

        def start(self):
            timers.append("started")

    monkeypatch.setattr(module.threading, "Timer", FakeTimer)
    monkeypatch.setattr(module.os, "kill", lambda pid, sig: signals.append((pid, sig)))
    exit_process = lambda code: None
    runtime = ModelRuntime(runtime_settings(), exit_process=exit_process)
    runtime._request_graceful_process_shutdown()

    assert signals == [(module.os.getpid(), module.signal.SIGTERM)]
    assert timers[0] == (module.FAILURE_EXIT_GRACE_SECONDS, exit_process, (FAILURE_EXIT_CODE,))
    assert timers[1] == "started"


def test_text_and_audio_calls_never_overlap(tmp_path, highlight_wav):
    recorder = ModelCallRecorder(delay=0.01)
    runtime, recorder = ready_runtime(tmp_path, recorder)
    text = runtime.text_generator()
    audio = runtime.audio_generator()

    jobs = [lambda: text.generate("calm piano")] * 6 + [lambda: audio.generate(highlight_wav)] * 3
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        results = [future.result(timeout=30) for future in [pool.submit(job) for job in jobs]]

    assert len(results) == 9
    assert recorder.calls.count("text") == 6
    assert recorder.calls.count("tokenizer") == 6
    assert recorder.calls.count("audio") == 3
    assert recorder.max_active == 1
    assert not runtime._inference_guard._lock.locked()


def test_runtime_injects_one_model_into_both_generators(tmp_path, highlight_wav):
    runtime, _ = ready_runtime(tmp_path)
    text = runtime.text_generator()
    audio = runtime.audio_generator()
    result = audio.generate(highlight_wav)
    profile = audio.generation_profile(highlight_wav)
    assert result.metadata["checkpoint_sha256"] == profile["checkpoint_sha256"]
    assert text.generate("calm piano").metadata["checkpoint_sha256"] == profile["checkpoint_sha256"]


def test_same_thread_reacquire_fails_without_deadlock(tmp_path):
    runtime, _ = ready_runtime(tmp_path)
    text = runtime.text_generator()

    def nested():
        with runtime._inference_guard:
            return text.generate("calm piano")

    with pytest.raises(InferenceGuardReentry):
        run_with_timeout(nested, timeout=2)
    assert not runtime._inference_guard._lock.locked()
    assert text.generate("calm piano").vector.shape == (1, 3)


def test_model_exception_releases_guard(tmp_path):
    runtime, recorder = ready_runtime(tmp_path)
    text = runtime.text_generator()
    recorder.fail_next_text = RuntimeError("model failure")
    with pytest.raises(TextEmbeddingError):
        text.generate("calm piano")
    assert not runtime._inference_guard._lock.locked()
    assert text.generate("calm piano").vector.shape == (1, 3)


def test_wait_limit_raises_inference_busy_and_recovers(tmp_path):
    runtime, recorder = ready_runtime(tmp_path, inference_lock_timeout_seconds=0.05)
    text = runtime.text_generator()
    recorder.block = threading.Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        holder = pool.submit(text.generate, "first")
        assert recorder.entered.wait(5)
        started = time.monotonic()
        with pytest.raises(InferenceBusy):
            run_with_timeout(lambda: text.generate("second"), timeout=2)
        assert time.monotonic() - started < 2
        recorder.block.set()
        holder.result(timeout=5)
    recorder.block = None
    assert not runtime._inference_guard._lock.locked()
    assert text.generate("third").vector.shape == (1, 3)


class AcquireCountingLock:
    """guard lock 획득 시도 횟수를 세어 다른 스레드가 lock 대기에 들어갔는지 확인한다."""

    def __init__(self):
        self._lock = threading.Lock()
        self._count_lock = threading.Lock()
        self.attempts = 0

    def acquire(self, *args, **kwargs):
        with self._count_lock:
            self.attempts += 1
        return self._lock.acquire(*args, **kwargs)

    def release(self):
        self._lock.release()

    def locked(self):
        return self._lock.locked()


def test_waiting_request_is_rejected_when_shutdown_starts(tmp_path):
    runtime, recorder = ready_runtime(tmp_path)
    counting_lock = AcquireCountingLock()
    runtime._inference_guard._lock = counting_lock
    text = runtime.text_generator()
    recorder.block = threading.Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        running = pool.submit(text.generate, "running")
        try:
            assert recorder.entered.wait(5)
            waiting = pool.submit(text.generate, "waiting")
            # 두 번째 요청이 실제로 guard 대기에 들어간 뒤에 shutdown한다.
            assert wait_until(lambda: counting_lock.attempts == 2)
            runtime.shutdown()
        finally:
            recorder.block.set()
        # 이미 시작된 추론은 끝까지 실행되고, 대기 중이던 요청은 새로 시작하지 않는다.
        assert running.result(timeout=5).vector.shape == (1, 3)
        with pytest.raises(ModelNotReady):
            waiting.result(timeout=5)
    assert not runtime._inference_guard._lock.locked()


def test_registration_slot_allows_one_and_recovers(tmp_path):
    runtime, _ = ready_runtime(tmp_path)
    with runtime.registration_slot():
        with pytest.raises(RegistrationBusy):
            with runtime.registration_slot():
                pass
    with pytest.raises(ValueError):
        with runtime.registration_slot():
            raise ValueError("registration failed")
    with runtime.registration_slot():
        pass


def test_concurrent_registrations_admit_only_one(tmp_path):
    runtime, _ = ready_runtime(tmp_path)
    barrier = threading.Barrier(6)
    inside = threading.Event()
    release = threading.Event()

    def register():
        barrier.wait()
        try:
            with runtime.registration_slot():
                inside.set()
                release.wait(5)
                return "registered"
        except RegistrationBusy:
            return "busy"

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(register) for _ in range(6)]
        try:
            assert inside.wait(5)
            # 첫 등록이 slot을 쥔 동안 나머지 5개가 모두 판정을 끝낸 뒤에만 slot을 반환한다.
            assert wait_until(lambda: sum(future.done() for future in futures) == 5)
            busy_results = [future.result() for future in futures if future.done()]
        finally:
            release.set()
        results = [future.result(timeout=5) for future in futures]

    assert busy_results == ["busy"] * 5
    assert results.count("registered") == 1
    assert results.count("busy") == 5


def test_thread_setting_absent_does_not_call_set_num_threads(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(torch, "set_num_threads", lambda count: calls.append(count))
    ready_runtime(tmp_path)
    assert calls == []


def test_thread_setting_is_applied_before_load(tmp_path, monkeypatch):
    order = []
    monkeypatch.setattr(torch, "set_num_threads", lambda count: order.append(("threads", count)))
    wrapper, _ = make_fake_wrapper(tmp_path)

    def loader():
        order.append("load")
        return wrapper

    runtime = ModelRuntime(runtime_settings(torch_num_threads=2), model_loader=loader)
    runtime.start()
    assert wait_until(lambda: runtime.state is ModelState.READY)
    assert order == [("threads", 2), "load"]


def test_load_restores_global_rng_state(tmp_path):
    wrapper, _ = make_fake_wrapper(tmp_path)

    def loader():
        random.random()
        torch.rand(4)
        return wrapper

    random.seed(1234)
    torch.manual_seed(1234)
    python_state = random.getstate()
    torch_state = torch.get_rng_state()
    runtime = ModelRuntime(runtime_settings(), model_loader=loader)
    runtime.start()
    assert wait_until(lambda: runtime.state is ModelState.READY)
    assert random.getstate() == python_state
    assert torch.equal(torch.get_rng_state(), torch_state)
