"""Synthetic vectors, real PostgreSQL connections and deterministic lock races."""
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from threading import Barrier
import pytest
import psycopg
from app.core.database import connect_database
from app.core.migrations import apply_migrations
from app.repository.audio_lifecycle_repository import AudioLifecycleRepository, AudioDeleted
from app.repository.audio_processing_repository import AudioProcessingRepository
from app.repository.embedding_repository import AudioEmbeddingRepository, prepare_embedding
from test_audio_identity_migrations import migration_database
from test_embedding_storage import make_result
from test_candidate_ranking import store as save_candidate, vector
from test_text_embedding_storage import make_result as text_result
pytestmark = pytest.mark.skipif(os.environ.get('RUN_IDENTITY_MIGRATION_TESTS') != '1', reason='Isolated DB opt-in required')

@pytest.fixture
def repo(migration_database):
    apply_migrations()
    return AudioProcessingRepository()

def claim(repo, revision=1, music='music'):
    result = make_result()
    with connect_database() as c:
        attempt = repo.acquire(c, music, revision, result.metadata['source_sha256'], prepare_embedding(result)[1])
    return attempt

def deleted(revision=1, music='music'):
    with connect_database() as c:
        return AudioLifecycleRepository().delete_through(c, music, revision)

def status(repo, attempt):
    with connect_database() as c:
        c.execute('SET TRANSACTION READ ONLY')
        return repo.get_status(c, attempt.music_id, attempt.audio_revision, attempt.profile_sha256)

def counts():
    with connect_database() as c:
        return tuple((c.execute('SELECT count(*) FROM ai_embeddings.' + name).fetchone()[0] for name in ('audio_sources', 'audio_embeddings', 'audio_processing_attempts')))

def test_boundary_is_monotonic_idempotent_and_source_free(repo):
    one = deleted(3)
    assert deleted(3) == one and deleted(1) == one
    assert deleted(5)[0] == 5
    assert counts() == (0, 0, 0)
    with connect_database() as c:
        value = repo.get_status(c, 'music', 4, 'a' * 64)
        assert value.state == 'deleted' and value.source_sha256 is None
        assert all((asdict(value)[key] is None for key in ('attempt_id', 'started_at', 'finished_at', 'failure_kind', 'failure_reason')))
        assert repo.get_status(c, 'music', 6, 'a' * 64) is None
        assert repo.get_status(c, 'other', 1, 'a' * 64) is None
    assert claim(repo, 6).audio_revision == 6
    assert claim(repo, 1, 'other').music_id == 'other'

@pytest.mark.parametrize('operation', ['acquire', 'save', 'complete', 'fail', 'stale'])
def test_deleted_operations_fail_even_if_caller_commits(repo, operation):
    a = claim(repo)
    deleted()
    before = counts()
    with connect_database() as c:
        with pytest.raises(AudioDeleted):
            mutate(repo, c, a, operation)
    assert counts() == before
    assert status(repo, a).state == 'deleted'

def mutate(repo, c, a, operation):
    result = make_result()
    if operation in ('acquire', 'stale'):
        cutoff = c.execute('SELECT clock_timestamp()').fetchone()[0] if operation == 'stale' else None
        return repo.acquire(c, a.music_id, a.audio_revision, a.source_sha256, prepare_embedding(result)[1], stale_before=cutoff)
    if operation == 'save':
        return repo.embeddings.save(c, a.music_id, a.audio_revision, result)
    if operation == 'complete':
        return repo.complete(c, a, result)
    return repo.fail(c, a, 'transient', 'audio_storage_failed')

@pytest.mark.parametrize('operation', ['acquire', 'save', 'complete', 'fail'])
@pytest.mark.parametrize('delete_first', [False, True])
def test_delete_writer_races_are_serialized(repo, operation, delete_first):
    a = claim(repo, 2) if operation in ('complete', 'fail') else None
    if a is None:
        from app.repository.audio_processing_repository import ProcessingAttempt
        from uuid import uuid4
        a = ProcessingAttempt(uuid4(), 'music', 2, make_result().metadata['source_sha256'], 'a' * 64)
    gate = Barrier(2, timeout=20)

    def second():
        with connect_database() as c:
            gate.wait()
            if delete_first:
                with pytest.raises(AudioDeleted):
                    mutate(repo, c, a, operation)
            else:
                AudioLifecycleRepository().delete_through(c, 'music', 2)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connect_database() as first:
            if delete_first:
                AudioLifecycleRepository().delete_through(first, 'music', 2)
            else:
                mutate(repo, first, a, operation)
            future = pool.submit(second)
            gate.wait()
        future.result()
    with connect_database() as c:
        assert c.execute('SELECT deleted_through_revision FROM ai_embeddings.audio_lifecycle').fetchone() == (2,)
    assert status(repo, a).state == 'deleted'

def test_initial_guard_race_and_rollback(repo):
    gate = Barrier(2, timeout=20)

    def request(boundary):
        with connect_database() as c:
            gate.wait()
            return AudioLifecycleRepository().delete_through(c, 'music', boundary)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(request, n) for n in (1, 2)]
        [f.result() for f in futures]
    assert deleted(1)[0] == 2
    with pytest.raises(RuntimeError):
        with connect_database() as c:
            AudioLifecycleRepository().delete_through(c, 'music', 9)
            raise RuntimeError('rollback')
    assert deleted(1)[0] == 2

def test_physical_rows_remain_and_all_profiles_are_hidden(repo):
    a = claim(repo)
    result = make_result()
    with connect_database() as c:
        repo.complete(c, a, result)
        result.metadata['device'] = 'other'
        second = repo.embeddings.save(c, 'music', 1, result)
    before = counts()
    deleted()
    assert counts() == before
    with connect_database() as c:
        assert repo.embeddings.get(c, 'music', 1, a.profile_sha256) is None
        assert repo.embeddings.get(c, 'music', 1, second.generation_profile_sha256) is None
        assert repo.embeddings.search(c, make_result())['candidate_count'] == 0
    assert status(repo, a).state == 'deleted'

def test_candidate_diagnostics_ranking_and_text_search(repo):
    from app.repository.embedding_repository import TextEmbeddingRepository
    with connect_database() as c:
        a = save_candidate(c, 'music', (1,))
        b = save_candidate(c, 'other', (1,))
        before = repo.embeddings.check_candidate_compatibility(c, [('music', 1), ('other', 1)], text_result())
    deleted()
    with connect_database() as c:
        diagnosed = repo.embeddings.check_candidate_compatibility(c, [('music', 1), ('other', 1)], text_result())
        assert [d.status.value for d in diagnosed] == ['DELETED', 'COMPATIBLE']
        with pytest.raises(ValueError, match='candidate_identity_unavailable'):
            repo.embeddings.rank_candidates(c, [d.compatible_candidate for d in before], text_result())
        assert [r['music_id'] for r in TextEmbeddingRepository().search_audio(c, text_result())['results']] == ['other']

@pytest.mark.parametrize('isolation', ['REPEATABLE READ', 'SERIALIZABLE'])
def test_old_snapshot_writer_does_not_hide_serialization_failure(repo, isolation):
    a = claim(repo)
    with connect_database() as c:
        c.execute('SET TRANSACTION ISOLATION LEVEL ' + isolation)
        c.execute('SELECT * FROM ai_embeddings.audio_lifecycle').fetchall()
        deleted()
        with pytest.raises(psycopg.errors.SerializationFailure):
            repo.complete(c, a, make_result())
    assert status(repo, a).state == 'deleted'

def test_status_snapshot_precedes_concurrent_delete(repo):
    a = claim(repo)
    gate = Barrier(2, timeout=20)

    def request():
        with connect_database() as c:
            c.execute('SET TRANSACTION READ ONLY')

            class Interleaved:

                def execute(self, sql, params):
                    cursor = c.execute(sql, params)
                    gate.wait()
                    gate.wait()
                    return cursor
            return repo.get_status(Interleaved(), 'music', 1, a.profile_sha256)
    with ThreadPoolExecutor(max_workers=1) as pool:
        f = pool.submit(request)
        gate.wait()
        deleted()
        gate.wait()
        assert f.result().state == 'processing'
    assert status(repo, a).state == 'deleted'

@pytest.mark.parametrize('operation', ['acquire', 'save', 'complete', 'fail'])
def test_outer_rollback_preserves_all_writer_atomicity(repo, operation):
    a = claim(repo) if operation in ('complete', 'fail') else None
    if a is None:
        from app.repository.audio_processing_repository import ProcessingAttempt
        from uuid import uuid4
        a = ProcessingAttempt(uuid4(), 'music', 1, make_result().metadata['source_sha256'], 'a' * 64)
    before = counts()
    with pytest.raises(RuntimeError):
        with connect_database() as c:
            mutate(repo, c, a, operation)
            raise RuntimeError('caller rollback')
    assert counts() == before

def test_acquire_validation_error_rolls_back_first_guard_when_caught(repo):
    with connect_database() as c:
        with pytest.raises(psycopg.errors.CheckViolation):
            repo.acquire(c, 'music', 1, 'invalid', prepare_embedding(make_result())[1])
    with connect_database() as c:
        assert c.execute('SELECT count(*) FROM ai_embeddings.audio_lifecycle').fetchone() == (0,)
    assert counts() == (0, 0, 0)

def test_all_500_candidates_are_required_before_top100(repo):
    with connect_database() as c:
        inputs = [save_candidate(c, 'music-' + str(i), (1,)) for i in range(500)]
    deleted(1, 'music-499')
    with connect_database() as c:
        with pytest.raises(ValueError, match='candidate_identity_unavailable'):
            repo.embeddings.rank_candidates(c, inputs, text_result())

def test_storage_deleted_request_never_generates(repo, tmp_path):
    from unittest.mock import Mock
    from app.embedding.storage import AudioEmbeddingStorage
    path = tmp_path / 'source'
    path.write_bytes(b'synthetic source')
    deleted()
    generator = Mock()
    generator.generation_profile.return_value = prepare_embedding(make_result())[1]
    with pytest.raises(AudioDeleted):
        AudioEmbeddingStorage(generator).store('music', path, audio_revision=1)
    generator.generate.assert_not_called()

def test_migration_five_preserves_existing_sources_embeddings_attempts(migration_database, monkeypatch, tmp_path):
    import shutil
    from app.core import migrations
    production = migrations.MIGRATION_DIRECTORY
    for source in production.glob('000[1-4]*.sql'):
        shutil.copyfile(source, tmp_path / source.name)
    monkeypatch.setattr(migrations, 'MIGRATION_DIRECTORY', tmp_path)
    apply_migrations()
    with connect_database() as c:
        with monkeypatch.context() as old_schema:
            old_schema.setattr('app.repository.embedding_repository.lock_audio_lifecycle', lambda *args: None)
            saved = AudioEmbeddingRepository().save(c, 'music', 1, make_result())
        c.execute("INSERT INTO ai_embeddings.audio_processing_attempts (music_id,audio_revision,source_sha256,generation_profile_sha256,state) VALUES (%s,%s,%s,%s,'processing')", ('music', 1, saved.source_sha256, saved.generation_profile_sha256))
        previous = {name: c.execute('SELECT * FROM ai_embeddings.' + name).fetchall() for name in ('audio_sources', 'audio_embeddings', 'audio_processing_attempts')}
    monkeypatch.setattr(migrations, 'MIGRATION_DIRECTORY', production)
    assert apply_migrations() == ['0005_audio_lifecycle.sql']
    assert apply_migrations() == []
    with connect_database() as c:
        assert {name: c.execute('SELECT * FROM ai_embeddings.' + name).fetchall() for name in previous} == previous
