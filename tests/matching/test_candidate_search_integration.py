"""합성 벡터와 실제 PostgreSQL/pgvector로 CandidateSearch를 검증한다. 모델 추론은 하지 않는다."""

import math
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus
import pytest

from app.core.database import connect_database
from app.core.migrations import apply_migrations
from app.embedding.audio_embedding import PREPROCESSING_VERSION, AudioEmbeddingResult
from app.matching.candidate_search import CandidateSearch, CandidateValidationFailed
from app.repository.audio_lifecycle_repository import AudioDeleted, AudioLifecycleRepository
from app.repository.audio_processing_repository import AudioProcessingRepository
from app.repository.embedding_repository import (
    AudioEmbeddingRepository,
    CandidateCompatibilityStatus as Status,
    prepare_embedding,
)
from tests.embedding.test_audio_identity_migrations import migration_database
from tests.embedding.test_candidate_ranking import store, vector
from tests.embedding.test_embedding_database import result as audio_result
from tests.embedding.test_embedding_storage import make_result as four_dimension_audio
from tests.embedding.test_text_embedding_storage import make_result as text_result


pytestmark = pytest.mark.skipif(os.environ.get('RUN_IDENTITY_MIGRATION_TESTS') != '1',
                                reason='Explicit isolated migration database opt-in required')

TIMEOUT = 20
PAIRS = [('a', 1), ('b', 1)]


@pytest.fixture(autouse=True)
def schema(migration_database):
    apply_migrations()


class HookedSearch(AudioEmbeddingRepository):
    """실제 Repository 호출 앞뒤의 정해진 지점에서만 hook을 실행하는 검색."""

    def __init__(self, hook=lambda point, connection: None, values=(1, 0)):
        self.hook = hook
        self.query = text_result(vector(*values))
        self.ranking_calls = 0

    def generate(self, text):
        self.hook('generate', None)
        return self.query

    def check_candidate_compatibility(self, connection, candidates, query):
        self.hook('before_check', connection)
        diagnostics = super().check_candidate_compatibility(connection, candidates, query)
        self.hook('after_check', connection)
        return diagnostics

    def rank_candidates(self, connection, candidates, query):
        self.ranking_calls += 1
        results = super().rank_candidates(connection, candidates, query)
        self.hook('after_rank', connection)
        return results

    def run(self, pairs=PAIRS):
        return CandidateSearch(self, self).search('calm piano', pairs)


def search(pairs=PAIRS, **options):
    return HookedSearch(**options).run(pairs)


def assert_rejected(pairs, statuses, **options):
    service = HookedSearch(**options)
    with pytest.raises(CandidateValidationFailed, match='^candidate_validation_failed$') as caught:
        service.run(pairs)
    diagnostics = caught.value.diagnostics
    assert [(d.music_id, d.audio_revision) for d in diagnostics] == list(pairs)
    assert [d.ordinal for d in diagnostics] == list(range(len(pairs)))
    assert [d.status for d in diagnostics] == statuses
    assert service.ranking_calls == 0


@contextmanager
def search_paused_at(point, pairs=PAIRS):
    """검색 스레드를 지점에서 멈춘다. 어느 쪽이 실패해도 Event를 풀어 스레드를 끝낸다."""
    reached, release = Event(), Event()

    def hook(current, connection):
        if current == point:
            if connection is not None:
                # 멈춘 지점은 SET TRANSACTION 이후의 열린 트랜잭션이다.
                assert connection.info.transaction_status == TransactionStatus.INTRANS
            reached.set()
            assert release.wait(TIMEOUT), 'search was not released'

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(search, pairs, hook=hook)
        future.add_done_callback(lambda _: reached.set())
        try:
            assert reached.wait(TIMEOUT), 'search did not reach the pause'
            if future.done():
                future.result()
                pytest.fail('search finished without reaching the pause')
            yield future
            assert not future.done()
        finally:
            release.set()


def save(music_id, values, **options):
    with connect_database() as connection:
        return store(connection, music_id, values, **options)


def execute(statement, params=()):
    with connect_database() as connection:
        return connection.execute(statement, params).rowcount


def delete_through(music_id, revision=1):
    with connect_database() as connection:
        return AudioLifecycleRepository().delete_through(connection, music_id, revision)


def wait_until(statement, params):
    """고정 대기 없이 실제 DB 상태를 제한 시간 안에서 다시 조회한다."""
    deadline = time.monotonic() + TIMEOUT
    with connect_database() as connection:
        # 트랜잭션 안에서는 pg_stat_activity가 고정되므로 조회마다 새로 읽는다.
        connection.autocommit = True
        while not connection.execute(statement, params).fetchone()[0]:
            assert time.monotonic() < deadline, statement


@pytest.fixture
def two_candidates():
    return save('a', (1, 0)), save('b', (1, 1))


def identities(rows):
    return [(row.music_id, row.audio_revision, row.embedding_id, row.generation_profile_sha256)
            for row in rows]


def test_matches_direct_repository_result_and_excludes_unrequested_rows():
    for music_id, revision in (('음악', 1), ('a', 10), ('a', 2), ('B', 1)):
        save(music_id, (1, 1), revision=revision)
    save('low', (-1, 0))
    save('outside', (1, 0))
    save('B', (1, 0), revision=2)
    pairs = [('low', 1), ('음악', 1), ('a', 10), ('B', 1), ('a', 2)]
    repository, query = AudioEmbeddingRepository(), text_result(vector(1, 0))
    with connect_database() as connection:
        diagnostics = repository.check_candidate_compatibility(connection, pairs, query)
        direct = repository.rank_candidates(
            connection, [d.compatible_candidate for d in diagnostics], query)
    results = search(pairs)
    assert results == direct
    assert [(row.music_id, row.audio_revision) for row in results] == [
        ('B', 1), ('a', 2), ('a', 10), ('음악', 1), ('low', 1)]
    assert len({row.raw_cosine for row in results[:4]}) == 1


def missing_music():
    return ('bad', 1), Status.MISSING_SOURCE


def missing_revision():
    save('bad', (1, 0), revision=1)
    return ('bad', 2), Status.MISSING_SOURCE


def missing_embedding():
    execute('INSERT INTO ai_embeddings.audio_sources VALUES (%s, %s, %s)', ('bad', 1, 'a' * 64))
    return ('bad', 1), Status.MISSING_EMBEDDING


def incompatible_profile():
    metadata = dict(audio_result().metadata, preprocessing_version='incompatible')
    with connect_database() as connection:
        AudioEmbeddingRepository().save(
            connection, 'bad', 1, AudioEmbeddingResult(vector(1, 0), metadata))
    return ('bad', 1), Status.INCOMPATIBLE_PROFILE


def ambiguous_profile():
    save('bad', (1, 0))
    save('bad', (1, 0), device='cuda')
    return ('bad', 1), Status.AMBIGUOUS_PROFILE


def invalid_dimension():
    with connect_database() as connection:
        AudioEmbeddingRepository().save(connection, 'bad', 1, four_dimension_audio())
    return ('bad', 1), Status.INVALID_DIMENSION


def deleted_music():
    save('bad', (1, 0))
    delete_through('bad')
    return ('bad', 1), Status.DELETED


def duplicate_pair():
    return ('a', 1), Status.DUPLICATE


@pytest.mark.parametrize('prepare', [
    missing_music, missing_revision, missing_embedding, incompatible_profile,
    ambiguous_profile, invalid_dimension, deleted_music, duplicate_pair,
])
def test_one_invalid_candidate_fails_the_whole_request(two_candidates, prepare):
    pair, status = prepare()
    assert_rejected([('a', 1), pair, ('b', 1)], [Status.COMPATIBLE, status, Status.COMPATIBLE])


@pytest.mark.parametrize('count,invalid', [(100, {0, 50, 99}), (500, {0, 250, 499})])
def test_partially_invalid_batch_never_returns_remaining_candidates(count, invalid):
    pairs = [(f'music-{index:03}', 1) for index in range(count)]
    with connect_database() as connection:
        for index, (music_id, _) in enumerate(pairs):
            if index not in invalid:
                store(connection, music_id, (1, 0))
    assert_rejected(pairs, [Status.MISSING_SOURCE if index in invalid else Status.COMPATIBLE
                            for index in range(count)])


def test_101_valid_candidates_return_the_best_100():
    pairs = [(f'music-{index:03}', 1) for index in range(101)]
    with connect_database() as connection:
        for index, (music_id, _) in enumerate(pairs):
            store(connection, music_id, (index + 1, 101 - index))
    results = search(pairs)
    # 첫 번째 후보의 cosine이 가장 낮다.
    assert [row.music_id for row in results] == [music_id for music_id, _ in reversed(pairs[1:])]


def test_pgvector_nan_ranked_first_is_rejected(two_candidates):
    overflow = save('overflow', (1e30,))
    pairs = [*PAIRS, ('overflow', 1)]
    repository, query = AudioEmbeddingRepository(), text_result(vector(1e30))
    with connect_database() as connection:
        direct = repository.rank_candidates(connection, [*two_candidates, overflow], query)
    assert direct[0].rank == 1 and direct[0].music_id == 'overflow'
    assert math.isnan(direct[0].raw_cosine)
    service = HookedSearch(values=(1e30,))
    with pytest.raises(ValueError, match='^invalid_database_cosine$'):
        service.run(pairs)
    assert service.ranking_calls == 1


def test_diagnostics_and_ranking_share_one_repeatable_read_read_only_transaction(two_candidates):
    observed = {}

    def hook(point, connection):
        if connection is not None:
            observed[point] = connection, connection.execute(
                """SELECT pg_backend_pid(), current_setting('transaction_isolation'),
                          current_setting('transaction_read_only')""").fetchone()

    assert len(search(hook=hook)) == 2
    assert list(observed) == ['before_check', 'after_check', 'after_rank']
    assert len({id(connection) for connection, _ in observed.values()}) == 1
    assert len({row for _, row in observed.values()}) == 1
    assert observed['after_rank'][1][1:] == ('repeatable read', 'on')


@pytest.mark.parametrize('point', ['generate', 'before_check'])
def test_delete_committed_before_the_first_candidate_query_is_rejected(two_candidates, point):
    # before_check는 SET TRANSACTION 이후다. snapshot은 그 시점이 아니라 첫 조회에서 생긴다.
    with search_paused_at(point) as future:
        delete_through('a')
    with pytest.raises(CandidateValidationFailed) as caught:
        future.result(timeout=TIMEOUT)
    assert [d.status for d in caught.value.diagnostics] == [Status.DELETED, Status.COMPATIBLE]


def logical_delete():
    delete_through('a')


def physical_delete():
    assert execute("DELETE FROM ai_embeddings.audio_embeddings WHERE music_id = 'a'") == 1


def new_compatible_profile():
    save('a', (0, 1), device='cuda')


@pytest.mark.parametrize('change,next_status', [
    (logical_delete, Status.DELETED),
    (physical_delete, Status.MISSING_EMBEDDING),
    (new_compatible_profile, Status.AMBIGUOUS_PROFILE),
])
def test_change_after_diagnostics_affects_only_new_requests(two_candidates, change, next_status):
    before = search()
    assert identities(before) == identities(two_candidates)
    with search_paused_at('after_check') as future:
        change()
    assert future.result(timeout=TIMEOUT) == before
    assert_rejected(PAIRS, [next_status, Status.COMPATIBLE])


def test_vector_update_after_diagnostics_keeps_the_original_cosine(two_candidates):
    before = search()
    assert [row.music_id for row in before] == ['a', 'b']
    assert before[0].raw_cosine == pytest.approx(1, abs=1e-6, rel=0)
    with search_paused_at('after_check') as future:
        assert execute("UPDATE ai_embeddings.audio_embeddings SET embedding = %s::vector "
                       "WHERE music_id = 'a'", (str(vector(0, 1)[0].tolist()),)) == 1
    assert future.result(timeout=TIMEOUT) == before
    after = search()
    assert [row.music_id for row in after] == ['b', 'a']
    assert after[1].raw_cosine == pytest.approx(0, abs=1e-6, rel=0)


def test_new_revision_after_diagnostics_keeps_the_selected_identity(two_candidates):
    before = search()
    with search_paused_at('after_check') as future:
        # 새 revision의 cosine이 더 높아도 요청한 revision을 대신할 수 없다.
        newer = save('b', (1, 0), revision=2)
    assert future.result(timeout=TIMEOUT) == before
    assert search() == before
    assert identities(search([('b', 2)])) == identities([newer])


def test_uncommitted_delete_lock_does_not_block_search(two_candidates):
    before = search()
    with connect_database() as deleter:
        AudioLifecycleRepository().delete_through(deleter, 'a', 1)
        with connect_database() as probe:
            with pytest.raises(psycopg.errors.LockNotAvailable):
                probe.execute("SELECT 1 FROM ai_embeddings.audio_lifecycle "
                              "WHERE music_id = 'a' FOR UPDATE NOWAIT")
        assert search() == before
        assert deleter.info.transaction_status == TransactionStatus.INTRANS
    assert_rejected(PAIRS, [Status.DELETED, Status.COMPATIBLE])


def test_open_search_does_not_block_delete_commit(two_candidates):
    before = search()
    with search_paused_at('after_rank') as future:
        delete_through('a')
        with connect_database() as reader:
            assert reader.execute("SELECT deleted_through_revision FROM ai_embeddings.audio_lifecycle "
                                  "WHERE music_id = 'a'").fetchone() == (1,)
    assert future.result(timeout=TIMEOUT) == before
    assert_rejected(PAIRS, [Status.DELETED, Status.COMPATIBLE])


def test_registration_delete_and_search_never_produce_a_partial_result():
    attempts = AudioProcessingRepository()
    audio = AudioEmbeddingResult(vector(1, 1), dict(
        audio_result().metadata, preprocessing_version=PREPROCESSING_VERSION))
    profile = prepare_embedding(audio)[1]

    def acquire(revision):
        with connect_database() as connection:
            return attempts.acquire(connection, 'b', revision, audio.metadata['source_sha256'], profile)

    save('a', (1, 0))

    # 1. 등록이 commit되기 전에는 전체 실패하고, commit된 뒤에는 전체 성공한다.
    first = acquire(1)
    assert_rejected(PAIRS, [Status.COMPATIBLE, Status.MISSING_EMBEDDING])
    with connect_database() as writer:
        saved = attempts.complete(writer, first, audio)
        assert_rejected(PAIRS, [Status.COMPATIBLE, Status.MISSING_EMBEDDING])
    before = search()
    assert [row.music_id for row in before] == ['a', 'b']
    assert before[1].embedding_id == saved.id

    # 2. 검색이 멈춘 동안 삭제가 먼저 lifecycle 행을 잠그고, 늦은 완료는 그 잠금을 기다린다.
    late = acquire(2)
    started = Event()
    writer_pid = []

    def complete_late():
        with connect_database() as writer:
            writer_pid.append(writer.info.backend_pid)
            started.set()
            return attempts.complete(writer, late, audio)

    with search_paused_at('after_check') as paused:
        with ThreadPoolExecutor(max_workers=1) as pool:
            # deleter가 나중에 종료되면 pool이 writer를 기다리기 전에 잠금도 풀린다.
            with connect_database() as deleter:
                AudioLifecycleRepository().delete_through(deleter, 'b', 2)
                completion = pool.submit(complete_late)
                assert started.wait(TIMEOUT)
                wait_until('SELECT %s = ANY(pg_blocking_pids(%s))',
                           (deleter.info.backend_pid, writer_pid[0]))
                # 삭제가 commit되지 않았으므로 새 검색도 막히지 않고 전체 성공한다.
                assert search() == before
                assert not completion.done()
            with pytest.raises(AudioDeleted):
                completion.result(timeout=TIMEOUT)
        assert_rejected(PAIRS, [Status.COMPATIBLE, Status.DELETED])
    assert paused.result(timeout=TIMEOUT) == before

    # 3. 삭제 경계가 유지되고, 늦은 완료는 embedding이나 처리 상태를 바꾸지 못한다.
    assert_rejected([('a', 1), ('b', 2)], [Status.COMPATIBLE, Status.DELETED])
    with connect_database() as reader:
        assert reader.execute("SELECT deleted_through_revision FROM ai_embeddings.audio_lifecycle "
                              "WHERE music_id = 'b'").fetchone() == (2,)
        assert reader.execute("SELECT id::text FROM ai_embeddings.audio_embeddings "
                              "WHERE music_id = 'b'").fetchall() == [(saved.id,)]
        assert reader.execute("SELECT state FROM ai_embeddings.audio_processing_attempts "
                              "WHERE attempt_id = %s", (late.id,)).fetchone() == ('processing',)


def run_failing_search(error):
    """실패한 검색의 연결이 닫히고 서버의 backend와 lock도 사라졌는지 확인한다."""
    captured = {}

    def hook(point, connection):
        if connection is not None:
            captured.setdefault('connection', connection)
            captured.setdefault('pid', connection.info.backend_pid)

    service = HookedSearch(hook=hook)
    with pytest.raises(error):
        service.run()
    assert captured['connection'].closed
    wait_until('SELECT NOT EXISTS (SELECT 1 FROM pg_stat_activity WHERE pid = %s)',
               (captured['pid'],))
    with connect_database() as reader:
        assert reader.execute('SELECT count(*) FROM pg_locks WHERE pid = %s',
                              (captured['pid'],)).fetchone() == (0,)
    return service


def test_sql_error_during_diagnostics_releases_the_connection(two_candidates):
    before = search()
    execute('ALTER TABLE ai_embeddings.audio_lifecycle RENAME TO audio_lifecycle_hidden')
    service = run_failing_search(psycopg.errors.UndefinedTable)
    assert service.ranking_calls == 0
    execute('ALTER TABLE ai_embeddings.audio_lifecycle_hidden RENAME TO audio_lifecycle')
    save('c', (0, 1))
    assert search() == before
    assert len(search([*PAIRS, ('c', 1)])) == 3


def test_sql_error_during_ranking_releases_the_connection(two_candidates):
    before = search()
    stored = vector(1, 0)[0].tolist()
    with connect_database() as connection:
        name, = connection.execute("""SELECT conname FROM pg_constraint
            WHERE conrelid = 'ai_embeddings.audio_embeddings'::regclass
              AND pg_get_constraintdef(oid) LIKE '%vector_dims%'""").fetchone()
        # 격리 DB에서만 제약을 제거해, 진단은 통과하고 ranking의 실제 거리 계산이 실패하게 한다.
        connection.execute(sql.SQL('ALTER TABLE ai_embeddings.audio_embeddings DROP CONSTRAINT {}')
                           .format(sql.Identifier(name)))
        connection.execute("UPDATE ai_embeddings.audio_embeddings SET embedding = '[1,0]' "
                           "WHERE music_id = 'a'")
    service = run_failing_search(psycopg.errors.DataException)
    assert service.ranking_calls == 1
    assert execute("UPDATE ai_embeddings.audio_embeddings SET embedding = %s::vector "
                   "WHERE music_id = 'a'", (str(stored),)) == 1
    save('c', (0, 1))
    assert search() == before
    assert len(search([*PAIRS, ('c', 1)])) == 3


def test_write_inside_search_transaction_is_rejected(two_candidates):
    before = search()

    def hook(point, connection):
        if point == 'after_check':
            connection.execute('DELETE FROM ai_embeddings.audio_embeddings')

    with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        search(hook=hook)
    assert search() == before
