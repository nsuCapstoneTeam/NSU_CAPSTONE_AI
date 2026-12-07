"""합성 벡터와 실제 PostgreSQL/pgvector로 RecommendationSearchService를 검증한다. 모델 추론은 하지 않는다."""

import os

import pytest
import torch

from app.core.database import connect_database
from app.core.migrations import apply_migrations
from app.matching.candidate_search import CandidateValidationFailed
from app.matching.recommendation_service import RecommendationSearchService
from app.repository.embedding_repository import CandidateCompatibilityStatus as Status
from tests.embedding.test_audio_identity_migrations import migration_database  # noqa: F401
from tests.embedding.test_candidate_ranking import store, vector
from tests.embedding.test_text_embedding_storage import make_result as text_result


pytestmark = pytest.mark.skipif(os.environ.get('RUN_IDENTITY_MIGRATION_TESTS') != '1',
                                reason='Explicit isolated migration database opt-in required')


@pytest.fixture(autouse=True)
def schema(migration_database):  # noqa: F811
    apply_migrations()


class QueryRuntime:
    """READY runtime 대신 고정 Text Embedding을 돌려주는 생성기를 제공한다."""

    def __init__(self, *values):
        self.query = text_result(vector(*values))
        self.texts = []

    def text_generator(self):
        return self

    def generate(self, text):
        self.texts.append(text)
        return self.query


def music_id(index):
    return f'01890a5d-ac96-774b-8cce-{index:012x}'


def save(music, values, **options):
    with connect_database() as connection:
        return store(connection, music, values, **options)


def rank(pairs, runtime=None):
    runtime = runtime or QueryRuntime(1, 0)
    return RecommendationSearchService(runtime).rank('calm piano', pairs)


def test_ranks_only_requested_exact_pairs_by_raw_cosine_descending():
    save(music_id(1), (0, 1))
    save(music_id(2), (1, 0))
    save(music_id(3), (1, 1))
    save(music_id(4), (-1, 0))
    # 요청 밖 최고 cosine과 같은 음악의 다른 revision은 결과에 들어오지 않는다.
    save(music_id(5), (1, 0))
    save(music_id(1), (1, 0), revision=2)
    runtime = QueryRuntime(1, 0)
    pairs = [(music_id(4), 1), (music_id(1), 1), (music_id(3), 1), (music_id(2), 1)]

    results = rank(pairs, runtime)

    assert runtime.texts == ['calm piano']
    assert [(row.rank, row.music_id, row.audio_revision) for row in results] == [
        (1, music_id(2), 1), (2, music_id(3), 1), (3, music_id(1), 1), (4, music_id(4), 1)]
    expected = [torch.nn.functional.cosine_similarity(vector(1, 0), vector(*values)).item()
                for values in ((1, 0), (1, 1), (0, 1), (-1, 0))]
    assert [row.raw_cosine for row in results] == pytest.approx(expected, abs=1e-6)


def test_returns_top_100_when_more_than_100_candidates():
    pairs = []
    for index in range(105):
        # index가 클수록 query와의 cosine이 작아진다.
        save(music_id(index), (1, index / 50))
        pairs.append((music_id(index), 1))

    results = rank(list(reversed(pairs)))

    assert len(results) == 100
    assert [row.rank for row in results] == list(range(1, 101))
    assert [row.music_id for row in results] == [music_id(index) for index in range(100)]
    cosines = [row.raw_cosine for row in results]
    assert cosines == sorted(cosines, reverse=True)


def test_one_missing_candidate_fails_whole_request_without_fallback():
    save(music_id(1), (1, 0))
    save(music_id(2), (0, 1))
    pairs = [(music_id(1), 1), (music_id(2), 2), (music_id(3), 1)]

    with pytest.raises(CandidateValidationFailed) as caught:
        rank(pairs)

    # revision 2가 없어도 revision 1로 대체하지 않는다.
    assert [d.status for d in caught.value.diagnostics] == [
        Status.COMPATIBLE, Status.MISSING_SOURCE, Status.MISSING_SOURCE]
