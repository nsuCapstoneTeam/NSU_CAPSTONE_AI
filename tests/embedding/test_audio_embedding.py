import array
import wave
from pathlib import Path
from unittest.mock import Mock

import pytest
import torch

from app.embedding.audio_embedding import (
    ANALYSIS_DURATION_SECONDS,
    CHUNK_COUNT,
    CHUNK_DURATION_SECONDS,
    PREPROCESSING_VERSION,
    TARGET_SAMPLE_RATE,
    AudioEmbeddingError,
    AudioEmbeddingGenerator,
    CALIBRATION_CHECKPOINT_REVISION,
    CALIBRATION_CHECKPOINT_SHA256,
    audio_file_sha256,
    _validate_duration_frames,
    validate_audio_embedding,
    validate_chunk_embeddings,
)
from app.embedding import audio_embedding as audio_embedding_module
from app.embedding.text_embedding import (
    CALIBRATION_MSCLAP_CONFIG_SHA256,
    CALIBRATION_MSCLAP_PACKAGE_VERSION,
    CALIBRATION_MSCLAP_SOURCE_FILE_COUNT,
    CALIBRATION_MSCLAP_SOURCE_SHA256,
)


SAMPLE_RATE = TARGET_SAMPLE_RATE


def write_audio(path, duration, *, channels=1, tail_value=20_000, sample_rate=SAMPLE_RATE):
    frame_count = round(duration * sample_rate)
    channel_data = [array.array('h') for _ in range(channels)]
    chunk_frames = CHUNK_DURATION_SECONDS * sample_rate
    for start in range(0, frame_count, chunk_frames):
        end = min(start + chunk_frames, frame_count)
        value = tail_value if start >= ANALYSIS_DURATION_SECONDS * SAMPLE_RATE else (start // chunk_frames + 1) * 1000
        for channel, values in enumerate(channel_data):
            # Different stereo channels make the chosen deterministic downmix observable.
            channel_value = value if channel == 0 else -value // 3
            values.extend(array.array('h', [channel_value]) * (end - start))
    with wave.open(str(path), 'wb') as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(sample_rate)
        interleaved = array.array('h')
        for frame in range(frame_count):
            for channel in range(channels):
                interleaved.append(channel_data[channel][frame])
        output.writeframes(interleaved.tobytes())
    return path


@pytest.fixture(autouse=True)
def package_metadata(monkeypatch):
    monkeypatch.setattr(
        'app.embedding.audio_embedding.importlib.metadata.version',
        lambda name: CALIBRATION_MSCLAP_PACKAGE_VERSION if name == 'msclap' else 'test',
    )
    monkeypatch.setattr('app.embedding.audio_embedding._runtime_msclap_implementation_identity', lambda: {
        'package_version': CALIBRATION_MSCLAP_PACKAGE_VERSION,
        'source_file_count': CALIBRATION_MSCLAP_SOURCE_FILE_COUNT,
        'source_sha256': CALIBRATION_MSCLAP_SOURCE_SHA256,
        'config_file': 'configs/config_2023.yml',
        'config_sha256': CALIBRATION_MSCLAP_CONFIG_SHA256,
    })


def audio_reading_model(*, vectors=None, mutate=None):
    import torchaudio

    observed = {'calls': [], 'paths': [], 'chunks': []}
    model = Mock(model_fp=f'/cache/snapshots/{CALIBRATION_CHECKPOINT_REVISION}/CLAP_weights_2023.pth')
    model.verified_checkpoint_sha256 = CALIBRATION_CHECKPOINT_SHA256

    def encode(paths, *, resample):
        observed['calls'].append((list(paths), resample))
        observed['paths'].extend(paths)
        rows = []
        for index, path in enumerate(paths):
            chunk, sample_rate = torchaudio.load(path)
            observed['chunks'].append((chunk.clone(), sample_rate))
            rows.append(torch.tensor([chunk.mean().item(), 1.0 + index / 10, 0.5]))
        if mutate is not None:
            mutate()
        return torch.stack(rows) if vectors is None else vectors

    model.get_audio_embeddings.side_effect = encode
    return model, observed


def test_default_loader_uses_calibration_pinned_revision_before_audio_use(monkeypatch):
    from types import SimpleNamespace

    model = Mock(
        model_fp=f'/cache/snapshots/{CALIBRATION_CHECKPOINT_REVISION}/CLAP_weights_2023.pth',
        get_audio_embeddings=Mock(),
    )
    model.verified_checkpoint_sha256 = CALIBRATION_CHECKPOINT_SHA256
    constructed = []

    class PinnedTextGenerator:
        def __init__(self):
            constructed.append(True)
            self._model = SimpleNamespace(model=model)

    monkeypatch.setattr('app.embedding.text_embedding.TextEmbeddingGenerator', PinnedTextGenerator)
    wrong_default_cache_model = Mock(model_fp='/cache/snapshots/unpinned/CLAP_weights_2023.pth')
    monkeypatch.setitem(
        __import__('sys').modules, 'msclap', SimpleNamespace(CLAP=lambda **kwargs: wrong_default_cache_model)
    )

    loaded = audio_embedding_module._load_calibration_pinned_msclap_model()

    assert loaded is model
    assert constructed == [True]
    assert CALIBRATION_CHECKPOINT_REVISION in loaded.model_fp


def test_default_loader_rejects_non_calibration_revision(monkeypatch):
    from types import SimpleNamespace

    model = Mock(
        model_fp='/cache/snapshots/' + '0' * 40 + '/CLAP_weights_2023.pth',
        get_audio_embeddings=Mock(),
    )

    class WrongRevisionTextGenerator:
        def __init__(self):
            self._model = SimpleNamespace(model=model)

    monkeypatch.setattr('app.embedding.text_embedding.TextEmbeddingGenerator', WrongRevisionTextGenerator)
    with pytest.raises(ValueError, match='audio_checkpoint_revision_mismatch'):
        audio_embedding_module._load_calibration_pinned_msclap_model()


@pytest.mark.parametrize(('duration', 'accepted'), [
    (56 * SAMPLE_RATE - 1, False),
    (56 * SAMPLE_RATE, True),
    (60 * SAMPLE_RATE, True),
    (60 * SAMPLE_RATE + 1, False),
])
def test_decoded_frame_duration_boundaries(tmp_path, monkeypatch, duration, accepted):
    import torchaudio

    saved = []
    waveform = torch.arange(duration, dtype=torch.float32).reshape(1, -1)
    monkeypatch.setattr(torchaudio, 'load', lambda _path: (waveform, SAMPLE_RATE))
    monkeypatch.setattr(
        torchaudio, 'save',
        lambda _path, chunk, _rate, **_kwargs: saved.append(
            (tuple(chunk.shape), float(chunk[0, 0]), float(chunk[0, -1]))
        ),
    )
    path = tmp_path / 'synthetic-audio.wav'
    path.write_bytes(b'synthetic source identity')
    model = Mock(
        model_fp=f'/cache/snapshots/{CALIBRATION_CHECKPOINT_REVISION}/CLAP_weights_2023.pth',
        get_audio_embeddings=Mock(return_value=torch.ones((CHUNK_COUNT, 3))),
    )
    model.verified_checkpoint_sha256 = CALIBRATION_CHECKPOINT_SHA256
    generator = AudioEmbeddingGenerator(model)
    if accepted:
        result = generator.generate(path)
        paths = model.get_audio_embeddings.call_args.args[0]
        assert result.vector.shape == (1, 3)
        assert len(paths) == CHUNK_COUNT == 8
        assert result.metadata['source_duration_seconds'] == pytest.approx(duration / SAMPLE_RATE)
        assert [entry[0] for entry in saved] == [(1, 7 * SAMPLE_RATE)] * CHUNK_COUNT
        assert [entry[1] for entry in saved] == [index * 7 * SAMPLE_RATE for index in range(CHUNK_COUNT)]
        assert saved[-1][2] == 56 * SAMPLE_RATE - 1
    else:
        expected = 'audio_duration_below_minimum' if duration < 56 * SAMPLE_RATE else 'audio_duration_above_maximum'
        with pytest.raises(AudioEmbeddingError, match=expected):
            generator.generate(path)
        assert saved == []
        model.get_audio_embeddings.assert_not_called()


@pytest.mark.parametrize('sample_rate', [8_000, 22_050, 44_100, 48_000])
@pytest.mark.parametrize(('seconds', 'frame_offset', 'accepted'), [
    (56, -1, False), (56, 0, True), (60, -1, True), (60, 0, True), (60, 1, False),
])
def test_duration_frame_boundaries_are_exact_for_supported_rates(
    sample_rate, seconds, frame_offset, accepted,
):
    frame_count = seconds * sample_rate + frame_offset
    if accepted:
        _validate_duration_frames(frame_count, sample_rate)
    else:
        expected = 'audio_duration_below_minimum' if seconds == 56 else 'audio_duration_above_maximum'
        with pytest.raises(ValueError, match=expected):
            _validate_duration_frames(frame_count, sample_rate)


def test_exact_chunk_count_boundaries_and_non_overlap(tmp_path):
    path = write_audio(tmp_path / 'minimum.wav', 56)
    model, observed = audio_reading_model()
    result = AudioEmbeddingGenerator(model).generate(path)

    assert len(observed['calls']) == 1
    paths, resample = observed['calls'][0]
    assert len(paths) == CHUNK_COUNT == 8
    assert resample is False
    assert len(observed['chunks']) == 8
    assert all(rate == TARGET_SAMPLE_RATE for _, rate in observed['chunks'])
    assert all(chunk.shape == (1, CHUNK_DURATION_SECONDS * TARGET_SAMPLE_RATE)
               for chunk, _ in observed['chunks'])
    expected_means = [index * 1000 / 32768 for index in range(1, 9)]
    assert [float(chunk.mean()) for chunk, _ in observed['chunks']] == pytest.approx(expected_means, abs=2e-5)
    assert result.metadata['preprocessing']['chunk_count'] == 8
    assert result.metadata['preprocessing']['chunk_overlap_seconds'] == 0


def test_stereo_is_deterministically_downmixed_without_time_flattening(tmp_path):
    path = write_audio(tmp_path / 'stereo.wav', 60, channels=2)
    model, observed = audio_reading_model()
    result = AudioEmbeddingGenerator(model).generate(path)

    expected = (1000 + (-1000 // 3)) / 2 / 32768
    assert float(observed['chunks'][0][0].mean()) == pytest.approx(expected, abs=2e-5)
    assert result.metadata['source_channels'] == 2
    assert result.metadata['preprocessing']['channel_policy'] == 'arithmetic_mean_downmix_to_mono'


def test_non_target_sample_rate_is_resampled_before_exact_chunking(tmp_path):
    source_rate = 22_050
    path = write_audio(tmp_path / 'resampled.wav', 60, sample_rate=source_rate)
    model, observed = audio_reading_model()

    result = AudioEmbeddingGenerator(model).generate(path)

    assert result.metadata['source_sample_rate'] == source_rate
    assert all(rate == TARGET_SAMPLE_RATE for _, rate in observed['chunks'])
    assert all(chunk.shape == (1, CHUNK_DURATION_SECONDS * TARGET_SAMPLE_RATE)
               for chunk, _ in observed['chunks'])
    assert len(observed['chunks']) == CHUNK_COUNT


@pytest.mark.parametrize('kind', ['missing', 'empty', 'decode_error'])
def test_invalid_source_files_fail_before_model_inference(tmp_path, kind):
    path = tmp_path / 'source.wav'
    if kind == 'empty':
        path.write_bytes(b'')
    elif kind == 'decode_error':
        path.write_bytes(b'not a wav file')
    model, _ = audio_reading_model()

    if kind == 'missing':
        with pytest.raises(AudioEmbeddingError, match='audio_file_missing'):
            AudioEmbeddingGenerator(model).generate(path)
    elif kind == 'empty':
        with pytest.raises(AudioEmbeddingError, match='audio_file_empty'):
            AudioEmbeddingGenerator(model).generate(path)
    else:
        with pytest.raises(AudioEmbeddingError, match='audio_decode_or_preprocessing_failed'):
            AudioEmbeddingGenerator(model).generate(path)
    model.get_audio_embeddings.assert_not_called()


def test_first_56_seconds_only_and_same_input_are_reproducible(tmp_path):
    first = write_audio(tmp_path / 'first.wav', 60, tail_value=20_000)
    second = write_audio(tmp_path / 'second.wav', 60, tail_value=-20_000)
    model1, _ = audio_reading_model()
    model2, _ = audio_reading_model()
    first_result = AudioEmbeddingGenerator(model1).generate(first)
    first_repeat = AudioEmbeddingGenerator(model1).generate(first)
    changed_tail = AudioEmbeddingGenerator(model2).generate(second)

    assert torch.equal(first_result.vector, first_repeat.vector)
    assert torch.equal(first_result.vector, changed_tail.vector)
    assert first_result.metadata['source_sha256'] != changed_tail.metadata['source_sha256']


def test_chunk_l2_mean_pooling_and_final_l2_normalization(tmp_path):
    path = write_audio(tmp_path / 'sixty.wav', 60)
    chunk_vectors = torch.tensor([
        [3.0, 0.0, 0.0], [0.0, 4.0, 0.0], [0.0, 0.0, 5.0],
        [3.0, 4.0, 0.0], [0.0, 4.0, 3.0], [4.0, 0.0, 3.0],
        [2.0, 2.0, 2.0], [1.0, 2.0, 3.0],
    ])
    model, _ = audio_reading_model(vectors=chunk_vectors)
    result = AudioEmbeddingGenerator(model).generate(path)

    normalized = chunk_vectors.double() / torch.linalg.vector_norm(chunk_vectors.double(), dim=1, keepdim=True)
    expected_mean = normalized.mean(dim=0, keepdim=True)
    expected = (expected_mean / torch.linalg.vector_norm(expected_mean, dim=1, keepdim=True)).float()
    assert result.vector == pytest.approx(expected, abs=1e-6)
    assert result.vector.norm().item() == pytest.approx(1.0, abs=1e-6)
    assert result.vector.shape == (1, 3)
    assert torch.isfinite(result.vector).all()


@pytest.mark.parametrize(('vectors', 'reason'), [
    (torch.ones(7, 3), 'invalid_chunk_embedding_shape'),
    (torch.tensor([[0.0, 0.0, 0.0]] + [[1.0, 0.0, 0.0]] * 7), 'zero_chunk_embedding'),
    (torch.tensor([[float('nan'), 0.0, 0.0]] + [[1.0, 0.0, 0.0]] * 7),
     'non_finite_or_non_float_chunk_embedding'),
])
def test_invalid_chunk_outputs_rejected(tmp_path, vectors, reason):
    path = write_audio(tmp_path / 'sixty.wav', 60)
    model, _ = audio_reading_model(vectors=vectors)
    with pytest.raises(AudioEmbeddingError, match=reason):
        AudioEmbeddingGenerator(model).generate(path)


def test_embedding_dimension_mismatch_rejected(tmp_path):
    path = write_audio(tmp_path / 'sixty.wav', 60)
    model, _ = audio_reading_model(vectors=torch.ones(8, 4))
    with pytest.raises(AudioEmbeddingError, match='embedding_dimension_mismatch'):
        AudioEmbeddingGenerator(model, expected_dimension=3).generate(path)


def test_zero_mean_vector_rejected_without_epsilon_threshold(tmp_path):
    path = write_audio(tmp_path / 'sixty.wav', 60)
    vectors = torch.tensor([[1.0, 0.0]] * 4 + [[-1.0, 0.0]] * 4)
    model, _ = audio_reading_model(vectors=vectors)
    with pytest.raises(AudioEmbeddingError, match='zero_mean_embedding'):
        AudioEmbeddingGenerator(model).generate(path)


def test_temporary_chunks_are_outside_source_and_always_cleaned(tmp_path):
    path = write_audio(tmp_path / 'sixty.wav', 60)
    model, observed = audio_reading_model()
    AudioEmbeddingGenerator(model).generate(path)
    temporary_paths = [Path(value) for value in observed['paths']]
    assert all(value.parent != path.parent for value in temporary_paths)
    assert all(not value.exists() for value in temporary_paths)


def test_temporary_chunks_cleaned_when_model_fails(tmp_path):
    path = write_audio(tmp_path / 'sixty.wav', 60)
    model, observed = audio_reading_model()
    def fail(paths, *, resample):
        observed['paths'].extend(paths)
        raise RuntimeError('inference failed')
    model.get_audio_embeddings.side_effect = fail
    with pytest.raises(AudioEmbeddingError, match='audio_embedding_failed'):
        AudioEmbeddingGenerator(model).generate(path)
    assert len(observed['paths']) == 8
    assert all(not Path(value).exists() for value in observed['paths'])


def test_source_sha256_validation_and_change_detection(tmp_path):
    path = write_audio(tmp_path / 'sixty.wav', 60)
    model, _ = audio_reading_model()
    with pytest.raises(AudioEmbeddingError, match='audio_source_changed'):
        AudioEmbeddingGenerator(model).generate(path, expected_sha256='0' * 64)
    model.get_audio_embeddings.assert_not_called()

    def mutate():
        path.write_bytes(b'changed after model input was created')

    model, _ = audio_reading_model(mutate=mutate)
    with pytest.raises(AudioEmbeddingError, match='audio_source_changed'):
        AudioEmbeddingGenerator(model).generate(path)


def test_metadata_has_stable_generation_profile_without_crop_seed(tmp_path):
    path = write_audio(tmp_path / 'sixty.wav', 60)
    model, _ = audio_reading_model()
    result = AudioEmbeddingGenerator(model).generate(path)
    metadata = result.metadata
    preprocessing = metadata['preprocessing']

    assert metadata['preprocessing_version'] == PREPROCESSING_VERSION
    assert metadata['checkpoint_revision'] == CALIBRATION_CHECKPOINT_REVISION
    assert metadata['checkpoint_sha256'] == CALIBRATION_CHECKPOINT_SHA256
    assert metadata['msclap_implementation']['source_sha256'] == CALIBRATION_MSCLAP_SOURCE_SHA256
    assert metadata['msclap_implementation']['config_sha256'] == CALIBRATION_MSCLAP_CONFIG_SHA256
    assert preprocessing == {
        'resample': True,
        'target_sample_rate': TARGET_SAMPLE_RATE,
        'channel_policy': 'arithmetic_mean_downmix_to_mono',
        'analysis_duration_seconds': 56,
        'chunk_duration_seconds': 7,
        'chunk_count': 8,
        'chunk_overlap_seconds': 0,
        'chunk_normalization': 'l2',
        'aggregation': 'mean',
        'final_normalization': 'l2',
        'chunk_input': 'temporary_pcm_float32_wav',
    }
    assert metadata['source_duration_seconds'] == 60
    assert 'source_duration_seconds' not in preprocessing
    assert not any('seed' in key for key in preprocessing)


def test_audio_validators_keep_single_and_batch_responsibilities_separate():
    validate_audio_embedding(torch.tensor([[1.0, 0.0]]), expected_dimension=2)
    validate_chunk_embeddings(torch.ones(8, 2), expected_dimension=2)
    with pytest.raises(ValueError, match='invalid_embedding_shape'):
        validate_audio_embedding(torch.ones(8, 2))
    with pytest.raises(ValueError, match='invalid_chunk_embedding_shape'):
        validate_chunk_embeddings(torch.ones(1, 2))


def test_preflight_profile_uses_verified_model_config_before_inference(tmp_path):
    from app.repository.embedding_repository import prepare_embedding

    model, observed = audio_reading_model()
    model.args.d_proj = 3
    path = write_audio(tmp_path / 'profile.wav', 56)
    generator = AudioEmbeddingGenerator(model)
    profile = generator.generation_profile(path)
    assert observed['calls'] == [] and profile['dimension'] == 3
    assert prepare_embedding(generator.generate(path))[1] == profile
    model.args.d_proj = None
    with pytest.raises(AudioEmbeddingError, match='audio_projection_dimension_unavailable'):
        generator.generation_profile(path)


def test_injected_inference_guard_replaces_module_lock(tmp_path, monkeypatch):
    events = []

    class RecordingGuard:
        def __enter__(self):
            events.append('enter')
            return self

        def __exit__(self, *exc_info):
            events.append('exit')
            return False

    class ForbiddenLock:
        def __enter__(self):
            raise AssertionError('module lock must not be used when a guard is injected')

        def __exit__(self, *exc_info):
            return False

    monkeypatch.setattr(audio_embedding_module, '_generation_lock', ForbiddenLock())
    path = write_audio(tmp_path / 'guarded.wav', 56)
    model, observed = audio_reading_model()
    model.args.d_proj = 3
    generator = AudioEmbeddingGenerator(model, inference_guard=RecordingGuard())

    generator.generation_profile(path)
    generator.generate(path)

    assert events == ['enter', 'exit', 'enter', 'exit']
    assert len(observed['calls']) == 1


def test_default_generator_still_uses_module_lock(tmp_path, monkeypatch):
    events = []

    class RecordingLock:
        def __enter__(self):
            events.append('enter')
            return self

        def __exit__(self, *exc_info):
            events.append('exit')
            return False

    monkeypatch.setattr(audio_embedding_module, '_generation_lock', RecordingLock())
    path = write_audio(tmp_path / 'default.wav', 56)
    model, _ = audio_reading_model()
    AudioEmbeddingGenerator(model).generate(path)

    assert events == ['enter', 'exit']
