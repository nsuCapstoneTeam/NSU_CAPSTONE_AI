"""실제 MSCLAP Text·Audio Embedding과 실제 PostgreSQL로 RecommendationSearchService를 검증한다.

고메모리 실행이다. 명시적 opt-in과 전용 일회용 DB, read-only model cache, 56~60초 WAV 폴더가 필요하다.
필요 환경변수: RUN_REAL_MSCLAP_SEARCH_TESTS=1, RUN_IDENTITY_MIGRATION_TESTS=1, HF_HUB_OFFLINE=1,
TRANSFORMERS_OFFLINE=1, HF_HUB_CACHE(=TRANSFORMERS_CACHE, model cache 경로), MSCLAP_SEARCH_AUDIO_DIR, DB_*.
MSCLAP_SEARCH_EVIDENCE가 있으면 측정한 generation profile SHA-256과 순위를 JSON으로 남긴다.
"""

import hashlib
import json
import os
import time
from pathlib import Path

import pytest
import torch

from app.core.config import ModelRuntimeSettings
from app.core.database import connect_database
from app.core.migrations import apply_migrations
from app.inference.model_runtime import ModelRuntime, ModelState
from app.matching.candidate_search import CandidateValidationFailed
from app.matching.recommendation_service import RecommendationSearchService
from app.repository.embedding_repository import (
    AudioEmbeddingRepository,
    CandidateCompatibilityStatus as Status,
    generation_profile_sha256,
    prepare_embedding,
    prepare_text_embedding,
)
from tests.embedding.test_audio_identity_migrations import migration_database  # noqa: F401


pytestmark = pytest.mark.skipif(
    os.environ.get('RUN_REAL_MSCLAP_SEARCH_TESTS') != '1'
    or os.environ.get('RUN_IDENTITY_MIGRATION_TESTS') != '1'
    # read-only로 mount한 고정 model cache를 offline으로만 사용한다.
    or os.environ.get('HF_HUB_OFFLINE') != '1'
    or os.environ.get('TRANSFORMERS_OFFLINE') != '1'
    or not os.environ.get('HF_HUB_CACHE')
    or not os.environ.get('MSCLAP_SEARCH_AUDIO_DIR'),
    reason='Explicit real MSCLAP, offline model cache, audio folder and isolated database opt-in required')

LOAD_TIMEOUT_SECONDS = 600
# 같은 실제 Audio Embedding을 서로 다른 musicId에 저장해 100개 초과 후보를 만든다.
COPIES_PER_AUDIO = 4
TEXTS = ('calm piano', 'epic orchestral trailer')


def music_id(index):
    return f'01890a5d-ac96-774b-8cce-{index:012x}'


@pytest.fixture(scope='module')
def runtime():
    model_runtime = ModelRuntime(ModelRuntimeSettings.from_environment())
    model_runtime.start()
    deadline = time.monotonic() + LOAD_TIMEOUT_SECONDS
    while model_runtime.state is ModelState.LOADING and time.monotonic() < deadline:
        time.sleep(0.5)
    assert model_runtime.state is ModelState.READY
    yield model_runtime
    model_runtime.shutdown()


@pytest.fixture(scope='module')
def audio_embeddings(runtime):
    files = sorted(Path(os.environ['MSCLAP_SEARCH_AUDIO_DIR']).glob('*.wav'))
    assert len(files) * COPIES_PER_AUDIO > 100
    generator = runtime.audio_generator()
    return [(path, generator.generate(path)) for path in files]


@pytest.fixture
def stored(migration_database, audio_embeddings):  # noqa: F811
    apply_migrations()
    repository = AudioEmbeddingRepository()
    rows = []
    with connect_database() as connection:
        for copy in range(COPIES_PER_AUDIO):
            for index, (path, result) in enumerate(audio_embeddings):
                music = music_id(copy * len(audio_embeddings) + index)
                saved = repository.save(connection, music, 1, result)
                rows.append((music, path, result, saved))
    return rows


def expected_cosine(text_result, audio_result):
    return torch.nn.functional.cosine_similarity(
        text_result.vector.to(torch.float64), audio_result.vector.to(torch.float64)).item()


def test_real_msclap_search_validates_all_candidates_and_ranks_top_100(runtime, stored):
    service = RecommendationSearchService(runtime)
    distinct = stored[:len(stored) // COPIES_PER_AUDIO]
    text_generator = runtime.text_generator()
    evidence = {'audio_inputs': [], 'queries': []}

    for music, path, result, saved in distinct:
        _, profile, _ = prepare_embedding(result)
        assert saved.generation_profile_sha256 == generation_profile_sha256(profile)
        evidence['audio_inputs'].append({
            'file': path.name,
            'file_sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'source_sha256': result.metadata['source_sha256'],
            'generation_profile_sha256': saved.generation_profile_sha256,
        })
    audio_profiles = {item['generation_profile_sha256'] for item in evidence['audio_inputs']}
    assert len(audio_profiles) == 1
    evidence['audio_generation_profile_sha256'] = audio_profiles.pop()
    # Audio metadata는 generation_version 대신 preprocessing_version으로 생성 방식을 표시한다.
    evidence['audio_preprocessing_version'] = distinct[0][2].metadata['preprocessing_version']

    for text in TEXTS:
        query = text_generator.generate(text)
        _, text_profile, _, _ = prepare_text_embedding(query)
        expected = {music: expected_cosine(query, result) for music, _, result, _ in stored}

        # 서로 다른 실제 Audio 후보 전체: raw cosine 내림차순, 독립 계산과 일치.
        pairs = [(music, 1) for music, _, _, _ in reversed(distinct)]
        results = service.rank(text, pairs)
        assert len(results) == len(distinct)
        assert [row.rank for row in results] == list(range(1, len(distinct) + 1))
        cosines = [row.raw_cosine for row in results]
        assert cosines == sorted(cosines, reverse=True)
        for row in results:
            assert row.raw_cosine == pytest.approx(expected[row.music_id], abs=1e-5)

        # 100개 초과 후보: 정확히 100개, 요청 후보만, 순서 유지.
        all_pairs = [(music, 1) for music, _, _, _ in stored]
        top = service.rank(text, all_pairs)
        assert len(top) == 100
        assert [row.rank for row in top] == list(range(1, 101))
        assert [row.raw_cosine for row in top] == sorted((row.raw_cosine for row in top), reverse=True)
        assert {row.music_id for row in top} <= {music for music, _ in all_pairs}
        assert top[0].raw_cosine == pytest.approx(max(expected.values()), abs=1e-5)

        evidence['queries'].append({
            'canonical_text': text,
            'text_generation_profile_sha256': generation_profile_sha256(text_profile),
            'text_generation_version': query.metadata['generation_version'],
            'distinct_candidate_count': len(distinct),
            'distinct_order': [(row.rank, distinct_file(distinct, row.music_id), row.raw_cosine)
                               for row in results],
            'over_100_candidate_count': len(all_pairs),
            'over_100_result_count': len(top),
            'over_100_last_raw_cosine': top[-1].raw_cosine,
        })

    # 후보 하나라도 없으면 전체 실패, 다른 revision으로 대체하지 않는다.
    missing = [(distinct[0][0], 1), (distinct[1][0], 2)]
    with pytest.raises(CandidateValidationFailed) as caught:
        service.rank(TEXTS[0], missing)
    assert [d.status for d in caught.value.diagnostics] == [Status.COMPATIBLE, Status.MISSING_SOURCE]

    output = os.environ.get('MSCLAP_SEARCH_EVIDENCE')
    if output:
        Path(output).write_text(json.dumps(evidence, indent=2, ensure_ascii=False), encoding='utf-8')


def distinct_file(distinct, music):
    return next(path.name for item_music, path, _, _ in distinct if item_music == music)
