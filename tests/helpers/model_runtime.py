"""ModelRuntime 테스트용 fake MSCLAP 모델. 실제 모델·가중치를 사용하지 않는다."""

import threading
import time
from types import SimpleNamespace

import torch

from app.embedding import text_embedding
from app.embedding.text_embedding import (
    CALIBRATION_CHECKPOINT_REVISION,
    CALIBRATION_CHECKPOINT_SHA256,
)
from app.inference.clap_model import ClapModel


FAKE_DIMENSION = 3


def fake_msclap_identity():
    return {
        "package_version": text_embedding.CALIBRATION_MSCLAP_PACKAGE_VERSION,
        "source_file_count": text_embedding.CALIBRATION_MSCLAP_SOURCE_FILE_COUNT,
        "source_sha256": text_embedding.CALIBRATION_MSCLAP_SOURCE_SHA256,
        "config_file": "configs/config_2023.yml",
        "config_sha256": text_embedding.CALIBRATION_MSCLAP_CONFIG_SHA256,
    }


def fake_text_encoder_identity():
    return {
        "model_id": text_embedding.TEXT_ENCODER_MODEL_ID,
        "revision": text_embedding.TEXT_ENCODER_REVISION,
        "config_sha256": text_embedding.TEXT_ENCODER_TOKENIZER_FILE_SHA256["config.json"],
        "model_file": text_embedding.TEXT_ENCODER_MODEL_FILE,
        "model_file_sha256": text_embedding.TEXT_ENCODER_MODEL_SHA256,
        "tokenizer_id": text_embedding.TEXT_ENCODER_MODEL_ID,
        "tokenizer_revision": text_embedding.TEXT_ENCODER_REVISION,
        "tokenizer_runtime_sha256": "0" * 64,
        "tokenizer_files_sha256": text_embedding.TEXT_ENCODER_TOKENIZER_FILE_SHA256.copy(),
    }


def patch_identity_checks(monkeypatch):
    """패키지 source hash와 package metadata 조회만 fake로 바꾼다. 생성기의 identity 검증은 그대로 실행된다."""
    monkeypatch.setattr(text_embedding, "_verify_msclap_implementation_identity", fake_msclap_identity)
    monkeypatch.setattr(
        "app.embedding.audio_embedding._runtime_msclap_implementation_identity", fake_msclap_identity
    )
    monkeypatch.setattr(
        text_embedding.importlib.metadata,
        "version",
        lambda name: text_embedding.CALIBRATION_MSCLAP_PACKAGE_VERSION if name == "msclap" else "test",
    )


class ModelCallRecorder:
    """모델(tokenizer 포함) 호출 구간이 겹치는지 기록한다."""

    def __init__(self, *, delay=0.0):
        self._lock = threading.Lock()
        self.active = 0
        self.max_active = 0
        self.calls = []
        self.delay = delay
        self.block = None  # threading.Event이면 encode_text가 set될 때까지 멈춘다.
        self.entered = threading.Event()
        self.fail_next_text = None

    def run(self, name, result):
        with self._lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls.append(name)
        try:
            if name == "text":
                self.entered.set()
                if self.block is not None:
                    self.block.wait(10)
                if self.fail_next_text is not None:
                    error, self.fail_next_text = self.fail_next_text, None
                    raise error
            if self.delay:
                time.sleep(self.delay)
            return result()
        finally:
            with self._lock:
                self.active -= 1


class FakeTokenizer:
    name_or_path = "gpt2"

    def __init__(self, recorder):
        self._recorder = recorder

    def encode_plus(self, *, text, max_length, **kwargs):
        return self._recorder.run(
            "tokenizer",
            lambda: {
                "attention_mask": torch.tensor([[1] * 4]),
                "input_ids": torch.zeros((1, max_length), dtype=torch.long),
            },
        )


def make_fake_wrapper(tmp_path, recorder=None):
    """``load_pinned_msclap_model``이 돌려주는 ClapModel wrapper와 같은 모양의 fake를 만든다."""
    recorder = recorder or ModelCallRecorder()
    checkpoint = tmp_path / "snapshots" / CALIBRATION_CHECKPOINT_REVISION / "CLAP_weights_2023.pth"
    checkpoint.parent.mkdir(parents=True, exist_ok=True)
    checkpoint.write_bytes(b"fake checkpoint")

    def get_text_embeddings(texts):
        return recorder.run("text", lambda: torch.tensor([[1.0, 2.0, 3.0]]))

    def get_audio_embeddings(paths, *, resample):
        return recorder.run(
            "audio", lambda: torch.tensor([[1.0, 0.5, 0.25]] * len(paths))
        )

    inner = SimpleNamespace(
        args=SimpleNamespace(text_model="gpt2", text_len=77, d_proj=FAKE_DIMENSION),
        tokenizer=FakeTokenizer(recorder),
        clap=SimpleNamespace(training=False),
        model_fp=str(checkpoint),
        verified_checkpoint_sha256=CALIBRATION_CHECKPOINT_SHA256,
        text_encoder_identity=fake_text_encoder_identity(),
        msclap_implementation_identity=fake_msclap_identity(),
        get_text_embeddings=get_text_embeddings,
        get_audio_embeddings=get_audio_embeddings,
    )
    return ClapModel.from_model_instance(inner), recorder


def runtime_settings(**overrides):
    from app.core.config import ModelRuntimeSettings

    values = {
        "preload": True,
        "torch_num_threads": None,
        "inference_lock_timeout_seconds": None,
        "load_failure_exit": True,
    }
    values.update(overrides)
    return ModelRuntimeSettings(**values)


def wait_until(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return predicate()


def join_loader_threads(timeout=5.0):
    for thread in threading.enumerate():
        if thread.name == "msclap-model-loader":
            thread.join(timeout)
