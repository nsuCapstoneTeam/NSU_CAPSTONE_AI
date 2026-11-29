"""Synthetic 벡터와 실제 PostgreSQL 독립 연결로 상태 snapshot을 검증한다."""
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Barrier
from unittest.mock import Mock

import pytest

from app.core.database import connect_database
from app.core.migrations import apply_migrations
from app.embedding.storage import AudioEmbeddingStorage
from app.repository.audio_processing_repository import AudioProcessingRepository, AttemptNoLongerProcessing
from app.repository.embedding_repository import EmbeddingConflict, prepare_embedding
from test_audio_identity_migrations import migration_database
from test_embedding_storage import make_result

pytestmark = pytest.mark.skipif(os.environ.get('RUN_IDENTITY_MIGRATION_TESTS') != '1',
                                reason='Explicit isolated migration database opt-in required')


@pytest.fixture
def repo(migration_database):
    apply_migrations()
    return AudioProcessingRepository()


def claim(repo, result, revision=1, **kwargs):
    with connect_database() as conn:
        return repo.acquire(conn, 'music', revision, result.metadata['source_sha256'],
                            prepare_embedding(result)[1], **kwargs)


def read(repo, attempt):
    with connect_database() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        return repo.get_status(conn, attempt.music_id, attempt.audio_revision, attempt.profile_sha256)


def test_missing_identity_and_profile_never_fall_back(repo):
    result = make_result()
    attempt = claim(repo, result)
    with connect_database() as conn:
        assert repo.get_status(conn, 'missing', 1, attempt.profile_sha256) is None
        assert repo.get_status(conn, 'music', 2, attempt.profile_sha256) is None
        assert repo.get_status(conn, 'music', 1, 'a' * 64) is None
    assert read(repo, attempt).state == 'processing'


def test_historical_embedding_is_ready_without_attempt(repo):
    with connect_database() as conn:
        saved = repo.embeddings.save(conn, 'music', 1, make_result())
    with connect_database() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        value = repo.get_status(conn, 'music', 1, saved.generation_profile_sha256)
    assert value.state == 'ready' and value.attempt_id is None
    assert value.failure_reason is None


def test_revisions_and_profiles_are_independent(repo):
    result = make_result()
    a = claim(repo, result)
    result.metadata['device'] = 'other'
    b = claim(repo, result)
    c = claim(repo, result, revision=2)
    with connect_database() as conn:
        repo.fail(conn, a, 'input', 'audio_file_empty')
        repo.complete(conn, b, result)
    assert read(repo, a).state == 'failed'
    assert read(repo, a).failure_kind == 'input'
    assert read(repo, b).state == 'ready'
    assert read(repo, c).state == 'processing'


def test_takeover_and_late_results_leave_current_state_consistent(repo):
    result = make_result()
    old = claim(repo, result)
    before = read(repo, old)
    new = claim(repo, result, stale_before=before.started_at)
    current = read(repo, new)
    assert current.state == 'processing' and current.attempt_id == new.id
    assert current.failure_reason is None
    for complete in (True, False):
        with connect_database() as conn:
            with pytest.raises(AttemptNoLongerProcessing):
                if complete:
                    repo.complete(conn, old, result)
                else:
                    repo.fail(conn, old, 'transient', 'audio_embedding_failed')
    with connect_database() as conn:
        repo.complete(conn, new, result)
    ready = read(repo, new)
    assert ready.state == 'ready' and ready.attempt_id == new.id
    assert ready.failure_kind is None and ready.failure_reason is None


def test_savepoint_rollback_cannot_publish_ready(repo):
    result = make_result()
    attempt = claim(repo, result)
    result.metadata['device'] = 'changed'
    with connect_database() as conn:
        with pytest.raises(EmbeddingConflict):
            repo.complete(conn, attempt, result)
    assert read(repo, attempt).state == 'processing'
    with connect_database() as conn:
        repo.fail(conn, attempt, 'transient', 'audio_storage_failed')
    assert read(repo, attempt).failure_reason == 'audio_storage_failed'


def test_query_keeps_one_snapshot_when_writer_commits_before_fetch(repo):
    result = make_result()
    attempt = claim(repo, result)
    gate = Barrier(2, timeout=20)

    def request():
        with connect_database() as conn:
            conn.execute('SET TRANSACTION READ ONLY')
            class InterleavedRead:
                def execute(self, statement, params):
                    cursor = conn.execute(statement, params)
                    gate.wait()
                    gate.wait()
                    return cursor
            return repo.get_status(InterleavedRead(), 'music', 1, attempt.profile_sha256)

    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(request)
        try:
            gate.wait()
            with connect_database() as writer:
                repo.complete(writer, attempt, result)
            gate.wait()
            previous = pending.result()
        finally:
            gate.abort()
    assert previous.state == 'processing' and previous.finished_at is None
    current = read(repo, attempt)
    assert current.state == 'ready' and current.finished_at is not None


def test_status_does_not_invoke_generator_or_modify_rows(repo, monkeypatch):
    result = make_result()
    attempt = claim(repo, result)
    generator = Mock(side_effect=AssertionError('inference forbidden'))
    monkeypatch.setattr('app.embedding.audio_embedding.AudioEmbeddingGenerator.generate', generator)
    with connect_database() as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        for _ in range(3):
            assert repo.get_status(conn, 'music', 1, attempt.profile_sha256).state == 'processing'
        assert conn.execute('SELECT count(*) FROM ai_embeddings.audio_processing_attempts').fetchone() == (1,)
        assert conn.execute('SELECT count(*) FROM ai_embeddings.audio_embeddings').fetchone() == (0,)
    generator.assert_not_called()


def test_raw_failure_details_are_not_exposed(repo):
    attempt = claim(repo, make_result())
    with connect_database() as conn:
        repo.fail(conn, attempt, 'transient', 'postgres://password@server/private.wav')
    assert read(repo, attempt).failure_reason == 'unclassified_failure'


def test_ready_without_embedding_is_rejected(repo):
    attempt = claim(repo, make_result())
    with connect_database() as conn:
        conn.execute("UPDATE ai_embeddings.audio_processing_attempts SET state='ready', finished_at=clock_timestamp()")
    with pytest.raises(EmbeddingConflict, match='ready_embedding_missing'):
        read(repo, attempt)


def test_timeout_after_commit_is_observed_as_ready(repo, tmp_path, monkeypatch):
    from app.embedding.audio_embedding import audio_file_sha256

    path = tmp_path / 'audio'
    path.write_bytes(b'synthetic source')
    result = make_result()
    result.metadata['source_sha256'] = audio_file_sha256(path)
    generator = Mock()
    generator.generation_profile.return_value = prepare_embedding(result)[1]
    generator.generate.return_value = result
    calls = 0

    @contextmanager
    def lose_acknowledgement():
        nonlocal calls
        calls += 1
        with connect_database() as conn:
            yield conn
        if calls == 2:
            raise TimeoutError('commit acknowledgement lost')

    monkeypatch.setattr('app.embedding.storage.connect_database', lose_acknowledgement)
    with pytest.raises(TimeoutError):
        AudioEmbeddingStorage(generator).store('music', path, audio_revision=1)
    profile = prepare_embedding(result)[1]
    from app.repository.embedding_repository import generation_profile_sha256
    with connect_database() as conn:
        status = repo.get_status(conn, 'music', 1, generation_profile_sha256(profile))
    assert status.state == 'ready' and status.failure_reason is None
    generator.generate.assert_called_once()


def test_processing_owner_wins_over_old_future_timestamp(repo):
    result = make_result()
    old = claim(repo, result)
    with connect_database() as conn:
        repo.fail(conn, old, 'input', 'audio_file_empty')
    current = claim(repo, result)
    with connect_database() as conn:
        conn.execute("UPDATE ai_embeddings.audio_processing_attempts SET started_at=clock_timestamp()+interval '1 day' WHERE attempt_id=%s", (old.id,))
    assert read(repo, current).attempt_id == current.id
    assert read(repo, current).state == 'processing'