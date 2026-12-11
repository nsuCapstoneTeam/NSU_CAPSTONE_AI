"""실제 PostgreSQL/pgvector와 app/main.py HTTP 경계로 추천 검색 계약을 검증한다. 모델 추론은 하지 않는다(합성 벡터)."""

import os

import pytest
import torch
from fastapi.testclient import TestClient

import app.main as main_module
from app.core.config import HttpSettings, RecommendationSettings
from app.core.migrations import apply_migrations
from app.matching.music_similarity import RESULT_VERSION, provisional_music_similarity
from tests.embedding.test_audio_identity_migrations import migration_database  # noqa: F401
from tests.embedding.test_candidate_ranking import vector
from tests.matching.test_recommendation_service_integration import QueryRuntime, music_id, save

pytestmark = pytest.mark.skipif(os.environ.get('RUN_IDENTITY_MIGRATION_TESTS') != '1',
                                reason='Explicit isolated migration database opt-in required')

PATH = '/internal/v1/recommendations/search'


@pytest.fixture
def client(migration_database, monkeypatch):  # noqa: F811
    apply_migrations()
    state = main_module.app.state
    monkeypatch.setattr(state, 'model_runtime', QueryRuntime(1, 0), raising=False)
    monkeypatch.setattr(state, 'http_settings', HttpSettings(), raising=False)
    monkeypatch.setattr(state, 'recommendation_settings', RecommendationSettings(), raising=False)
    return TestClient(main_module.app, raise_server_exceptions=False)


def request(*indexes, revision=1):
    return {'canonicalText': 'calm piano',
            'candidates': [{'musicId': music_id(i), 'audioRevision': revision} for i in indexes]}


def test_http_ranks_by_raw_cosine_with_provisional_score(client):
    values = {1: (0, 1), 2: (1, 0), 3: (1, 1), 4: (-1, 0)}
    for index, value in values.items():
        save(music_id(index), value)
    response = client.post(PATH, json=request(4, 1, 3, 2))
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['resultVersion'] == RESULT_VERSION
    expected = sorted(((torch.nn.functional.cosine_similarity(vector(1, 0), vector(*v)).item(), i)
                       for i, v in values.items()), key=lambda item: -item[0])
    assert [r['musicId'] for r in body['results']] == [music_id(i) for _, i in expected]
    assert [r['musicSimilarity'] for r in body['results']] == pytest.approx(
        [provisional_music_similarity(c) for c, _ in expected], abs=1e-4)
    assert all(r['details'] is None for r in body['results'])


def test_http_returns_top_100(client):
    for index in range(105):
        save(music_id(index), (1, index / 100))
    response = client.post(PATH, json=request(*range(105)))
    results = response.json()['results']
    assert len(results) == 100
    assert results[0]['musicId'] == music_id(0)
    assert music_id(104) not in {r['musicId'] for r in results}


def test_http_unusable_candidates_are_422_with_reasons(client):
    save(music_id(1), (1, 0))
    response = client.post(PATH, json={'canonicalText': 'calm piano', 'candidates': [
        {'musicId': music_id(1), 'audioRevision': 1},
        {'musicId': music_id(1 + 1), 'audioRevision': 1},
    ]})
    assert response.status_code == 422
    body = response.json()
    assert body['code'] == 'CANDIDATE_UNUSABLE'
    assert body['invalidCandidates'] == [{'musicId': music_id(2), 'audioRevision': 1, 'reason': 'NOT_FOUND'}]
    assert body['invalidCandidateCount'] == 1


# NSUAI-35: AI가 확인할 수 있는 "Spring 재정렬 금지" 전제. 응답 순서 = rank, 같은 입력이면 같은 순서(동점·요청 순서 무관).
TIES = {1: (1, 1), 2: (1, 1), 3: (1, 1), 4: (1, 0), 5: (0, 1), 6: (-1, 0)}


def test_http_order_is_rank_order_and_deterministic_with_ties(client):
    for index, value in TIES.items():
        save(music_id(index), value)
    bodies = [client.post(PATH, json=request(*order)).json()
              for order in ((6, 3, 1, 5, 2, 4), (4, 2, 5, 1, 3, 6), (6, 3, 1, 5, 2, 4))]
    assert bodies[0] == bodies[1] == bodies[2]
    results = bodies[0]['results']
    assert [r['rank'] for r in results] == list(range(1, 7))
    # 동점(1·2·3)은 기존 Repository의 결정 순서(music_id C collation)를 따른다.
    assert [r['musicId'] for r in results] == [music_id(i) for i in (4, 1, 2, 3, 5, 6)]


def test_http_music_similarity_is_independent_of_candidate_set(client):
    for index, value in TIES.items():
        save(music_id(index), value)
    scores = []
    for indexes in ((1,), (1, 4, 5), (6, 3, 2, 1)):
        results = client.post(PATH, json=request(*indexes)).json()['results']
        scores.append({r['musicId']: r['musicSimilarity'] for r in results})
    assert scores[0][music_id(1)] == scores[1][music_id(1)] == scores[2][music_id(1)]
    # 같은 raw cosine(같은 vector)의 다른 곡도 같은 값이다.
    assert scores[2][music_id(2)] == scores[2][music_id(3)] == scores[0][music_id(1)]
