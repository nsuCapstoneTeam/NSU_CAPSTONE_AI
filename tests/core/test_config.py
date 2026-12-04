import pytest

from app.core.config import DatabaseSettings


@pytest.fixture(autouse=True)
def explicit_database_host(monkeypatch):
    monkeypatch.setenv("DB_HOST", "test-db")


def test_environment_settings(monkeypatch):
    monkeypatch.setenv("DB_HOST", "test-db")
    monkeypatch.setenv("DB_PORT", "5433")
    monkeypatch.setenv("DB_NAME", "test_database")
    monkeypatch.setenv("DB_USER", "test_user")
    monkeypatch.setenv("DB_PASSWORD", "test_password")
    monkeypatch.setenv("DB_CONNECT_TIMEOUT", "5")

    settings = DatabaseSettings.from_environment()

    assert settings.host == "test-db"
    assert settings.port == 5433
    assert settings.name == "test_database"
    assert settings.user == "test_user"
    assert settings.password == "test_password"
    assert settings.connect_timeout == 5


def test_missing_password(monkeypatch):
    monkeypatch.delenv("DB_PASSWORD", raising=False)

    with pytest.raises(KeyError):
        DatabaseSettings.from_environment()


def test_missing_host(monkeypatch):
    monkeypatch.setenv("DB_PASSWORD", "test_password")
    monkeypatch.delenv("DB_HOST", raising=False)

    with pytest.raises(KeyError, match="DB_HOST"):
        DatabaseSettings.from_environment()


@pytest.mark.parametrize("host", ["", " ", "\t"])
def test_blank_host(monkeypatch, host):
    monkeypatch.setenv("DB_PASSWORD", "test_password")
    monkeypatch.setenv("DB_HOST", host)

    with pytest.raises(ValueError, match="DB_HOST"):
        DatabaseSettings.from_environment()


@pytest.mark.parametrize("port", ["0", "65536", "abc"])
def test_invalid_port(monkeypatch, port):
    monkeypatch.setenv("DB_PASSWORD", "test_password")
    monkeypatch.setenv("DB_PORT", port)

    with pytest.raises(ValueError):
        DatabaseSettings.from_environment()


def _clear_model_runtime_environment(monkeypatch):
    for name in (
        "AI_MODEL_PRELOAD",
        "AI_TORCH_NUM_THREADS",
        "AI_INFERENCE_LOCK_TIMEOUT_SECONDS",
        "AI_MODEL_LOAD_FAILURE_EXIT",
    ):
        monkeypatch.delenv(name, raising=False)


def test_model_runtime_defaults(monkeypatch):
    from app.core.config import ModelRuntimeSettings

    _clear_model_runtime_environment(monkeypatch)
    settings = ModelRuntimeSettings.from_environment()

    assert settings.preload is True
    assert settings.torch_num_threads is None
    assert settings.inference_lock_timeout_seconds is None
    assert settings.load_failure_exit is True


def test_model_runtime_explicit_settings(monkeypatch):
    from app.core.config import ModelRuntimeSettings

    _clear_model_runtime_environment(monkeypatch)
    monkeypatch.setenv("AI_MODEL_PRELOAD", "False")
    monkeypatch.setenv("AI_TORCH_NUM_THREADS", "2")
    monkeypatch.setenv("AI_INFERENCE_LOCK_TIMEOUT_SECONDS", "1.5")
    monkeypatch.setenv("AI_MODEL_LOAD_FAILURE_EXIT", "false")
    settings = ModelRuntimeSettings.from_environment()

    assert settings.preload is False
    assert settings.torch_num_threads == 2
    assert settings.inference_lock_timeout_seconds == 1.5
    assert settings.load_failure_exit is False


@pytest.mark.parametrize(("name", "value"), [
    ("AI_MODEL_PRELOAD", "yes"),
    ("AI_MODEL_PRELOAD", ""),
    ("AI_MODEL_LOAD_FAILURE_EXIT", "1"),
    ("AI_TORCH_NUM_THREADS", "0"),
    ("AI_TORCH_NUM_THREADS", "-1"),
    ("AI_TORCH_NUM_THREADS", "1.5"),
    ("AI_TORCH_NUM_THREADS", ""),
    ("AI_INFERENCE_LOCK_TIMEOUT_SECONDS", "0"),
    ("AI_INFERENCE_LOCK_TIMEOUT_SECONDS", "-1"),
    ("AI_INFERENCE_LOCK_TIMEOUT_SECONDS", "nan"),
    ("AI_INFERENCE_LOCK_TIMEOUT_SECONDS", "inf"),
    ("AI_INFERENCE_LOCK_TIMEOUT_SECONDS", "soon"),
])
def test_model_runtime_rejects_invalid_settings(monkeypatch, name, value):
    from app.core.config import ModelRuntimeSettings

    _clear_model_runtime_environment(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name):
        ModelRuntimeSettings.from_environment()
