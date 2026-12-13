"""HF 캐시의 snapshot checkpoint가 symlink·hard link·일반 파일 어느 형태여도 같은 identity를 갖는지 검증한다."""

import hashlib
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.embedding import audio_embedding, text_embedding
from app.embedding.audio_embedding import AudioEmbeddingGenerator
from app.embedding.text_embedding import (
    CALIBRATION_CHECKPOINT_REVISION,
    CALIBRATION_MSCLAP_CONFIG_SHA256,
    CALIBRATION_MSCLAP_PACKAGE_VERSION,
    CALIBRATION_MSCLAP_SOURCE_FILE_COUNT,
    CALIBRATION_MSCLAP_SOURCE_SHA256,
    TEXT_ENCODER_REVISION,
    TextEmbeddingError,
    TextEmbeddingGenerator,
)


CHECKPOINT_BYTES = b'fake calibration checkpoint'
CHECKPOINT_SHA256 = hashlib.sha256(CHECKPOINT_BYTES).hexdigest()
CHECKPOINT_NAME = 'CLAP_weights_2023.pth'
TEXT_FILE_BYTES = {
    'config.json': b'config', 'model.safetensors': b'model', 'tokenizer.json': b'tokenizer',
    'tokenizer_config.json': b'tokenizer-config', 'vocab.json': b'vocab', 'merges.txt': b'merges',
}


def _symlink(link, target, *, directory=False):
    """symlink 생성 권한이 없는 로컬 Windows에서만 skip한다. Linux(CI, Docker)에서는 항상 생성된다."""
    try:
        os.symlink(target, link, target_is_directory=directory)
    except OSError as error:
        pytest.skip(f'symlink 생성 불가: {error}')


@pytest.fixture(autouse=True)
def pinned_hashes(monkeypatch):
    monkeypatch.setattr(text_embedding, 'CALIBRATION_CHECKPOINT_SHA256', CHECKPOINT_SHA256)
    monkeypatch.setattr(audio_embedding, 'CALIBRATION_CHECKPOINT_SHA256', CHECKPOINT_SHA256)
    monkeypatch.setattr(
        text_embedding, 'TEXT_ENCODER_MODEL_SHA256',
        hashlib.sha256(TEXT_FILE_BYTES['model.safetensors']).hexdigest(),
    )
    monkeypatch.setattr(text_embedding, 'TEXT_ENCODER_TOKENIZER_FILE_SHA256', {
        name: hashlib.sha256(TEXT_FILE_BYTES[name]).hexdigest()
        for name in text_embedding.TEXT_ENCODER_TOKENIZER_FILE_SHA256
    })
    # MSCLAP 구현 identity는 기존 Audio 테스트와 같은 방식으로 stub한다.
    monkeypatch.setattr(audio_embedding, '_runtime_msclap_implementation_identity', lambda: {
        'package_version': CALIBRATION_MSCLAP_PACKAGE_VERSION,
        'source_file_count': CALIBRATION_MSCLAP_SOURCE_FILE_COUNT,
        'source_sha256': CALIBRATION_MSCLAP_SOURCE_SHA256,
        'config_file': 'configs/config_2023.yml',
        'config_sha256': CALIBRATION_MSCLAP_CONFIG_SHA256,
    })


def _use_cache(monkeypatch, hub):
    """_huggingface_cache_paths가 읽는 HF·transformers cache 위치를 이 hub로 지정한다.

    두 라이브러리는 import 시점에 환경 변수를 상수로 읽으므로 그 상수를 바꾼다.
    """
    import huggingface_hub.constants
    from transformers.utils import hub as transformers_hub

    monkeypatch.delenv('TRANSFORMERS_CACHE', raising=False)
    monkeypatch.setattr(huggingface_hub.constants, 'HF_HUB_CACHE', str(hub))
    monkeypatch.setattr(transformers_hub, 'TRANSFORMERS_CACHE', str(hub))


def build_cache(hub, link_kind, *, revision=CALIBRATION_CHECKPOINT_REVISION, snapshot_dir_link=False):
    """hub/models--microsoft--msclap/{blobs/<sha>, snapshots/<rev>/CLAP_weights_2023.pth}를 만든다."""
    repository = hub / 'models--microsoft--msclap'
    blob = repository / 'blobs' / CHECKPOINT_SHA256
    blob.parent.mkdir(parents=True)
    blob.write_bytes(CHECKPOINT_BYTES)

    snapshots = repository / 'snapshots'
    snapshots.mkdir()
    if snapshot_dir_link:
        # snapshot 디렉터리 자체를 이름이 다른 실제 디렉터리로 연결한다.
        # 실제 디렉터리도 repository 두 단계 아래에 두어 '../../blobs' 상대 링크가 같은 blob을 가리키게 한다.
        real_snapshot = repository / 'snapshot-store' / 'real-snapshot-dir'
        real_snapshot.mkdir(parents=True)
        _symlink(snapshots / revision, Path('..') / 'snapshot-store' / real_snapshot.name, directory=True)
    else:
        (snapshots / revision).mkdir()

    checkpoint = snapshots / revision / CHECKPOINT_NAME
    if link_kind == 'symlink':
        _symlink(checkpoint, Path('..') / '..' / 'blobs' / CHECKPOINT_SHA256)
    elif link_kind == 'hardlink':
        os.link(blob, checkpoint)
    else:
        checkpoint.write_bytes(CHECKPOINT_BYTES)

    text_snapshot = hub / 'models--gpt2' / 'snapshots' / TEXT_ENCODER_REVISION
    text_snapshot.mkdir(parents=True)
    for name, content in TEXT_FILE_BYTES.items():
        (text_snapshot / name).write_bytes(content)
    return checkpoint, blob


def _audio_identity(model_fp, *, verified_sha256=None):
    model = SimpleNamespace(model_fp=str(model_fp))
    if verified_sha256 is not None:
        model.verified_checkpoint_sha256 = verified_sha256
    return AudioEmbeddingGenerator(model)._initialize_model_identity()


def _assert_snapshot_path(path):
    path = Path(path)
    assert path.is_absolute()
    assert path.name == CHECKPOINT_NAME
    assert path.parts[-3:-1] == ('snapshots', CALIBRATION_CHECKPOINT_REVISION)


def _identity_through_loader(monkeypatch, hub):
    _use_cache(monkeypatch, hub)
    _, checkpoint, expected = text_embedding._verified_text_encoder_snapshot()
    _assert_snapshot_path(checkpoint)
    assert expected['checkpoint_sha256'] == CHECKPOINT_SHA256

    text_checkpoint, text_sha256 = TextEmbeddingGenerator._initialize_checkpoint_identity(
        SimpleNamespace(model=SimpleNamespace(model_fp=str(checkpoint)))
    )
    _assert_snapshot_path(text_checkpoint)
    assert text_sha256 == CHECKPOINT_SHA256

    # 로더가 넘긴 검증 해시와, 파일 내용을 직접 해시하는 경로를 모두 확인한다.
    for verified in (expected['checkpoint_sha256'], None):
        identity = _audio_identity(checkpoint, verified_sha256=verified)
        assert identity['checkpoint_revision'] == CALIBRATION_CHECKPOINT_REVISION
        assert identity['checkpoint_sha256'] == CHECKPOINT_SHA256
        _assert_snapshot_path(identity['checkpoint_path'])
    return identity


@pytest.mark.parametrize('link_kind', ['symlink', 'hardlink', 'regular'])
def test_snapshot_checkpoint_link_kinds_keep_pinned_revision(tmp_path, monkeypatch, link_kind):
    hub = tmp_path / 'hub'
    build_cache(hub, link_kind)

    _identity_through_loader(monkeypatch, hub)


def test_snapshot_checkpoint_link_kinds_share_profile_identity(tmp_path, monkeypatch):
    identities = {}
    for link_kind in ('symlink', 'hardlink', 'regular'):
        hub = tmp_path / link_kind / 'hub'
        build_cache(hub, link_kind)
        identity = _identity_through_loader(monkeypatch, hub)
        identities[link_kind] = (identity['checkpoint_revision'], identity['checkpoint_sha256'])

    assert len(set(identities.values())) == 1
    assert identities['symlink'] == (CALIBRATION_CHECKPOINT_REVISION, CHECKPOINT_SHA256)


@pytest.mark.parametrize('linked', ['snapshot_dir', 'hub_root'])
def test_symlinked_snapshot_dir_or_cache_root_keeps_pinned_revision(tmp_path, monkeypatch, linked):
    if linked == 'snapshot_dir':
        hub = tmp_path / 'hub'
        build_cache(hub, 'symlink', snapshot_dir_link=True)
    else:
        real_hub = tmp_path / 'real-cache-volume'
        build_cache(real_hub, 'symlink')
        hf_home = tmp_path / 'hf-home'
        hf_home.mkdir()
        hub = hf_home / 'hub'
        _symlink(hub, real_hub, directory=True)

    _identity_through_loader(monkeypatch, hub)


def test_symlinked_checkpoint_under_other_revision_is_rejected(tmp_path, monkeypatch):
    other_revision = '0' * 40
    checkpoint, _ = build_cache(tmp_path / 'hub', 'symlink', revision=other_revision)
    _use_cache(monkeypatch, tmp_path / 'hub')

    with pytest.raises(ValueError, match='audio_checkpoint_revision_mismatch'):
        _audio_identity(checkpoint.absolute(), verified_sha256=CHECKPOINT_SHA256)
    with pytest.raises(TextEmbeddingError, match='checkpoint is unavailable'):
        text_embedding._verified_text_encoder_snapshot()


def test_checkpoint_path_without_snapshot_structure_is_rejected(tmp_path):
    _, blob = build_cache(tmp_path / 'hub', 'regular')

    with pytest.raises(ValueError, match='audio_checkpoint_revision_mismatch'):
        _audio_identity(blob, verified_sha256=CHECKPOINT_SHA256)


def test_symlink_target_with_different_content_is_rejected(tmp_path, monkeypatch):
    hub = tmp_path / 'hub'
    checkpoint, blob = build_cache(hub, 'symlink')
    blob.write_bytes(b'different checkpoint content')
    _use_cache(monkeypatch, hub)

    with pytest.raises(ValueError, match='audio_checkpoint_sha256_mismatch'):
        _audio_identity(checkpoint.absolute())
    with pytest.raises(TextEmbeddingError, match='checkpoint differs from the validated calibration checkpoint'):
        text_embedding._verified_text_encoder_snapshot()
